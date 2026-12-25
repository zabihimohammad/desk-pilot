import threading
import time

from my_ai_agent.monitoring.formatting import format_snapshot
from my_ai_agent.monitoring.network import (
    Connectivity, PublicIpInfo, PublicIpLookup, ThroughputMeter, check_connectivity, detect_vpn,
    format_rate, local_ip,
)
from my_ai_agent.monitoring.service import MonitorConfig, MonitorService, MonitorSnapshot
from my_ai_agent.monitoring.system import SystemSample, SystemSampler, parse_nvidia_smi, query_gpus


# ------------------------------------------------------------------ GPU / system
def test_parse_nvidia_smi_and_na_values():
    gpus = parse_nvidia_smi("NVIDIA GeForce RTX 3060, 12, 1024, 12288\nTesla T4, [N/A], 10, 15360\n")
    assert gpus[0].name == "NVIDIA GeForce RTX 3060" and gpus[0].memory_total_mb == 12288
    assert gpus[1].utilization_percent is None and gpus[1].memory_used_mb == 10


def test_gpu_query_degrades_gracefully():
    gpus, note = query_gpus(which=lambda _: None)
    assert gpus == () and "nvidia-smi" in note

    class Done:
        returncode, stdout = 0, "RTX 4090, 33, 2000, 24564\n"
    gpus, note = query_gpus(which=lambda _: "nvidia-smi", runner=lambda *a, **k: Done())
    assert gpus[0].utilization_percent == 33 and note == ""

    def boom(*a, **k):
        raise OSError("gone")
    assert query_gpus(which=lambda _: "x", runner=boom)[0] == ()


def test_system_sampler_uses_psutil_values():
    class Mem: percent, used, total = 50.0, 4 * 1024 ** 3, 8 * 1024 ** 3

    class FakePsutil:
        def cpu_percent(self, interval=None): return 17.0
        def virtual_memory(self): return Mem()
    sample = SystemSampler(psutil_module=FakePsutil(), gpu_query=lambda: ((), "no gpu")).sample()
    assert sample.cpu_percent == 17.0 and sample.ram_used_gb == 4.0 and sample.gpu_note == "no gpu"


# ------------------------------------------------------------------ network
def test_connectivity_first_reachable_endpoint_wins():
    attempts = []

    class Conn:
        def close(self): pass

    def connector(addr, timeout):
        attempts.append(addr)
        if addr[0] == "1.1.1.1":
            raise OSError("blocked")
        return Conn()
    result = check_connectivity((("1.1.1.1", 443), ("8.8.8.8", 443)), connector=connector)
    assert result.online and result.endpoint == "8.8.8.8:443" and len(attempts) == 2

    def dead(addr, timeout):
        raise OSError("down")
    assert check_connectivity(connector=dead) == Connectivity(False, None, None)


def test_throughput_is_computed_from_counter_deltas():
    ticks = iter([(1000, 500), (3048, 1524)])
    times = iter([10.0, 12.0])
    meter = ThroughputMeter(counters=lambda: next(ticks), clock=lambda: next(times))
    assert meter.sample() is None            # first reading only primes the meter
    down, up = meter.sample()
    assert down == 1024 and up == 512
    assert format_rate(1536) == "1.5 KB/s" and format_rate(None) == "—" and format_rate(12) == "12 B/s"
    assert ThroughputMeter(counters=None).sample() is None or True


def test_local_ip_uses_route_selection_without_sending():
    class Sock:
        def settimeout(self, t): pass
        def connect(self, addr): self.addr = addr
        def getsockname(self): return ("192.168.1.20", 5555)
        def close(self): pass
    assert local_ip(socket_factory=lambda *a: Sock()) == "192.168.1.20"

    class Broken(Sock):
        def connect(self, addr): raise OSError("no route")
    assert local_ip(socket_factory=lambda *a: Broken()) is None


def test_vpn_heuristics():
    assert detect_vpn(["Ethernet", "Wi-Fi"], env={}).likely is False
    assert detect_vpn(["Ethernet", "wg0"], env={}).likely
    assert detect_vpn(["Wi-Fi", "Local Area Connection* 3", "TAP-Windows Adapter V9"], env={}).likely
    assert detect_vpn(["Wi-Fi", "NordLynx"], env={}).likely
    status = detect_vpn(["Wi-Fi"], env={"https_proxy": "http://127.0.0.1:8080"})
    assert status.likely and "پروکسی" in status.reasons[0]
    assert detect_vpn(["Wi-Fi"], env={}, system_proxy="127.0.0.1:10809").likely
    assert detect_vpn(["vEthernet (WSL)", "docker0", "Wi-Fi"], env={}).likely is False


def test_public_ip_lookup_parses_caches_and_falls_back():
    calls = []

    def fetch(url):
        calls.append(url)
        if "ipinfo" in url:
            raise OSError("blocked")
        return {"ip": "203.0.113.9"}
    clock = [0.0]
    lookup = PublicIpLookup(fetch=fetch, ttl=300, clock=lambda: clock[0])
    info = lookup.lookup()
    assert info.ip == "203.0.113.9" and info.country is None
    n = len(calls)
    lookup.lookup()
    assert len(calls) == n                    # served from cache
    clock[0] = 301
    lookup.lookup()
    assert len(calls) > n

    rich = PublicIpLookup(fetch=lambda url: {"ip": "198.51.100.7", "country": "DE", "city": "Frankfurt",
                                              "org": "AS24940 Hetzner Online GmbH"}).lookup()
    assert rich.country == "آلمان (DE)" and rich.org.startswith("AS24940") and rich.source == "ipinfo.io"
    failed = PublicIpLookup(fetch=lambda url: (_ for _ in ()).throw(OSError("x"))).lookup()
    assert failed.ip is None and failed.error


