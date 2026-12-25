"""CPU / RAM / GPU sampling. Every probe degrades gracefully when its source is unavailable."""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class GpuInfo:
    name: str
    utilization_percent: float | None
    memory_used_mb: float | None
    memory_total_mb: float | None


@dataclass(frozen=True, slots=True)
class SystemSample:
    cpu_percent: float | None = None
    ram_percent: float | None = None
    ram_used_gb: float | None = None
    ram_total_gb: float | None = None
    gpus: tuple[GpuInfo, ...] = field(default_factory=tuple)
    gpu_note: str = ""


def _number(text: str) -> float | None:
    try:
        return float(text.strip())
    except ValueError:
        return None  # nvidia-smi prints "[N/A]" for unsupported counters


def parse_nvidia_smi(output: str) -> tuple[GpuInfo, ...]:
    gpus: list[GpuInfo] = []
    for line in output.strip().splitlines():
        pieces = line.rsplit(",", 3)
        if len(pieces) != 4:
            continue
        name, util, used, total = pieces
        gpus.append(GpuInfo(name.strip(), _number(util), _number(used), _number(total)))
    return tuple(gpus)


def query_gpus(*, runner: Callable[..., Any] = subprocess.run,
               which: Callable[[str], str | None] = shutil.which,
               timeout: float = 4.0) -> tuple[tuple[GpuInfo, ...], str]:
    """NVIDIA GPUs through nvidia-smi (fixed arguments, no shell). Other vendors are not probed."""
    exe = which("nvidia-smi")
    if not exe:
        return (), "GPU انویدیا یافت نشد (نمایش GPU فقط با nvidia-smi پشتیبانی می‌شود)"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        completed = runner(
            [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=timeout, check=False, shell=False, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return (), "پاسخ nvidia-smi دریافت نشد"
    if completed.returncode != 0:
        return (), "nvidia-smi خطا برگرداند"
    gpus = parse_nvidia_smi(completed.stdout)
    return gpus, "" if gpus else "GPU فعالی گزارش نشد"


class SystemSampler:
    def __init__(self, *, psutil_module: Any | None = None, gpu_query: Callable[[], tuple[tuple[GpuInfo, ...], str]] = query_gpus) -> None:
        if psutil_module is None:
            try:
                import psutil as psutil_module  # type: ignore[no-redef]
            except ImportError:
                psutil_module = None
        self._psutil = psutil_module
        self._gpu_query = gpu_query
        self._last_gpu: tuple[tuple[GpuInfo, ...], str] = ((), "")
        if self._psutil is not None:
            self._psutil.cpu_percent(interval=None)  # prime: the first reading is meaningless

    @property
    def available(self) -> bool:
        return self._psutil is not None

    def sample(self, *, refresh_gpu: bool = True) -> SystemSample:
        cpu = ram_pct = used = total = None
        if self._psutil is not None:
            try:
                cpu = float(self._psutil.cpu_percent(interval=None))
                memory = self._psutil.virtual_memory()
                ram_pct, used, total = float(memory.percent), memory.used / 1024 ** 3, memory.total / 1024 ** 3
            except Exception:
                pass
        if refresh_gpu:
            try:
                self._last_gpu = self._gpu_query()
            except Exception:
                self._last_gpu = ((), "خطا در خواندن GPU")
        gpus, note = self._last_gpu
        return SystemSample(cpu, ram_pct, used, total, gpus, note)
