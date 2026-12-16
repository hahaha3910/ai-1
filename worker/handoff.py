"""Checkpoint handoff between Pickle-1 and Pickle-2 workers (GPT-DEV-024).

State, lease (with fencing token), dedup ledger and checkpoints are stored in
one atomic JSON file (``<state_dir>/handoff.json``). A lease guarantees only
one owner works on a task at a time; a checkpoint carries progress, remaining
work, file references and test status so the other Pickle can resume after a
normal quota shortage or outage.

Terms compliance: each owner only ever uses its *own* independent quota. This
module never shares credentials/tokens and never bypasses rate limits or terms
of service. When both owners are unavailable the task waits and a report is
recorded instead of looping.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from lab.timeutil import iso_now

LEASE_OWNERS = ("pickle-1", "pickle-2")
HANDOFF_STATUSES = ("OFFERED", "ACCEPTED", "COMPLETED", "CANCELLED")
DEFAULT_ATTEMPT = 1


def normalize_attempt(value: Any) -> int:
    """Optional retry counter ``attempt`` shared with worker/queue.py (int >= 1, default 1)."""
    if value is None or value == "":
        return DEFAULT_ATTEMPT
    if isinstance(value, bool):
        raise HandoffError("attempt must be a positive integer")
    if isinstance(value, float) and not value.is_integer():
        raise HandoffError("attempt must be a positive integer")
    try:
        attempt = int(value)
    except (TypeError, ValueError) as exc:
        raise HandoffError("attempt must be a positive integer") from exc
    if attempt < 1:
        raise HandoffError("attempt must be >= 1")
    return attempt


class HandoffError(RuntimeError):
    """Invalid handoff/lease operation."""


class LeaseConflict(HandoffError):
    """Another active owner holds the lease (or a stale fencing token was used)."""


class CheckpointCorrupt(HandoffError):
    """A stored checkpoint failed its checksum verification."""


def _canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


class HandoffStore:
    """Thread-safe, atomic-file lease/checkpoint/handoff store."""

    def __init__(
        self,
        state_dir: str | os.PathLike,
        *,
        clock: Callable[[], float] | None = None,
        lease_ttl_seconds: float = 120.0,
    ) -> None:
        self.path = Path(state_dir) / "handoff.json"
        self.clock = clock or time.time
        self.lease_ttl_seconds = float(lease_ttl_seconds)
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "schema": 1,
            "leases": {},
            "checkpoints": {},
            "handoffs": {},
            "dedup": {},
            "events": [],
        }
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for key in ("leases", "checkpoints", "handoffs", "dedup"):
            if isinstance(data.get(key), dict):
                self._state[key] = dict(data[key])
        if isinstance(data.get("events"), list):
            self._state["events"] = list(data["events"])

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        del self._state["events"][:-500]
        payload = json.dumps(self._state, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix="handoff-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def _event(self, event_type: str, **fields: Any) -> dict[str, Any]:
        event = {"type": event_type, "at": iso_now(), **fields}
        self._state["events"].append(event)
        return event

    @staticmethod
    def _valid_owner(owner: str) -> str:
        owner = str(owner or "").strip()
        if owner not in LEASE_OWNERS:
            raise HandoffError(f"unknown owner: {owner!r} (expected one of {LEASE_OWNERS})")
        return owner

    # ------------------------------------------------------------------
    # Leases (atomic within this process; fencing token rejects stale owners)
    # ------------------------------------------------------------------
    def _active_lease_locked(self, task_id: str) -> dict[str, Any] | None:
        lease = self._state["leases"].get(task_id)
        if not isinstance(lease, dict):
            return None
        try:
            if float(lease.get("expires_at", 0)) <= self.clock():
                return None
        except (TypeError, ValueError):
            return None
        return lease

    def active_lease(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            lease = self._active_lease_locked(task_id)
            return copy.deepcopy(lease) if lease else None

    def holder(self, task_id: str) -> str | None:
        lease = self.active_lease(task_id)
        return lease["owner"] if lease else None

    def acquire(self, task_id: str, owner: str, *, ttl_seconds: float | None = None, attempt: int = DEFAULT_ATTEMPT) -> dict[str, Any]:
        owner = self._valid_owner(owner)
        if not str(task_id or "").strip():
            raise HandoffError("task_id is required")
        attempt_value = normalize_attempt(attempt)
        with self._lock:
            active = self._active_lease_locked(task_id)
            if active is not None:
                if active["owner"] == owner:
                    reused = copy.deepcopy(active)
                    reused["reused"] = True
                    return reused
                raise LeaseConflict(f"task {task_id} is already leased by {active['owner']}")
            previous = self._state["leases"].get(task_id) or {}
            token = int(previous.get("fencing_token", 0)) + 1
            now = self.clock()
            ttl = self.lease_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
            lease = {
                "task_id": task_id,
                "owner": owner,
                "fencing_token": token,
                "attempt": attempt_value,
                "acquired_at": now,
                "expires_at": now + ttl,
            }
            self._state["leases"][task_id] = lease
            self._event("LEASE_ACQUIRED", task_id=task_id, owner=owner, fencing_token=token)
            self._save()
            created = copy.deepcopy(lease)
            created["reused"] = False
            return created

    def renew(self, task_id: str, owner: str, fencing_token: int, *, ttl_seconds: float | None = None) -> dict[str, Any]:
        with self._lock:
            lease = self._active_lease_locked(task_id)
            if lease is None:
                raise HandoffError(f"no active lease for {task_id}")
            if lease["owner"] != owner or int(lease["fencing_token"]) != int(fencing_token):
                raise LeaseConflict("lease owner or fencing token mismatch")
            ttl = self.lease_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
            lease["expires_at"] = self.clock() + ttl
            self._event("LEASE_RENEWED", task_id=task_id, owner=owner, fencing_token=lease["fencing_token"])
            self._save()
            return copy.deepcopy(lease)

    def release(self, task_id: str, owner: str, fencing_token: int) -> bool:
        with self._lock:
            lease = self._state["leases"].get(task_id)
            if not lease or lease.get("owner") != owner or int(lease.get("fencing_token", 0)) != int(fencing_token):
                raise LeaseConflict("lease owner or fencing token mismatch")
            lease["expires_at"] = 0
            lease["released_at"] = self.clock()
            self._event("LEASE_RELEASED", task_id=task_id, owner=owner, fencing_token=int(fencing_token))
            self._save()
            return True

    # ------------------------------------------------------------------
    # Dedup ledger
    # ------------------------------------------------------------------
    def mark_done(self, task_id: str, owner: str, dedup_key: str, *, result_ref: str = "") -> dict[str, Any]:
        owner = self._valid_owner(owner)
        key = str(dedup_key or task_id or "").strip()
        if not key:
            raise HandoffError("dedup_key or task_id is required")
        with self._lock:
            entry = {"task_id": task_id, "owner": owner, "dedup_key": key, "result_ref": str(result_ref), "at": iso_now()}
            self._state["dedup"][key] = entry
            self._event("TASK_DONE", task_id=task_id, owner=owner, dedup_key=key)
            self._save()
            return dict(entry)

    def is_duplicate(self, task_id: str, dedup_key: str = "") -> bool:
        with self._lock:
            key = str(dedup_key or task_id or "").strip()
            if key and key in self._state["dedup"]:
                return True
            return any(entry.get("task_id") == task_id for entry in self._state["dedup"].values())

    # ------------------------------------------------------------------
    # Checkpoints
    # ------------------------------------------------------------------
    @staticmethod
    def _checkpoint_body(
        task_id: str, owner: str, progress: str, remaining: list, files: list,
        test_status: str, state: dict, dedup_key: str, fencing_token: int,
        attempt: int = DEFAULT_ATTEMPT,
    ) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "owner": owner,
            "progress": str(progress),
            "remaining": list(remaining or []),
            "files": list(files or []),
            "test_status": str(test_status),
            "state": copy.deepcopy(dict(state or {})),
            "dedup_key": str(dedup_key or ""),
            "fencing_token": int(fencing_token),
            "attempt": normalize_attempt(attempt),
        }

    def save_checkpoint(
        self,
        task_id: str,
        owner: str,
        *,
        progress: str = "",
        remaining: list | None = None,
        files: list | None = None,
        test_status: str = "unknown",
        state: dict | None = None,
        dedup_key: str = "",
        fencing_token: int | None = None,
        attempt: int | None = None,
    ) -> dict[str, Any]:
        owner = self._valid_owner(owner)
        with self._lock:
            lease = self._active_lease_locked(task_id)
            if lease is None:
                raise HandoffError(f"no active lease for {task_id} — acquire a lease before saving a checkpoint")
            if lease["owner"] != owner:
                raise LeaseConflict(f"task {task_id} is leased by {lease['owner']}, not {owner}")
            if fencing_token is not None and int(fencing_token) != int(lease["fencing_token"]):
                raise LeaseConflict("stale fencing token — lease was taken over")
            attempt_value = normalize_attempt(
                attempt if attempt is not None else lease.get("attempt", DEFAULT_ATTEMPT)
            )
            body = self._checkpoint_body(
                task_id, owner, progress, list(remaining or []), list(files or []),
                test_status, dict(state or {}), dedup_key, int(lease["fencing_token"]),
                attempt_value,
            )
            checkpoint_id = "HCK-" + uuid.uuid4().hex[:12]
            record = {
                "checkpoint_id": checkpoint_id,
                "created_at": iso_now(),
                **body,
                "sha256": _digest(body),
            }
            self._state["checkpoints"][checkpoint_id] = record
            self._event("CHECKPOINT_SAVED", task_id=task_id, checkpoint_id=checkpoint_id, owner=owner)
            self._save()
            return copy.deepcopy(record)

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._state["checkpoints"].get(checkpoint_id)
            if record is None:
                raise HandoffError(f"checkpoint not found: {checkpoint_id}")
            keys = ["task_id", "owner", "progress", "remaining", "files",
                    "test_status", "state", "dedup_key", "fencing_token"]
            if "attempt" in record:
                keys.append("attempt")
            body = {key: record.get(key) for key in keys}
            if _digest(body) != record.get("sha256"):
                raise CheckpointCorrupt(f"checkpoint checksum mismatch: {checkpoint_id}")
            result = copy.deepcopy(record)
            result["attempt"] = int(result.get("attempt", DEFAULT_ATTEMPT))
            return result

    # ------------------------------------------------------------------
    # Handoff flow
    # ------------------------------------------------------------------
    def handoff(
        self,
        task_id: str,
        from_owner: str,
        to_owner: str,
        reason: str,
        *,
        progress: str = "",
        remaining: list | None = None,
        files: list | None = None,
        test_status: str = "unknown",
        state: dict | None = None,
        dedup_key: str = "",
        attempt: int | None = None,
    ) -> dict[str, Any]:
        from_owner = self._valid_owner(from_owner)
        to_owner = self._valid_owner(to_owner)
        if from_owner == to_owner:
            raise HandoffError("handoff requires two different owners")
        with self._lock:
            lease = self._active_lease_locked(task_id)
            if lease is None:
                raise HandoffError(f"no active lease for {task_id}")
            if lease["owner"] != from_owner:
                raise LeaseConflict(f"task {task_id} is leased by {lease['owner']}, not {from_owner}")
            if self.is_duplicate(task_id, dedup_key):
                raise HandoffError(f"task {task_id} is already marked done")
            checkpoint = self.save_checkpoint(
                task_id,
                from_owner,
                progress=progress,
                remaining=remaining,
                files=files,
                test_status=test_status,
                state=state,
                dedup_key=dedup_key,
                fencing_token=lease["fencing_token"],
                attempt=attempt,
            )
            handoff_id = "HND-" + uuid.uuid4().hex[:10]
            record = {
                "handoff_id": handoff_id,
                "task_id": task_id,
                "from_owner": from_owner,
                "to_owner": to_owner,
                "checkpoint_id": checkpoint["checkpoint_id"],
                "reason": str(reason),
                "status": "OFFERED",
                "attempt": checkpoint["attempt"],
                "created_at": iso_now(),
                "accepted_at": "",
                "accepted_by": "",
                "from_fencing_token": lease["fencing_token"],
            }
            # Release the lease so the receiving owner can acquire it atomically.
            stored_lease = self._state["leases"][task_id]
            stored_lease["expires_at"] = 0
            stored_lease["released_for_handoff"] = handoff_id
            self._state["handoffs"][handoff_id] = record
            self._event(
                "HANDOFF_OFFERED",
                task_id=task_id,
                handoff_id=handoff_id,
                from_owner=from_owner,
                to_owner=to_owner,
                reason=str(reason),
            )
            self._save()
            return {"handoff": copy.deepcopy(record), "checkpoint": checkpoint}

    def get_handoff(self, handoff_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._state["handoffs"].get(handoff_id)
            if record is None:
                raise HandoffError(f"handoff not found: {handoff_id}")
            return copy.deepcopy(record)

    def accept(self, handoff_id: str, to_owner: str) -> dict[str, Any]:
        to_owner = self._valid_owner(to_owner)
        with self._lock:
            record = self._state["handoffs"].get(handoff_id)
            if record is None:
                raise HandoffError(f"handoff not found: {handoff_id}")
            if record["to_owner"] != to_owner:
                raise HandoffError("handoff is addressed to another owner")
            if record["status"] == "ACCEPTED":
                lease = self.active_lease(record["task_id"])
                return {
                    "handoff": copy.deepcopy(record),
                    "lease": lease,
                    "checkpoint": self.get_checkpoint(record["checkpoint_id"]),
                    "duplicate_accept": True,
                    "resume": self._resume_payload(record["checkpoint_id"]),
                }
            if record["status"] != "OFFERED":
                raise HandoffError(f"handoff is {record['status']}, not OFFERED")
            self.get_checkpoint(record["checkpoint_id"])  # verify before taking over
            lease = self.acquire(record["task_id"], to_owner, attempt=int(record.get("attempt", DEFAULT_ATTEMPT)))
            record["status"] = "ACCEPTED"
            record["accepted_at"] = iso_now()
            record["accepted_by"] = to_owner
            record["lease_fencing_token"] = lease["fencing_token"]
            self._event(
                "HANDOFF_ACCEPTED",
                task_id=record["task_id"],
                handoff_id=handoff_id,
                to_owner=to_owner,
                fencing_token=lease["fencing_token"],
            )
            self._save()
            return {
                "handoff": copy.deepcopy(record),
                "lease": lease,
                "checkpoint": self.get_checkpoint(record["checkpoint_id"]),
                "duplicate_accept": False,
                "resume": self._resume_payload(record["checkpoint_id"]),
            }

    def _resume_payload(self, checkpoint_id: str) -> dict[str, Any]:
        checkpoint = self.get_checkpoint(checkpoint_id)
        return {
            "checkpoint_id": checkpoint["checkpoint_id"],
            "task_id": checkpoint["task_id"],
            "progress": checkpoint["progress"],
            "remaining": checkpoint["remaining"],
            "files": checkpoint["files"],
            "test_status": checkpoint["test_status"],
            "state": checkpoint["state"],
            "attempt": checkpoint.get("attempt", DEFAULT_ATTEMPT),
        }

    def complete(self, handoff_id: str, to_owner: str, *, result_ref: str = "") -> dict[str, Any]:
        to_owner = self._valid_owner(to_owner)
        with self._lock:
            record = self._state["handoffs"].get(handoff_id)
            if record is None:
                raise HandoffError(f"handoff not found: {handoff_id}")
            if record["status"] != "ACCEPTED" or record["accepted_by"] != to_owner:
                raise HandoffError("handoff must be ACCEPTED by this owner before completing")
            lease = self._active_lease_locked(record["task_id"])
            if lease is None or lease["owner"] != to_owner:
                raise LeaseConflict("active lease is not held by the completing owner")
            self.release(record["task_id"], to_owner, lease["fencing_token"])
            checkpoint = self.get_checkpoint(record["checkpoint_id"])
            dedup_key = checkpoint.get("dedup_key") or record["task_id"]
            self.mark_done(record["task_id"], to_owner, dedup_key, result_ref=result_ref)
            record["status"] = "COMPLETED"
            record["completed_at"] = iso_now()
            record["result_ref"] = str(result_ref)
            self._event("HANDOFF_COMPLETED", task_id=record["task_id"], handoff_id=handoff_id, owner=to_owner)
            self._save()
            return copy.deepcopy(record)

    # ------------------------------------------------------------------
    # Routing: keep / hand over / both-unavailable wait + report
    # ------------------------------------------------------------------
    def report_waiting(
        self,
        task_id: str,
        *,
        owners: tuple[str, ...] | list[str] = LEASE_OWNERS,
        reason: str = "",
        attempt: int = DEFAULT_ATTEMPT,
    ) -> dict[str, Any]:
        attempt_value = normalize_attempt(attempt)
        with self._lock:
            event = self._event(
                "BOTH_UNAVAILABLE_WAITING",
                task_id=task_id,
                owners=list(owners),
                reason=str(reason),
                attempt=attempt_value,
                reported=True,
                message="피클 1·피클 2 모두 사용 불가 — 작업을 대기 상태로 두고 보고합니다",
            )
            self._save()
            return {"status": "WAITING", **copy.deepcopy(event)}

    def route(
        self,
        task_id: str,
        current_owner: str,
        *,
        available: dict[str, bool],
        reason: str = "",
        attempt: int = DEFAULT_ATTEMPT,
    ) -> dict[str, Any]:
        """Decide what to do when the current owner loses capacity."""
        current_owner = self._valid_owner(current_owner)
        attempt_value = normalize_attempt(attempt)
        other = "pickle-2" if current_owner == "pickle-1" else "pickle-1"
        if available.get(current_owner, False):
            return {"action": "KEEP", "task_id": task_id, "owner": current_owner, "attempt": attempt_value}
        if available.get(other, False):
            return {
                "action": "HANDOFF",
                "task_id": task_id,
                "from_owner": current_owner,
                "to_owner": other,
                "reason": reason,
                "attempt": attempt_value,
            }
        waiting = self.report_waiting(
            task_id, owners=[current_owner, other], reason=reason, attempt=attempt_value
        )
        return {"action": "WAIT", "task_id": task_id, **waiting}

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._state["events"][-max(1, int(limit)):])

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "leases": copy.deepcopy(self._state["leases"]),
                "handoffs": copy.deepcopy(self._state["handoffs"]),
                "checkpoints": sorted(self._state["checkpoints"].keys()),
                "dedup_count": len(self._state["dedup"]),
                "events": copy.deepcopy(self._state["events"][-20:]),
            }
