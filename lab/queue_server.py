"""Authenticated worker queue server (GPT-DEV-032).

A standard-library HTTP queue for the Windows local worker. It is the
server side of the protocol that ``worker/queue.py`` already speaks, with the
security properties the guidelines require:

* bearer tokens are verified against a **SHA-256 hash**; the registry never
  contains the raw token,
* every token carries ``expires_at`` (short-lived) and least-privilege scopes
  (``worker:poll`` / ``worker:report``) plus optional ``worker_id`` /
  ``agent_id`` binding,
* leasing is atomic under one lock and hands each lease a monotonic
  ``fencing_token`` so a stale worker can never finish somebody else's work,
* ``dedup_key`` and ``attempt`` are validated, a failing attempt is retried at
  most ``max_attempts`` times and then fails terminally,
* a ``STOP`` flag empties polls immediately while still accepting results for
  work that is already running,
* checkpoint / handoff routes (``/checkpoint``, ``/handoff``,
  ``/handoff/accept``, ``/handoff/cancel``) are shared with the Apps Script
  worker bridge v1.3 and Pickle-2's worker.
* tokens are accepted only from an ``Authorization: Bearer`` header or a POST
  JSON body ``worker_token``; a URL query ``worker_token`` is rejected, and
  ``POST /tasks`` works like ``GET /tasks`` for clients (``auth_mode="body"``)
  that cannot send headers (GPT-DEV-034).

Binding is loopback only. The real 0-cost HTTPS endpoint is the user's own
deployed Apps Script web app (or another separately approved free server);
this process never opens a public port.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlparse

from . import stop_state as _stop_state

SERVICE = "ai-lab-queue"
SERVER_VERSION = "0.6.5"

SCOPE_POLL = "worker:poll"
SCOPE_REPORT = "worker:report"
KNOWN_SCOPES = (SCOPE_POLL, SCOPE_REPORT)

MAX_BODY_BYTES = 64 * 1024
DEFAULT_LEASE_SECONDS = 600.0
DEFAULT_MAX_ATTEMPTS = 2
MAX_LEASE_SECONDS = 3600.0
MAX_DEFER_SECONDS = 3600.0
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")

TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
WORKER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
DEDUP_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{6,80}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

SUCCESS_STATUSES = {"OK", "CACHED", "DONE", "SUCCESS"}
TERMINAL_TASK_STATUSES = {"done", "failed", "cancelled"}
# v0.6.5 (GPT-DEV-038 / P0 #4): status 는 필수이며 허용 목록 외 값은 INVALID_STATUS 로 거부한다.
ALLOWED_RESULT_STATUSES = {
    "OK", "CACHED", "DONE", "SUCCESS", "ERROR", "FAILED", "REJECTED", "DENIED",
    "STOPPED", "WAITING_BUDGET", "DUPLICATE", "RUNNING", "PROGRESS",
}
# v0.6.5 (GPT-DEV-038 / P0 #3): handoff 유효시간 상한(초)
HANDOFF_TTL_SECONDS = 600.0


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class QueueError(Exception):
    """A request error with a stable code and an HTTP status."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status)

    def to_dict(self) -> dict:
        return {"ok": False, "code": self.code, "message": str(self)}


class AuthError(QueueError):
    """Token missing, unknown, expired, revoked or lacking a scope."""


def bad_request(message: str, code: str = "BAD_REQUEST") -> QueueError:
    return QueueError(code, message, 400)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def sha256_hex(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def iso_utc(epoch: float | None) -> str | None:
    if not epoch:
        return None
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def normalize_attempt(value: Any) -> int:
    """Validate the optional retry counter ``attempt`` (integer >= 1, default 1)."""
    if value is None or value == "":
        return 1
    if isinstance(value, bool):
        raise bad_request("attempt must be a positive integer")
    if isinstance(value, float) and not value.is_integer():
        raise bad_request("attempt must be a positive integer")
    try:
        attempt = int(value)
    except (TypeError, ValueError) as exc:
        raise bad_request("attempt must be a positive integer") from exc
    if attempt < 1:
        raise bad_request("attempt must be >= 1")
    return attempt


def _lenient_attempt(value: Any) -> int:
    try:
        return normalize_attempt(value)
    except QueueError:
        return 1


def _text(value: Any, field_name: str, *, max_len: int = 256) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise bad_request(f"{field_name} must be a string")
    text = value.strip()
    if len(text) > max_len:
        raise bad_request(f"{field_name} is too long (max {max_len})")
    return text


def _number(value: Any, field_name: str, *, default: float, low: float, high: float) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise bad_request(f"{field_name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise bad_request(f"{field_name} must be a number") from exc
    if number != number or number in (float("inf"), float("-inf")):
        raise bad_request(f"{field_name} must be finite")
    if number < low or number > high:
        raise bad_request(f"{field_name} must be between {low} and {high}")
    return number


# ---------------------------------------------------------------------------
# Token registry (hashes only)
# ---------------------------------------------------------------------------
@dataclass
class TokenRecord:
    token_id: str
    sha256: str
    expires_at: float
    scopes: tuple[str, ...] = (SCOPE_POLL,)
    worker_id: str = ""
    agent_id: str = ""
    revoked: bool = False

    def public(self) -> dict:
        """Metadata that is safe to show (never the raw token)."""
        return {
            "token_id": self.token_id,
            "expires_at": iso_utc(self.expires_at),
            "scopes": list(self.scopes),
            "worker_id": self.worker_id or None,
            "agent_id": self.agent_id or None,
            "revoked": self.revoked,
        }


def parse_expiry(value: Any) -> float:
    """Accept epoch seconds, epoch milliseconds or an ISO/KST timestamp string."""
    if value is None or value == "":
        raise ValueError("expires_at is required")
    if isinstance(value, bool):
        raise ValueError("expires_at must be a timestamp")
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 1e12:  # milliseconds
            number /= 1000.0
        return number
    text = str(value).strip()
    if re.fullmatch(r"\d{10,13}", text):
        number = float(text)
        if number > 1e12:
            number /= 1000.0
        return number
    candidate = text.replace(" ", "T")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", candidate):
        candidate += ":00"
    if not re.search(r"(?:[zZ]|[+-]\d{2}:?\d{2})$", candidate):
        candidate += "+09:00"  # operator timestamps are written in KST
    return datetime.fromisoformat(candidate).timestamp()


def load_token_registry(data: Any) -> list[TokenRecord]:
    """Build the registry from ``{"tokens": [...]}`` or a bare list.

    Any entry that carries a plaintext ``token``/``raw``/``secret`` field is
    rejected: only hashes may be configured on the server side.
    """
    entries = data.get("tokens") if isinstance(data, dict) else data
    if entries is None:
        raise ValueError("token registry must be a list or {\"tokens\": [...]}")
    if not isinstance(entries, list):
        raise ValueError("token registry entries must be a list")
    records: list[TokenRecord] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"token entry #{index} must be an object")
        for forbidden in ("token", "raw", "secret", "plaintext", "value"):
            if entry.get(forbidden):
                raise ValueError(
                    f"token entry #{index} contains plaintext '{forbidden}' — only sha256 hashes may be stored"
                )
        digest = str(entry.get("sha256") or "").strip().lower()
        if not HEX64_RE.match(digest):
            raise ValueError(f"token entry #{index} sha256 must be 64 hex characters")
        scopes = entry.get("scopes")
        if scopes is None:
            scopes = [SCOPE_POLL]
        if isinstance(scopes, str):
            scopes = [scopes]
        if not isinstance(scopes, list) or not scopes:
            raise ValueError(f"token entry #{index} scopes must be a non-empty list")
        cleaned_scopes = []
        for scope in scopes:
            name = str(scope).strip()
            if name not in KNOWN_SCOPES:
                raise ValueError(f"token entry #{index} has unknown scope: {name}")
            if name not in cleaned_scopes:
                cleaned_scopes.append(name)
        token_id = str(entry.get("token_id") or "").strip() or f"wt-{index + 1}"
        if not re.fullmatch(r"[A-Za-z0-9._:-]{2,40}", token_id):
            raise ValueError(f"token entry #{index} token_id is invalid")
        worker_id = str(entry.get("worker_id") or "").strip()
        agent_id = str(entry.get("agent_id") or "").strip()
        # v0.6.4 (GPT-DEV-037): worker_id 와 agent_id 바인딩은 필수다 (fail-closed).
        if not worker_id or not agent_id:
            raise ValueError(
                f"TOKEN_BINDING_MISSING: token entry #{index} must bind both worker_id and agent_id "
                "(issue a new token with scripts/issue_worker_token.py --worker-id <id> --agent-id <id>)"
            )
        if not WORKER_ID_RE.match(worker_id):
            raise ValueError(f"token entry #{index} worker_id is invalid")
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,31}", agent_id):
            raise ValueError(f"token entry #{index} agent_id is invalid")
        records.append(
            TokenRecord(
                token_id=token_id,
                sha256=digest,
                expires_at=parse_expiry(entry.get("expires_at")),
                scopes=tuple(cleaned_scopes),
                worker_id=worker_id,
                agent_id=agent_id,
                revoked=bool(entry.get("revoked")),
            )
        )
    return records


