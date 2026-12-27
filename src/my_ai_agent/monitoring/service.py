"""Background monitor: samples hardware/network on worker threads and publishes snapshots.

Nothing here touches Qt. The UI subscribes through a callback and re-emits snapshots as a Qt
signal, so the interface thread never performs a probe (no network call can freeze the window).
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, RLock, Thread
from typing import Any

from my_ai_agent.monitoring.network import (
    Connectivity, PublicIpInfo, PublicIpLookup, ThroughputMeter, VpnStatus, active_interface_names,
    check_connectivity, detect_vpn, local_ip, read_system_proxy,
)
from my_ai_agent.monitoring.system import SystemSample, SystemSampler

logger = logging.getLogger("my_ai_agent.monitor")


@dataclass(slots=True)
class MonitorConfig:
    enabled: bool = True
    panel_expanded: bool = True
    interval_seconds: float = 2.0          # CPU/RAM/throughput refresh
    public_ip_lookup: bool = True          # contacts a third-party service; can be switched off
    public_ip_interval_seconds: float = 300.0
    gpu: bool = True

    def normalized(self) -> "MonitorConfig":
        return MonitorConfig(
            bool(self.enabled), bool(self.panel_expanded),
            min(max(float(self.interval_seconds), 1.0), 30.0), bool(self.public_ip_lookup),
            min(max(float(self.public_ip_interval_seconds), 60.0), 3600.0), bool(self.gpu))

    def to_json(self) -> str:
        n = self.normalized()
        return json.dumps({"enabled": n.enabled, "panel_expanded": n.panel_expanded,
                           "interval_seconds": n.interval_seconds, "public_ip_lookup": n.public_ip_lookup,
                           "public_ip_interval_seconds": n.public_ip_interval_seconds, "gpu": n.gpu})

    @classmethod
    def from_json(cls, text: str | None) -> "MonitorConfig":
        if not text:
            return cls()
        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError
            return cls(**{k: data[k] for k in ("enabled", "panel_expanded", "interval_seconds",
                                               "public_ip_lookup", "public_ip_interval_seconds", "gpu")
                          if k in data}).normalized()
        except (ValueError, TypeError):
            return cls()


@dataclass(frozen=True, slots=True)
class MonitorSnapshot:
    taken_at: float = 0.0
    connectivity: Connectivity | None = None
    down_bps: float | None = None
    up_bps: float | None = None
    local_ip: str | None = None
    public_ip: PublicIpInfo | None = None
    vpn: VpnStatus | None = None
    system: SystemSample | None = None
    ollama_running: bool | None = None
    ollama_installed: bool | None = None
    ollama_models: int | None = None
    ollama_error: str | None = None
    errors: tuple[str, ...] = field(default_factory=tuple)


class MonitorService:
    """Two daemon threads: a fast loop (CPU/RAM/throughput) and a slow loop (connectivity,
    GPU, Ollama, public IP). Both stop promptly on :meth:`stop`."""

    SLOW_INTERVAL = 8.0

    def __init__(self, config: MonitorConfig, publish: Callable[[MonitorSnapshot], None], *,
                 ollama: Any | None = None, system_sampler: SystemSampler | None = None,
                 throughput: ThroughputMeter | None = None,
                 connectivity: Callable[[], Connectivity] = check_connectivity,
                 ip_lookup: PublicIpLookup | None = None,
                 interfaces: Callable[[], list[str]] = active_interface_names,
                 proxy_reader: Callable[[], str | None] = read_system_proxy,
                 local_ip_fn: Callable[[], str | None] = local_ip,
                 slow_interval: float | None = None) -> None:
        self.config = config.normalized()
        self._publish = publish
        self._ollama = ollama
        self._system = system_sampler or SystemSampler()
        self._throughput = throughput or ThroughputMeter()
        self._connectivity = connectivity
        self._ip = ip_lookup or PublicIpLookup(ttl=self.config.public_ip_interval_seconds)
        self._interfaces, self._proxy, self._local_ip = interfaces, proxy_reader, local_ip_fn
        self._slow_interval = slow_interval if slow_interval is not None else self.SLOW_INTERVAL
        self._stop = Event()
        self._wake = Event()
        self._force_ip = Event()
        self._threads: list[Thread] = []
        self._lock = RLock()
        self._state: dict[str, Any] = {}
        self._errors: dict[str, str] = {}
        self._ip_signature: tuple[Any, ...] | None = None
        self._ip_checked_at = 0.0

    # ------------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def start(self) -> None:
        if self.running or not self.config.enabled:
            return
        self._stop.clear()
        self._threads = [Thread(target=self._fast_loop, name="monitor-fast", daemon=True),
                         Thread(target=self._slow_loop, name="monitor-slow", daemon=True)]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []

    def update_config(self, config: MonitorConfig) -> None:
        was_enabled = self.config.enabled
        self.config = config.normalized()
        self._wake.set()
        if not self.config.enabled and was_enabled:
            self.stop()
        elif self.config.enabled and not self.running:
            self.start()

    def refresh_now(self) -> None:
        self._force_ip.set()
        self._wake.set()

    def snapshot(self) -> MonitorSnapshot:
        with self._lock:
            state = dict(self._state)
            errors = tuple(f"{k}: {v}" for k, v in self._errors.items())
        return MonitorSnapshot(taken_at=time.time(), errors=errors, **state)

    # ------------------------------------------------------------------ helpers
    def _set(self, **values: Any) -> None:
        with self._lock:
            self._state.update(values)

    def _guard(self, name: str, func: Callable[[], Any]) -> Any:
        try:
            result = func()
            self._errors.pop(name, None)
            return result
        except Exception as exc:  # a failing probe must never kill the monitor
            if self._errors.get(name) != type(exc).__name__:
                logger.warning("Monitor probe %s failed: %s", name, type(exc).__name__)
            self._errors[name] = type(exc).__name__
            return None

    def _emit(self) -> None:
        try:
            self._publish(self.snapshot())
        except Exception:
            logger.exception("Monitor subscriber failed")

    # ------------------------------------------------------------------ loops
    def _fast_loop(self) -> None:
        while not self._stop.is_set():
            rates = self._guard("throughput", self._throughput.sample)
            system = self._guard("system", lambda: self._system.sample(refresh_gpu=False))
            if system is not None:
                with self._lock:
                    previous = self._state.get("system")
                if previous is not None and (previous.gpus or previous.gpu_note):
                    system = SystemSample(system.cpu_percent, system.ram_percent, system.ram_used_gb,
                                          system.ram_total_gb, previous.gpus, previous.gpu_note)
                self._set(system=system)
            if rates is not None:
                self._set(down_bps=rates[0], up_bps=rates[1])
            self._emit()
            self._wake.wait(self.config.interval_seconds)
            self._wake.clear()

    def _slow_loop(self) -> None:
        while not self._stop.is_set():
            self._slow_tick()
            self._wake.wait(self._slow_interval)
            self._wake.clear()

    def _slow_tick(self) -> None:
        connectivity = self._guard("connectivity", self._connectivity)
        if connectivity is not None:
            self._set(connectivity=connectivity)
        interfaces = self._guard("interfaces", self._interfaces) or []
        proxy = self._guard("proxy", self._proxy)
        vpn = detect_vpn(interfaces, system_proxy=proxy)
        lip = self._guard("local_ip", self._local_ip)
        self._set(vpn=vpn, local_ip=lip)
        if self.config.gpu:
            gpu = self._guard("gpu", lambda: self._system.sample(refresh_gpu=True))
            if gpu is not None:
                with self._lock:
                    current = self._state.get("system")
                merged = SystemSample(current.cpu_percent if current else gpu.cpu_percent,
                                      current.ram_percent if current else gpu.ram_percent,
                                      current.ram_used_gb if current else gpu.ram_used_gb,
                                      current.ram_total_gb if current else gpu.ram_total_gb,
                                      gpu.gpus, gpu.gpu_note)
                self._set(system=merged)
        if self._ollama is not None:
            status = self._guard("ollama", lambda: self._ollama.status(force=False))
            if status is not None:
                self._set(ollama_running=status.running, ollama_installed=status.installed,
                          ollama_models=len(status.models), ollama_error=status.error)
        self._refresh_public_ip(connectivity, vpn, lip, proxy)
        self._emit()

    def _refresh_public_ip(self, connectivity: Connectivity | None, vpn: VpnStatus, lip: str | None,
                           proxy: str | None) -> None:
        if not self.config.public_ip_lookup:
            self._set(public_ip=None)
            return
        if connectivity is None or not connectivity.online:
            return
        signature = (vpn.likely, lip, proxy)
        due = time.monotonic() - self._ip_checked_at >= self.config.public_ip_interval_seconds
        changed = signature != self._ip_signature and time.monotonic() - self._ip_checked_at >= 20
        forced = self._force_ip.is_set()
        if not (due or changed or forced or self._state.get("public_ip") is None):
            return
        self._force_ip.clear()
        info = self._guard("public_ip", lambda: self._ip.lookup(force=changed or forced))
        self._ip_signature = signature
        self._ip_checked_at = time.monotonic()
        if info is not None:
            self._set(public_ip=info)
