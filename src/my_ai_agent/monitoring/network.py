"""Connectivity, throughput, VPN/proxy heuristics and public-IP lookup."""
from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any

DEFAULT_ENDPOINTS: tuple[tuple[str, int], ...] = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))

COUNTRY_NAMES = {
    "US": "ایالات متحده", "DE": "آلمان", "GB": "بریتانیا", "FR": "فرانسه", "NL": "هلند", "CA": "کانادا",
    "IR": "ایران", "TR": "ترکیه", "AE": "امارات", "SE": "سوئد", "FI": "فنلاند", "CH": "سوئیس",
    "JP": "ژاپن", "SG": "سنگاپور", "IN": "هند", "RU": "روسیه", "CN": "چین", "AU": "استرالیا",
    "IT": "ایتالیا", "ES": "اسپانیا", "PL": "لهستان", "UA": "اوکراین", "AM": "ارمنستان", "KR": "کره جنوبی",
}


# ------------------------------------------------------------------ connectivity
@dataclass(frozen=True, slots=True)
class Connectivity:
    online: bool
    latency_ms: float | None
    endpoint: str | None


def check_connectivity(endpoints: tuple[tuple[str, int], ...] = DEFAULT_ENDPOINTS, *, timeout: float = 2.0,
                       connector: Callable[..., Any] = socket.create_connection,
                       clock: Callable[[], float] = time.perf_counter) -> Connectivity:
    """TCP-connect to well-known anycast resolvers; no data is sent."""
    for host, port in endpoints:
        started = clock()
        try:
            conn = connector((host, port), timeout=timeout)
        except OSError:
            continue
        latency = (clock() - started) * 1000
        try:
            conn.close()
        except OSError:
            pass
        return Connectivity(True, latency, f"{host}:{port}")
    return Connectivity(False, None, None)