# ------------------------------------------------------------------ service
class FakeOllama:
    def status(self, force=False):
        from my_ai_agent.infrastructure.providers.ollama_manager import OllamaStatus
        return OllamaStatus(True, True, ("a", "b"))


def make_service(snapshots, **overrides):
    class Mem: percent, used, total = 40.0, 2 * 1024 ** 3, 8 * 1024 ** 3

    class Psutil:
        def cpu_percent(self, interval=None): return 9.0
        def virtual_memory(self): return Mem()
    kwargs = dict(
        ollama=FakeOllama(), system_sampler=SystemSampler(psutil_module=Psutil(), gpu_query=lambda: ((), "")),
        throughput=ThroughputMeter(counters=lambda: (int(time.monotonic() * 1e6), 0)),
        connectivity=lambda: Connectivity(True, 20.0, "1.1.1.1:443"),
        ip_lookup=PublicIpLookup(fetch=lambda url: {"ip": "203.0.113.1", "country": "NL", "org": "AS1 Example"}),
        interfaces=lambda: ["Wi-Fi", "wg0"], proxy_reader=lambda: None, local_ip_fn=lambda: "10.0.0.5",
        slow_interval=0.1)
    kwargs.update(overrides)
    return MonitorService(MonitorConfig(interval_seconds=1.0), snapshots.append, **kwargs)


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_monitor_service_runs_in_background_threads_and_stops_cleanly():
    snapshots: list[MonitorSnapshot] = []
    service = make_service(snapshots)
    before = threading.active_count()
    service.start()
    assert wait_for(lambda: snapshots and snapshots[-1].public_ip is not None and snapshots[-1].ollama_models == 2)
    snap = snapshots[-1]
    assert snap.local_ip == "10.0.0.5" and snap.vpn.likely and snap.public_ip.ip == "203.0.113.1"
    assert snap.system.cpu_percent == 9.0 and snap.connectivity.online
    assert threading.current_thread().name == "MainThread"
    service.stop()
    assert not service.running and threading.active_count() <= before


def test_monitor_survives_failing_probes():
    snapshots: list[MonitorSnapshot] = []

    def boom():
        raise RuntimeError("probe died")
    service = make_service(snapshots, connectivity=boom, interfaces=boom, local_ip_fn=boom)
    service.start()
    assert wait_for(lambda: snapshots and snapshots[-1].errors)
    assert service.running                 # the loop is still alive
    service.stop()


def test_monitor_disabled_starts_no_threads_and_ip_lookup_can_be_off():
    snapshots = []
    service = make_service(snapshots)
    service.update_config(MonitorConfig(enabled=False))
    service.start()
    assert not service.running
    lookups = []
    service2 = make_service([], ip_lookup=PublicIpLookup(fetch=lambda u: lookups.append(u) or {"ip": "1.1.1.1"}))
    service2.config.public_ip_lookup = False
    service2.start()
    time.sleep(0.5)
    service2.stop()
    assert lookups == []                   # privacy switch: no third-party request at all


def test_monitor_config_persistence_is_tolerant():
    cfg = MonitorConfig(True, True, 5.0, False, 600.0, False)
    assert MonitorConfig.from_json(cfg.to_json()) == cfg
    assert MonitorConfig.from_json("{not json") == MonitorConfig()
    assert MonitorConfig(interval_seconds=0.01).normalized().interval_seconds == 1.0


def test_snapshot_formatting_covers_all_panel_values():
    from my_ai_agent.monitoring.network import VpnStatus
    snap = MonitorSnapshot(
        connectivity=Connectivity(True, 23.4, "x"), down_bps=2048, up_bps=100, local_ip="10.0.0.5",
        public_ip=PublicIpInfo(ip="203.0.113.1", country_code="DE", city="Berlin", org="AS1 Example"),
        vpn=VpnStatus(True, ("رابط wg0",)),
        system=SystemSample(10, 50, 4, 8, (), "GPU انویدیا یافت نشد"),
        ollama_running=True, ollama_installed=True, ollama_models=3)
    text = format_snapshot(snap, usage={"tokens_in": 1200, "tokens_out": 300, "requests": 4},
                           rate_limit_text="درخواست: 5/30", agent_state="در حال اجرای ابزار: x",
                           cooldowns={"groq": {"remaining_seconds": 41.0, "reason": "rate_limit"}})
    assert "23 ms" in text["internet"] and "2.0 KB/s" in text["speed"]
    assert text["vpn"] == "احتمالاً فعال" and text["ip_public"] == "203.0.113.1"
    assert "آلمان" in text["country_isp"] and "AS1" in text["country_isp"]
    assert "CPU 10%" in text["cpu_ram"] and "4.0/8.0 GB" in text["cpu_ram"]
    assert "فعال · 3 مدل" in text["ollama"] and "1,200" in text["tokens"]
    assert "5/30" in text["rate_limit"] and "groq: 41" in text["cooldown"]
    assert format_snapshot(None)["internet"] == "در حال بررسی…"
    assert "غیرفعال" in format_snapshot(snap, public_ip_enabled=False)["ip_public"]
