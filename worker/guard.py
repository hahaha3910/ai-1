"""Resource guard for the Windows local worker (GPT-DEV-019/020/022).

Enforces the user's hardware constraints:
- disk free space floor of 40 GB (C: had ~125 GB free; 40 GB must stay free),
- download pre-flight size check (free - download >= 40 GB),
- CPU/job slot and GPU slot concurrency of exactly 1 (lease-file locks),
- RAM usage ceiling (the PC idles at 70-72% of 16 GB),
- never deletes any personal file: the guard only creates/releases its own lock files.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

GIB = 1024 ** 3
HARD_MIN_FREE_DISK_GB = 40.0
DEFAULT_MAX_RAM_USED_PERCENT = 88.0


@dataclass
class ResourceSnapshot:
    disk_free_gb: float
    disk_total_gb: float
    ram_used_percent: float | None = None
    gpu_available: bool = False
    gpu_name: str = ""
    captured_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "disk_free_gb": round(self.disk_free_gb, 2),
            "disk_total_gb": round(self.disk_total_gb, 2),
            "ram_used_percent": None if self.ram_used_percent is None else round(self.ram_used_percent, 1),
            "gpu_available": self.gpu_available,
            "gpu_name": self.gpu_name,
            "captured_at": self.captured_at,
        }


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def read_ram_used_percent() -> float | None:
    """Cross-platform RAM usage percentage; returns None if unavailable."""
    if sys.platform.startswith("win"):
        try:
            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return float(status.dwMemoryLoad)
        except Exception:  # noqa: BLE001 - probe must never crash the worker
            return None
        return None
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None
    values: dict[str, float] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, raw = line.split(":", 1)
        parts = raw.strip().split()
        if parts:
            try:
                values[key.strip()] = float(parts[0])
            except ValueError:
                continue
    total = values.get("MemTotal")
    if not total:
        return None
    available = values.get("MemAvailable")
    if available is None:
        available = values.get("MemFree", 0.0) + values.get("Buffers", 0.0) + values.get("Cached", 0.0)
    return max(0.0, min(100.0, (1.0 - available / total) * 100.0))


def read_gpu_info() -> tuple[bool, str]:
    """Return (available, name) using nvidia-smi when present (no install, read-only)."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False, ""
    try:
        completed = subprocess.run(
            [exe, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if completed.returncode != 0:
        return False, ""
    name = (completed.stdout or "").strip().splitlines()[0].strip() if completed.stdout.strip() else ""
    return bool(name), name


class SystemProbe:
    """Reads disk, RAM and GPU state from the OS without administrator rights."""

    def __init__(self, work_dir: str | os.PathLike) -> None:
        self.work_dir = Path(work_dir)
        self._gpu_cached: tuple[bool, str] | None = None

    def disk_usage(self) -> tuple[float, float]:
        target = self.work_dir
        while not target.exists() and target != target.parent:
            target = target.parent
        usage = shutil.disk_usage(target)
        return usage.free / GIB, usage.total / GIB

    def gpu_info(self) -> tuple[bool, str]:
        if self._gpu_cached is None:
            self._gpu_cached = read_gpu_info()
        return self._gpu_cached

    def snapshot(self) -> ResourceSnapshot:
        free_gb, total_gb = self.disk_usage()
        gpu_available, gpu_name = self.gpu_info()
        return ResourceSnapshot(
            disk_free_gb=free_gb,
            disk_total_gb=total_gb,
            ram_used_percent=read_ram_used_percent(),
            gpu_available=gpu_available,
            gpu_name=gpu_name,
            captured_at=time.time(),
        )


class FileLock:
    """Lease-based exclusive lock file (no admin, no port, no service)."""

    def __init__(self, path: str | os.PathLike, *, ttl_seconds: float = 300.0, clock: Callable[[], float] | None = None) -> None:
        self.path = Path(path)
        self.ttl_seconds = float(ttl_seconds)
        self.clock = clock or time.time

    def _read(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    def holder(self) -> str | None:
        data = self._read()
        if not data:
            return None
        try:
            expires_at = float(data.get("expires_at", 0))
        except (TypeError, ValueError):
            return None
        if expires_at <= self.clock():
            return None
        return str(data.get("owner") or "") or None

    def is_held(self) -> bool:
        return self.holder() is not None

    def acquire(self, owner: str, *, ttl_seconds: float | None = None) -> bool:
        ttl = self.ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        now = self.clock()
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                data = self._read()
                if data:
                    try:
                        if float(data.get("expires_at", 0)) > now:
                            return data.get("owner") == owner
                    except (TypeError, ValueError):
                        pass
                # Expired or corrupt own lock file: remove only that lock file and retry once.
                try:
                    self.path.unlink()
                except OSError:
                    return False
                continue
            except OSError:
                return False
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"owner": owner, "acquired_at": now, "expires_at": now + ttl}, handle)
            return True
        return False

    def release(self, owner: str) -> bool:
        data = self._read()
        if not data or data.get("owner") != owner:
            return False
        try:
            self.path.unlink()
            return True
        except OSError:
            return False


@dataclass
class GuardDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    snapshot: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "reasons": list(self.reasons), "snapshot": self.snapshot}


