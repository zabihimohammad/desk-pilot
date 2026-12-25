"""Turns monitoring data into display strings (no Qt, so it is unit-testable)."""
from __future__ import annotations

from typing import Any

from my_ai_agent.monitoring.network import format_rate
from my_ai_agent.monitoring.service import MonitorSnapshot


def _gpu_text(gpu: Any) -> str:
    text = gpu.name
    if gpu.utilization_percent is not None:
        text += f": {gpu.utilization_percent:.0f}%"
    if gpu.memory_used_mb is not None and gpu.memory_total_mb is not None:
        text += f" · VRAM {gpu.memory_used_mb:.0f}/{gpu.memory_total_mb:.0f} MB"
    return text


def format_snapshot(snap: MonitorSnapshot | None, *, usage: dict[str, Any] | None = None,
                    rate_limit_text: str | None = None, agent_state: str = "بیکار",
                    cooldowns: dict[str, dict[str, object]] | None = None,
                    public_ip_enabled: bool = True) -> dict[str, str]:
    usage = usage or {}
    out: dict[str, str] = {"agent": agent_state}
    s = snap
    if s is None or s.connectivity is None:
        out["internet"] = "در حال بررسی…"
    elif s.connectivity.online:
        out["internet"] = "متصل" + (f" · {s.connectivity.latency_ms:.0f} ms" if s.connectivity.latency_ms else "")
    else:
        out["internet"] = "قطع"
    out["speed"] = (f"↓ {format_rate(s.down_bps)}   ↑ {format_rate(s.up_bps)}"
                    if s is not None and s.down_bps is not None else "—")
    out["vpn"] = s.vpn.label if s is not None and s.vpn is not None else "—"
    out["vpn_detail"] = "؛ ".join(s.vpn.reasons) if s is not None and s.vpn is not None and s.vpn.reasons else \
        "هیچ رابط تونل یا پروکسی شناسایی نشد (تشخیص تقریبی است)"
    out["ip_local"] = (s.local_ip if s is not None and s.local_ip else "—")
    if not public_ip_enabled:
        out["ip_public"] = out["country_isp"] = "جست‌وجوی IP عمومی غیرفعال است"
    elif s is None or s.public_ip is None:
        out["ip_public"] = out["country_isp"] = "در حال بررسی…"
    elif s.public_ip.ip is None:
        out["ip_public"] = "دریافت نشد"
        out["country_isp"] = f"ناموفق ({s.public_ip.error or 'نامشخص'})"
    else:
        out["ip_public"] = s.public_ip.ip
        place = " · ".join(x for x in (s.public_ip.country, s.public_ip.city) if x)
        out["country_isp"] = " | ".join(x for x in (place, s.public_ip.org) if x) or "—"
    sysm = s.system if s is not None else None
    if sysm is not None and sysm.cpu_percent is not None:
        ram = f"{sysm.ram_used_gb:.1f}/{sysm.ram_total_gb:.1f} GB ({sysm.ram_percent:.0f}%)" if sysm.ram_total_gb else "—"
        out["cpu_ram"] = f"CPU {sysm.cpu_percent:.0f}%   RAM {ram}"
    else:
        out["cpu_ram"] = "نیازمند psutil" if sysm is not None else "—"
    if sysm is not None and sysm.gpus:
        out["gpu"] = " | ".join(_gpu_text(g) for g in sysm.gpus)
    else:
        out["gpu"] = sysm.gpu_note if sysm is not None and sysm.gpu_note else "—"
    if s is None or s.ollama_running is None:
        out["ollama"] = "—"
    elif s.ollama_running:
        out["ollama"] = f"فعال · {s.ollama_models or 0} مدل محلی"
    else:
        out["ollama"] = "نصب‌شده ولی اجرا نیست" if s.ollama_installed else "نصب نشده یا در دسترس نیست"
    out["tokens"] = (f"ورودی {usage.get('tokens_in', 0):,} · خروجی {usage.get('tokens_out', 0):,}"
                     f" ({usage.get('requests', 0)} درخواست در این نشست)")
    out["rate_limit"] = rate_limit_text or "Provider اطلاعاتی ارائه نکرده است"
    if cooldowns:
        out["cooldown"] = "؛ ".join(f"{k}: {v['remaining_seconds']:.0f} ثانیه" for k, v in cooldowns.items())
    else:
        out["cooldown"] = "هیچ Providerای در استراحت نیست"
    return out