class TokenRegistry:
    """Verifies presented tokens by hash, expiry and scope."""

    def __init__(self, records: Iterable[TokenRecord], *, clock: Callable[[], float] | None = None) -> None:
        self._records = tuple(records)
        if not self._records:
            raise ValueError("token registry is empty — issue a worker token first")
        self.clock = clock or time.time

    # ------------------------------------------------------------------
    @classmethod
    def from_file(cls, path: str | os.PathLike, *, clock: Callable[[], float] | None = None) -> "TokenRegistry":
        return cls.from_data(json.loads(Path(path).read_text(encoding="utf-8")), clock=clock)

    @classmethod
    def from_data(cls, data: Any, *, clock: Callable[[], float] | None = None) -> "TokenRegistry":
        return cls(load_token_registry(data), clock=clock)

    # ------------------------------------------------------------------
    def __len__(self) -> int:
        return len(self._records)

    def public(self) -> list[dict]:
        return [record.public() for record in self._records]

    def verify(self, presented: str, required_scope: str, *, worker_id: str = "", agent_id: str = "") -> TokenRecord:
        if required_scope not in KNOWN_SCOPES:
            raise ValueError(f"unknown required scope: {required_scope}")
        token = (presented or "").strip()
        if not token:
            raise AuthError(
                "TOKEN_MISSING",
                "작업자 토큰이 없습니다 (Authorization: Bearer <token> 또는 POST JSON 본문의 worker_token)",
                401,
            )
        if len(token) < 24:
            raise AuthError("TOKEN_INVALID", "작업자 토큰 형식이 올바르지 않습니다", 401)
        digest = sha256_hex(token)
        match: TokenRecord | None = None
        for record in self._records:
            if hmac.compare_digest(digest, record.sha256):
                match = record
                break
        if match is None:
            raise AuthError("TOKEN_UNKNOWN", "등록되지 않은 작업자 토큰입니다", 401)
        if match.revoked:
            raise AuthError("TOKEN_REVOKED", "폐기된 작업자 토큰입니다", 401)
        if match.expires_at <= self.clock():
            raise AuthError("TOKEN_EXPIRED", "작업자 토큰이 만료되었습니다 — 새 토큰을 발급하세요", 401)
        if required_scope not in match.scopes:
            raise AuthError(
                "SCOPE_DENIED",
                f"이 토큰에는 {required_scope} 권한이 없습니다 (허용: {', '.join(match.scopes)})",
                403,
            )
        # v0.6.4 (GPT-DEV-037): worker_id·agent_id 필수 바인딩
        if not match.worker_id or not match.agent_id:
            raise AuthError(
                "TOKEN_BINDING_MISSING",
                "토큰에 worker_id/agent_id 바인딩이 없습니다 — issue_worker_token.py --worker-id <id> --agent-id <id> 로 새 토큰을 발급하세요",
                403,
            )
        if worker_id and match.worker_id != worker_id:
            raise AuthError("WORKER_ID_MISMATCH", "토큰이 다른 worker_id 에 묶여 있습니다", 403)
        wanted_agent = str(agent_id or "").strip().lower()
        if wanted_agent and match.agent_id != wanted_agent:
            raise AuthError("WORKER_AGENT_MISMATCH", "토큰이 다른 agent_id 에 묶여 있습니다", 403)
        return match