class ResourceGuard:
    """Checks hardware limits before a task runs and holds the single job/GPU slot."""

    def __init__(
        self,
        work_dir: str | os.PathLike,
        *,
        probe: Any | None = None,
        min_free_disk_gb: float = HARD_MIN_FREE_DISK_GB,
        max_ram_used_percent: float = DEFAULT_MAX_RAM_USED_PERCENT,
        clock: Callable[[], float] | None = None,
        lease_ttl_seconds: float = 300.0,
    ) -> None:
        if float(min_free_disk_gb) < HARD_MIN_FREE_DISK_GB:
            raise ValueError("min_free_disk_gb must be >= 40 (하한 40GB 강제)")
        self.work_dir = Path(work_dir)
        self.probe = probe or SystemProbe(self.work_dir)
        self.min_free_disk_gb = float(min_free_disk_gb)
        self.max_ram_used_percent = float(max_ram_used_percent)
        self.job_lock = FileLock(self.work_dir / "locks" / "job.lock", ttl_seconds=lease_ttl_seconds, clock=clock)
        self.gpu_lock = FileLock(self.work_dir / "locks" / "gpu.lock", ttl_seconds=lease_ttl_seconds, clock=clock)

    def snapshot(self) -> dict[str, Any]:
        return self.probe.snapshot().to_dict()

    def check(
        self,
        task_type: str = "safe_compute",
        *,
        needs_gpu: bool = False,
        download_bytes: int = 0,
        owner: str = "worker",
    ) -> GuardDecision:
        snapshot = self.probe.snapshot()
        reasons: list[str] = []

        free_gb = float(snapshot.disk_free_gb)
        if free_gb < self.min_free_disk_gb:
            reasons.append(
                f"disk_low: 여유 {free_gb:.1f}GB < 하한 {self.min_free_disk_gb:.0f}GB"
            )
        if download_bytes and int(download_bytes) > 0:
            projected = free_gb - int(download_bytes) / GIB
            if projected < self.min_free_disk_gb:
                reasons.append(
                    f"download_headroom: 다운로드 {int(download_bytes) / GIB:.2f}GB 후 여유 "
                    f"{projected:.1f}GB < 하한 {self.min_free_disk_gb:.0f}GB"
                )

        if snapshot.ram_used_percent is not None and float(snapshot.ram_used_percent) >= self.max_ram_used_percent:
            reasons.append(
                f"ram_high: RAM 사용률 {float(snapshot.ram_used_percent):.1f}% >= 상한 {self.max_ram_used_percent:.0f}%"
            )

        if needs_gpu and not snapshot.gpu_available:
            reasons.append("gpu_unavailable: GPU 감지 불가")

        job_holder = self.job_lock.holder()
        if job_holder is not None and job_holder != owner:
            reasons.append(f"cpu_concurrency_limit: 작업 슬롯이 {job_holder} 에 의해 점유 중 (동시 1개)")
        gpu_holder = self.gpu_lock.holder()
        if needs_gpu and gpu_holder is not None and gpu_holder != owner:
            reasons.append(f"gpu_concurrency_limit: GPU 슬롯이 {gpu_holder} 에 의해 점유 중 (동시 1개)")

        return GuardDecision(
            allowed=not reasons,
            reasons=reasons,
            snapshot=snapshot.to_dict(),
        )

    def acquire(self, owner: str, *, needs_gpu: bool = False, download_bytes: int = 0) -> GuardDecision:
        decision = self.check(needs_gpu=needs_gpu, download_bytes=download_bytes, owner=owner)
        if not decision.allowed:
            return decision
        if not self.job_lock.acquire(owner):
            return GuardDecision(False, ["cpu_concurrency_limit: 작업 슬롯 획득 실패"], decision.snapshot)
        if needs_gpu and not self.gpu_lock.acquire(owner):
            self.job_lock.release(owner)
            return GuardDecision(False, ["gpu_concurrency_limit: GPU 슬롯 획득 실패"], decision.snapshot)
        return decision

    def release(self, owner: str, *, needs_gpu: bool = False) -> None:
        if needs_gpu:
            self.gpu_lock.release(owner)
        self.job_lock.release(owner)

    def preflight_download(self, size_bytes: int, *, owner: str = "worker") -> GuardDecision:
        """Check disk headroom before any download; refuses if free - size < 40 GB."""
        return self.check("download_preflight", download_bytes=int(size_bytes), owner=owner)