# ------------------------------------------------------------------ throughput
class ThroughputMeter:
    """Bytes/second received and sent, from the OS interface counters (needs psutil)."""

    def __init__(self, *, counters: Callable[[], tuple[int, int]] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if counters is None:
            try:
                import psutil

                def counters() -> tuple[int, int]:  # type: ignore[misc]
                    io = psutil.net_io_counters()
                    return int(io.bytes_recv), int(io.bytes_sent)
            except ImportError:
                counters = None
        self._counters = counters
        self._clock = clock
        self._last: tuple[float, int, int] | None = None

    def sample(self) -> tuple[float, float] | None:
        """(download_Bps, upload_Bps); None until two readings exist or if counters are unavailable."""
        if self._counters is None:
            return None
        try:
            received, sent = self._counters()
        except Exception:
            return None
        now = self._clock()
        previous, self._last = self._last, (now, received, sent)
        if previous is None or now <= previous[0]:
            return None
        elapsed = now - previous[0]
        return max(0.0, (received - previous[1]) / elapsed), max(0.0, (sent - previous[2]) / elapsed)


def format_rate(bytes_per_second: float | None) -> str:
    if bytes_per_second is None:
        return "—"
    value = float(bytes_per_second)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024 or unit == "GB/s":
            return f"{value:.0f} {unit}" if unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1024
    return "—"


# ------------------------------------------------------------------ addresses
def local_ip(*, socket_factory: Callable[..., Any] = socket.socket) -> str | None:
    """Preferred outbound address. A UDP "connect" only selects a route; no packet is sent."""
    sock = socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(1.0)
        sock.connect(("192.0.2.1", 9))  # TEST-NET-1, never routed to a real host
        return str(sock.getsockname()[0])
    except OSError:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ------------------------------------------------------------------ VPN / proxy heuristics
_VPN_NAME_PATTERNS = (
    re.compile(r"^(tun|tap|wg|ppp|utun|ipsec|tailscale)\d*"),
    re.compile(r"(vpn|wireguard|openvpn|wintun|nordlynx|tailscale|zerotier|anyconnect|fortinet|proton|mullvad|"
               r"outline|hamachi|softether|warp|clash|v2ray|sing-?box|nekoray|tap-windows|tunnel)"),
)
_PROXY_ENV = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")


@dataclass(frozen=True, slots=True)
class VpnStatus:
    likely: bool
    reasons: tuple[str, ...]

    @property
    def label(self) -> str:
        return "احتمالاً فعال" if self.likely else "تشخیص داده نشد"


def detect_vpn(active_interfaces: list[str], env: Mapping[str, str] | None = None,
               system_proxy: str | None = None) -> VpnStatus:
    """Best-effort heuristic from interface names and proxy settings. It cannot prove a VPN is
    (or is not) routing traffic, e.g. split tunnelling or an app-level tunnel go undetected."""
    env = os.environ if env is None else env
    reasons: list[str] = []
    for name in active_interfaces:
        lowered = name.casefold()
        if any(pattern.search(lowered) for pattern in _VPN_NAME_PATTERNS):
            reasons.append(f"رابط شبکهٔ فعال شبیه تونل/VPN: {name}")
    lowered_env = {key.upper(): value for key, value in env.items() if value}
    for key in _PROXY_ENV:
        if lowered_env.get(key):
            reasons.append(f"متغیر پروکسی {key} تنظیم شده است")
            break
    if system_proxy:
        reasons.append("پروکسی سیستم ویندوز فعال است")
    return VpnStatus(bool(reasons), tuple(reasons))


def read_system_proxy() -> str | None:
    """Windows system proxy (Internet Settings). None on other platforms or when disabled."""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            if int(winreg.QueryValueEx(key, "ProxyEnable")[0]) != 1:
                return None
            return str(winreg.QueryValueEx(key, "ProxyServer")[0]) or "enabled"
    except (OSError, ImportError, ValueError):
        return None


def active_interface_names() -> list[str]:
    try:
        import psutil

        return [name for name, stat in psutil.net_if_stats().items() if stat.isup]
    except Exception:
        return []


# ------------------------------------------------------------------ public IP
@dataclass(frozen=True, slots=True)
class PublicIpInfo:
    ip: str | None = None
    country_code: str | None = None
    city: str | None = None
    org: str | None = None            # "ASxxxx ISP name" as reported by the lookup service
    source: str | None = None
    error: str | None = None

    @property
    def country(self) -> str | None:
        if not self.country_code:
            return None
        name = COUNTRY_NAMES.get(self.country_code.upper())
        return f"{name} ({self.country_code})" if name else self.country_code


_LOOKUP_URLS = ("https://ipinfo.io/json", "https://api.ipify.org?format=json")


def fetch_json(url: str, timeout: float = 6.0) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "MyAIAgent/0.25.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https URLs
        data = json.loads(response.read(65536).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("unexpected response")
    return data


class PublicIpLookup:
    """Queries a third-party service (ipinfo.io, falling back to ipify). It is opt-in from the UI
    because the service necessarily sees the user's public IP address."""

    def __init__(self, *, fetch: Callable[[str], dict[str, Any]] = fetch_json, ttl: float = 300.0,
                 clock: Callable[[], float] = time.monotonic, urls: tuple[str, ...] = _LOOKUP_URLS) -> None:
        self._fetch, self._ttl, self._clock, self._urls = fetch, ttl, clock, urls
        self._cached: tuple[float, PublicIpInfo] | None = None
        self._lock = RLock()

    def lookup(self, force: bool = False) -> PublicIpInfo:
        with self._lock:
            now = self._clock()
            if self._cached and not force and now - self._cached[0] < self._ttl:
                return self._cached[1]
        info = self._query()
        with self._lock:
            # Failures are retried sooner than successes.
            stamp = self._clock() - (self._ttl - 30 if info.ip is None else 0)
            self._cached = (stamp, info)
        return info

    def _query(self) -> PublicIpInfo:
        last_error = "no response"
        for url in self._urls:
            try:
                data = self._fetch(url)
            except Exception as exc:
                last_error = type(exc).__name__
                continue
            ip = str(data.get("ip") or "").strip()
            if not ip:
                last_error = "no ip in response"
                continue
            return PublicIpInfo(ip=ip, country_code=(str(data["country"]).upper() if data.get("country") else None),
                                city=str(data["city"]) if data.get("city") else None,
                                org=str(data["org"]) if data.get("org") else None,
                                source=url.split("/")[2])
        return PublicIpInfo(error=last_error)