# ---------------------------------------------------------------------------
# Queue state
# ---------------------------------------------------------------------------
def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class QueueStore:
    """Atomic lease/attempt/dedup/handoff store backed by one JSON file."""

    def __init__(
        self,
        state_dir: str | os.PathLike,
        *,
        clock: Callable[[], float] | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        require_fencing: bool = True,  # kept for compatibility; fencing is always required (v0.6.4)
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_path = self.state_dir / "queue_state.json"
        self.stop_path = self.state_dir / "STOP"
        self.clock = clock or time.time
        self.lease_seconds = float(lease_seconds)
        self.max_attempts = int(max_attempts)
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        # v0.6.4 (GPT-DEV-037): fencing_token 검증은 항상 필수 — 인자는 구버전 호환용으로만 받는다.
        self.require_fencing = True
        self._lock = threading.RLock()
        self._state = self._load()

    # ------------------------------------------------------------------
    def _blank(self) -> dict:
        return {
            "version": 1,
            "fencing_counter": 0,
            "tasks": {},
            "order": [],
            "leases": {},
            "completed": {},
            "handoffs": {},
            "checkpoint_seq": 0,
            "enqueued": 0,
        }

    def _load(self) -> dict:
        if not self.state_path.exists():
            return self._blank()
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise QueueError(
                "STATE_UNREADABLE",
                f"queue state 파일을 읽을 수 없습니다: {self.state_path.name} ({type(exc).__name__})",
                500,
            ) from exc
        if not isinstance(data, dict):
            raise QueueError("STATE_UNREADABLE", "queue state 형식이 올바르지 않습니다", 500)
        state = self._blank()
        state.update({k: v for k, v in data.items() if k in state})
        for key in ("tasks", "leases", "completed", "handoffs"):
            state[key] = dict(state.get(key) or {})
        state["order"] = list(state.get("order") or [])
        return state

    def _save(self) -> None:
        _atomic_write(self.state_path, self._state)

    # ------------------------------------------------------------------
    # STOP flag
    # ------------------------------------------------------------------
    def stop_requested(self) -> bool:
        """Fail-closed STOP check (PKL1-RP-OPS-001).

        Honours ``<state_dir>/STOP``, the temp-dir fallback marker written when
        the state dir was read-only, and treats an unreadable STOP/stat failure
        as STOP (``Path.exists()`` used to swallow PermissionError as False).
        """
        return _stop_state.stop_present(self.state_dir)

    def stop_detail(self) -> dict:
        """Diagnostic view of which STOP marker is active (read-only)."""
        return _stop_state.stop_status(self.state_dir)

    def set_stop(self, active: bool, reason: str = "manual") -> dict:
        with self._lock:
            if active:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                written = _stop_state.write_stop_files(self.state_dir, reason, now=self.clock())
                if not written:
                    raise QueueError("STOP_WRITE_FAILED", "STOP 기록을 쓰지 못했습니다", 500)
            else:
                # Resume clears the state-dir STOP and the temp-dir fallback
                # marker together (PKL3-RP-008 R5); a hidden fallback STOP would
                # otherwise keep the next process halted.
                cleared = _stop_state.clear_stop_markers(self.state_dir)
                if not cleared.get("ok"):
                    raise QueueError("STOP_CLEAR_FAILED", "STOP 기록을 지우지 못했습니다", 500)
            return {"ok": True, "stop": self.stop_requested()}

    # ------------------------------------------------------------------
    # Enqueue (ingress from an approved producer; not exposed to workers)
    # ------------------------------------------------------------------
    def enqueue(self, raw: Any) -> dict:
        if not isinstance(raw, dict):
            raise bad_request("task must be a JSON object")
        task_id = _text(raw.get("task_id") or raw.get("id"), "task_id", max_len=128)
        if not TASK_ID_RE.match(task_id):
            raise bad_request("task_id 형식이 올바르지 않습니다 (영문/숫자/._:- 128자 이내)")
        task_type = _text(raw.get("task_type") or raw.get("type"), "task_type", max_len=64)
        if not task_type:
            raise bad_request("task_type is required")
        payload = raw.get("payload")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise bad_request("payload must be a JSON object")
        attempt = normalize_attempt(raw.get("attempt"))
        agent_id = _text(raw.get("agent_id"), "agent_id", max_len=32)
        target_worker_id = _text(raw.get("target_worker_id"), "target_worker_id", max_len=32).lower()
        if target_worker_id and not WORKER_ID_RE.match(target_worker_id):
            raise bad_request("target_worker_id 형식이 올바르지 않습니다 (소문자/숫자/._- 2~32자)")
        dedup_key = _text(raw.get("dedup_key"), "dedup_key", max_len=80)
        if dedup_key and not DEDUP_KEY_RE.match(dedup_key):
            raise bad_request("dedup_key 형식이 올바르지 않습니다 (6~80자 영문·숫자·_.:-)")
        if not dedup_key:
            fingerprint = json.dumps([task_id, task_type, payload], sort_keys=True, ensure_ascii=False)
            dedup_key = "task-" + sha256_hex(fingerprint)[:16]
        now = self.clock()
        with self._lock:
            existing = self._state["tasks"].get(task_id)
            if existing is not None:
                if (existing.get("dedup_key") == dedup_key
                        and (existing.get("target_worker_id") or "") == target_worker_id):
                    return {"ok": True, "status": "DUPLICATE", "duplicate": True, "task": self._view(existing)}
                raise QueueError("TASK_ID_EXISTS", f"이미 다른 내용으로 등록된 task_id 입니다: {task_id}", 409)
            if dedup_key in self._state["completed"]:
                record = self._state["completed"][dedup_key]
                return {
                    "ok": True,
                    "status": "DUPLICATE",
                    "duplicate": True,
                    "task_id": record.get("task_id", task_id),
                    "dedup_key": dedup_key,
                }
            task = {
                "task_id": task_id,
                "task_type": task_type,
                "payload": payload,
                "dedup_key": dedup_key,
                "agent_id": agent_id,
                "target_worker_id": target_worker_id,
                "attempt": attempt,
                "status": "queued",
                "available_after": now,
                "created_at": now,
                "lease_id": "",
                "fencing_token": 0,
                "lease_expires_at": 0.0,
                "checkpoint": None,
                "last_result": None,
            }
            self._state["tasks"][task_id] = task
            self._state["order"].append(task_id)
            self._state["enqueued"] = int(self._state.get("enqueued") or 0) + 1
            self._save()
            return {"ok": True, "status": "QUEUED", "task": self._view(task)}

    # ------------------------------------------------------------------
    # Views / status
    # ------------------------------------------------------------------
    def _view(self, task: dict) -> dict:
        view = {
            "task_id": task.get("task_id", ""),
            "task_type": task.get("task_type", ""),
            "payload": dict(task.get("payload") or {}),
            "dedup_key": task.get("dedup_key", ""),
            "agent_id": task.get("agent_id", ""),
            "target_worker_id": task.get("target_worker_id") or "",
            "attempt": _lenient_attempt(task.get("attempt")),
            "status": task.get("status", ""),
            "lease_id": task.get("lease_id", ""),
            "fencing_token": int(task.get("fencing_token") or 0),
            "lease_expires_at": iso_utc(task.get("lease_expires_at")),
        }
        if task.get("checkpoint"):
            view["checkpoint"] = task["checkpoint"]
        return view

    def status(self) -> dict:
        with self._lock:
            self._reap_expired()
            tasks = self._state["tasks"]
            counts: dict[str, int] = {}
            for task in tasks.values():
                counts[str(task.get("status"))] = counts.get(str(task.get("status")), 0) + 1
            return {
                "ok": True,
                "service": SERVICE,
                "version": SERVER_VERSION,
                "stop": self.stop_requested(),
                "server_time": iso_utc(self.clock()),
                "tasks": len(tasks),
                "leases": len(self._state["leases"]),
                "handoffs_pending": sum(
                    1 for item in self._state["handoffs"].values() if item.get("status") == "pending"
                ),
                "counts": counts,
                "max_attempts": self.max_attempts,
                "lease_seconds": self.lease_seconds,
                "require_fencing": True,
                "fencing_required": True,
                "token_binding_required": ["worker_id", "agent_id"],
            }

    # ------------------------------------------------------------------
    # Lease / heartbeat / checkpoint
    # ------------------------------------------------------------------
    def _next_fencing(self) -> int:
        self._state["fencing_counter"] = int(self._state.get("fencing_counter") or 0) + 1
        return int(self._state["fencing_counter"])

    def _new_lease(self, task: dict, worker_id: str, now: float, agent_id: str = "") -> dict:
        fencing = self._next_fencing()
        lease_id = "ls_" + uuid.uuid4().hex[:16]
        lease = {
            "lease_id": lease_id,
            "task_id": task["task_id"],
            "worker_id": worker_id,
            "agent_id": agent_id,
            "fencing_token": fencing,
            "acquired_at": now,
            "expires_at": now + self.lease_seconds,
            "seq": 0,
        }
        self._state["leases"][lease_id] = lease
        task["status"] = "leased"
        task["lease_id"] = lease_id
        task["fencing_token"] = fencing
        task["lease_expires_at"] = lease["expires_at"]
        return lease

    def _reap_expired(self) -> list[dict]:
        """Expire leases whose holder went silent; a silent try counts as an attempt."""
        now = self.clock()
        expired: list[dict] = []
        for lease_id, lease in list(self._state["leases"].items()):
            if float(lease.get("expires_at") or 0) > now:
                continue
            task = self._state["tasks"].get(lease.get("task_id", ""))
            self._state["leases"].pop(lease_id, None)
            if task is None:
                continue
            if task.get("lease_id") != lease_id:
                continue
            task["lease_id"] = ""
            task["lease_expires_at"] = 0.0
            if task.get("status") == "handoff_pending":
                continue
            attempt = _lenient_attempt(task.get("attempt")) + 1
            task["attempt"] = attempt
            if attempt > self.max_attempts:
                task["status"] = "failed"
                task["last_result"] = {"status": "lease_expired", "error": "lease expired", "at": iso_utc(now)}
            else:
                task["status"] = "queued"
                task["available_after"] = now
            expired.append({"lease_id": lease_id, "task_id": task.get("task_id"), "status": task.get("status")})
        return expired

    def _find_lease(self, *, lease_id: str, task_id: str, worker_id: str) -> tuple[dict, dict]:
        self._reap_expired()
        lease: dict | None = None
        if lease_id:
            lease = self._state["leases"].get(lease_id)
            if lease is None:
                raise QueueError("LEASE_NOT_FOUND", "lease 를 찾을 수 없습니다 (만료되었거나 이미 종료됨)", 404)
            if task_id and lease.get("task_id") != task_id:
                # v0.6.5 (GPT-DEV-038 / P0 #4): lease_id 와 task_id 교차 검증
                raise QueueError("LEASE_TASK_MISMATCH", "lease_id 가 요청 task_id 와 다른 작업의 lease 입니다", 409)
        else:
            for candidate in self._state["leases"].values():
                if candidate.get("task_id") == task_id:
                    lease = candidate
                    break
            if lease is None:
                raise QueueError(
                    "LEASE_NOT_FOUND",
                    "이 task 에 대한 유효한 lease 가 없습니다 — 다시 poll 하세요",
                    404,
                )
        if worker_id and lease.get("worker_id") != worker_id:
            raise QueueError("LEASE_NOT_HELD", "이 lease 는 다른 작업자가 보유하고 있습니다", 403)
        task = self._state["tasks"].get(lease.get("task_id", ""))
        if task is None:
            raise QueueError("TASK_NOT_FOUND", "lease 가 가리키는 task 가 없습니다", 404)
        return lease, task

    def _check_fencing(self, lease: dict, fencing_token: Any) -> int:
        # v0.6.4 (GPT-DEV-037): fencing_token 은 항상 필수다 — 누락·불일치·오래된 값 모두 409 FENCING_MISMATCH
        if fencing_token is None or fencing_token == "":
            raise QueueError(
                "FENCING_MISMATCH",
                "fencing_token 이 필요합니다 — poll 이 발급한 값을 그대로 보내세요",
                409,
            )
        if isinstance(fencing_token, bool):
            raise bad_request("fencing_token must be an integer")
        try:
            presented = int(fencing_token)
        except (TypeError, ValueError) as exc:
            raise bad_request("fencing_token must be an integer") from exc
        if presented != int(lease.get("fencing_token") or 0):
            raise QueueError(
                "FENCING_MISMATCH",
                "fencing_token 이 현재 lease 와 다릅니다 (다른 작업자가 인수했을 수 있음)",
                409,
            )
        return presented

    def lease_tasks(self, worker_id: str, *, limit: int = 1, agent_id: str = "") -> dict:
        worker = _text(worker_id, "worker_id", max_len=32)
        if not WORKER_ID_RE.match(worker):
            raise bad_request("worker_id 형식이 올바르지 않습니다 (소문자/숫자/._- 2~32자)")
        try:
            count = int(limit)
        except (TypeError, ValueError) as exc:
            raise bad_request("limit must be an integer") from exc
        count = max(1, min(count, 5))
        with self._lock:
            self._reap_expired()
            if self.stop_requested():
                return {"ok": True, "stop": True, "tasks": [], "leases": [], "server_time": iso_utc(self.clock())}
            now = self.clock()
            leased: list[dict] = []
            for task_id in list(self._state["order"]):
                if len(leased) >= count:
                    break
                task = self._state["tasks"].get(task_id)
                if task is None or task.get("status") != "queued":
                    continue
                if float(task.get("available_after") or 0) > now:
                    continue
                if agent_id and task.get("agent_id") and task["agent_id"] != agent_id:
                    continue
                # v0.6.4 (GPT-DEV-037): target_worker_id 가 있으면 그 worker 만 lease 가능
                target_worker = task.get("target_worker_id") or ""
                if target_worker and target_worker != worker:
                    continue
                self._new_lease(task, worker, now, agent_id=agent_id)
                leased.append(self._view(task))
            if leased:
                self._save()
            return {
                "ok": True,
                "stop": False,
                "tasks": leased,
                "leases": leased,
                "server_time": iso_utc(now),
                "lease_seconds": self.lease_seconds,
            }

    def heartbeat(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        lease_id = _text(body.get("lease_id"), "lease_id", max_len=64)
        task_id = _text(body.get("task_id"), "task_id", max_len=128)
        if not worker_id:
            raise bad_request("worker_id is required")
        if not lease_id:
            raise QueueError(
                "LEASE_REQUIRED",
                "lease_id 가 필요합니다 — poll 이 발급한 lease_id 를 그대로 보내세요",
                409,
            )
        with self._lock:
            lease, task = self._find_lease(lease_id=lease_id, task_id=task_id, worker_id=worker_id)
            self._check_fencing(lease, body.get("fencing_token"))
            now = self.clock()
            lease["expires_at"] = now + self.lease_seconds
            task["lease_expires_at"] = lease["expires_at"]
            self._save()
            return {
                "ok": True,
                "stop": self.stop_requested(),
                "lease_id": lease["lease_id"],
                "fencing_token": lease["fencing_token"],
                "lease_expires_at": iso_utc(lease["expires_at"]),
                "server_time": iso_utc(now),
            }

    def checkpoint(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        lease_id = _text(body.get("lease_id"), "lease_id", max_len=64)
        task_id = _text(body.get("task_id"), "task_id", max_len=128)
        checkpoint = body.get("checkpoint")
        if checkpoint is None:
            checkpoint = {}
        if not isinstance(checkpoint, dict):
            raise bad_request("checkpoint must be a JSON object")
        encoded = json.dumps(checkpoint, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 16 * 1024:
            raise bad_request("checkpoint is too large (max 16KB)")
        if not worker_id:
            raise bad_request("worker_id is required")
        if not lease_id:
            raise QueueError(
                "LEASE_REQUIRED",
                "lease_id 가 필요합니다 — poll 이 발급한 lease_id 를 그대로 보내세요",
                409,
            )
        with self._lock:
            lease, task = self._find_lease(lease_id=lease_id, task_id=task_id, worker_id=worker_id)
            self._check_fencing(lease, body.get("fencing_token"))
            now = self.clock()
            self._state["checkpoint_seq"] = int(self._state.get("checkpoint_seq") or 0) + 1
            seq = int(self._state["checkpoint_seq"])
            task["checkpoint"] = {
                "seq": seq,
                "at": iso_utc(now),
                "worker_id": worker_id,
                "fencing_token": lease["fencing_token"],
                "data": checkpoint,
            }
            lease["expires_at"] = now + self.lease_seconds
            task["lease_expires_at"] = lease["expires_at"]
            self._save()
            return {
                "ok": True,
                "checkpoint_seq": seq,
                "lease_id": lease["lease_id"],
                "lease_expires_at": iso_utc(lease["expires_at"]),
            }

    # ------------------------------------------------------------------
    # Results
    # ------------------------------------------------------------------
    def complete(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        task_id = _text(body.get("task_id"), "task_id", max_len=128)
        lease_id = _text(body.get("lease_id"), "lease_id", max_len=64)
        phase = _text(body.get("phase"), "phase", max_len=32).upper()
        if not worker_id:
            raise bad_request("worker_id is required")
        if not task_id:
            raise bad_request("task_id is required")
        # v0.6.4 (GPT-DEV-037): lease_id·fencing_token 누락은 거부 (완료 후 재전송도 예외 없음)
        if not lease_id:
            raise QueueError(
                "LEASE_REQUIRED",
                "lease_id 가 필요합니다 — poll 이 발급한 lease_id 를 그대로 보내세요",
                409,
            )
        fencing_raw = body.get("fencing_token")
        if fencing_raw is None or fencing_raw == "":
            raise QueueError(
                "FENCING_MISMATCH",
                "fencing_token 이 필요합니다 — poll 이 발급한 값을 그대로 보내세요",
                409,
            )
        if isinstance(fencing_raw, bool):
            raise bad_request("fencing_token must be an integer")
        try:
            fencing_in = int(fencing_raw)
        except (TypeError, ValueError) as exc:
            raise bad_request("fencing_token must be an integer") from exc
        # v0.6.5 (GPT-DEV-038 / P0 #4): status 필수 — 기본 "OK" 허용 금지, 허용 목록 외 거부
        status_text = _text(body.get("status"), "status", max_len=32).upper()
        if not status_text:
            raise QueueError(
                "STATUS_REQUIRED",
                "results 에는 status 필드가 필수입니다(예: OK, ERROR, REJECTED, DENIED, STOPPED)",
                400,
            )
        if status_text not in ALLOWED_RESULT_STATUSES:
            raise QueueError(
                "INVALID_STATUS",
                f"알 수 없는 result status: {status_text} (허용: {', '.join(sorted(ALLOWED_RESULT_STATUSES))})",
                400,
            )
        status_raw = status_text
        attempt = normalize_attempt(body.get("attempt"))
        release = body.get("release")
        release_flag = bool(release) if not isinstance(release, str) else release.strip().lower() in ("1", "true", "yes")
        defer_seconds = _number(body.get("defer_seconds"), "defer_seconds", default=0.0, low=0.0, high=MAX_DEFER_SECONDS)
        result = body.get("result")
        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise bad_request("result must be a JSON object")
        # v0.6.5 (P0 #4): delta 봉투도 status·lease_id·fencing_token 이 있어야 한다(위에서 이미 필수 검증).
        delta = body.get("delta")
        if delta is not None:
            if not isinstance(delta, dict):
                raise bad_request("delta must be a JSON object")
            result = {**result, **delta}
        error = _text(body.get("error"), "error", max_len=2000)
        with self._lock:
            self._reap_expired()
            task = self._state["tasks"].get(task_id)
            if task is None:
                raise QueueError("TASK_NOT_FOUND", f"등록되지 않은 task 입니다: {task_id}", 404)
            dedup_key = task.get("dedup_key", "")
            presented_dedup = _text(body.get("dedup_key"), "dedup_key", max_len=80)
            if presented_dedup and dedup_key and presented_dedup != dedup_key:
                raise QueueError("DEDUP_KEY_MISMATCH", "dedup_key 가 서버가 도출한 task dedup_key 와 다릅니다", 409)
            previous = self._state["completed"].get(dedup_key)
            if previous is not None:
                # v0.6.5 (P0 #4): DUPLICATE 는 동일 task_id 의 terminal 성공 완료 상태일 때만 반환한다
                if previous.get("task_id") != task_id:
                    raise QueueError("DEDUP_KEY_MISMATCH", "이 dedup_key 는 다른 task 의 완료 기록입니다", 409)
                if str(previous.get("status") or "").upper() not in SUCCESS_STATUSES:
                    raise QueueError("DUPLICATE_NOT_TERMINAL", "완료 원장에 terminal 성공 상태가 아닌 기록이 있습니다", 409)
                # 완료 후 재전송 멱등: 같은 lease·fencing·worker 일 때만 기존 결과를 돌려준다 (덮어쓰기 0)
                if previous.get("worker_id") and previous["worker_id"] != worker_id:
                    raise QueueError("LEASE_NOT_HELD", "이 작업은 다른 작업자가 완료했습니다", 403)
                if previous.get("lease_id") and previous["lease_id"] != lease_id:
                    raise QueueError("FENCING_MISMATCH", "lease_id 가 완료된 lease 와 다릅니다", 409)
                if previous.get("fencing_token") is not None and int(previous.get("fencing_token") or 0) != fencing_in:
                    raise QueueError("FENCING_MISMATCH", "fencing_token 이 완료된 lease 와 다릅니다 (오래된 값)", 409)
                return {
                    "ok": True,
                    "status": "DUPLICATE",
                    "duplicate": True,
                    "task_id": task_id,
                    "task_status": task.get("status"),
                    "dedup_key": dedup_key,
                    "previous": previous.get("result"),
                }
            if task.get("status") in TERMINAL_TASK_STATUSES and task.get("status") != "done":
                raise QueueError("TASK_NOT_LEASED", f"task 가 이미 종료되었습니다 (status={task.get('status')})", 409)
            lease, _ = self._find_lease(lease_id=lease_id, task_id=task_id, worker_id=worker_id)
            fencing = self._check_fencing(lease, fencing_raw)
            if attempt != _lenient_attempt(task.get("attempt")):
                raise QueueError(
                    "ATTEMPT_MISMATCH",
                    f"attempt 가 맞지 않습니다 (task={task.get('attempt')}, 결과={attempt})",
                    409,
                )
            seq = body.get("seq")
            if seq is not None and seq != "":
                try:
                    seq_value = int(seq)
                except (TypeError, ValueError) as exc:
                    raise bad_request("seq must be an integer") from exc
                if seq_value <= int(lease.get("seq") or 0):
                    raise QueueError("SEQ_OUT_OF_ORDER", "seq 가 이전 결과보다 크지 않습니다", 409)
                lease["seq"] = seq_value
            now = self.clock()
            if phase in ("PROGRESS", "CHECKPOINT", "HEARTBEAT"):
                task["last_result"] = {"status": phase, "result": result, "at": iso_utc(now)}
                lease["expires_at"] = now + self.lease_seconds
                task["lease_expires_at"] = lease["expires_at"]
                self._save()
                return {
                    "ok": True,
                    "status": "PROGRESS",
                    "task_status": task.get("status"),
                    "lease_id": lease["lease_id"],
                    "fencing_token": lease["fencing_token"],
                    "lease_expires_at": iso_utc(lease["expires_at"]),
                }

            store = {
                "task_id": task_id,
                "dedup_key": dedup_key,
                "lease_id": lease["lease_id"],
                "status": status_raw,
                "result": result,
                "error": error,
                "worker_id": worker_id,
                "fencing_token": fencing,
                "attempt": attempt,
                "at": iso_utc(now),
            }
            self._state["leases"].pop(lease["lease_id"], None)
            task["lease_id"] = ""
            task["lease_expires_at"] = 0.0
            task["last_result"] = store
            if status_raw in SUCCESS_STATUSES:
                task["status"] = "done"
                self._state["completed"][dedup_key] = store
                self._save()
                return {"ok": True, "status": "DONE", "task_status": "done", "dedup_key": dedup_key, "attempt": attempt, "lease_id": lease["lease_id"], "fencing_token": fencing}
            # failure: bounded retry, then terminal failure
            next_attempt = attempt + 1
            task["attempt"] = next_attempt
            if next_attempt > self.max_attempts:
                task["status"] = "failed"
                outcome = "FAILED"
            else:
                task["status"] = "queued"
                task["available_after"] = now + (defer_seconds if defer_seconds > 0 else min(60.0, 5.0 * next_attempt))
                outcome = "RETRY_QUEUED"
            if release_flag and task["status"] == "queued":
                task["available_after"] = now
            self._save()
            return {
                "ok": True,
                "status": outcome,
                "task_status": task["status"],
                "attempt": next_attempt,
                "max_attempts": self.max_attempts,
                "defer_seconds": defer_seconds,
                "dedup_key": dedup_key,
            }

    # ------------------------------------------------------------------
    # Handoff (Pickle-1 <-> Pickle-2)
    # ------------------------------------------------------------------
    def handoff(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        task_id = _text(body.get("task_id"), "task_id", max_len=128)
        lease_id = _text(body.get("lease_id"), "lease_id", max_len=64)
        to_worker = _text(body.get("to_worker_id") or body.get("to_agent_id"), "to_worker_id", max_len=32)
        reason = _text(body.get("reason"), "reason", max_len=500)
        checkpoint = body.get("checkpoint") or body.get("handoff") or {}
        if not isinstance(checkpoint, dict):
            raise bad_request("checkpoint must be a JSON object")
        if not worker_id:
            raise bad_request("worker_id is required")
        # v0.6.4 (GPT-DEV-037): handoff 도 lease_id·fencing_token 이 필수
        if not lease_id:
            raise QueueError("LEASE_REQUIRED", "lease_id 가 필요합니다 — poll 이 발급한 lease_id 를 그대로 보내세요", 409)
        fencing_raw = body.get("fencing_token")
        if fencing_raw is None or fencing_raw == "":
            raise QueueError("FENCING_MISMATCH", "fencing_token 이 필요합니다 — poll 이 발급한 값을 그대로 보내세요", 409)
        if isinstance(fencing_raw, bool):
            raise bad_request("fencing_token must be an integer")
        try:
            fencing_in = int(fencing_raw)
        except (TypeError, ValueError) as exc:
            raise bad_request("fencing_token must be an integer") from exc
        with self._lock:
            try:
                lease, task = self._find_lease(lease_id=lease_id, task_id=task_id, worker_id=worker_id)
            except QueueError as exc:
                if exc.code == "LEASE_NOT_FOUND":
                    # 같은 lease 로 이미 인계한 경우의 재전송은 멱등 응답
                    for hid, rec in self._state["handoffs"].items():
                        if rec.get("lease_id") == lease_id and rec.get("from_worker_id") == worker_id:
                            if int(rec.get("fencing_token") or 0) != fencing_in:
                                raise QueueError("FENCING_MISMATCH", "fencing_token 이 인계된 lease 와 다릅니다", 409)
                            return {"ok": True, "status": "DUPLICATE", "duplicate": True, "handoff_id": hid,
                                    "task_id": rec.get("task_id"), "task_status": "handoff_pending", "handoff": rec}
                raise
            task_id = task["task_id"]
            self._check_fencing(lease, fencing_raw)
            now = self.clock()
            handoff_id = "ho_" + uuid.uuid4().hex[:16]
            record = {
                "handoff_id": handoff_id,
                "task_id": task_id,
                "lease_id": lease["lease_id"],
                "from_worker_id": worker_id,
                "from_agent_id": _text(body.get("agent_id"), "agent_id", max_len=32).lower(),
                "to_worker_id": to_worker,
                "reason": reason,
                "checkpoint": checkpoint,
                "attempt": _lenient_attempt(task.get("attempt")),
                "dedup_key": task.get("dedup_key", ""),
                "status": "pending",
                "created_at": iso_utc(now),
                "expires_at": now + HANDOFF_TTL_SECONDS,
                "accepted_by": "",
                "accepted_at": None,
                "fencing_token": lease.get("fencing_token"),
            }
            self._state["handoffs"][handoff_id] = record
            self._state["leases"].pop(lease["lease_id"], None)
            task["status"] = "handoff_pending"
            task["lease_id"] = ""
            task["lease_expires_at"] = 0.0
            task["checkpoint"] = {"seq": int(self._state.get("checkpoint_seq") or 0), "at": iso_utc(now), "data": checkpoint}
            self._save()
            return {
                "ok": True,
                "handoff_id": handoff_id,
                "task_id": task_id,
                "task_status": task["status"],
                "handoff": record,
            }

    def accept_handoff(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        handoff_id = _text(body.get("handoff_id"), "handoff_id", max_len=64)
        if not worker_id:
            raise bad_request("worker_id is required")
        if not handoff_id:
            raise bad_request("handoff_id is required")
        with self._lock:
            # v0.6.5 (GPT-DEV-038 / P0 #3): handoff accept 는 새 배포와 같다 — STOP 이면 즉시 거부
            if self.stop_requested():
                raise QueueError("WORKER_STOPPED", "STOP 상태에서는 handoff 를 인수할 수 없습니다", 409)
            self._reap_expired()
            now = self.clock()
            record = self._state["handoffs"].get(handoff_id)
            if record is None:
                raise QueueError("HANDOFF_NOT_FOUND", "handoff 를 찾을 수 없습니다", 404)
            if record.get("status") == "accepted":
                if record.get("accepted_by") == worker_id:
                    task = self._state["tasks"].get(record.get("task_id", ""), {})
                    lease = self._state["leases"].get(task.get("lease_id", "")) if task.get("lease_id") else None
                    if lease is not None and lease.get("worker_id") == worker_id and float(lease.get("expires_at") or 0) > now:
                        return {
                            "ok": True,
                            "status": "ALREADY_ACCEPTED",
                            "handoff_id": handoff_id,
                            "task_status": task.get("status"),
                            "lease_id": task.get("lease_id", ""),
                            "fencing_token": int(task.get("fencing_token") or 0),
                        }
                raise QueueError("HANDOFF_NOT_PENDING", "이 handoff 는 다른 작업자가 이미 인수했거나 유효한 lease 가 없습니다", 409)
            if record.get("status") != "pending":
                raise QueueError("HANDOFF_NOT_PENDING", f"handoff 상태가 pending 이 아닙니다 ({record.get('status')})", 409)
            # v0.6.5 (P0 #3): 만료된 handoff 거부 (expires_at 없는 구기록도 fail-closed 로 만료 취급)
            expires_at = record.get("expires_at")
            try:
                expires_value = float(expires_at) if expires_at is not None else 0.0
            except (TypeError, ValueError):
                expires_value = 0.0
            if expires_value <= 0 or expires_value <= now:
                raise QueueError("WORKER_HANDOFF_EXPIRED", "handoff 가 만료되었습니다 — 발신 worker 가 다시 인계해야 합니다", 409)
            if record.get("to_worker_id") and record["to_worker_id"] != worker_id:
                # v0.6.5 (P0 #3): to_worker_id 불일치 코드 통일
                raise QueueError("WORKER_TARGET_MISMATCH", "이 handoff 는 다른 작업자(to_worker_id)에게 지정되었습니다", 403)
            task = self._state["tasks"].get(record.get("task_id", ""))
            if task is None:
                raise QueueError("TASK_NOT_FOUND", "handoff 가 가리키는 task 가 없습니다", 404)
            # v0.6.5 (P0 #3): attempt 상한 초과 거부
            record_attempt = _lenient_attempt(record.get("attempt"))
            task_attempt = _lenient_attempt(task.get("attempt"))
            if max(record_attempt, task_attempt) > self.max_attempts:
                raise QueueError("WORKER_ATTEMPT_EXCEEDED", "attempt 상한을 초과해 handoff 를 인수할 수 없습니다", 409)
            # v0.6.5 (P0 #3): 종료된 TASK 는 인수 불가
            if task.get("status") in TERMINAL_TASK_STATUSES:
                raise QueueError("WORKER_TASK_TERMINAL", f"이미 종료된 task({task.get('status')})는 handoff 를 인수할 수 없습니다", 409)
            # v0.6.5 (P0 #3): 활성 lease 가 남아 있으면 인수 불가 (기존 lease 덮어쓰기 금지)
            active_lease = next(
                (lease for lease in self._state["leases"].values() if lease.get("task_id") == task.get("task_id")),
                None,
            )
            if active_lease is not None or task.get("status") != "handoff_pending":
                raise QueueError("WORKER_ACTIVE_LEASE_EXISTS", "이 task 에 활성 lease 가 남아 있거나 handoff_pending 상태가 아닙니다", 409)
            # v0.6.4: 대상 PC 제한 — target_worker_id 가 있으면 그 worker 만 인수할 수 있다
            target_worker = task.get("target_worker_id") or ""
            if target_worker and target_worker != worker_id:
                raise QueueError("WORKER_TARGET_MISMATCH", "이 작업은 다른 작업자(target_worker_id)에게 지정되었습니다", 403)
            lease = self._new_lease(task, worker_id, now, agent_id=_text(body.get("agent_id"), "agent_id", max_len=32))
            record["status"] = "accepted"
            record["accepted_by"] = worker_id
            record["accepted_at"] = iso_utc(now)
            self._save()
            return {
                "ok": True,
                "status": "ACCEPTED",
                "handoff_id": handoff_id,
                "lease_id": lease["lease_id"],
                "fencing_token": lease["fencing_token"],
                "lease_expires_at": iso_utc(lease["expires_at"]),
                "task": self._view(task),
            }

    def cancel_handoff(self, body: dict) -> dict:
        worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
        handoff_id = _text(body.get("handoff_id"), "handoff_id", max_len=64)
        if not worker_id:
            raise bad_request("worker_id is required")
        if not handoff_id:
            raise bad_request("handoff_id is required")
        with self._lock:
            record = self._state["handoffs"].get(handoff_id)
            if record is None:
                raise QueueError("HANDOFF_NOT_FOUND", "handoff 를 찾을 수 없습니다", 404)
            if record.get("status") != "pending":
                raise QueueError("HANDOFF_NOT_PENDING", f"handoff 상태가 pending 이 아닙니다 ({record.get('status')})", 409)
            # v0.6.5 (GPT-DEV-038 / P0 #3): 발신/수신 worker 또는 해당 agent 만 취소 가능 (제3자 취소 거부)
            caller_agent = _text(body.get("agent_id"), "agent_id", max_len=32).lower()
            from_agent = str(record.get("from_agent_id") or "").lower()
            to_agent = str(record.get("to_agent_id") or "").lower()
            allowed = (
                worker_id == record.get("from_worker_id")
                or (bool(record.get("to_worker_id")) and worker_id == record.get("to_worker_id"))
                or (bool(from_agent) and caller_agent == from_agent)
                or (bool(to_agent) and caller_agent == to_agent)
            )
            if not allowed:
                raise QueueError("WORKER_HANDOFF_FORBIDDEN", "이 handoff 를 취소할 권한이 없습니다 (발신/수신 worker 또는 해당 agent 만 가능)", 403)
            task = self._state["tasks"].get(record.get("task_id", ""))
            record["status"] = "cancelled"
            record["cancelled_by"] = worker_id
            record["cancelled_at"] = iso_utc(self.clock())
            if task is not None:
                task["status"] = "queued"
                task["available_after"] = self.clock()
            self._save()
            return {
                "ok": True,
                "status": "CANCELLED",
                "handoff_id": handoff_id,
                "task_status": (task or {}).get("status"),
            }

    # ------------------------------------------------------------------
    def task(self, task_id: str) -> dict:
        with self._lock:
            task = self._state["tasks"].get(_text(task_id, "task_id", max_len=128))
            if task is None:
                raise QueueError("TASK_NOT_FOUND", f"등록되지 않은 task 입니다: {task_id}", 404)
            return {"ok": True, "task": self._view(task)}


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------
class QueueHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class QueueRequestHandler(BaseHTTPRequestHandler):
    server_version = "AiLabQueue/" + SERVER_VERSION
    protocol_version = "HTTP/1.1"
    store: QueueStore
    registry: TokenRegistry

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        """Silence access logs: they would contain worker ids and URLs, never tokens."""
        return

    # ------------------------------------------------------------------
    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise bad_request("invalid Content-Length") from exc
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise QueueError("PAYLOAD_TOO_LARGE", "요청 본문이 너무 큽니다", 413)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise bad_request("요청 본문이 올바른 UTF-8 JSON 이 아닙니다") from exc
        if not isinstance(data, dict):
            raise bad_request("JSON object required")
        return data

    def _authorize(self, scope: str, worker_id: str = "", presented: str = "", agent_id: str = "") -> TokenRecord:
        """Bearer header first; a POST JSON body ``worker_token`` is also accepted (the Apps
        Script bridge cannot read request headers — same short-lived token, hash-verified).
        URL query tokens are never accepted: callers must not pass a query value here."""
        token = (presented or "").strip()
        if not token:
            header = self.headers.get("Authorization") or ""
            if header.lower().startswith("bearer "):
                token = header[7:].strip()
        if not token:
            raise AuthError(
                "TOKEN_MISSING",
                "Authorization: Bearer <token> 헤더 또는 POST JSON 본문의 worker_token 이 필요합니다 (URL 쿼리 토큰 불허)",
                401,
            )
        return self.registry.verify(token, scope, worker_id=worker_id, agent_id=agent_id)

    def _handle(self, fn: Callable[[], dict]) -> None:
        try:
            self._json(200, fn())
        except QueueError as exc:
            self._json(exc.status, exc.to_dict())
        except Exception as exc:  # noqa: BLE001 - never leak internals
            self._json(500, {"ok": False, "code": "INTERNAL_ERROR", "message": f"서버 내부 오류: {type(exc).__name__}"})

    # ------------------------------------------------------------------
    def do_GET(self):  # noqa: N802 - stdlib naming
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)

        if path in ("/health", "/ping"):
            return self._json(200, {"ok": True, "service": SERVICE, "version": SERVER_VERSION})
        if path == "/tasks":
            def run() -> dict:
                if "worker_token" in query:
                    # v1.3 (GPT-DEV-034): 토큰을 URL 쿼리로 받지 않는다 (로그·Referer 로 새는 것 방지).
                    raise AuthError(
                        "TOKEN_MISSING",
                        "URL 쿼리의 worker_token 은 허용되지 않습니다 — Authorization: Bearer 헤더 또는 POST /tasks 본문(JSON)의 worker_token 을 사용하세요",
                        401,
                    )
                worker_id = (query.get("worker_id") or [""])[0]
                if worker_id and not WORKER_ID_RE.match(worker_id):
                    raise bad_request("worker_id 형식이 올바르지 않습니다 (소문자/숫자/._- 2~32자)")
                requested_agent = (query.get("agent_id") or [""])[0]
                token = self._authorize(SCOPE_POLL, worker_id=worker_id, agent_id=requested_agent)
                limit = (query.get("limit") or ["1"])[0]
                # v0.6.4 (GPT-DEV-037): 요청 agent_id 는 검증만 하고 실제 필터는 토큰 바인딩 값을 쓴다
                return self.store.lease_tasks(worker_id, limit=limit, agent_id=token.agent_id)
            return self._handle(run)
        if path == "/status":
            def status() -> dict:
                self._authorize(SCOPE_REPORT)
                return {"ok": True, "registry": self.registry.public(), **self.store.status()}
            return self._handle(status)
        return self._json(404, {"ok": False, "code": "NOT_FOUND", "message": "없는 경로입니다"})

    def do_POST(self):  # noqa: N802 - stdlib naming
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        routes = {
            "/tasks": SCOPE_POLL,
            "/lease": SCOPE_POLL,
            "/heartbeat": SCOPE_POLL,
            "/checkpoint": SCOPE_POLL,
            "/results": SCOPE_REPORT,
            "/handoff": SCOPE_REPORT,
            "/handoff/accept": SCOPE_POLL,
            "/handoff/cancel": SCOPE_REPORT,
        }
        scope = routes.get(path)
        if scope is None:
            self._body()
            return self._json(404, {"ok": False, "code": "NOT_FOUND", "message": "없는 경로입니다"})

        def run() -> dict:
            body = self._body()
            worker_id = _text(body.get("worker_id"), "worker_id", max_len=32)
            if worker_id and not WORKER_ID_RE.match(worker_id):
                raise bad_request("worker_id 형식이 올바르지 않습니다 (소문자/숫자/._- 2~32자)")
            requested_agent = _text(body.get("agent_id"), "agent_id", max_len=32).lower()
            # v1.3: POST 본문의 worker_token 만 받는다 (쿼리 토큰은 보지 않는다).
            token = self._authorize(
                scope, worker_id=worker_id, presented=str(body.get("worker_token") or ""), agent_id=requested_agent
            )
            # v0.6.4 (GPT-DEV-037): 요청값이 아니라 토큰 바인딩 신원만 쓴다 (불일치는 위에서 403).
            effective_worker = worker_id or token.worker_id
            body["worker_id"] = effective_worker
            body["agent_id"] = token.agent_id
            if path in ("/tasks", "/lease"):
                return self.store.lease_tasks(
                    effective_worker,
                    limit=body.get("limit", 1),
                    agent_id=token.agent_id,
                )
            if path == "/heartbeat":
                return self.store.heartbeat(body)
            if path == "/checkpoint":
                return self.store.checkpoint(body)
            if path == "/results":
                return self.store.complete(body)
            if path == "/handoff":
                return self.store.handoff(body)
            if path == "/handoff/accept":
                return self.store.accept_handoff(body)
            return self.store.cancel_handoff(body)

        return self._handle(run)


def create_server(
    store: QueueStore,
    registry: TokenRegistry,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> QueueHTTPServer:
    """Bind the queue server. Only loopback hosts are accepted (no public port)."""
    if host not in LOOPBACK_HOSTS:
        raise ValueError("공개 포트 금지 — queue server 는 loopback(127.0.0.1)에만 바인딩할 수 있습니다")
    handler = type("BoundQueueHandler", (QueueRequestHandler,), {"store": store, "registry": registry})
    server = QueueHTTPServer((host, port), handler)
    server.store = store  # type: ignore[attr-defined]
    server.registry = registry  # type: ignore[attr-defined]
    return server


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def default_state_dir() -> Path:
    override = os.environ.get("AI_LAB_QUEUE_STATE_DIR")
    if override:
        return Path(expand_user(override))
    return Path.home() / ".ai-lab-queue"


def expand_user(raw: str) -> str:
    return os.path.expanduser(os.path.expandvars(raw))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI R&D Lab authenticated worker queue (loopback only)")
    parser.add_argument("--state-dir", default=str(default_state_dir()))
    parser.add_argument("--tokens-file", default="", help="token registry JSON (hashes only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 picks a free loopback port")
    parser.add_argument("--lease-seconds", type=float, default=DEFAULT_LEASE_SECONDS)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--require-fencing", action="store_true", help="(deprecated, always on) fencing_token is required for every lease route")
    parser.add_argument("--enqueue", default="", help="enqueue tasks from a JSON file and exit")
    parser.add_argument("--status", action="store_true", help="print queue status and exit")
    parser.add_argument("--stop", action="store_true", help="create the STOP flag and exit")
    parser.add_argument("--resume", action="store_true", help="remove the STOP flag and exit")
    args = parser.parse_args(argv)

    store = QueueStore(
        args.state_dir,
        lease_seconds=args.lease_seconds,
        max_attempts=args.max_attempts,
        require_fencing=args.require_fencing,
    )
    if args.stop:
        print(json.dumps(store.set_stop(True, "cli"), ensure_ascii=False))
        return 0
    if args.resume:
        print(json.dumps(store.set_stop(False, "cli"), ensure_ascii=False))
        return 0
    if args.enqueue:
        payload = json.loads(Path(expand_user(args.enqueue)).read_text(encoding="utf-8"))
        items = payload.get("tasks") if isinstance(payload, dict) else payload
        if items is None and isinstance(payload, dict):
            items = [payload]
        if not isinstance(items, list):
            print("enqueue file must be a list or {\"tasks\": [...]}", flush=True)
            return 2
        results = []
        for item in items:
            try:
                results.append(store.enqueue(item))
            except QueueError as exc:
                results.append(exc.to_dict())
        print(json.dumps({"ok": True, "results": results}, ensure_ascii=False, indent=2))
        return 0
    if args.status:
        print(json.dumps(store.status(), ensure_ascii=False, indent=2))
        return 0
    if not args.tokens_file:
        print("--tokens-file 이 필요합니다 (토큰 해시 레지스트리)", flush=True)
        return 2
    registry = TokenRegistry.from_file(expand_user(args.tokens_file))
    server = create_server(store, registry, host=args.host, port=args.port)
    host, port = server.server_address[0], server.server_address[1]
    print(json.dumps({"ok": True, "listening": f"http://{host}:{port}", "tokens": len(registry)}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
