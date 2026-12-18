"""Windows local worker MVP (GPT-DEV-017/019/020/022).

Runs as a normal (non-admin) user process in a dedicated folder under
``%LOCALAPPDATA%\\AiLabWorker``. It makes outbound authenticated polls only,
never listens on a port, executes only an explicit whitelist of pure/local
tasks, enforces the 40 GB disk floor and single job/GPU slot, honours a STOP
file, keeps a daily AI-call budget with user headroom, caches by TTL and sends
only changed result fields (delta) on repeat deliveries.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Callable

from lab.optimization import DailyCallBudget, RetryPolicy, TTLCache
from lab.timeutil import iso_now
from lab import stop_state as _stop_state

from .guard import GIB, HARD_MIN_FREE_DISK_GB, ResourceGuard
from .queue import HttpQueueTransport, QueueAuthError, QueueError, detect_api_style, resolve_token

WORKER_VERSION = "0.5.0"
ALLOWED_TASKS = ("status_check", "sandbox_test_file", "safe_compute")
ALLOWED_COMPUTE_OPS = ("sum", "mean", "min", "max", "count", "median", "clamp", "sha256")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_SANDBOX_BYTES = 65536
MAX_TEXT_BYTES = 65536
MAX_COMPUTE_ITEMS = 10000
MAX_AI_CALLS_PER_TASK = 100
STATE_RETENTION = 200
DEFAULT_ATTEMPT = 1


def _parse_attempt(value: Any) -> int:
    """Optional retry counter shared with queue/handoff schemas (int >= 1, default 1)."""
    if value is None or value == "" or isinstance(value, bool):
        return DEFAULT_ATTEMPT
    try:
        attempt = int(value)
    except (TypeError, ValueError):
        return DEFAULT_ATTEMPT
    return attempt if attempt >= 1 else DEFAULT_ATTEMPT


class TaskRejected(Exception):
    """The task is not allowed or its payload is unsafe."""


class TaskError(Exception):
    """The allowed task failed while executing."""


def default_work_dir() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return str(Path(local_app_data) / "AiLabWorker")
    return str(Path.home() / ".ai-lab-worker")


def resolve_stop_file(work_dir: Path, stop_file: str) -> Path:
    """Resolve ``config.stop_file`` (PKL3-RP-043 STOP-17).

    An absolute path is used as-is; a relative path is anchored at
    ``work_dir``.  Parent traversal (``..``) stays rejected.
    """
    raw = str(stop_file or "").strip()
    if not raw:
        raise ValueError("stop_file must not be empty")
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    if any(part == ".." for part in candidate.parts):
        raise ValueError("stop_file must stay inside the work folder or be an absolute path")
    return Path(work_dir) / candidate


def _as_number(value: Any, name: str = "value") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TaskRejected(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise TaskRejected(f"{name} must be finite")
    return number


@dataclass
class WorkerConfig:
    worker_id: str = "win-pc-01"
    agent_id: str = "pickle-1"
    work_dir: str = ""
    queue_url: str = ""
    token_env: str = "AI_LAB_WORKER_TOKEN"
    # "header" (기본, Authorization: Bearer) 또는 "body" (Apps Script 웹앱: 헤더를 읽을 수 없음)
    auth_mode: str = "header"
    # "auto"(기본: queue_url 이 /exec·/dev 로 끝나면 Apps Script 단일 엔드포인트 방식),
    # "routes" (/tasks·/heartbeat·/results 경로), "exec" (POST <queue_url> + body action)
    api_style: str = "auto"
    poll_interval_seconds: float = 30.0
    heartbeat_interval_seconds: float = 60.0
    min_free_disk_gb: float = HARD_MIN_FREE_DISK_GB
    max_ram_used_percent: float = 88.0
    max_concurrent_jobs: int = 1
    max_concurrent_gpu_jobs: int = 1
    allowed_tasks: tuple[str, ...] = ALLOWED_TASKS
    daily_call_budget: int = 200
    reserve_for_user: int = 20
    cache_ttl_seconds: float = 300.0
    stop_file: str = "STOP"
    log_max_bytes: int = 1_000_000
    request_timeout_seconds: float = 15.0
    sandbox_subdir: str = "sandbox"

    def __post_init__(self) -> None:
        if isinstance(self.allowed_tasks, list):
            self.allowed_tasks = tuple(self.allowed_tasks)
        unknown = [task for task in self.allowed_tasks if task not in ALLOWED_TASKS]
        if unknown:
            raise ValueError(f"allowed_tasks may only contain {ALLOWED_TASKS}; got {unknown}")
        if self.max_concurrent_jobs != 1 or self.max_concurrent_gpu_jobs != 1:
            raise ValueError("작업/GPU 동시 실행은 1개로 제한됩니다")
        if float(self.min_free_disk_gb) < HARD_MIN_FREE_DISK_GB:
            raise ValueError("min_free_disk_gb must be >= 40 (하한 40GB 강제)")
        if float(self.poll_interval_seconds) < 1.0:
            raise ValueError("poll_interval_seconds must be >= 1")
        if int(self.daily_call_budget) < 1 or not (0 <= int(self.reserve_for_user) < int(self.daily_call_budget)):
            raise ValueError("daily_call_budget must be > 0 and reserve_for_user must be within it")
        if str(self.auth_mode).strip().lower() not in ("header", "body"):
            raise ValueError("auth_mode must be 'header' or 'body'")
        self.auth_mode = str(self.auth_mode).strip().lower()
        if str(self.api_style).strip().lower() not in ("auto", "routes", "exec"):
            raise ValueError("api_style must be 'auto', 'routes' or 'exec'")
        self.api_style = str(self.api_style).strip().lower()
        raw_stop_file = str(self.stop_file or "").strip()
        if raw_stop_file == "":
            raise ValueError("stop_file must not be empty")
        stop_candidate = Path(raw_stop_file)
        if not stop_candidate.is_absolute() and any(part == ".." for part in stop_candidate.parts):
            raise ValueError("stop_file must stay inside the work folder or be an absolute path")
        if Path(self.sandbox_subdir).name != self.sandbox_subdir:
            raise ValueError("sandbox_subdir must be a single folder name")

    def resolve_work_dir(self) -> Path:
        raw = self.work_dir or default_work_dir()
        expanded = os.path.expanduser(os.path.expandvars(raw))
        return Path(expanded)


def load_config(path: str | os.PathLike, environ: dict[str, str] | None = None) -> WorkerConfig:
    text = Path(path).read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("worker config must be a JSON object")
    known = {field.name for field in fields(WorkerConfig)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ValueError(f"unknown config keys: {unknown}")
    data.pop("comment", None) if False else None
    if "allowed_tasks" in data:
        if not isinstance(data["allowed_tasks"], list) or not all(isinstance(t, str) for t in data["allowed_tasks"]):
            raise ValueError("allowed_tasks must be a list of strings")
        data["allowed_tasks"] = tuple(data["allowed_tasks"])
    env = os.environ if environ is None else environ
    overrides = {
        "AI_LAB_WORKER_ID": "worker_id",
        "AI_LAB_WORKER_AGENT_ID": "agent_id",
        "AI_LAB_WORKER_QUEUE_URL": "queue_url",
        "AI_LAB_WORKER_AUTH_MODE": "auth_mode",
        "AI_LAB_WORKER_API_STYLE": "api_style",
        "AI_LAB_WORKER_DIR": "work_dir",
    }
    for env_name, field_name in overrides.items():
        value = str(env.get(env_name, "") or "").strip()
        if value:
            data[field_name] = value
    return WorkerConfig(**data)


class LocalWorker:
    """Single-slot outbound-polling worker with whitelist, guard, budget and delta delivery."""

    def __init__(
        self,
        config: WorkerConfig,
        transport,
        *,
        probe: Any | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config
        self.transport = transport
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.work_dir = config.resolve_work_dir()
        for sub in ("logs", "state", self.config.sandbox_subdir, "locks"):
            (self.work_dir / sub).mkdir(parents=True, exist_ok=True)
        self.guard = ResourceGuard(
            self.work_dir,
            probe=probe,
            min_free_disk_gb=config.min_free_disk_gb,
            max_ram_used_percent=config.max_ram_used_percent,
            clock=self.clock,
        )
        self.cache = TTLCache(ttl_seconds=config.cache_ttl_seconds, clock=self.clock)
        self.budget = DailyCallBudget(
            config.daily_call_budget,
            reserve_for_user=config.reserve_for_user,
            path=self.work_dir / "state" / "budget.json",
        )
        self.state_path = self.work_dir / "state" / "worker_state.json"
        self._state = self._load_state()
        self.metrics: dict[str, int] = {
            "tasks_polled": 0,
            "tasks_processed": 0,
            "cache_hits": 0,
            "denied": 0,
            "rejected": 0,
            "errors": 0,
            "results_sent": 0,
            "delta_bytes_sent": 0,
            "full_bytes_would_be": 0,
            "ai_calls_used": 0,
            **self._state.get("metrics", {}),
        }
        self.stop_requested = False
        self.last_heartbeat_at = 0.0
        # v0.6.4 (GPT-DEV-037): 서버가 발급한 lease 를 기억해 heartbeat 에 lease_id·fencing_token 을 함께 보낸다.
        self.active_lease: dict[str, Any] | None = None
        self.retry = RetryPolicy(
            max_attempts=2,
            base_delay=max(1.0, float(config.poll_interval_seconds)),
            factor=2.0,
            max_delay=300.0,
        )
        self.consecutive_failures = 0
        self.started_at = self.clock()

    # ------------------------------------------------------------------
    # State / logging
    # ------------------------------------------------------------------
    def _load_state(self) -> dict[str, Any]:
        empty = {"processed": {}, "last_results": {}, "metrics": {}}
        if not self.state_path.exists():
            return empty
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return empty
        if not isinstance(data, dict):
            return empty
        return {
            "processed": dict(data.get("processed") or {}),
            "last_results": dict(data.get("last_results") or {}),
            "metrics": dict(data.get("metrics") or {}),
        }

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state["metrics"] = dict(self.metrics)
        for key in ("processed", "last_results"):
            store = self._state.get(key, {})
            if len(store) > STATE_RETENTION:
                for old_key in list(store.keys())[: len(store) - STATE_RETENTION]:
                    store.pop(old_key, None)
        payload = json.dumps(self._state, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix="worker-state-", suffix=".json", dir=str(self.state_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.state_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def _log(self, event: str, **fields: Any) -> None:
        log_path = self.work_dir / "logs" / "worker.jsonl"
        try:
            if log_path.exists() and log_path.stat().st_size > int(self.config.log_max_bytes):
                os.replace(log_path, self.work_dir / "logs" / "worker.jsonl.1")
            record = {"at": iso_now(), "event": event, "worker_id": self.config.worker_id, **fields}
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Emergency stop (STOP file or flag)
    # ------------------------------------------------------------------
    def stop_flag_path(self) -> Path:
        return resolve_stop_file(self.work_dir, self.config.stop_file)

    def is_stopped(self) -> bool:
        """Fail-closed STOP (PKL1-RP-OPS-001, PKL3-RP-043 STOP-17).

        Checks own flag, the canonical ``STOP`` marker, the configured
        ``stop_file`` marker (e.g. ``HALT``) and the temp fallback together.
        A dangling symlink, directory, damaged content or stat error at any of
        them still counts as STOP instead of quietly meaning “keep running”.
        """
        if self.stop_requested:
            return True
        return _stop_state.stop_present(self.work_dir, extra_markers=[self.stop_flag_path()])

    def request_stop(self, reason: str = "manual") -> str:
        self.stop_requested = True
        written = _stop_state.write_stop_files(self.work_dir, reason)
        path = self.stop_flag_path()
        if str(path) not in written:
            # custom stop_file name (relative to work_dir or absolute): write it too
            if _stop_state.write_marker(path, reason):
                written.append(str(path))
        self._log("stop_requested", reason=reason)
        return str(path)

    def resume(self) -> bool:
        """Clear the STOP flag, custom marker and temp-dir fallback together (own control files)."""
        cleared = _stop_state.clear_stop_markers(self.work_dir, extra_markers=[self.stop_flag_path()])
        if not cleared.get("ok"):
            # a marker could not be removed: stay fail-closed (do not resume)
            self.stop_requested = True
            return False
        removed = bool(cleared.get("removed"))
        self.stop_requested = False
        if removed:
            self._log("resumed")
        return removed

    # ------------------------------------------------------------------
    # Heartbeat
    # ------------------------------------------------------------------
    def heartbeat(self, *, force: bool = False) -> dict | None:
        now = self.clock()
        if not force and self.last_heartbeat_at > 0 and now - self.last_heartbeat_at < float(self.config.heartbeat_interval_seconds):
            return None
        lease = self.active_lease
        if not lease or not lease.get("lease_id"):
            # v0.6.4: lease 없는 heartbeat 는 서버가 LEASE_REQUIRED 로 거부한다 — 보유 lease 가 있을 때만 보낸다.
            return None
        if self.is_stopped():
            status = "STOPPED"
        elif self.budget.usable_remaining() <= 0:
            status = "BUDGET_NEAR_LIMIT"
        else:
            status = "BUSY"
        payload = {
            "agent_id": self.config.agent_id,
            "lease_id": lease["lease_id"],
            "task_id": lease.get("task_id", ""),
            "fencing_token": lease.get("fencing_token"),
            "status": status,
            "version": WORKER_VERSION,
            "at": iso_now(),
            "resources": self.guard.snapshot(),
            "budget": self.budget.status(),
            "cache": self.cache.stats(),
            "metrics": dict(self.metrics),
            "allowed_tasks": list(self.config.allowed_tasks),
            "listening_ports": 0,
        }
        try:
            response = self.transport.heartbeat(self.config.worker_id, payload)
        except QueueError as exc:
            # Apps Script 는 lease 없이 오는 생존 신고를 MISSING_FIELD 로 거절한다
            # (heartbeat 는 lease/task 를 요구). 실패가 아니라 미지원으로 기록한다.
            if getattr(exc, "code", "") == "MISSING_FIELD":
                self._log("heartbeat_unsupported", code=exc.code)
                return None
            self._log("heartbeat_failed", error=str(exc))
            return None
        self.last_heartbeat_at = now
        self._log("heartbeat", status=status, lease_id=lease["lease_id"])
        return response

    def _set_active_lease(self, task: dict | None) -> None:
        if task and task.get("lease_id"):
            self.active_lease = {
                "lease_id": str(task["lease_id"]),
                "task_id": str(task.get("task_id") or ""),
                "fencing_token": task.get("fencing_token"),
                "attempt": _parse_attempt(task.get("attempt")),
            }
        else:
            self.active_lease = None

    # ------------------------------------------------------------------
    # Allowed task handlers (whitelist only — never a shell)
    # ------------------------------------------------------------------
    def _handle_status_check(self, payload: dict) -> dict:
        return {
            "worker_id": self.config.worker_id,
            "agent_id": self.config.agent_id,
            "version": WORKER_VERSION,
            "at": iso_now(),
            "resources": self.guard.snapshot(),
            "budget": self.budget.status(),
            "cache": self.cache.stats(),
            "metrics": dict(self.metrics),
            "stopped": self.is_stopped(),
            "allowed_tasks": list(self.config.allowed_tasks),
        }

    def _handle_sandbox_test_file(self, payload: dict) -> dict:
        name = payload.get("name")
        if not isinstance(name, str) or not SAFE_FILENAME_RE.match(name) or name in (".", ".."):
            raise TaskRejected("sandbox 파일명이 안전하지 않습니다 (영문/숫자/._- 64자 이내)")
        content = payload.get("content", "")
        if not isinstance(content, str):
            raise TaskRejected("content must be a string")
        data = content.encode("utf-8")
        if len(data) > MAX_SANDBOX_BYTES:
            raise TaskRejected("sandbox 파일이 너무 큽니다 (최대 64KB)")
        sandbox = (self.work_dir / self.config.sandbox_subdir).resolve()
        sandbox.mkdir(parents=True, exist_ok=True)
        target = sandbox / name
        if target.is_symlink():
            raise TaskRejected("심볼릭 링크 대상에는 쓰지 않습니다")
        resolved = target.resolve()
        if resolved.parent != sandbox:
            raise TaskRejected("전용 sandbox 폴더 밖 접근 차단")
        target.write_bytes(data)
        readback = target.read_bytes()
        if readback != data:
            raise TaskError("기록 내용 검증 실패")
        return {
            "file": name,
            "relative_path": f"{self.config.sandbox_subdir}/{name}",
            "bytes": len(data),
            "sha256": hashlib.sha256(readback).hexdigest(),
            "kept": True,
            "note": "전용 sandbox 폴더에만 기록하며 자동 삭제하지 않음",
        }

    def _handle_safe_compute(self, payload: dict) -> dict:
        op = str(payload.get("op") or "").strip().lower()
        if op not in ALLOWED_COMPUTE_OPS:
            raise TaskRejected(f"허용되지 않은 연산: {op or '(없음)'}")
        if op == "sha256":
            text = payload.get("text", "")
            if not isinstance(text, str):
                raise TaskRejected("text must be a string")
            raw = text.encode("utf-8")
            if len(raw) > MAX_TEXT_BYTES:
                raise TaskRejected("text too large (max 64KB)")
            return {"op": "sha256", "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
        if op == "clamp":
            value = _as_number(payload.get("value"), "value")
            low = _as_number(payload.get("lo"), "lo")
            high = _as_number(payload.get("hi"), "hi")
            if low > high:
                raise TaskRejected("lo must be <= hi")
            return {"op": "clamp", "result": min(max(value, low), high)}
        numbers = payload.get("numbers")
        if not isinstance(numbers, list) or not numbers:
            raise TaskRejected("numbers must be a non-empty list")
        if len(numbers) > MAX_COMPUTE_ITEMS:
            raise TaskRejected(f"numbers too long (max {MAX_COMPUTE_ITEMS})")
        values = [_as_number(value, "numbers[]") for value in numbers]
        if op == "sum":
            result = math.fsum(values)
        elif op == "mean":
            result = math.fsum(values) / len(values)
        elif op == "min":
            result = min(values)
        elif op == "max":
            result = max(values)
        elif op == "count":
            result = float(len(values))
        else:  # median
            ordered = sorted(values)
            middle = len(ordered) // 2
            result = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2.0
        return {"op": op, "result": result, "count": len(values)}

    def _execute(self, task_type: str, payload: dict) -> dict:
        if task_type == "status_check":
            return self._handle_status_check(payload)
        if task_type == "sandbox_test_file":
            return self._handle_sandbox_test_file(payload)
        if task_type == "safe_compute":
            return self._handle_safe_compute(payload)
        raise TaskRejected(f"허용되지 않은 작업 유형: {task_type or '(없음)'}")

    # ------------------------------------------------------------------
    # Task processing
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_task(raw: Any) -> dict | None:
        if not isinstance(raw, dict):
            return None
        task_id = str(raw.get("task_id") or raw.get("id") or "").strip()
        if not task_id or len(task_id) > 128:
            return None
        task_type = str(raw.get("task_type") or raw.get("type") or "").strip().lower()
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        dedup_key = str(raw.get("dedup_key") or "").strip()[:128]
        normalized = {
            "task_id": task_id,
            "task_type": task_type,
            "payload": dict(payload),
            "dedup_key": dedup_key,
            "attempt": _parse_attempt(raw.get("attempt")),
        }
        # 서버가 lease 를 발급했다면 결과에 그대로 돌려준다 (Apps Script 브리지·큐 서버 공통).
        if raw.get("lease_id"):
            normalized["lease_id"] = str(raw.get("lease_id"))[:64]
        if raw.get("fencing_token") is not None:
            normalized["fencing_token"] = raw.get("fencing_token")
        return normalized

    @staticmethod
    def _result(task: dict, status: str, *, result: dict | None = None, error: str = "") -> dict:
        payload = {
            "task_id": task.get("task_id", ""),
            "worker_id": task.get("worker_id", ""),
            "agent_id": task.get("agent_id", ""),
            "task_type": task.get("task_type", ""),
            "attempt": _parse_attempt(task.get("attempt")),
            "status": status,
            "result": result or {},
            "error": error,
            "at": iso_now(),
            "version": WORKER_VERSION,
        }
        if task.get("dedup_key"):
            payload["dedup_key"] = str(task["dedup_key"])
        # lease/fencing 을 발급한 서버(Apps Script 브리지·큐 서버)는 결과에 같은 lease 를 요구한다.
        if task.get("lease_id"):
            payload["lease_id"] = task["lease_id"]
        if task.get("fencing_token") is not None:
            payload["fencing_token"] = task["fencing_token"]
        return payload

    @staticmethod
    def _payload_cache_key(task: dict) -> str:
        raw = json.dumps([task["task_id"], task["task_type"], task["payload"]], sort_keys=True, ensure_ascii=False)
        return "task-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def process_task(self, raw_task: Any) -> dict:
        task = self._normalize_task(raw_task)
        if task is None:
            self.metrics["rejected"] += 1
            return {
                "task_id": "", "worker_id": self.config.worker_id, "agent_id": self.config.agent_id,
                "task_type": "", "attempt": DEFAULT_ATTEMPT, "status": "REJECTED", "result": {},
                "error": "유효하지 않은 작업 형식", "at": iso_now(), "version": WORKER_VERSION,
            }
        task["worker_id"] = self.config.worker_id
        task["agent_id"] = self.config.agent_id
        task_type = task["task_type"]
        payload = task["payload"]
        dedup_key = task["dedup_key"] or self._payload_cache_key(task)

        if self.is_stopped():
            return self._result(task, "STOPPED", error="긴급 정지(STOP) 활성화 — 작업을 실행하지 않음")

        # Whitelist first: unknown types never reach the guard/handlers.
        if task_type not in ALLOWED_TASKS or task_type not in self.config.allowed_tasks:
            self.metrics["rejected"] += 1
            self._log("task_rejected", task_id=task["task_id"], task_type=task_type, reason="not_whitelisted")
            return self._result(task, "REJECTED", error=f"허용되지 않은 작업 유형: {task_type or '(없음)'}")

        # TTL cache + persistent dedup ledger.
        cached = self.cache.get(dedup_key)
        if cached is not None:
            self.metrics["cache_hits"] += 1
            self._log("task_cache_hit", task_id=task["task_id"], task_type=task_type)
            # v0.6.4: 캐시된 결과에는 이전 lease 가 들어 있다 — 현재 lease·신원으로 덮어써 일관되게 보낸다.
            return self._stamp_current_lease({**cached, "status": "CACHED", "cached": True}, task)
        processed = self._state["processed"].get(dedup_key)
        if processed is not None:
            self.metrics["cache_hits"] += 1
            previous = self._state["last_results"].get(dedup_key)
            if isinstance(previous, dict):
                return self._stamp_current_lease({**previous, "status": "CACHED", "cached": True}, task)
            return self._result(task, "DUPLICATE", result={"processed": processed})

        needs_gpu = bool(payload.get("needs_gpu", False))
        try:
            download_bytes = int(payload.get("download_bytes", 0) or 0)
            ai_calls = int(payload.get("ai_calls", 0) or 0)
        except (TypeError, ValueError):
            self.metrics["rejected"] += 1
            return self._result(task, "REJECTED", error="download_bytes/ai_calls must be integers")
        if download_bytes < 0 or ai_calls < 0 or ai_calls > MAX_AI_CALLS_PER_TASK:
            self.metrics["rejected"] += 1
            return self._result(task, "REJECTED", error="download_bytes/ai_calls out of range")

        owner = self.config.worker_id
        decision = self.guard.acquire(owner, needs_gpu=needs_gpu, download_bytes=download_bytes)
        if not decision.allowed:
            self.metrics["denied"] += 1
            self._log("task_denied", task_id=task["task_id"], task_type=task_type, reasons=decision.reasons)
            return self._result(task, "DENIED", result={"guard": decision.to_dict()}, error="; ".join(decision.reasons))

        try:
            if ai_calls > 0:
                budget_result = self.budget.consume(ai_calls, role=task_type, reason=task["task_id"])
                if not budget_result.get("ok"):
                    self._log("budget_wait", task_id=task["task_id"], budget=budget_result)
                    return self._result(task, "WAITING_BUDGET", result={"budget": budget_result},
                                        error=str(budget_result.get("message") or "budget exhausted"))
                self.metrics["ai_calls_used"] += ai_calls
                if budget_result.get("warning"):
                    self._log("budget_near_limit", warning=budget_result["warning"])

            try:
                output = self._execute(task_type, payload)
            except TaskRejected as exc:
                self.metrics["rejected"] += 1
                self._log("task_rejected", task_id=task["task_id"], task_type=task_type, reason=str(exc))
                return self._result(task, "REJECTED", error=str(exc))
            except TaskError as exc:
                self.metrics["errors"] += 1
                self._log("task_error", task_id=task["task_id"], task_type=task_type, error=str(exc))
                return self._result(task, "ERROR", error=str(exc))
            except Exception as exc:  # noqa: BLE001 - isolate handler failures
                self.metrics["errors"] += 1
                self._log("task_exception", task_id=task["task_id"], task_type=task_type, error=type(exc).__name__)
                return self._result(task, "ERROR", error=f"handler error: {type(exc).__name__}")

            result = self._result(task, "OK", result=output)
            cache_entry = dict(result)
            self.cache.set(dedup_key, cache_entry, source=f"worker:{owner}", version=WORKER_VERSION)
            self._state["processed"][dedup_key] = {
                "task_id": task["task_id"],
                "task_type": task_type,
                "status": "OK",
                "at": iso_now(),
            }
            self.metrics["tasks_processed"] += 1
            self._log("task_ok", task_id=task["task_id"], task_type=task_type)
            return result
        finally:
            self.guard.release(owner, needs_gpu=needs_gpu)

    # ------------------------------------------------------------------
    # Result delivery: only changed fields after the first delivery
    # ------------------------------------------------------------------
    def _stamp_current_lease(self, result: dict, task: dict) -> dict:
        """캐시·이전 결과를 현재 요청의 신원·lease·attempt 로 다시 맞춘다 (v0.6.4)."""
        out = dict(result)
        out["attempt"] = _parse_attempt(task.get("attempt"))
        out["worker_id"] = self.config.worker_id
        out["agent_id"] = self.config.agent_id
        if task.get("dedup_key"):
            out["dedup_key"] = str(task["dedup_key"])
        if task.get("lease_id"):
            out["lease_id"] = task["lease_id"]
            if task.get("fencing_token") is not None:
                out["fencing_token"] = task["fencing_token"]
        return out

    def submit_result(self, result: dict, task_key: str) -> dict:
        full_bytes = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        previous = self._state["last_results"].get(task_key)
        if isinstance(previous, dict):
            changed = {key: value for key, value in result.items() if previous.get(key) != value}
            unchanged = len(result) - len(changed)
            envelope: dict[str, Any] = {
                "task_id": result.get("task_id", ""),
                "partial": True,
                "attempt": _parse_attempt(result.get("attempt")),
                "changed_fields": sorted(changed.keys()),
                "unchanged": unchanged,
                "delta": changed,
            }
            if not changed:
                envelope["unchanged_result"] = True
        else:
            envelope = dict(result)
        envelope["worker_id"] = self.config.worker_id
        envelope["agent_id"] = self.config.agent_id
        envelope["attempt"] = _parse_attempt(envelope.get("attempt", result.get("attempt")))
        # v0.6.5 (GPT-DEV-038 / P0 #4): delta 봉투에도 status 를 항상 최상위로 보낸다
        # (서버는 results 의 status 를 필수로 검증하며 누락 시 STATUS_REQUIRED 로 거부한다).
        if envelope.get("status") in (None, ""):
            envelope["status"] = result.get("status", "")
        # v0.6.4 (GPT-DEV-037): delta 본문에서도 신원·lease·fencing·dedup_key 를 항상 유지한다
        for field in ("lease_id", "fencing_token", "dedup_key"):
            if result.get(field) not in (None, ""):
                envelope[field] = result[field]
        sent_bytes = len(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
        try:
            response = self.transport.submit(self.config.worker_id, envelope)
        except QueueError as exc:
            self._log("submit_failed", task_id=result.get("task_id", ""), error=str(exc))
            return {"ok": False, "error": str(exc)}
        self._state["last_results"][task_key] = dict(result)
        self.metrics["results_sent"] += 1
        self.metrics["delta_bytes_sent"] += sent_bytes
        self.metrics["full_bytes_would_be"] += full_bytes
        return {"ok": True, "response": response, "sent_bytes": sent_bytes, "full_bytes": full_bytes}

    # ------------------------------------------------------------------
    # Poll loop
    # ------------------------------------------------------------------
    def _server_stop_requested(self) -> bool:
        """True when the queue answered ``stop: true`` (server-side emergency stop)."""
        if getattr(self.transport, "stop_signal", False):
            if not self.stop_requested:
                self.request_stop("server stop flag")
            return True
        return False

    def poll_once(self) -> dict:
        if self.is_stopped():
            self.heartbeat(force=True)
            return {"ok": True, "stopped": True, "results": []}
        self.heartbeat(force=False)
        if self._server_stop_requested():
            return {"ok": True, "stopped": True, "server_stop": True, "results": []}
        try:
            tasks = self.transport.poll(
                self.config.worker_id,
                limit=self.config.max_concurrent_jobs,
                agent_id=self.config.agent_id,
            )
            self.consecutive_failures = 0
            if self._server_stop_requested():
                # 서버가 stop:true 를 돌려주면 받은 작업을 실행하지 않고 정지한다.
                self._save_state()
                return {"ok": True, "stopped": True, "server_stop": True, "results": []}
        except QueueAuthError as exc:
            self.consecutive_failures += 1
            self._log("poll_auth_error", error=str(exc))
            return {"ok": False, "error": str(exc), "results": []}
        except QueueError as exc:
            self.consecutive_failures += 1
            backoff = self.retry.delay(self.consecutive_failures) if self.consecutive_failures < self.retry.max_attempts else self.retry.max_delay
            self._log("poll_error", error=str(exc), failures=self.consecutive_failures, backoff_seconds=backoff)
            return {"ok": False, "error": str(exc), "backoff_seconds": backoff, "results": []}

        outcomes: list[dict] = []
        for raw in tasks:
            self.metrics["tasks_polled"] += 1
            task = self._normalize_task(raw) or {}
            self._set_active_lease(task)
            if self.active_lease:
                # lease 를 받은 직후 lease_id·fencing_token 을 붙여 heartbeat 로 알린다
                self.heartbeat(force=True)
            result = self.process_task(raw)
            task_key = task.get("dedup_key") or self._payload_cache_key(task) if task else ""
            submit = self.submit_result(result, task_key)
            if submit.get("ok"):
                self.active_lease = None
            outcomes.append({"result": result, "submit": submit})
        self._save_state()
        return {"ok": True, "stopped": False, "results": outcomes}

    def run_forever(self, *, max_iterations: int | None = None) -> dict:
        iterations = 0
        while max_iterations is None or iterations < max_iterations:
            outcome = self.poll_once()
            iterations += 1
            if self.is_stopped():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break
            wait = float(self.config.poll_interval_seconds)
            if not outcome.get("ok") and outcome.get("backoff_seconds"):
                wait = float(outcome["backoff_seconds"])
            self.sleep(wait)
        return dict(self.metrics)


def read_status(config: WorkerConfig) -> dict:
    work_dir = config.resolve_work_dir()
    state_path = work_dir / "state" / "worker_state.json"
    budget_path = work_dir / "state" / "budget.json"
    stop_path = resolve_stop_file(work_dir, config.stop_file)
    stop_detail = _stop_state.stop_status(work_dir, extra_markers=[stop_path])
    status: dict[str, Any] = {
        "worker_id": config.worker_id,
        "agent_id": config.agent_id,
        "work_dir": str(work_dir),
        "stop_flag": _stop_state.marker_path_present(stop_path),
        "stop_file_path": str(stop_path),
        "stop_present": bool(stop_detail["stop"]),
        "stop_reason": str(stop_detail.get("reason") or ""),
        "queue_url_configured": bool(config.queue_url),
        "api_style": config.api_style,
        "api_style_resolved": detect_api_style(config.queue_url) if config.api_style == "auto" and config.queue_url else config.api_style,
        "allowed_tasks": list(config.allowed_tasks),
        "min_free_disk_gb": config.min_free_disk_gb,
    }
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        status["processed"] = len(state.get("processed") or {})
        status["metrics"] = state.get("metrics") or {}
    except (OSError, json.JSONDecodeError, ValueError):
        status["state_error"] = "unreadable"
    try:
        budget = json.loads(budget_path.read_text(encoding="utf-8")) if budget_path.exists() else {}
        status["budget"] = budget
    except (OSError, json.JSONDecodeError, ValueError):
        status["budget"] = {}
    try:
        status["resources"] = ResourceGuard(work_dir, min_free_disk_gb=config.min_free_disk_gb).snapshot()
    except OSError:
        status["resources"] = {}
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI R&D Lab local worker v0.5 (outbound polling only)")
    parser.add_argument("--config", required=True, help="path to worker config JSON")
    parser.add_argument("--once", action="store_true", help="poll and process one batch, then exit")
    parser.add_argument("--status", action="store_true", help="print local status without network")
    parser.add_argument("--stop", action="store_true", help="create the STOP file (emergency stop)")
    parser.add_argument("--resume", action="store_true", help="remove own STOP file")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    work_dir = config.resolve_work_dir()
    stop_path = resolve_stop_file(work_dir, config.stop_file)
    if args.stop:
        work_dir.mkdir(parents=True, exist_ok=True)
        written = _stop_state.write_stop_files(work_dir, "cli")
        if str(stop_path) not in written and _stop_state.write_marker(stop_path, "cli"):
            written.append(str(stop_path))
        print(json.dumps({"ok": True, "stop_file": str(stop_path), "written": written}, ensure_ascii=False))
        return 0
    if args.resume:
        cleared = _stop_state.clear_stop_markers(work_dir, extra_markers=[stop_path])
        ok = bool(cleared.get("ok"))
        print(json.dumps({"ok": ok, "resumed": ok and bool(cleared.get("removed")), "cleared": cleared}, ensure_ascii=False))
        return 0 if ok else 1
    if args.status:
        print(json.dumps(read_status(config), ensure_ascii=False, indent=2))
        return 0
    if not config.queue_url:
        print("queue_url is not configured (set it in the JSON config or AI_LAB_WORKER_QUEUE_URL)", file=sys.stderr)
        return 2
    try:
        token = resolve_token(config.token_env)
    except QueueAuthError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    transport = HttpQueueTransport(
        config.queue_url,
        token,
        timeout=config.request_timeout_seconds,
        auth_mode=config.auth_mode,
        api_style=config.api_style,
    )
    worker = LocalWorker(config, transport)
    if args.once:
        outcome = worker.poll_once()
        print(json.dumps(outcome, ensure_ascii=False))
        return 0 if outcome.get("ok") else 1
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        worker.heartbeat(force=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
