"""Integrated autonomous-operation orchestrator (GPT-DEV-043).

Standard-library only.  Instead of adopting an external agent framework
(LangGraph / CrewAI / n8n) or even APScheduler, this module composes the
modules ai-1 already owns:

* ``lab/queue_server.py`` — ``QueueStore`` gives the event queue its
  ``dedup_key`` idempotency, atomic lease, ``fencing_token`` and ACK
  (``complete``) semantics, bounded retry (``max_attempts``/``defer_seconds``),
  per-task ``checkpoint`` and the ``STOP`` flag.
* ``worker/autostart.py`` — ``stop_present()``, restart/backoff history
  (``record_restart``/``recent_restarts``) for the circuit breaker,
  ``mask_fields()`` for logs and ``DEFAULT_BACKOFF_SECONDS``.
* ``worker/backup.py`` — ``snapshot()``/``recover()`` checkpoint snapshots of
  the whole orchestrator state directory.

On top of those it adds the pieces the brief asks for:

* persistent polling loop with 429-adaptive interval and STOP fail-closed,
* ``BudgetGuard`` — 0 KRW policy (paid API blocked) + daily call cap,
* ``EventQueue`` — idempotent event ingress over ``QueueStore``,
* ``AutoAssigner`` — idle-AI detection and non-duplicate work assignment,
* ``KnowledgeIndex`` — RESEARCH/KNOWLEDGE shared index snapshot,
* per-AI adapters:
    - ``OfficialAPIScheduledAdapter`` — official connections / scheduled actions,
    - ``ManualHandoffAdapter`` — ChatGPT/Claude consumer web sessions: official
      unattended invocation is UNSUPPORTED (no official API); browser/session
      or rate-limit bypass is FORBIDDEN; instead it builds MESSAGES/TASK
      manual hand-off rows,
    - ``MiniAppStateAdapter`` — read-only JSON state snapshot contract for the
      mini-app / command center.  Actual counts only; estimated progress is
      rejected by ``validate()``.
* ``LightweightScheduler`` — an APScheduler-compatible minimal subset
  (interval jobs only) so APScheduler can be dropped in later if ever needed.

Nothing in this module opens a socket, spawns a process or calls an LLM API.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date as _Date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

try:  # POSIX advisory lock, used by the budget counter (PKL3-RP-002 K4)
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
try:  # Windows advisory lock, used by the budget counter (PKL3-RP-002 K4)
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
    _msvcrt = None

from worker import autostart as _autostart
from worker import backup as _backup

from . import alert_events as _alert_events
from . import stop_state as _stop_state
from .budget_state import (
    BUDGET_COUNTER_FIELDS,
    BUDGET_DATE_RE,
    BUDGET_HIGH_WATER_SUFFIX,
    BUDGET_STATE_REQUIRED_KEYS,
    BudgetStateError,
    as_budget_counter as _as_budget_counter,
    check_budget_state,
    high_water_name as _high_water_name,
    parse_budget_date as _parse_budget_date,
    read_high_water as _read_high_water_payload,
    restore_candidate_reason,
    validate_budget_state,
    witness_regressions as _witness_regressions,
)
from .queue_server import (
    ALLOWED_RESULT_STATUSES,
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    SUCCESS_STATUSES,
    QueueError,
    QueueStore,
    WORKER_ID_RE,
)

ORCHESTRATOR_VERSION = "0.7.6"
KST = timezone(timedelta(hours=9))
DEFAULT_WORKER_ID = "pickle-1"
DEFAULT_AGENT_ID = "pickle-1"
DEFAULT_BASE_INTERVAL = 30.0
DEFAULT_MAX_INTERVAL = 900.0
DEFAULT_DAILY_CALL_LIMIT = 200
DEFAULT_CIRCUIT_MAX_RESTARTS = 5
DEFAULT_CIRCUIT_WINDOW_SECONDS = 3600.0
DEFAULT_SNAPSHOT_EVERY_TICKS = 10
DEFAULT_BACKUP_KEEP = 5
BACKUP_DIR_NAME = "backups"
BACKOFF_SECONDS = tuple(float(v) for v in _autostart.DEFAULT_BACKOFF_SECONDS)  # (5, 15, 45)

# Engine review captured 2026-12-16 from official repositories / PyPI / docs.
# Kept in code so the snapshot and tests can cite the exact decision record.
ENGINE_REVIEW: dict[str, Any] = {
    "accessed": "2026-12-16",
    "candidates": {
        "langgraph": {
            "license": "MIT",
            "language": "Python >= 3.11",
            "pinned_version": "1.3.3 (libs/langgraph/pyproject.toml)",
            "dependencies": [
                "langchain-core>=1.4.7,<2",
                "langgraph-checkpoint>=4.3.0,<5.0.0",
                "langgraph-sdk>=0.4.16,<0.5.0",
                "langgraph-prebuilt>=1.1.3,<1.2.0",
                "pydantic>=2.7.4",
                "xxhash>=3.5.0",
            ],
            "security_notes": "large transitive dependency surface; checkpoint backends add DB drivers; LLM calls need a paid key",
            "free_scope": "library is 0 KRW; model calls are not free",
            "adopted": False,
            "reason": "heavy LangChain dependency tree for what is a local stdlib queue + schedule loop; would break the repo's zero-dependency CI",
        },
        "crewai": {
            "license": "MIT",
            "language": "Python >= 3.10,<3.14",
            "pinned_version": "1.15.52 (PyPI)",
            "dependencies": [
                "crewai-core==1.15.52",
                "openai>=2.30.0,<3",
                "instructor",
                "lancedb",
                "qdrant-client",
                "opentelemetry-*",
                "pydantic",
                "pdfplumber",
                "pyjwt",
            ],
            "security_notes": "LLM-provider API keys required (OPENAI_API_KEY / ANTHROPIC_API_KEY); large dependency tree incl. telemetry/vector DB",
            "free_scope": "library is 0 KRW; execution needs a paid LLM API key",
            "adopted": False,
            "reason": "role-playing LLM agents with paid API keys — violates the 0 KRW / paid-API-blocked rule and duplicates existing adapters",
        },
        "n8n": {
            "license": "Sustainable Use License (SUL, fair-code; NOT OSI open source); .ee. files Enterprise License",
            "runtime": "Node.js / Docker always-on server (n8n 3.0+ Docker-only, >= 4GB RAM, 2 vCPU)",
            "dependencies": ["Docker", "Node.js", "SQLite or PostgreSQL"],
            "security_notes": "always-on server with public webhooks and a credential store to administer; SUL forbids hosting it as a service or letting outsiders build workflows",
            "free_scope": "self-hosted Community Edition free for personal/internal use only; n8n Cloud is paid",
            "adopted": False,
            "reason": "non-OSI license, always-on server to run/secure, and every needed capability is already covered by stdlib queue + scheduled actions",
        },
        "apscheduler": {
            "license": "MIT",
            "language": "Python >= 3.8 (3.x) / >= 3.11 (4.x)",
            "pinned_version": "3.11.3 stable (2026-06-28); 4.0.0a6 is a pre-release (GitHub warns: do NOT use v4.0 pre-release in production)",
            "dependencies": ["anyio~=4.0", "attrs>=22.1", "tenacity>=8.0,<10.0", "tzlocal>=3.0"],
            "security_notes": "pure in-process scheduler, small dependency set; optional DB stores add drivers",
            "free_scope": "MIT, 0 KRW, fully offline",
            "adopted": False,
            "reason": "closest fit, but the interval-only subset we need is ~60 lines of stdlib; a compatible interface is provided so APScheduler 3.x can be swapped in later without adding a dependency now",
        },
    },
    "selected": "stdlib self-implementation with APScheduler-compatible lightweight interface",
    "selected_module": "lab/orchestrator.py",
    "paid_api_krw": 0,
}

# ---------------------------------------------------------------------------
# Errors and small helpers
# ---------------------------------------------------------------------------


class OrchestratorError(Exception):
    """Stable error code for orchestrator misuse."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "message": str(self)}


class BudgetError(OrchestratorError):
    """0 KRW policy or daily call cap blocked an action."""


class RateLimitedError(Exception):
    """Raised by a task handler when an upstream answered HTTP 429."""

    def __init__(self, message: str = "rate limited", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def _kst_stamp(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), KST).strftime("%Y-%m-%d %H:%M KST")


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            unlink_quietly(tmp_name)


def unlink_quietly(name: str | os.PathLike) -> None:
    try:
        os.unlink(name)
    except OSError:
        pass


def _append_jsonl(path: Path, event: str, now: float, **fields: Any) -> None:
    entry: dict[str, Any] = {
        "ts": float(now),
        "ts_iso": _iso(now),
        "event": str(event)[:80],
        "component": "lab.orchestrator",
    }
    entry.update(_autostart.mask_fields(fields))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Availability / budget guard (0 KRW, paid API blocked, daily call cap)
# ---------------------------------------------------------------------------
# PKL1-RP-P0-02 (GPT-TEST-1217-15): the counter file is only accepted when its
# schema is complete.  A bare ``{}`` or a dict with a missing / wrong-typed field
# used to be merged onto a blank state, which silently handed out a fresh daily
# cap.  Numbers are never coerced or reset to 0 — that is damage, not a fresh day.
# The schema, the witness reader and the rollback rule live in
# ``lab/budget_state.py`` (PKL1-RP-P0-04, N1): ``worker/backup.py`` restores a
# whole snapshot and must apply exactly the same rules, and it cannot import
# this module (this module already imports ``worker.backup``).  The names stay
# available here, unchanged, for every existing caller and test.
BUDGET_LOCK_SUFFIX = ".lock"
BUDGET_LOCK_TIMEOUT_SECONDS = 5.0
# Budget error codes that must halt unattended operation (fail-closed).
BUDGET_STOP_CODES = ("BUDGET_STATE_CORRUPT", "BUDGET_STATE_UNWRITABLE", "BUDGET_STATE_LOCKED")
# Non-budget state I/O that must also halt unattended operation with a STOP record
# (PKL1-RP-P0-04, N3/N4): a read-only state dir raised a bare OSError out of
# tick()/run() and left no STOP behind.
STATE_UNWRITABLE_CODE = "STATE_UNWRITABLE"


class _BudgetStateLock:
    """Cross-process advisory lock around one budget counter (``PKL3-RP-002`` K4).

    ``BudgetGuard`` re-reads the counter, decides, increments and writes inside
    this lock, so two workers sharing one ``state_dir`` cannot each spend the
    full daily cap and then overwrite each other's counter.  POSIX uses
    ``fcntl.flock`` and Windows uses ``msvcrt.locking``; both are advisory OS
    locks on a sidecar ``<counter>.lock`` file.  Acquiring is re-entrant inside
    one instance/thread (the CLI path nests ``check()`` inside ``consume()``) and
    bounded by ``BUDGET_LOCK_TIMEOUT_SECONDS`` so a stuck holder cannot hang the
    poll loop forever; a timeout becomes ``BUDGET_STATE_LOCKED``.
    """

    def __init__(self, path: Path) -> None:
        self.path = path.with_name(path.name + BUDGET_LOCK_SUFFIX)
        self._depth = 0
        self._handle: Any = None
        self._thread_lock = threading.RLock()

    @staticmethod
    def supported() -> bool:
        return _fcntl is not None or _msvcrt is not None

    def __enter__(self) -> "_BudgetStateLock":
        self._thread_lock.acquire()
        try:
            if self._depth == 0:
                self._acquire_file()
            self._depth += 1
        except BaseException:
            self._thread_lock.release()
            raise
        return self

    def __exit__(self, *_exc: Any) -> bool:
        self._depth -= 1
        try:
            if self._depth == 0:
                self._release_file()
        finally:
            self._thread_lock.release()
        return False

    def _acquire_file(self) -> None:
        if not self.supported():
            return  # no locking primitive on this platform: degrade, never fail the guard
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")
        except OSError as exc:
            raise BudgetError(
                "BUDGET_STATE_LOCKED", "예산 카운터 잠금 파일을 열지 못했습니다: " + str(exc)[:120]
            )
        deadline = time.monotonic() + BUDGET_LOCK_TIMEOUT_SECONDS
        while True:
            try:
                self._try_lock(handle)
            except OSError as exc:
                if time.monotonic() >= deadline:
                    try:
                        handle.close()
                    except OSError:
                        pass
                    raise BudgetError(
                        "BUDGET_STATE_LOCKED",
                        "예산 카운터 잠금을 " + str(BUDGET_LOCK_TIMEOUT_SECONDS) + "초 안에 얻지 못했습니다: " + str(exc)[:120],
                    )
                time.sleep(0.05)
                continue
            self._handle = handle
            return

    @staticmethod
    def _try_lock(handle: Any) -> None:
        if _fcntl is not None:
            _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            return
        if _msvcrt is not None:
            handle.seek(0)
            _msvcrt.locking(handle.fileno(), _msvcrt.LK_NBLCK, 1)

    def _release_file(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            if _fcntl is not None:
                _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
            elif _msvcrt is not None:
                handle.seek(0)
                _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass


class BudgetGuard:
    """0 KRW guard: any non-zero cost is blocked and daily calls are capped.

    The counter file is fail-closed (PKL2-RP-013 GAP-043-02): a missing file is
    a normal first run, but an unreadable/undecodable file is *not* silently
    reset to zero.  The guard first tries to roll the file back from the newest
    verified ``worker.backup`` snapshot and, when that fails, refuses every call
    with ``BUDGET_STATE_CORRUPT`` instead of handing out a fresh call budget.

    ``PKL1-RP-P0-02`` (GPT-TEST-1217-15) closes the three remaining holes:

    1. a *parseable* but wrong-shaped file (``{}``, missing keys, ``"total_calls":
       "abc"``) is schema-checked and treated as corruption, never merged onto a
       blank counter;
    2. numbers are never coerced or reset to 0, and a monotonic high-water
       witness (``<counter>.hw.json``) stops an older snapshot from rolling the
       day's count backwards;
    3. a backup candidate must pass the same schema (and the rollback check)
       before ``restore_file()`` accepts it as a recovery copy.

    ``PKL3-RP-002`` K1~K4 close the four paths that survived that work:

    * **K1** — a *missing* counter no longer skips the witness: when the witness
      records the same day, the fresh counter starts clamped to it (the deleted
      counter used to hand the whole cap back and pollute the witness upwards);
    * **K2** — a *missing* (not merely unreadable) witness no longer allows a
      backup restore: without it the rollback cannot be disproved, so the guard
      fails closed instead of restoring a previous-day snapshot and rolling over;
    * **K3** — the date must be a real calendar day (``date.fromisoformat``) and
      may not be in the future; a future date is damage, not a rollover;
    * **K4** — read → decide → increment → write runs under an OS file lock
      (``fcntl.flock`` / ``msvcrt.locking``), so two instances sharing one
      ``state_dir`` cannot both spend the full cap.

    A write that fails (read-only disk, full disk) raises
    ``BUDGET_STATE_UNWRITABLE`` instead of an uncaught ``OSError``, so ``tick()``
    can record ``STOP`` rather than ending the loop silently.

    ``PKL1-RP-P0-04`` (피클 3 `REPORT PKL3-RP-006`) closes the paths that survived
    that work, and moves the schema/witness rules into ``lab/budget_state.py`` so
    the backup restore can apply exactly the same ones:

    * **N1** — a whole-snapshot restore (``worker.backup.recover`` /
      ``scripts/backup_state.py``) no longer puts an older ``orchestrator_budget.json``
      back: a valid live counter is authoritative, and a missing/damaged one is
      restored only when the candidate passes the schema and witness rules;
    * **N2** — rolling over to a new day clamps the blank counter to that day's
      witness in both ``_reload`` and ``_roll``, so the first ``check()`` after
      midnight cannot report the whole daily cap while calls were already made;
    * **N5** — a corrupt or future-dated witness next to a *valid* counter fails
      closed instead of being ignored;
    * **N6** — ``restore_skipped`` entries carry the snapshot folder they came from;
    * **N7** — ``Orchestrator``'s exported snapshot survives a failing
      ``budget.snapshot()``.
    """

    def __init__(
        self,
        path: str | os.PathLike,
        *,
        daily_call_limit: int = DEFAULT_DAILY_CALL_LIMIT,
        max_cost_krw: float = 0.0,
        clock: Callable[[], float] | None = None,
        backup_dir: str | os.PathLike | None = None,
        alert_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if isinstance(daily_call_limit, bool) or int(daily_call_limit) < 0:
            raise ValueError("daily_call_limit must be a non-negative integer")
        if float(max_cost_krw) != 0.0:
            raise ValueError("0원 원칙: max_cost_krw 는 0 만 허용합니다")
        self.path = Path(path)
        self.clock = clock or time.time
        self.daily_call_limit = int(daily_call_limit)
        self.max_cost_krw = 0.0
        self.backup_dir = Path(backup_dir) if backup_dir is not None else None
        self.state_key = self.path.name
        # PKL1-RP-OPS-001: alerts are built as synthetic events (not sent) and
        # handed to an optional sink (the Orchestrator logs them into the outbox).
        self.alert_sink = alert_sink
        self.alerts: list[dict[str, Any]] = []
        self._alert_seen: set[str] = set()
        self._regression_seen: set[str] = set()
        self._monotonic_pending = False
        # Monotonic witness (PKL1-RP-P0-02): written next to the counter so a stale
        # snapshot cannot roll today's call count backwards.
        self.high_water_path = self.path.with_name(_high_water_name(self.path))
        self.lock = _BudgetStateLock(self.path)
        self.recovery: dict[str, Any] = {
            "status": "ok",
            "reason": None,
            "backup_snapshot_id": None,
            "kept_original": None,
            "fail_closed_at": None,
            "high_water": None,
            "high_water_clamped": None,
            "restore_skipped": [],
        }
        self._fail_closed = False
        self._rolled_over = False
        self._state = self._load()

    def _today(self, now: float) -> str:
        return datetime.fromtimestamp(float(now), timezone.utc).strftime("%Y-%m-%d")

    def _emit_alert(self, code: str, summary: str, **kwargs: Any) -> None:
        """Build one synthetic alert event (never sent) and hand it to the sink.

        PKL1-RP-OPS-001: corruption / regression / unwritable witness detection
        produces a standard ``lab.alert_events`` record.  Alerting must never
        break the guard path itself, so any failure is only recorded.
        """
        try:
            event = _alert_events.build_alert_event(
                code,
                now=self.clock(),
                summary=summary,
                source="lab.orchestrator.BudgetGuard",
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - alerting must never break the guard
            self.recovery["alert_error"] = type(exc).__name__ + ": " + str(exc)[:120]
            return
        if event["event_id"] in self._alert_seen:
            return
        self._alert_seen.add(event["event_id"])
        if len(self.alerts) >= 50:
            self.alerts = self.alerts[-49:]
        self.alerts.append(event)
        self.recovery["alert_events"] = [item["code"] for item in self.alerts[-5:]]
        sink = self.alert_sink
        if sink is not None:
            try:
                sink(event)
            except Exception as exc:  # noqa: BLE001
                self.recovery["alert_error"] = "sink: " + type(exc).__name__

    def _blank(self, date: str) -> dict[str, Any]:
        return {
            "date": date,
            "total_calls": 0,
            "calls_by_agent": {},
            "blocked_calls": 0,
            "paid_api_blocked": 0,
            "cost_krw": 0.0,
        }

    def _read_state(self) -> tuple[str, Any, str | None]:
        """Return ``(status, data, reason)`` with status ``ok|missing|corrupt``."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "missing", None, None
        except OSError as exc:
            return "corrupt", None, "OSError: " + str(exc)[:120]
        except UnicodeDecodeError as exc:
            return "corrupt", None, "UnicodeDecodeError: " + str(exc)[:120]
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            return "corrupt", None, type(exc).__name__ + ": " + str(exc)[:120]
        if not isinstance(data, dict):
            return "corrupt", None, "state is not a JSON object: " + type(data).__name__
        # PKL1-RP-P0-02: ``{}`` / missing key / wrong-typed number is damage, not a
        # fresh counter — it must not reach ``_merge`` and be merged onto a blank.
        try:
            check_budget_state(data, today=self._today(self.clock()))
        except BudgetStateError as exc:
            return "corrupt", None, "schema: " + str(exc)[:160]
        return "ok", data, None

    def _merge(self, base: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
        """Merge a *schema-valid* state onto the blank template.

        No field is coerced and nothing falls back to 0: an invalid payload raises
        ``BudgetStateError`` so the caller can fail closed instead of granting a
        fresh daily budget (PKL1-RP-P0-02).
        """
        check_budget_state(data)
        merged = dict(base)
        merged["date"] = data["date"]
        merged["total_calls"] = _as_budget_counter(data["total_calls"], "total_calls")
        merged["calls_by_agent"] = {
            str(key): _as_budget_counter(value, "calls_by_agent[" + str(key) + "]")
            for key, value in data["calls_by_agent"].items()
        }
        merged["blocked_calls"] = _as_budget_counter(data["blocked_calls"], "blocked_calls")
        merged["paid_api_blocked"] = _as_budget_counter(data["paid_api_blocked"], "paid_api_blocked")
        merged["cost_krw"] = 0.0
        return merged

    # -- monotonic witness -------------------------------------------------
    def _read_high_water(self) -> tuple[str, dict[str, Any] | None, str | None]:
        """Return ``(status, payload, reason)`` with status ``ok|missing|corrupt``."""
        return _read_high_water_payload(self.high_water_path, today=self._today(self.clock()))

    def _advance_high_water(self) -> None:
        """Record the highest usage counters seen for the current counter day.

        PKL1-RP-OPS-001: every counter is witnessed (total_calls, blocked_calls,
        paid_api_blocked and the per-agent breakdown).  A witness write failure is
        fail-closed: a counter that advanced while the witness lagged behind could
        later be rolled back below the real usage.
        """
        if self._fail_closed:
            return
        date = self._state.get("date")
        payload: dict[str, Any] = {
            "schema": 2,
            "date": date,
            "total_calls": int(self._state.get("total_calls") or 0),
            "blocked_calls": int(self._state.get("blocked_calls") or 0),
            "paid_api_blocked": int(self._state.get("paid_api_blocked") or 0),
            "calls_by_agent": {
                str(k): int(v) for k, v in (self._state.get("calls_by_agent") or {}).items()
            },
            "updated_at": _iso(self.clock()),
        }
        status, hw, _why = self._read_high_water()
        if status == "ok" and hw is not None and hw["date"] == date:
            payload["total_calls"] = max(payload["total_calls"], int(hw["total_calls"]))
            payload["blocked_calls"] = max(payload["blocked_calls"], int(hw.get("blocked_calls") or 0))
            payload["paid_api_blocked"] = max(payload["paid_api_blocked"], int(hw.get("paid_api_blocked") or 0))
            merged_agents = dict(hw.get("calls_by_agent") or {})
            for agent, value in payload["calls_by_agent"].items():
                merged_agents[agent] = max(int(value), int(merged_agents.get(agent) or 0))
            payload["calls_by_agent"] = merged_agents
        try:
            _atomic_json(self.high_water_path, payload)
        except OSError as exc:
            self.recovery["high_water"] = "write_failed: " + type(exc).__name__
            self.recovery.update(
                {
                    "status": "state_unwritable",
                    "reason": "high-water witness write failed: " + str(exc)[:160],
                    "fail_closed_at": _iso(self.clock()),
                }
            )
            self._emit_alert(
                "BUDGET_STATE_UNWRITABLE",
                "high-water witness write failed: " + type(exc).__name__,
                scope="usage ledger high-water witness",
            )
            raise BudgetError(
                "BUDGET_STATE_UNWRITABLE",
                "예산 고수위 증인을 저장하지 못했습니다 (사용량 감소 방지 불가, fail-closed): " + str(exc)[:160],
            )
        self.recovery["high_water"] = {
            "date": date,
            "total_calls": payload["total_calls"],
            "blocked_calls": payload["blocked_calls"],
            "paid_api_blocked": payload["paid_api_blocked"],
            "calls_by_agent": dict(payload["calls_by_agent"]),
            "path": str(self.high_water_path),
        }

    def _record_regression(
        self, regressions: list[dict[str, Any]], changed_fields: dict[str, dict[str, int]]
    ) -> None:
        """Record a usage regression once and raise a synthetic alert event."""
        signature = json.dumps(regressions, sort_keys=True, ensure_ascii=False) + "|" + self._today(self.clock())
        if signature in self._regression_seen:
            return
        self._regression_seen.add(signature)
        first = regressions[0] if regressions else {"field": "total_calls", "candidate": 0, "recorded": 0}
        summary = "usage regression: %s %s < recorded %s" % (
            first.get("field"), first.get("candidate"), first.get("recorded")
        )
        self._emit_alert(
            "LEDGER_REGRESSION",
            summary,
            scope="usage ledger (high-water witness)",
            auto_action_result="clamped to recorded value (monotonic non-decreasing)",
        )

    def _apply_high_water(self, merged: dict[str, Any]) -> dict[str, Any]:
        """Clamp a restored counter up to the witness so no usage can decrease.

        PKL1-RP-OPS-001: clamps every witnessed counter (total_calls,
        blocked_calls, paid_api_blocked, calls_by_agent), records the regression
        in ``recovery['monotonic']``, raises a synthetic alert event, and marks
        the clamp for persistence at the next locked write (``_roll``).
        """
        status, hw, _why = self._read_high_water()
        if status != "ok" or hw is None:
            return merged
        self.recovery["high_water"] = {
            "date": hw["date"],
            "total_calls": hw["total_calls"],
            "path": str(self.high_water_path),
        }
        if merged.get("date") != hw["date"]:
            return merged
        regressions = _witness_regressions(merged, hw)
        changed_fields: dict[str, dict[str, int]] = {}
        if int(merged.get("total_calls") or 0) < int(hw["total_calls"]):
            before = int(merged.get("total_calls") or 0)
            merged["total_calls"] = int(hw["total_calls"])
            self.recovery["high_water_clamped"] = {
                "from": before,
                "to": int(hw["total_calls"]),
                "date": hw["date"],
                "source": "high_water_witness",
            }
            changed_fields["total_calls"] = {"from": before, "to": int(hw["total_calls"])}
            self._monotonic_pending = True
        for field in ("blocked_calls", "paid_api_blocked"):
            before = int(merged.get(field) or 0)
            recorded = int(hw.get(field) or 0)
            if before < recorded:
                merged[field] = recorded
                changed_fields[field] = {"from": before, "to": recorded}
                self._monotonic_pending = True
        agents = dict(merged.get("calls_by_agent") or {})
        for agent, recorded in (hw.get("calls_by_agent") or {}).items():
            before = int(agents.get(agent) or 0)
            if before < int(recorded):
                agents[agent] = int(recorded)
                changed_fields["calls_by_agent[" + str(agent) + "]"] = {"from": before, "to": int(recorded)}
                self._monotonic_pending = True
        merged["calls_by_agent"] = agents
        if changed_fields or regressions:
            self.recovery["high_water_clamped_fields"] = changed_fields
            self.recovery["monotonic"] = {
                "status": "clamped" if changed_fields else "regression_detected",
                "regressions": regressions,
                "fields": changed_fields,
                "source": "high_water_witness",
            }
            if regressions:
                self._record_regression(regressions, changed_fields)
        return merged

    def _restore_candidate_reason(self, payload: Any) -> str | None:
        """Reject a backup candidate that is invalid *or* would roll the counter back.

        A same-day candidate below the witness is accepted here on purpose so the
        guard can clamp it up and persist the clamped value (``_apply_high_water``
        + ``_roll``); the whole-snapshot restore in ``worker/backup.py`` refuses
        such a candidate outright (``require_no_decrease=True``).
        """
        status, hw, why = self._read_high_water()
        return restore_candidate_reason(
            payload,
            today=self._today(self.clock()),
            witness_status=status,
            witness=hw,
            witness_reason=str(why or ""),
            require_no_decrease=False,
        )

    def _recover_from_backup(self, reason: str) -> dict[str, Any] | None:
        """Roll the counter file back from the newest verified snapshot, if any."""
        if self.backup_dir is None:
            return None
        # N6 (PKL1-RP-P0-04): every skipped candidate carries the snapshot folder it
        # came from, so a refused restore is traceable even when *no* candidate
        # qualifies (the rejections used to be recorded with an empty id).
        skipped: list[dict[str, Any]] = []
        try:
            result = _backup.restore_file(
                self.backup_dir,
                self.state_key,
                self.path.parent,
                now=self.clock(),
                validator=self._restore_candidate_reason,
                skipped_sink=skipped,
            )
        except (_backup.BackupError, OSError):
            result = None
        if not result:
            # No candidate qualified: keep the rejection reasons as evidence next to
            # the fail-closed status instead of an empty list.
            self.recovery["restore_skipped"] = list(skipped)
            return None
        status, data, _why = self._read_state()
        if status != "ok":
            return None
        self.recovery.update(
            {
                "status": "restored_from_backup",
                "reason": reason,
                "backup_snapshot_id": result.get("snapshot_id"),
                "kept_original": result.get("kept_original"),
                "fail_closed_at": None,
                "restore_skipped": list(result.get("skipped") or []),
            }
        )
        return data

    def _fail_closed_state(self, reason: str) -> dict[str, Any]:
        """Freeze the day's budget and keep the damaged file as evidence."""
        self._fail_closed = True
        self.recovery.update(
            {
                "status": "corrupt_fail_closed",
                "reason": reason,
                "fail_closed_at": _iso(self.clock()),
            }
        )
        self._emit_alert("BUDGET_STATE_CORRUPT", reason or "budget state corrupt", scope="usage ledger (orchestrator_budget.json)")
        return self._blank(self._today(self.clock()))

    def _load(self) -> dict[str, Any]:
        # PKL1-RP-OPS-001: the load/repair path runs under the counter lock too,
        # because a clamped counter is persisted immediately (never leave a lower
        # usage count on disk, never clobber a concurrent increment).
        with self.lock:
            return self._reload()

    def _finish_reload(self, state: dict[str, Any]) -> dict[str, Any]:
        """Persist a monotonic clamp immediately, under the counter lock."""
        if self._monotonic_pending and not self._fail_closed:
            self._state = state
            self._monotonic_pending = False
            try:
                self._save()
            except BudgetError as exc:
                return self._fail_closed_state(
                    "could not persist clamped usage counter (fail-closed): " + str(exc)[:160] + " (" + exc.code + ")"
                )
        return state

    def _reload(self) -> dict[str, Any]:
        """Read the counter from disk into a fresh in-memory state.

        Used at construction and again before every locked read-modify-write, so
        an increment written by another instance is never overwritten (K4).
        """
        today = self._today(self.clock())
        base = self._blank(today)
        status, data, reason = self._read_state()
        if status == "missing":
            # First run (or a deliberately cleared state dir): an empty counter.
            # K1 (PKL3-RP-002): a witness that records *this* day proves calls were
            # already spent today, so the fresh counter starts clamped to it instead
            # of handing the whole daily cap back.
            hw_status, _hw, hw_reason = self._read_high_water()
            if hw_status == "corrupt":
                return self._fail_closed_state(
                    "high-water witness unreadable while the counter is missing: " + str(hw_reason or "")
                )
            return self._finish_reload(self._apply_high_water(base))
        if status == "corrupt":
            restored = self._recover_from_backup(reason or "unreadable budget state")
            if restored is None:
                return self._fail_closed_state(reason or "unreadable budget state")
            data = restored
        else:
            # N5 (PKL1-RP-P0-04): a damaged or future-dated witness next to a *valid*
            # counter used to be ignored silently.  Without a trustworthy witness a
            # rollback cannot be disproved, so this is damage, not a reason to trust
            # the counter (same rule the deleted-counter path already follows).
            hw_status, _hw, hw_reason = self._read_high_water()
            if hw_status == "corrupt":
                return self._fail_closed_state(
                    "high-water witness unreadable while the counter is valid: " + str(hw_reason or "")
                )
        try:
            merged = self._merge(base, data)
        except BudgetStateError as exc:
            return self._fail_closed_state("schema: " + str(exc))
        if str(merged.get("date")) != today:
            # N2 (PKL1-RP-P0-04): a previous day's counter is rolled over *and*
            # clamped to today's witness here, so the first read after a rollover
            # never reports a full daily cap while the witness records calls today.
            # The write is deferred to ``_roll`` (construction stays read-only for
            # a plain rollover).
            rolled = self._rollover_state(today)
            self._rolled_over = True
            return rolled
        return self._finish_reload(self._apply_high_water(merged))

    def _rollover_state(self, today: str) -> dict[str, Any]:
        """Blank counter for ``today``, clamped up to the same day's witness."""
        rolled = self._apply_high_water(self._blank(today))
        if self.recovery.get("high_water_clamped"):
            self.recovery["rollover_clamped"] = dict(self.recovery["high_water_clamped"])
        return rolled

    def _sync_from_disk(self) -> None:
        """Refresh ``_state`` from disk while the counter lock is held (K4)."""
        if self._fail_closed:
            return
        self._state = self._reload()

    def _save(self) -> None:
        if self._fail_closed:
            # Never overwrite the damaged file: it is the evidence a human needs.
            return
        try:
            _atomic_json(self.path, self._state)
        except OSError as exc:
            # PKL3-RP-002 LOW #1: an unwritable counter (full or read-only disk)
            # used to escape as a bare OSError and end tick()/run() with no STOP
            # record.  It becomes a budget error the loop can act on.
            self.recovery.update(
                {
                    "status": "state_unwritable",
                    "reason": "OSError: " + str(exc)[:160],
                    "fail_closed_at": _iso(self.clock()),
                }
            )
            self._emit_alert("BUDGET_STATE_UNWRITABLE", "counter write failed: " + type(exc).__name__, scope="usage ledger (orchestrator_budget.json)")
            raise BudgetError(
                "BUDGET_STATE_UNWRITABLE",
                "예산 카운터를 저장하지 못했습니다 (상한 확인 불가, fail-closed): " + str(exc)[:160],
            )
        self._advance_high_water()

    def _roll(self, now: float) -> None:
        if self._fail_closed:
            return
        today = self._today(now)
        if self._state.get("date") != today:
            # N2: the rollover keeps today's witness count instead of starting at 0.
            self._state = self._rollover_state(today)
            self._rolled_over = False
            self._monotonic_pending = False
            self._save()
        elif self._rolled_over or self._monotonic_pending:
            # ``_reload`` rolled/clamped the in-memory counter; persist it now that
            # a write is safe (locked), instead of leaving a lower file on disk.
            self._rolled_over = False
            self._monotonic_pending = False
            self._save()

    def check(self, *, cost_krw: Any = 0, agent_id: str = "", now: float | None = None) -> dict[str, Any]:
        """Return ``{allowed, code, reason}`` without consuming a call."""
        # K4 (PKL3-RP-002): the counter is read and possibly written under the
        # shared OS lock, so two instances agree on one daily count.
        with self.lock:
            self._sync_from_disk()
            return self._check(cost_krw=cost_krw, agent_id=agent_id, now=now)

    def _check(self, *, cost_krw: Any = 0, agent_id: str = "", now: float | None = None) -> dict[str, Any]:
        moment = self.clock() if now is None else float(now)
        self._roll(moment)
        if self._fail_closed:
            return {
                "allowed": False,
                "code": "BUDGET_STATE_CORRUPT",
                "reason": "예산 상태 파일이 손상되었고 복구할 백업이 없어 호출을 차단합니다 (fail-closed): "
                + str(self.recovery.get("reason") or ""),
                "state": "fail_closed",
            }
        try:
            cost = float(cost_krw if cost_krw is not None else 0)
        except (TypeError, ValueError):
            cost = float("nan")
        if cost != cost or cost != 0.0:
            self._state["blocked_calls"] = int(self._state.get("blocked_calls") or 0) + 1
            self._state["paid_api_blocked"] = int(self._state.get("paid_api_blocked") or 0) + 1
            self._save()
            return {
                "allowed": False,
                "code": "PAID_API_BLOCKED",
                "reason": "0원 원칙: 유료 API 호출(cost_krw != 0)은 차단됩니다",
                "cost_krw": cost if cost == cost else None,
            }
        total = int(self._state.get("total_calls") or 0)
        if total >= self.daily_call_limit:
            return {
                "allowed": False,
                "code": "DAILY_CALL_LIMIT",
                "reason": f"일일 호출 상한 도달 ({total}/{self.daily_call_limit})",
                "daily_call_limit": self.daily_call_limit,
            }
        return {
            "allowed": True,
            "code": "OK",
            "remaining": self.daily_call_limit - total,
        }

    def consume(self, *, agent_id: str = "", cost_krw: Any = 0, now: float | None = None) -> dict[str, Any]:
        """Reserve one call; raises ``BudgetError`` when the guard blocks it."""
        # K4: read → check → increment → write is one critical section, so two
        # instances sharing this counter cannot each spend the full cap.
        with self.lock:
            self._sync_from_disk()
            decision = self._check(cost_krw=cost_krw, agent_id=agent_id, now=now)
            if not decision["allowed"]:
                raise BudgetError(decision["code"], decision["reason"])
            self._state["total_calls"] = int(self._state.get("total_calls") or 0) + 1
            calls = self._state.setdefault("calls_by_agent", {})
            calls[str(agent_id or "unknown")] = int(calls.get(str(agent_id or "unknown"), 0)) + 1
            self._state["cost_krw"] = 0.0
            self._save()
            return self.snapshot(now=now)

    def snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        with self.lock:
            self._sync_from_disk()
            moment = self.clock() if now is None else float(now)
            self._roll(moment)
        total = int(self._state.get("total_calls") or 0)
        return {
            "date": self._state.get("date"),
            "total_calls": total,
            "daily_call_limit": self.daily_call_limit,
            "remaining": max(0, self.daily_call_limit - total),
            "calls_by_agent": dict(self._state.get("calls_by_agent") or {}),
            "cost_krw": 0.0,
            "max_cost_krw": 0.0,
            "paid_api": "blocked",
            "blocked_calls": int(self._state.get("blocked_calls") or 0),
            "paid_api_blocked": int(self._state.get("paid_api_blocked") or 0),
            "state_recovery": dict(self.recovery),
        }


# ---------------------------------------------------------------------------
# Adaptive poll interval (429 response)
# ---------------------------------------------------------------------------
class AdaptiveInterval:
    """Poll interval that backs off on 429 and recovers on success."""

    def __init__(
        self,
        base_seconds: float = DEFAULT_BASE_INTERVAL,
        *,
        max_seconds: float = DEFAULT_MAX_INTERVAL,
        backoff_factor: float = 2.0,
        recovery_factor: float = 0.5,
    ) -> None:
        if float(base_seconds) <= 0 or float(max_seconds) < float(base_seconds):
            raise ValueError("base_seconds must be > 0 and max_seconds >= base_seconds")
        self.base = float(base_seconds)
        self.max = float(max_seconds)
        self.backoff_factor = float(backoff_factor)
        self.recovery_factor = float(recovery_factor)
        self.current = self.base
        self.rate_limit_events = 0

    def on_success(self) -> float:
        if self.current > self.base:
            self.current = max(self.base, self.current * self.recovery_factor)
        return self.current

    def on_rate_limited(self, retry_after: float | None = None) -> float:
        self.rate_limit_events += 1
        candidate = max(self.base * self.backoff_factor, self.current * self.backoff_factor)
        if retry_after is not None:
            try:
                candidate = max(candidate, float(retry_after))
            except (TypeError, ValueError):
                pass
        self.current = min(self.max, candidate)
        return self.current

    def reset(self) -> float:
        self.current = self.base
        return self.current

    def snapshot(self) -> dict[str, Any]:
        return {
            "base_seconds": self.base,
            "max_seconds": self.max,
            "current_seconds": round(self.current, 3),
            "rate_limit_events": self.rate_limit_events,
        }


# ---------------------------------------------------------------------------
# Event queue (dedup_key idempotency over QueueStore)
# ---------------------------------------------------------------------------
class EventQueue:
    """Idempotent event ingress over ``QueueStore.enqueue``."""

    def __init__(
        self,
        store: QueueStore,
        *,
        ledger_path: str | os.PathLike | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self.ledger_path = Path(ledger_path) if ledger_path is not None else None
        self.clock = clock or time.time
        self._ledger: dict[str, dict[str, Any]] = {}
        if self.ledger_path is not None and self.ledger_path.exists():
            try:
                data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                entries = data.get("entries") if isinstance(data, dict) else None
                if isinstance(entries, dict):
                    self._ledger = {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}
            except (OSError, json.JSONDecodeError):
                self._ledger = {}

    def _save(self) -> None:
        if self.ledger_path is not None:
            _atomic_json(self.ledger_path, {"version": 1, "entries": self._ledger})

    @staticmethod
    def derive_dedup_key(*, event_id: str = "", task_type: str = "", payload: Any = None) -> str:
        canonical = json.dumps(
            {"event_id": str(event_id or ""), "task_type": str(task_type or ""), "payload": payload or {}},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return "evt-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    def submit(
        self,
        *,
        task_type: str,
        payload: dict[str, Any] | None = None,
        event_id: str = "",
        dedup_key: str = "",
        agent_id: str = "",
        target_worker_id: str = "",
        attempt: Any = None,
    ) -> dict[str, Any]:
        body = dict(payload or {})
        key = str(dedup_key or "").strip() or self.derive_dedup_key(
            event_id=event_id, task_type=task_type, payload=body
        )
        task_id = str(event_id or "").strip() or ("evt-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16])
        now = self.clock()
        # Ledger-first idempotency: the same dedup_key with a different event_id
        # must not create a second pending task.
        prior_entry = self._ledger.get(key)
        if prior_entry is not None and prior_entry.get("task_id"):
            prior_id = str(prior_entry["task_id"])
            try:
                existing_task = self.store.task(prior_id).get("task")
            except QueueError:
                existing_task = None
            if existing_task is not None:
                prior_entry["submissions"] = int(prior_entry.get("submissions") or 0) + 1
                prior_entry["status"] = "DUPLICATE"
                prior_entry["last_submitted_at"] = _iso(now)
                self._save()
                return {
                    "ok": True,
                    "status": "DUPLICATE",
                    "duplicate": True,
                    "task_id": prior_id,
                    "dedup_key": key,
                    "task": existing_task,
                }
        raw: dict[str, Any] = {
            "task_id": task_id,
            "task_type": task_type,
            "payload": body,
            "dedup_key": key,
            "agent_id": agent_id,
            "target_worker_id": target_worker_id,
        }
        if attempt is not None:
            raw["attempt"] = attempt
        result = self.store.enqueue(raw)
        entry = self._ledger.setdefault(
            key,
            {"task_id": task_id, "task_type": task_type, "accepted_at": _iso(now), "submissions": 0},
        )
        entry["submissions"] = int(entry.get("submissions") or 0) + 1
        entry["status"] = "DUPLICATE" if result.get("duplicate") else "QUEUED"
        entry["last_submitted_at"] = _iso(now)
        self._save()
        out = dict(result)
        out["dedup_key"] = key
        out.setdefault("task_id", (result.get("task") or {}).get("task_id", task_id))
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "events": len(self._ledger),
            "duplicates": sum(1 for v in self._ledger.values() if v.get("status") == "DUPLICATE"),
        }


# ---------------------------------------------------------------------------
# Knowledge / learning sharing index (RESEARCH + KNOWLEDGE)
# ---------------------------------------------------------------------------
class KnowledgeIndex:
    """Shared snapshot index of RESEARCH and KNOWLEDGE rows (no invented data)."""

    SCHEMA = "knowledge-index/1"

    def __init__(self, path: str | os.PathLike | None = None, *, clock: Callable[[], float] | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self.clock = clock or time.time
        self._snapshot: dict[str, Any] | None = None

    @staticmethod
    def _tags(row: dict[str, Any]) -> list[str]:
        raw = row.get("tags")
        if raw is None:
            raw = row.get("keywords")
        if raw is None:
            raw = row.get("topic")
        if raw is None:
            raw = ""
        if isinstance(raw, (list, tuple, set)):
            parts = [str(x) for x in raw]
        else:
            parts = re.split(r"[,;/|\n]+", str(raw))
        out: list[str] = []
        for part in parts:
            tag = part.strip().lower()
            if tag and tag not in out:
                out.append(tag)
        return out

    def build_snapshot(
        self,
        research_rows: Iterable[dict[str, Any]] | None = None,
        knowledge_rows: Iterable[dict[str, Any]] | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        moment = self.clock() if now is None else float(now)
        research_entries: list[dict[str, Any]] = []
        for row in research_rows or []:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("research_id") or row.get("id") or "").strip()
            if not rid:
                continue
            title = row.get("title") or row.get("topic") or row.get("question") or row.get("summary") or ""
            research_entries.append(
                {"id": rid, "kind": "RESEARCH", "title": str(title)[:200], "tags": self._tags(row)}
            )
        knowledge_entries: list[dict[str, Any]] = []
        for row in knowledge_rows or []:
            if not isinstance(row, dict):
                continue
            kid = str(row.get("knowledge_id") or row.get("id") or "").strip()
            rule = (
                row.get("rule_or_finding")
                or row.get("rule")
                or row.get("finding")
                or row.get("content")
                or row.get("summary")
                or ""
            )
            rule = str(rule).strip()
            if not kid and not rule:
                continue
            if not kid:
                kid = "K-" + hashlib.sha256(rule.encode("utf-8")).hexdigest()[:10]
            knowledge_entries.append(
                {"id": kid, "kind": "KNOWLEDGE", "title": rule[:200], "tags": self._tags(row)}
            )
        entries = research_entries + knowledge_entries
        tag_index: dict[str, list[str]] = {}
        for entry in entries:
            for tag in entry["tags"]:
                tag_index.setdefault(tag, []).append(entry["id"])
        snapshot = {
            "schema": self.SCHEMA,
            "built_at": _iso(moment),
            "counts": {
                "research": len(research_entries),
                "knowledge": len(knowledge_entries),
                "total": len(entries),
            },
            "tag_index": tag_index,
            "entries": entries,
        }
        self._snapshot = snapshot
        if self.path is not None:
            _atomic_json(self.path, snapshot)
        return snapshot

    def load(self) -> dict[str, Any] | None:
        if self.path is None or not self.path.exists():
            return self._snapshot
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if isinstance(data, dict):
            self._snapshot = data
            return data
        return None

    def search(self, query: str = "", *, tags: Iterable[str] = (), kind: str | None = None) -> list[str]:
        snapshot = self._snapshot or self.load() or {"entries": []}
        q = str(query or "").strip().lower()
        wanted = {str(t).strip().lower() for t in tags if str(t).strip()}
        found: list[str] = []
        for entry in snapshot.get("entries") or []:
            if kind and str(entry.get("kind", "")).upper() != str(kind).upper():
                continue
            entry_tags = set(entry.get("tags") or [])
            if wanted and not wanted.issubset(entry_tags):
                continue
            haystack = " ".join([str(entry.get("id", "")), str(entry.get("title", "")), " ".join(entry_tags)]).lower()
            if q and q not in haystack:
                continue
            found.append(str(entry.get("id")))
        return found

    def summary(self) -> dict[str, Any]:
        snapshot = self._snapshot or self.load()
        if not snapshot:
            return {"schema": self.SCHEMA, "built_at": None, "counts": {"research": 0, "knowledge": 0, "total": 0}}
        return {
            "schema": self.SCHEMA,
            "built_at": snapshot.get("built_at"),
            "counts": dict(snapshot.get("counts") or {}),
        }


# ---------------------------------------------------------------------------
# Independent work auto-assignment
# ---------------------------------------------------------------------------
ADAPTER_OFFICIAL = "official_api"
ADAPTER_MANUAL = "manual_handoff"
ADAPTER_UNREACHABLE = "unreachable"

_OFFICIAL_ALIASES = {"official_api", "official_api_scheduled", "official", "scheduled", "pickle", "drive", "github", "sheet_native", "clone_bridge", "apps_script_bridge"}
_MANUAL_ALIASES = {"manual_handoff", "manual", "consumer_web", "chatgpt", "claude", "web_session"}


def normalize_adapter_kind(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in _OFFICIAL_ALIASES:
        return ADAPTER_OFFICIAL
    if text in _MANUAL_ALIASES:
        return ADAPTER_MANUAL
    return ADAPTER_UNREACHABLE


@dataclass
class AgentSpec:
    agent_id: str
    adapter: str = ADAPTER_OFFICIAL
    connected: bool = True
    idle: bool = True
    skills: tuple[str, ...] = ()
    note: str = ""

    @classmethod
    def from_any(cls, data: "AgentSpec | dict[str, Any]") -> "AgentSpec":
        if isinstance(data, cls):
            raw = data
        elif isinstance(data, dict):
            raw = cls(
                agent_id=str(data.get("agent_id") or data.get("id") or "").strip(),
                adapter=normalize_adapter_kind(data.get("adapter") or data.get("adapter_type") or data.get("adapter_kind")),
                connected=bool(data.get("connected", data.get("is_connected", True))),
                idle=bool(data.get("idle", True)),
                skills=tuple(str(s).strip().lower() for s in (data.get("skills") or data.get("capabilities") or ()) if str(s).strip()),
                note=str(data.get("note") or ""),
            )
        else:
            raise TypeError("agent must be AgentSpec or dict")
        skills = raw.skills
        if isinstance(skills, str):
            skills = tuple(part.strip().lower() for part in re.split(r"[,;/|\s]+", skills) if part.strip())
        else:
            skills = tuple(str(s).strip().lower() for s in skills if str(s).strip())
        return cls(
            agent_id=str(raw.agent_id or "").strip(),
            adapter=normalize_adapter_kind(raw.adapter),
            connected=bool(raw.connected),
            idle=bool(raw.idle),
            skills=skills,
            note=str(raw.note or ""),
        )


class AutoAssigner:
    """Detect idle capable agents and assign distinct work items without duplicates."""

    def __init__(self, ledger_path: str | os.PathLike | None = None, *, clock: Callable[[], float] | None = None) -> None:
        self.ledger_path = Path(ledger_path) if ledger_path is not None else None
        self.clock = clock or time.time
        self._assigned: dict[str, dict[str, Any]] = {}
        if self.ledger_path is not None and self.ledger_path.exists():
            try:
                data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                entries = data.get("assigned") if isinstance(data, dict) else None
                if isinstance(entries, dict):
                    self._assigned = {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}
            except (OSError, json.JSONDecodeError):
                self._assigned = {}

    def _save(self) -> None:
        if self.ledger_path is not None:
            _atomic_json(self.ledger_path, {"version": 1, "assigned": self._assigned})

    def assigned(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._assigned)

    def release(self, work_id: str) -> bool:
        existed = self._assigned.pop(str(work_id), None) is not None
        if existed:
            self._save()
        return existed

    def assign(
        self,
        items: Iterable[dict[str, Any]] | None,
        agents: Iterable[AgentSpec | dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        specs = [AgentSpec.from_any(a) for a in (agents or [])]
        specs = [s for s in specs if s.agent_id]
        now = self.clock()
        loads: dict[str, int] = {s.agent_id: 0 for s in specs}
        busy: set[str] = {s.agent_id for s in specs if (not s.connected) or (not s.idle)}
        results: list[dict[str, Any]] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            work_id = str(item.get("work_id") or item.get("id") or "").strip()
            if not work_id:
                continue
            if work_id in self._assigned:
                prior = self._assigned[work_id]
                results.append(
                    {
                        "work_id": work_id,
                        "status": "DUPLICATE",
                        "assigned_to": prior.get("agent_id", ""),
                        "mode": prior.get("mode", ""),
                        "reason": "already_assigned",
                    }
                )
                continue
            needed = {str(s).strip().lower() for s in (item.get("required_skills") or item.get("skills") or ()) if str(s).strip()}

            def matches(spec: AgentSpec) -> bool:
                return (not needed) or needed.issubset(set(spec.skills))

            auto_candidates = [
                s for s in specs
                if s.adapter == ADAPTER_OFFICIAL and s.connected and s.agent_id not in busy and matches(s)
            ]
            manual_candidates = [
                s for s in specs
                if s.adapter == ADAPTER_MANUAL and s.connected and matches(s)
            ]
            if auto_candidates:
                pick = min(auto_candidates, key=lambda s: (loads.get(s.agent_id, 0), s.agent_id))
                loads[pick.agent_id] = loads.get(pick.agent_id, 0) + 1
                busy.add(pick.agent_id)  # one item per idle detection
                record = {
                    "work_id": work_id,
                    "status": "ASSIGNED",
                    "assigned_to": pick.agent_id,
                    "mode": ADAPTER_OFFICIAL,
                    "at": _iso(now),
                }
            elif manual_candidates:
                pick = min(manual_candidates, key=lambda s: (loads.get(s.agent_id, 0), s.agent_id))
                loads[pick.agent_id] = loads.get(pick.agent_id, 0) + 1
                record = {
                    "work_id": work_id,
                    "status": "MANUAL_QUEUED",
                    "assigned_to": pick.agent_id,
                    "mode": ADAPTER_MANUAL,
                    "at": _iso(now),
                }
            else:
                connected_any = any(s.connected for s in specs)
                reason = "all_capable_agents_busy" if connected_any else "no_connected_agent"
                results.append({"work_id": work_id, "status": "UNASSIGNED", "assigned_to": "", "mode": "", "reason": reason})
                continue
            self._assigned[work_id] = {"agent_id": record["assigned_to"], "mode": record["mode"], "status": record["status"], "at": record["at"]}
            results.append(record)
        self._save()
        return results


# ---------------------------------------------------------------------------
# AI-specific adapters
# ---------------------------------------------------------------------------
class OfficialAPIScheduledAdapter:
    """Official connections and scheduled actions (Pickle / Drive / GitHub / bridge)."""

    adapter_type = "official_api_scheduled"
    AUTOMATIC_CALL_SUPPORTED = True
    CHANNELS = {
        "pickle": "Pickle official app (scheduled action + sheet-native polling)",
        "google_drive": "Google Drive/Sheets official connection (gog: read/append)",
        "github": "GitHub official connection (git/gh, Actions)",
        "apps_script_bridge": "Apps Script lab bridge (official whitelisted POST /exec)",
        "clone_bridge": "Pickle clone bridge (tell_clone)",
    }

    def __init__(
        self,
        queue: EventQueue | None = None,
        *,
        schedule_path: str | os.PathLike | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.queue = queue
        self.schedule_path = Path(schedule_path) if schedule_path is not None else None
        self.clock = clock or time.time
        self._schedules: list[dict[str, Any]] = []
        if self.schedule_path is not None and self.schedule_path.exists():
            try:
                data = json.loads(self.schedule_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._schedules = [item for item in data if isinstance(item, dict)]
            except (OSError, json.JSONDecodeError):
                self._schedules = []

    def describe(self) -> dict[str, Any]:
        return {
            "adapter_type": self.adapter_type,
            "automatic_call_supported": self.AUTOMATIC_CALL_SUPPORTED,
            "channels": sorted(self.CHANNELS),
            "delivery": "official connection / scheduled action / queue event",
            "cost_krw": 0,
            "note": "official connections and scheduled actions only; never a consumer web session",
        }

    def _save_schedules(self) -> None:
        if self.schedule_path is not None:
            _atomic_json(self.schedule_path, self._schedules)

    def dispatch(
        self,
        envelope: dict[str, Any] | None,
        *,
        agent_id: str = "",
        channel: str = "pickle",
    ) -> dict[str, Any]:
        env = dict(envelope or {})
        try:
            cost = float(env.get("cost_krw", 0) or 0)
        except (TypeError, ValueError):
            cost = float("nan")
        if cost != cost or cost != 0.0:
            return {"ok": False, "status": "blocked", "code": "PAID_API_BLOCKED", "cost_krw": env.get("cost_krw")}
        channel_name = str(channel or "").strip().lower()
        if channel_name not in self.CHANNELS:
            return {
                "ok": False,
                "status": "unreachable",
                "code": "UNSUPPORTED_CHANNEL",
                "channel": channel_name,
                "supported": sorted(self.CHANNELS),
            }
        task_type = str(env.get("task_type") or env.get("msg_type") or "general").strip() or "general"
        payload = env.get("payload") if isinstance(env.get("payload"), dict) else {"envelope": env}
        if self.queue is not None:
            result = self.queue.submit(
                task_type=task_type,
                payload=payload,
                event_id=str(env.get("event_id") or env.get("task_id") or ""),
                dedup_key=str(env.get("dedup_key") or ""),
                agent_id=agent_id,
            )
            duplicate = bool(result.get("duplicate"))
            return {
                "ok": True,
                "status": "duplicate" if duplicate else "queued",
                "duplicate": duplicate,
                "delivery": "official_api_scheduled",
                "channel": channel_name,
                "task_id": result.get("task_id", ""),
                "dedup_key": result.get("dedup_key", ""),
            }
        # Schedule mode: record an official scheduled alternative (nothing executes here).
        canonical = json.dumps(
            {"channel": channel_name, "agent_id": agent_id, "task_type": task_type, "payload": payload},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        schedule_id = "sch-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        for existing in self._schedules:
            if existing.get("schedule_id") == schedule_id:
                return {
                    "ok": True,
                    "status": "duplicate",
                    "duplicate": True,
                    "delivery": "official_api_scheduled",
                    "channel": channel_name,
                    "schedule": existing,
                }
        record = {
            "schedule_id": schedule_id,
            "channel": channel_name,
            "agent_id": agent_id,
            "task_type": task_type,
            "created_at": _iso(self.clock()),
            "status": "SCHEDULED_PENDING_EXECUTION",
            "executed": False,
            "cost_krw": 0,
        }
        self._schedules.append(record)
        self._save_schedules()
        return {
            "ok": True,
            "status": "scheduled",
            "duplicate": False,
            "delivery": "official_api_scheduled",
            "channel": channel_name,
            "schedule": record,
        }


class ManualHandoffAdapter:
    """ChatGPT / Claude consumer web sessions — manual hand-off queue only.

    There is no official API to invoke a consumer ChatGPT or Claude web
    session unattended, so automatic invocation is explicitly UNSUPPORTED.
    Reaching those sessions through browser automation, reused session
    cookies, or any rate-limit/quota bypass is FORBIDDEN.  Instead this
    adapter builds MESSAGES and TASK row templates for a human (or the AI's
    own official scheduled polling) to pick up.
    """

    adapter_type = "manual_handoff"
    AUTOMATIC_CALL_SUPPORTED = False
    BYPASS_FORBIDDEN = True
    CONSUMER_WEB_TARGETS = ("chatgpt", "claude")
    TARGET_NAMES = {"chatgpt": "ChatGPT", "claude": "Claude"}
    FORBIDDEN_ENVELOPE_KEYS = {
        "browser_automation",
        "browser_bypass",
        "browser_cookie",
        "cookie",
        "cookies",
        "session_cookie",
        "session_token",
        "rate_limit_bypass",
        "limit_bypass",
        "quota_bypass",
        "stealth",
        "playwright",
        "selenium",
        "puppeteer",
        "headless_browser",
    }

    def __init__(self, queue_path: str | os.PathLike | None = None, *, clock: Callable[[], float] | None = None) -> None:
        self.queue_path = Path(queue_path) if queue_path is not None else None
        self.clock = clock or time.time
        self._entries: list[dict[str, Any]] = []
        if self.queue_path is not None and self.queue_path.exists():
            try:
                data = json.loads(self.queue_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("entries"), list):
                    self._entries = [item for item in data["entries"] if isinstance(item, dict)]
                elif isinstance(data, list):
                    self._entries = [item for item in data if isinstance(item, dict)]
            except (OSError, json.JSONDecodeError):
                self._entries = []

    def _save(self) -> None:
        if self.queue_path is not None:
            _atomic_json(self.queue_path, {"version": 1, "entries": self._entries})

    def capability(self, target: str = "") -> dict[str, Any]:
        name = str(target or "").strip().lower()
        return {
            "target": name or None,
            "adapter_type": self.adapter_type,
            "automatic_call_supported": False,
            "code": "CONSUMER_SESSION_AUTO_UNSUPPORTED",
            "reason": "ChatGPT/Claude consumer web sessions have no official unattended invocation API — automatic call is unsupported (not guessed)",
            "bypass_policy": "forbidden — browser automation, session reuse and rate-limit/quota bypass are not used",
            "consumer_web_targets": list(self.CONSUMER_WEB_TARGETS),
            "alternatives": [
                "MESSAGES manual handoff row",
                "TASK manual assignment row",
                "official scheduled action where the AI itself polls the shared sheet",
            ],
            "cost_krw": 0,
        }

    def describe(self) -> dict[str, Any]:
        return {
            "adapter_type": self.adapter_type,
            "automatic_call_supported": False,
            "bypass_policy": "forbidden",
            "targets": list(self.CONSUMER_WEB_TARGETS),
            "pending": self.pending_count(),
            "cost_krw": 0,
            "note": "manual MESSAGES/TASK hand-off queue; no browser/session automation",
        }

    @classmethod
    def _forbidden_keys(cls, value: Any, prefix: str = "") -> list[str]:
        found: list[str] = []
        if isinstance(value, dict):
            for key, sub in value.items():
                name = str(key)
                lowered = name.strip().lower()
                path = f"{prefix}.{name}" if prefix else name
                if lowered in cls.FORBIDDEN_ENVELOPE_KEYS or any(
                    token in lowered for token in ("bypass", "cookie", "session_token", "browser_auto")
                ):
                    found.append(path)
                found.extend(cls._forbidden_keys(sub, path))
        elif isinstance(value, (list, tuple)):
            for index, sub in enumerate(value):
                found.extend(cls._forbidden_keys(sub, f"{prefix}[{index}]"))
        return found

    def dispatch(
        self,
        envelope: dict[str, Any] | None,
        *,
        target: str = "chatgpt",
        require_auto: bool = False,
        from_ai: str = "pickle-1",
        research_id: str = "",
        priority: str = "MEDIUM",
    ) -> dict[str, Any]:
        env = dict(envelope or {})
        forbidden = self._forbidden_keys(env)
        if forbidden:
            return {
                "ok": False,
                "status": "forbidden",
                "code": "BYPASS_FORBIDDEN",
                "keys": forbidden,
                "message": "브라우저 우회·세션 재사용·한도 우회 요청은 금지됩니다",
            }
        target_name = str(target or "").strip().lower()
        if require_auto:
            return {
                "ok": False,
                "status": "unsupported",
                "code": "CONSUMER_SESSION_AUTO_UNSUPPORTED",
                "target": target_name,
                "message": "ChatGPT/Claude 소비자 웹 세션은 공식 자동 호출 미지원입니다 — 수동/공식 예약 대안 큐를 사용하세요",
                "alternatives": ["MANUAL_HANDOFF_QUEUE", "MESSAGES row", "TASK row"],
            }
        try:
            cost = float(env.get("cost_krw", 0) or 0)
        except (TypeError, ValueError):
            cost = float("nan")
        if cost != cost or cost != 0.0:
            return {"ok": False, "status": "blocked", "code": "PAID_API_BLOCKED", "cost_krw": env.get("cost_krw")}
        now = self.clock()
        created_at = _kst_stamp(now)
        task_type = str(env.get("task_type") or "MANUAL_HANDOFF").strip() or "MANUAL_HANDOFF"
        payload = env.get("payload") if isinstance(env.get("payload"), dict) else {}
        instruction = str(
            env.get("instruction") or env.get("content") or payload.get("instruction") or env.get("title") or ""
        ).strip()
        if not instruction:
            instruction = json.dumps(payload or env, ensure_ascii=False, sort_keys=True)[:500]
        digest = hashlib.sha256(
            json.dumps(
                {"target": target_name, "task_type": task_type, "instruction": instruction, "research_id": research_id},
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        entry_id = "man-" + digest[:12]
        for existing in self._entries:
            if existing.get("id") == entry_id:
                return {
                    "ok": True,
                    "status": "duplicate",
                    "duplicate": True,
                    "code": "MANUAL_HANDOFF_DUPLICATE",
                    "delivery": "manual_handoff",
                    "target": target_name,
                    "entry": existing,
                    "messages_row": existing.get("messages_row"),
                    "task_row": existing.get("task_row"),
                }
        display = self.TARGET_NAMES.get(target_name, target_name or "manual-target")
        msg_id = "MSG-MAN-" + digest[:10].upper()
        task_id = "TASK-MAN-" + digest[:10].upper()
        msg_row = [
            msg_id,
            created_at,
            str(from_ai or "pickle-1"),
            display,
            str(research_id or ""),
            "MANUAL_HANDOFF",
            instruction[:1000],
            "0",
            "man-" + digest[:24],
        ]
        task_row = [
            task_id,
            created_at,
            str(from_ai or "pickle-1"),
            display,
            str(research_id or ""),
            task_type,
            instruction[:1000],
            str(priority or "MEDIUM"),
            "OPEN",
            "",
        ]
        entry = {
            "id": entry_id,
            "target": target_name,
            "created_at": created_at,
            "created_epoch": float(now),
            "status": "MANUAL_QUEUED",
            "executed": False,
            "reason": "consumer web session: automatic invocation unsupported; queued for manual/official-scheduled handoff",
            "messages_row": msg_row,
            "task_row": task_row,
            "cost_krw": 0,
        }
        self._entries.append(entry)
        self._save()
        return {
            "ok": True,
            "status": "queued_manual",
            "duplicate": False,
            "code": "MANUAL_HANDOFF_QUEUED",
            "delivery": "manual_handoff",
            "target": target_name,
            "entry": entry,
            "messages_row": msg_row,
            "task_row": task_row,
            "automatic_call_supported": False,
        }

    def pending(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._entries if item.get("status") == "MANUAL_QUEUED"]

    def pending_count(self) -> int:
        return len(self.pending())


class MiniAppStateAdapter:
    """Read-only JSON state snapshot for the mini-app / command center."""

    SCHEMA = "orchestrator-state/1"
    FILE_NAME = "orchestrator_state.json"
    REQUIRED_KEYS = ("schema", "read_only", "generated_at", "stop", "queue", "budget", "poll", "adapters")
    FORBIDDEN_KEY_RE = re.compile(
        r"(^|[_\-\s])(estimat\w*|project\w*|predict\w*|eta|guess\w*)", re.IGNORECASE
    )

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)

    @classmethod
    def build(
        cls,
        *,
        generated_at: str,
        stop: bool,
        queue: dict[str, Any],
        budget: dict[str, Any],
        poll: dict[str, Any],
        adapters: dict[str, Any],
        knowledge: dict[str, Any] | None = None,
        manual_queue: dict[str, Any] | None = None,
        assignments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "schema": cls.SCHEMA,
            "read_only": True,
            "generated_at": str(generated_at),
            "orchestrator_version": ORCHESTRATOR_VERSION,
            "stop": bool(stop),
            "queue": dict(queue or {}),
            "budget": dict(budget or {}),
            "poll": dict(poll or {}),
            "adapters": dict(adapters or {}),
            "knowledge_index": dict(knowledge or {}),
            "manual_queue": dict(manual_queue or {}),
            "assignments": dict(assignments or {}),
            "progress_rule": "actual measured counts only; estimated progress/ETA fields are forbidden",
        }

    @classmethod
    def _scan_forbidden(cls, value: Any, prefix: str = "") -> list[str]:
        found: list[str] = []
        if isinstance(value, dict):
            for key, sub in value.items():
                name = str(key)
                path = f"{prefix}.{name}" if prefix else name
                if cls.FORBIDDEN_KEY_RE.search(name):
                    found.append(path)
                found.extend(cls._scan_forbidden(sub, path))
        elif isinstance(value, (list, tuple)):
            for index, sub in enumerate(value):
                found.extend(cls._scan_forbidden(sub, f"{prefix}[{index}]"))
        return found

    @classmethod
    def validate(cls, doc: dict[str, Any]) -> None:
        if not isinstance(doc, dict):
            raise ValueError("snapshot must be a JSON object")
        if doc.get("schema") != cls.SCHEMA:
            raise ValueError(f"schema must be {cls.SCHEMA}")
        if doc.get("read_only") is not True:
            raise ValueError("snapshot must declare read_only=true")
        missing = [key for key in cls.REQUIRED_KEYS if key not in doc]
        if missing:
            raise ValueError("snapshot missing required keys: " + ", ".join(missing))
        forbidden = cls._scan_forbidden(doc)
        if forbidden:
            raise ValueError("estimated/projected progress fields are forbidden: " + ", ".join(forbidden))

    def export(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        self.validate(snapshot)
        _atomic_json(self.path, snapshot)
        return {
            "ok": True,
            "path": str(self.path),
            "schema": self.SCHEMA,
            "generated_at": snapshot.get("generated_at"),
            "bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def read(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    @classmethod
    def read_contract(cls) -> dict[str, Any]:
        return {
            "schema": cls.SCHEMA,
            "file": cls.FILE_NAME,
            "read_only": True,
            "producer": "lab.orchestrator.Orchestrator",
            "consumers": ["mini-app AI 관제센터 (GPT-DEV-042)", "command center"],
            "required_keys": list(cls.REQUIRED_KEYS),
            "fields": {
                "stop": "bool — STOP flag state at generation time",
                "queue": "actual QueueStore counts (tasks, counts, leases, handoffs_pending)",
                "budget": "actual BudgetGuard snapshot (0 KRW, daily call cap)",
                "poll": "last poll outcome and current adaptive interval",
                "adapters": "adapter capability descriptions",
                "knowledge_index": "counts/built_at of RESEARCH+KNOWLEDGE index snapshot",
                "manual_queue": "pending manual hand-off entries",
            },
            "rules": [
                "actual measured counts only",
                "estimated progress / ETA / projected fields are forbidden and rejected by validate()",
                "snapshot is replaced atomically on every poll; readers never write it",
            ],
            "forbidden_key_pattern": cls.FORBIDDEN_KEY_RE.pattern,
        }


# ---------------------------------------------------------------------------
# APScheduler-compatible lightweight scheduler (interval subset, stdlib)
# ---------------------------------------------------------------------------
class LightweightScheduler:
    """Minimal APScheduler-compatible subset: interval jobs, single thread."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self.clock = clock or time.time
        self._jobs: dict[str, dict[str, Any]] = {}

    def add_job(
        self,
        func: Callable[..., Any],
        trigger: str = "interval",
        *,
        seconds: float = 60.0,
        id: str | None = None,
        kwargs: dict[str, Any] | None = None,
        next_run_time: float | None = None,
        replace_existing: bool = True,
    ) -> str:
        if str(trigger) != "interval":
            raise ValueError("LightweightScheduler supports only the interval trigger")
        interval = float(seconds)
        if interval <= 0:
            raise ValueError("seconds must be > 0")
        job_id = str(id or f"job-{len(self._jobs) + 1}")
        if job_id in self._jobs and not replace_existing:
            raise ValueError(f"job already exists: {job_id}")
        now = self.clock()
        first = float(next_run_time) if next_run_time is not None else now + interval
        self._jobs[job_id] = {
            "id": job_id,
            "func": func,
            "trigger": "interval",
            "seconds": interval,
            "kwargs": dict(kwargs or {}),
            "next_run_time": first,
            "runs": 0,
        }
        return job_id

    def remove_job(self, job_id: str) -> None:
        if job_id not in self._jobs:
            raise KeyError(job_id)
        self._jobs.pop(job_id)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        return {key: copy.deepcopy(job[key]) for key in ("id", "trigger", "seconds", "next_run_time", "runs")}

    def get_jobs(self) -> list[dict[str, Any]]:
        return [
            {key: copy.deepcopy(job[key]) for key in ("id", "trigger", "seconds", "next_run_time", "runs")}
            for job in self._jobs.values()
        ]

    def run_pending(self, now: float | None = None) -> list[dict[str, Any]]:
        moment = self.clock() if now is None else float(now)
        ran: list[dict[str, Any]] = []
        for job in list(self._jobs.values()):
            if float(job["next_run_time"]) > moment:
                continue
            try:
                outcome = job["func"](**job["kwargs"])
            except Exception as exc:  # noqa: BLE001 - a job error must not stop the scheduler
                outcome = {"error": type(exc).__name__}
            job["runs"] = int(job["runs"]) + 1
            while float(job["next_run_time"]) <= moment:
                job["next_run_time"] = float(job["next_run_time"]) + float(job["seconds"])
            ran.append(
                {
                    "job_id": job["id"],
                    "at": _iso(moment),
                    "outcome": outcome if isinstance(outcome, dict) else {"result": str(outcome)},
                }
            )
        return ran

    def shutdown(self) -> None:
        self._jobs.clear()


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
class Orchestrator:
    """Integrated autonomous-operation orchestrator over ai-1's own modules.

    ``PKL1-RP-P0-04`` N3/N4: on a read-only or full ``state_dir`` the loop used to
    end with a bare ``PermissionError``/``OSError`` from ``QueueStore`` saves or the
    mini-app snapshot export, and the ``STOP`` write failed silently in the same
    read-only folder.  Now every such failure becomes a ``stopped_state_unwritable``
    outcome, the halt is remembered in memory, and ``STOP`` falls back to a marker
    in the OS temp dir when the state dir itself cannot be written.
    """

    def __init__(
        self,
        state_dir: str | os.PathLike,
        *,
        worker_id: str = DEFAULT_WORKER_ID,
        agent_id: str = DEFAULT_AGENT_ID,
        clock: Callable[[], float] | None = None,
        base_interval: float = DEFAULT_BASE_INTERVAL,
        max_interval: float = DEFAULT_MAX_INTERVAL,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_seconds: tuple[float, ...] = BACKOFF_SECONDS,
        daily_call_limit: int = DEFAULT_DAILY_CALL_LIMIT,
        circuit_max_restarts: int = DEFAULT_CIRCUIT_MAX_RESTARTS,
        circuit_window_seconds: float = DEFAULT_CIRCUIT_WINDOW_SECONDS,
        snapshot_every_ticks: int = DEFAULT_SNAPSHOT_EVERY_TICKS,
        backup_keep: int = DEFAULT_BACKUP_KEEP,
        stop_dir: str | os.PathLike | None = None,
    ) -> None:
        if not WORKER_ID_RE.match(str(worker_id)):
            raise ValueError("worker_id 형식이 올바르지 않습니다 (소문자/숫자/._- 2~32자)")
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.worker_id = str(worker_id)
        self.agent_id = str(agent_id or DEFAULT_AGENT_ID)
        self.clock = clock or time.time
        self.lease_seconds = float(lease_seconds)
        self.max_attempts = int(max_attempts)
        self.backoff_seconds = tuple(float(v) for v in backoff_seconds) or (5.0,)
        self.circuit_max_restarts = int(circuit_max_restarts)
        self.circuit_window_seconds = float(circuit_window_seconds)
        self.snapshot_every_ticks = max(0, int(snapshot_every_ticks))
        self.backup_keep = max(1, int(backup_keep))
        self.stop_dir = Path(stop_dir) if stop_dir is not None else None

        # Directly reused state modules
        # PKL1-RP-OPS-001: standard alert events (synthetic, never sent) feed an
        # in-memory outbox so dedup/ACK/retry/폭주 제한 can be verified offline.
        self.log_path = self.state_dir / "logs" / "orchestrator.jsonl"
        self.handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self.stats: dict[str, Any] = {
            "ticks": 0,
            "leased": 0,
            "succeeded": 0,
            "failed": 0,
            "circuit_open": 0,
            "last_poll_at": None,
            "last_outcome": None,
        }
        self._last_snapshot: dict[str, Any] | None = None
        self.alerts: list[dict[str, Any]] = []
        self.alert_outbox = _alert_events.AlertOutbox(clock=self.clock)
        self.store = self._make_store()
        self.interval = AdaptiveInterval(float(base_interval), max_seconds=float(max_interval))
        self.daily_call_limit = int(daily_call_limit)
        self.budget = self._make_budget()
        self.events = EventQueue(self.store, ledger_path=self.state_dir / "orchestrator_events.json", clock=self.clock)
        self.assigner = AutoAssigner(self.state_dir / "orchestrator_assignments.json", clock=self.clock)
        self.knowledge = KnowledgeIndex(self.state_dir / "knowledge_index.json", clock=self.clock)
        self.official_adapter = OfficialAPIScheduledAdapter(
            self.events, schedule_path=self.state_dir / "orchestrator_schedule.json", clock=self.clock
        )
        self.manual_adapter = ManualHandoffAdapter(
            self.state_dir / "manual_handoff_queue.json", clock=self.clock
        )
        self.state_adapter = MiniAppStateAdapter(self.state_dir / MiniAppStateAdapter.FILE_NAME)
        self.scheduler = LightweightScheduler(clock=self.clock)

    # ------------------------------------------------------------------
    def _make_store(self) -> QueueStore:
        return QueueStore(
            self.state_dir,
            clock=self.clock,
            lease_seconds=self.lease_seconds,
            max_attempts=self.max_attempts,
        )

    def _make_budget(self) -> BudgetGuard:
        """Build the 0 KRW guard for this state dir (also used after a restore)."""
        return BudgetGuard(
            self.state_dir / _backup.BUDGET_COUNTER_KEY,
            daily_call_limit=self.daily_call_limit,
            max_cost_krw=0.0,
            clock=self.clock,
            backup_dir=self.state_dir / BACKUP_DIR_NAME,
            alert_sink=self._handle_alert,
        )

    def _handle_alert(self, event: dict[str, Any]) -> None:
        """Record a synthetic alert event via the outbox and the local JSONL log.

        Nothing is sent: ``delivery.sent`` stays False.  The outbox applies
        dedup / night / hourly-cap (overflow → ALERT_DIGEST) / daily-cap
        suppression and keeps ACK/retry bookkeeping.
        """
        decision = self.alert_outbox.submit(event, now=self.clock())
        if len(self.alerts) >= 100:
            self.alerts = self.alerts[-99:]
        self.alerts.append(event)
        self._log(
            "alert_event",
            code=event.get("code"),
            severity=event.get("severity"),
            decision=decision.get("decision"),
            dedupe_key=event.get("dedupe_key"),
            user_action_required=event.get("user_action_required"),
            sent=False,
        )
        if decision.get("decision") == "SUPPRESSED_HOURLY_CAP":
            # P1 flood cap: the overflow is bundled into one hourly ALERT_DIGEST
            # summary (synthetic, never sent); record it in the local log too.
            self._log(
                "alert_digest",
                hour_bucket=decision.get("hour_bucket_kst"),
                digest_event_id=decision.get("digest_event_id"),
                digest_count=decision.get("digest_count"),
                digest_created=decision.get("digest_created"),
                sent=False,
            )
        return decision

    def alert_snapshot(self) -> dict[str, Any]:
        """Read-only summary of the synthetic alert outbox (sent is always 0)."""
        snap = self.alert_outbox.snapshot()
        snap["last_codes"] = [str(item.get("code")) for item in self.alerts[-5:]]
        return snap

    # ------------------------------------------------------------------
    def is_stopped(self) -> bool:
        if self.stats.get("stop_requested"):
            # In-memory stop (PKL1-RP-P0-04 N3): when the state dir is read-only no
            # STOP file can exist there, so the instance has to remember the halt
            # itself or every next tick would try again.
            return True
        if self.store.stop_requested():
            # PKL1-RP-OPS-001: covers <state_dir>/STOP, its temp-dir fallback and
            # stat/permission errors (fail-closed); survives a restart.
            return True
        if self.stop_dir is not None and _stop_state.stop_present(self.stop_dir, fallback_key=self.state_dir):
            return True
        return False

    def _log(self, event: str, **fields: Any) -> None:
        _append_jsonl(self.log_path, event, self.clock(), **fields)

    def register_handler(self, task_type: str, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.handlers[str(task_type)] = handler

    # ------------------------------------------------------------------
    # Events / dispatch / assignment / knowledge
    # ------------------------------------------------------------------
    def enqueue_event(
        self,
        *,
        task_type: str,
        payload: dict[str, Any] | None = None,
        event_id: str = "",
        dedup_key: str = "",
        agent_id: str = "",
        target_worker_id: str = "",
    ) -> dict[str, Any]:
        return self.events.submit(
            task_type=task_type,
            payload=payload,
            event_id=event_id,
            dedup_key=dedup_key,
            agent_id=agent_id,
            target_worker_id=target_worker_id,
        )

    def dispatch_agent(self, agent: AgentSpec | dict[str, Any], envelope: dict[str, Any] | None) -> dict[str, Any]:
        """Route an envelope to the right per-AI adapter (never a consumer-session bypass)."""
        spec = AgentSpec.from_any(agent)
        env = dict(envelope or {})
        decision = self.budget.check(cost_krw=env.get("cost_krw", 0), agent_id=spec.agent_id)
        if not decision["allowed"]:
            return {"ok": False, "status": "blocked", "code": decision["code"], "message": decision["reason"]}
        if not spec.connected or spec.adapter == ADAPTER_UNREACHABLE:
            return {
                "ok": False,
                "status": "unreachable",
                "code": "AGENT_UNREACHABLE",
                "agent_id": spec.agent_id,
                "adapter": spec.adapter,
            }
        if spec.adapter == ADAPTER_MANUAL:
            return self.manual_adapter.dispatch(
                env,
                target=spec.agent_id,
                require_auto=bool(env.get("require_auto", False)),
                from_ai=str(env.get("from_ai") or self.agent_id),
                research_id=str(env.get("research_id") or ""),
                priority=str(env.get("priority") or "MEDIUM"),
            )
        channel = str(env.get("channel") or _channel_for(spec.agent_id))
        return self.official_adapter.dispatch(env, agent_id=spec.agent_id, channel=channel)

    def assign_work(
        self,
        items: Iterable[dict[str, Any]] | None,
        agents: Iterable[AgentSpec | dict[str, Any]] | None,
        *,
        dispatch: bool = False,
    ) -> list[dict[str, Any]]:
        results = self.assigner.assign(items, agents)
        if not dispatch:
            return results
        specs = {s.agent_id: s for s in (AgentSpec.from_any(a) for a in (agents or []))}
        item_by_id = {str(i.get("work_id") or i.get("id") or "").strip(): i for i in (items or []) if isinstance(i, dict)}
        for record in results:
            if record.get("status") not in ("ASSIGNED", "MANUAL_QUEUED"):
                continue
            spec = specs.get(record["assigned_to"])
            item = item_by_id.get(record["work_id"], {})
            if spec is None:
                continue
            envelope = {
                "task_type": item.get("task_type") or "general",
                "payload": item.get("payload") if isinstance(item.get("payload"), dict) else {},
                "instruction": item.get("instruction") or item.get("title") or "",
                "event_id": "work-" + record["work_id"],
                "research_id": item.get("research_id") or "",
                "priority": item.get("priority") or "MEDIUM",
                "from_ai": self.agent_id,
            }
            record["dispatch"] = self.dispatch_agent(spec, envelope)
        return results

    def build_knowledge_index(
        self,
        research_rows: Iterable[dict[str, Any]] | None = None,
        knowledge_rows: Iterable[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        snapshot = self.knowledge.build_snapshot(research_rows, knowledge_rows, now=self.clock())
        self._export_snapshot(self.stats.get("last_outcome") or "knowledge_index_built")
        return snapshot

    # ------------------------------------------------------------------
    # Checkpoints (task lease checkpoint + full snapshot recovery)
    # ------------------------------------------------------------------
    def save_state_snapshot(self) -> dict[str, Any]:
        """Checkpoint the whole state dir with worker.backup.snapshot (reused)."""
        result = _backup.snapshot(self.state_dir, worker_dir=None, keep=self.backup_keep, now=self.clock())
        self._log("state_snapshot", snapshot_id=result.get("snapshot_id"), files=result.get("files"))
        return result

    def recover_state(self, *, fail_closed: bool = False) -> dict[str, Any]:
        """Detect corrupt state and restore the latest verified snapshot (reused).

        The whole-snapshot restore holds back ``orchestrator_budget.json`` unless it
        passes the witness/schema rules (N1), so the in-memory ``BudgetGuard`` is
        rebuilt only when that counter was actually put back: the counter on disk is
        the authority and no valid counter is ever rolled back here.
        """
        result = _backup.recover(
            self.state_dir, worker_dir=None, fail_closed=fail_closed, keep=self.backup_keep, now=self.clock()
        )
        if result.get("status") == "restored":
            # QueueStore caches state in memory: reload it after files were restored.
            self.store = self._make_store()
            self.events.store = self.store
            self.interval.reset()
            counter_key = _backup.BUDGET_COUNTER_KEY
            if counter_key in (result.get("restored_files") or []):
                # Only possible when the counter was missing/damaged and the
                # candidate passed the witness rules: reload the guard from disk.
                self.budget = self._make_budget()
            self._log(
                "state_restored",
                snapshot_id=result.get("snapshot_id"),
                budget_counter_restored=counter_key in (result.get("restored_files") or []),
                protected_skipped=[item.get("key") for item in result.get("protected_skipped") or []],
            )
        elif not result.get("ok"):
            self._log("state_recover_stopped", status=result.get("status"))
        return result

    # ------------------------------------------------------------------
    # Polling loop
    # ------------------------------------------------------------------
    def _backoff_delay(self, attempt: int) -> float:
        index = max(int(attempt) - 1, 0)
        return float(self.backoff_seconds[min(index, len(self.backoff_seconds) - 1)])

    def _maybe_snapshot(self) -> None:
        if self.snapshot_every_ticks <= 0:
            return
        if int(self.stats["ticks"]) % self.snapshot_every_ticks == 0:
            self.save_state_snapshot()

    def _poll_snapshot(self, outcome: str, **extra: Any) -> dict[str, Any]:
        self.stats["last_outcome"] = outcome
        poll = {
            "last_at": _iso(self.stats.get("last_poll_at")),
            "outcome": outcome,
            "ticks": int(self.stats["ticks"]),
            "leased": int(self.stats["leased"]),
            "succeeded": int(self.stats["succeeded"]),
            "failed": int(self.stats["failed"]),
            "circuit_open": int(self.stats["circuit_open"]),
            "interval_seconds": round(self.interval.current, 3),
            "rate_limit_events": self.interval.rate_limit_events,
        }
        poll.update(extra)
        return poll

    def _export_snapshot(self, outcome: str | None = None, *, strict: bool = False) -> dict[str, Any]:
        """Build and write the mini-app state snapshot.

        Neither the budget snapshot nor the queue status may break the export
        (PKL1-RP-P0-04, N7): a guard that cannot read its own counter, or a queue
        file that just became unreadable, still deserves a snapshot that says so.
        The write itself raises ``OSError`` only when ``strict`` is set, so a
        read-only state dir is turned into a STOP outcome by ``tick()`` instead of
        escaping the loop (N3/N4).
        """
        now = self.clock()
        try:
            status = self.store.status()
        except (QueueError, OSError) as exc:
            self._log("queue_status_failed", error=type(exc).__name__ + ": " + str(exc)[:120])
            queue: dict[str, Any] = {
                "tasks": 0,
                "counts": {},
                "leases": 0,
                "handoffs_pending": 0,
                "error": type(exc).__name__ + ": " + str(exc)[:120],
            }
        else:
            queue = {
                "tasks": int(status.get("tasks", 0)),
                "counts": dict(status.get("counts") or {}),
                "leases": int(status.get("leases", 0)),
                "handoffs_pending": int(status.get("handoffs_pending", 0)),
            }
        adapters = {
            "official_api_scheduled": self.official_adapter.describe(),
            "manual_handoff": self.manual_adapter.describe(),
            "mini_app_state": MiniAppStateAdapter.read_contract(),
        }
        doc = self.state_adapter.build(
            generated_at=_iso(now) or "",
            stop=self.is_stopped(),
            queue=queue,
            budget=self._budget_snapshot_safe(now),
            poll=self._poll_snapshot(str(outcome or self.stats.get("last_outcome") or "unknown")),
            adapters=adapters,
            knowledge=self.knowledge.summary(),
            manual_queue={"pending": self.manual_adapter.pending_count()},
            assignments={"assigned": len(self.assigner.assigned())},
        )
        try:
            self.state_adapter.export(doc)
        except OSError as exc:
            self.stats["last_export_error"] = type(exc).__name__ + ": " + str(exc)[:160]
            self._log("state_export_failed", error=self.stats["last_export_error"])
            if strict:
                raise
        else:
            self.stats.pop("last_export_error", None)
        self._last_snapshot = doc
        return doc

    def _budget_snapshot_safe(self, now: float) -> dict[str, Any]:
        """``BudgetGuard.snapshot()`` that never breaks the exported snapshot (N7)."""
        try:
            return self.budget.snapshot(now=now)
        except BudgetError as exc:
            self._log("budget_snapshot_failed", code=exc.code)
            return {
                "error": exc.code,
                "message": str(exc)[:200],
                "daily_call_limit": self.budget.daily_call_limit,
                "max_cost_krw": 0.0,
                "paid_api": "blocked",
                "state_recovery": dict(getattr(self.budget, "recovery", {}) or {}),
            }
        except Exception as exc:  # noqa: BLE001 - a snapshot must never kill the export
            self._log("budget_snapshot_crashed", error=type(exc).__name__)
            return {
                "error": type(exc).__name__,
                "message": str(exc)[:200],
                "max_cost_krw": 0.0,
                "paid_api": "blocked",
                "state_recovery": {"status": "error", "reason": type(exc).__name__},
            }

    def _export_or_stop(self, outcome: str) -> dict[str, Any] | None:
        """Export the snapshot; a read-only/unwritable state dir becomes a STOP.

        Returns ``None`` when the export succeeded, or the ``stopped_*`` outcome the
        caller must return (PKL1-RP-P0-04, N3/N4).
        """
        try:
            self._export_snapshot(outcome, strict=True)
        except OSError as exc:
            return self._state_write_stop_outcome("state_export", exc)
        return None

    def _stop_outcome(self, action: str, code: str, reason: str, **extra: Any) -> dict[str, Any]:
        """Write ``STOP`` (with a temp-dir fallback) and report a fail-closed halt."""
        stops = _backup.write_stop_files(self.state_dir, reason, worker_dir=self.stop_dir)
        self.stats["last_outcome"] = action
        self.stats["stop_requested"] = True
        self.stats["stop_reason"] = reason[:200]
        self.stats["stop_files"] = list(stops)
        fallback = [path for path in stops if Path(path).name.startswith(_backup.STOP_FALLBACK_PREFIX)]
        self._log(action, code=code, stop_files=len(stops), stop_fallback=bool(fallback))
        # PKL1-RP-OPS-001: a halt is also a standard alert event (synthetic, not sent).
        alert_code = {
            "STATE_UNWRITABLE": "STATE_UNWRITABLE",
            "BUDGET_STATE_CORRUPT": "BUDGET_STATE_CORRUPT",
            "BUDGET_STATE_UNWRITABLE": "BUDGET_STATE_UNWRITABLE",
            "BUDGET_STATE_LOCKED": "BUDGET_STATE_LOCKED",
        }.get(str(code), "CIRCUIT_OPEN" if action == "circuit_open" else "STOP_ACTIVE")
        try:
            event = _alert_events.build_alert_event(
                alert_code,
                now=self.clock(),
                summary=reason,
                scope="orchestrator state_dir",
                source="lab.orchestrator.Orchestrator",
            )
            self._handle_alert(event)
        except Exception as exc:  # noqa: BLE001 - alerting must never break the STOP path
            self.stats["alert_error"] = type(exc).__name__ + ": " + str(exc)[:120]
        outcome = {
            "ok": False,
            "action": action,
            "code": code,
            "message": reason,
            "stop": True,
            "stop_files": stops,
            "stop_fallback": bool(fallback),
            "ticks": int(self.stats["ticks"]),
        }
        outcome.update(extra)
        return outcome

    def _budget_stop_outcome(self, code: str, message: str = "") -> dict[str, Any]:
        """Write ``STOP`` and report the poll loop as stopped (fail-closed budget)."""
        reasons = {
            "BUDGET_STATE_CORRUPT": "budget state corrupt (fail-closed)",
            "BUDGET_STATE_UNWRITABLE": "budget state unwritable (fail-closed)",
            "BUDGET_STATE_LOCKED": "budget counter lock unavailable (fail-closed)",
        }
        action = "stopped_budget_state_corrupt" if code == "BUDGET_STATE_CORRUPT" else "stopped_budget_state_unwritable"
        return self._stop_outcome(action, code, reasons.get(code, "budget stopped (fail-closed)"), detail=message)

    def _state_write_stop_outcome(self, where: str, exc: BaseException | None = None) -> dict[str, Any]:
        """A state-dir write failed: halt with ``stopped_state_unwritable``.

        PKL1-RP-P0-04 N3/N4: ``QueueStore`` saves and the mini-app snapshot export
        used to raise a bare ``OSError``/``PermissionError`` out of ``tick()`` and
        ``run()``, leaving no STOP record anywhere on a read-only state dir.
        """
        detail = (type(exc).__name__ + ": " + str(exc)[:160]) if exc is not None else ""
        reason = "state dir write failed in " + str(where) + (" — " + detail if detail else "")
        return self._stop_outcome("stopped_state_unwritable", STATE_UNWRITABLE_CODE, reason, where=where)

    def tick(self, *, handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
        """One poll iteration, never leaking a state-dir ``OSError``.

        PKL1-RP-P0-04 N3/N4: a read-only ``state_dir`` used to end ``tick()``/``run()``
        with a bare ``PermissionError``/``OSError`` and no STOP record.  Every such
        failure is turned into a ``stopped_*`` outcome that says where it happened.
        """
        try:
            return self._tick(handler=handler)
        except OSError as exc:
            return self._state_write_stop_outcome("tick", exc)

    def _tick(self, *, handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
        """One poll iteration: STOP check → scheduled jobs → budget → lease → process → snapshot."""
        now = self.clock()
        self.stats["ticks"] = int(self.stats["ticks"]) + 1
        self.stats["last_poll_at"] = now

        if self.is_stopped():
            outcome = {"ok": True, "action": "stopped", "stop": True, "ticks": int(self.stats["ticks"])}
            return self._export_or_stop("stopped") or outcome

        try:
            ran_jobs = self.scheduler.run_pending(now)
        except Exception:  # noqa: BLE001 - scheduler already isolates job errors
            ran_jobs = []
        if ran_jobs:
            self._log("scheduled_jobs_ran", jobs=[item.get("job_id") for item in ran_jobs])

        try:
            decision = self.budget.check(agent_id=self.agent_id, now=now)
        except BudgetError as exc:
            # PKL3-RP-002 LOW #1: an unwritable counter (or an unavailable lock) is
            # a fail-closed stop, not an exception that silently ends the loop.
            return self._budget_stop_outcome(exc.code, str(exc))
        if not decision["allowed"]:
            if decision["code"] in BUDGET_STOP_CODES:
                # Fail-closed: an unreadable counter with no valid backup must stop
                # unattended operation, not continue with a fresh daily cap.
                return self._budget_stop_outcome(decision["code"], decision.get("reason", ""))
            self._log("budget_blocked", code=decision["code"])
            stop = self._export_or_stop("budget_blocked")
            if stop is not None:
                return stop
            return {
                "ok": False,
                "action": "budget_blocked",
                "code": decision["code"],
                "message": decision.get("reason", ""),
                "stop": False,
                "ticks": int(self.stats["ticks"]),
            }

        try:
            leased = self.store.lease_tasks(self.worker_id, limit=1, agent_id=self.agent_id)
        except OSError as exc:
            # N4: the lease save (queue_state.json) hit a read-only/full state dir.
            return self._state_write_stop_outcome("lease_tasks", exc)
        except QueueError as exc:
            if exc.status == 429 or exc.code == "RATE_LIMITED":
                interval = self.interval.on_rate_limited()
                self._log("rate_limited", code=exc.code, interval_seconds=interval)
                stop = self._export_or_stop("rate_limited")
                if stop is not None:
                    return stop
                return {
                    "ok": False,
                    "action": "rate_limited",
                    "code": exc.code,
                    "interval_seconds": interval,
                    "ticks": int(self.stats["ticks"]),
                }
            raise

        if leased.get("stop"):
            outcome = {"ok": True, "action": "stopped", "stop": True, "ticks": int(self.stats["ticks"])}
            return self._export_or_stop("stopped") or outcome

        tasks = leased.get("tasks") or []
        if not tasks:
            self.interval.on_success()
            self._maybe_snapshot()
            stop = self._export_or_stop("idle")
            if stop is not None:
                return stop
            return {
                "ok": True,
                "action": "idle",
                "processed": 0,
                "interval_seconds": self.interval.current,
                "ticks": int(self.stats["ticks"]),
            }

        task = tasks[0]
        self.stats["leased"] = int(self.stats["leased"]) + 1
        outcome = self._process_task(task, handler=handler)
        if outcome.get("action") != "circuit_open":
            self._maybe_snapshot()
        if str(outcome.get("action") or "").startswith("stopped"):
            # The task path already halted fail-closed (budget/state write): keep the
            # STOP outcome instead of replacing it with a snapshot write failure.
            outcome.setdefault("ticks", int(self.stats["ticks"]))
            return outcome
        stop = self._export_or_stop(outcome.get("action"))
        if stop is not None:
            return stop
        outcome.setdefault("ticks", int(self.stats["ticks"]))
        outcome.setdefault("interval_seconds", self.interval.current)
        return outcome

    def _process_task(
        self,
        task: dict[str, Any],
        *,
        handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        now = self.clock()
        task_id = str(task.get("task_id", ""))
        task_type = str(task.get("task_type", ""))
        attempt = int(task.get("attempt") or 1)
        lease_id = str(task.get("lease_id", ""))
        fencing_token = task.get("fencing_token")
        handler_fn = handler or self.handlers.get(task_type)

        envelope = {
            "task_id": task_id,
            "task_type": task_type,
            "payload": dict(task.get("payload") or {}),
            "attempt": attempt,
            "checkpoint": task.get("checkpoint"),
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "worker_id": self.worker_id,
            "agent_id": self.agent_id,
        }
        rate_limited: RateLimitedError | None = None
        try:
            if handler_fn is None:
                outcome_raw: dict[str, Any] = {"status": "ERROR", "error": f"NO_HANDLER: {task_type}"}
            else:
                produced = handler_fn(envelope)
                outcome_raw = dict(produced) if isinstance(produced, dict) else {"status": "OK", "result": {"value": produced}}
        except RateLimitedError as exc:
            rate_limited = exc
            outcome_raw = {"status": "ERROR", "error": f"RATE_LIMITED: {exc}"}
        except Exception as exc:  # noqa: BLE001 - a handler crash is a task failure, never a loop crash
            outcome_raw = {"status": "ERROR", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

        if rate_limited is not None:
            self.interval.on_rate_limited(retry_after=rate_limited.retry_after)

        # One AI call consumed for this processed task (0 KRW enforced by guard).
        try:
            self.budget.consume(agent_id=self.agent_id, cost_krw=outcome_raw.get("cost_krw", 0), now=now)
        except BudgetError as exc:
            if exc.code in BUDGET_STOP_CODES:
                # The counter could not be read, locked or written: stop the loop
                # with a STOP record instead of finishing without one.
                self._log("budget_stop_on_consume", code=exc.code, task_id=task_id)
                return self._budget_stop_outcome(exc.code, str(exc))
            self._log("budget_blocked_on_consume", code=exc.code, task_id=task_id)
            outcome_raw = {"status": "ERROR", "error": f"{exc.code}: {exc}"}

        status = str(outcome_raw.get("status") or "OK").strip().upper()
        error = str(outcome_raw.get("error") or "")[:2000]
        result = outcome_raw.get("result")
        if result is None:
            result = {}
        if not isinstance(result, dict):
            result = {"value": result}
        if status not in ALLOWED_RESULT_STATUSES:
            error = f"INVALID_STATUS({status})"
            status = "ERROR"

        checkpoint_applied = False
        checkpoint = outcome_raw.get("checkpoint")
        if isinstance(checkpoint, dict):
            try:
                self.store.checkpoint(
                    {
                        "worker_id": self.worker_id,
                        "task_id": task_id,
                        "lease_id": lease_id,
                        "fencing_token": fencing_token,
                        "checkpoint": checkpoint,
                    }
                )
                checkpoint_applied = True
            except QueueError as exc:
                self._log("checkpoint_failed", task_id=task_id, code=exc.code)
                if status in SUCCESS_STATUSES:
                    status = "ERROR"
                    error = f"CHECKPOINT_FAILED: {exc.code}"

        body: dict[str, Any] = {
            "worker_id": self.worker_id,
            "task_id": task_id,
            "lease_id": lease_id,
            "fencing_token": fencing_token,
            "attempt": attempt,
            "status": status,
            "result": result,
            "error": error,
        }
        if status not in SUCCESS_STATUSES:
            body["defer_seconds"] = self.interval.current if rate_limited is not None else self._backoff_delay(attempt)

        try:
            completion = self.store.complete(body)
        except QueueError as exc:
            self._log("complete_rejected", task_id=task_id, code=exc.code)
            if exc.status == 429 or exc.code == "RATE_LIMITED":
                interval = self.interval.on_rate_limited()
                return {"ok": False, "action": "rate_limited", "code": exc.code, "interval_seconds": interval, "task_id": task_id}
            raise

        outcome_name = str(completion.get("status") or "")
        if outcome_name == "DONE":
            self.stats["succeeded"] = int(self.stats["succeeded"]) + 1
            self.interval.on_success()
            self._log("task_done", task_id=task_id, task_type=task_type, attempt=attempt, checkpoint=checkpoint_applied)
            return {
                "ok": True,
                "action": "done",
                "task_id": task_id,
                "task_status": completion.get("task_status"),
                "attempt": attempt,
                "checkpoint": checkpoint_applied,
            }

        # Failure path: bounded retry inside QueueStore + circuit breaker history reused from autostart.
        self.stats["failed"] = int(self.stats["failed"]) + 1
        history = _autostart.record_restart(
            self.state_dir,
            now=now,
            reason=f"orchestrator task failure: {task_id} ({outcome_name})",
            window_seconds=self.circuit_window_seconds,
        )
        self._log(
            "task_failed",
            task_id=task_id,
            task_type=task_type,
            attempt=attempt,
            outcome=outcome_name,
            error=error[:200],
            failures_in_window=len(history),
            circuit_limit=self.circuit_max_restarts,
        )
        if len(history) > self.circuit_max_restarts:
            self.stats["circuit_open"] = int(self.stats["circuit_open"]) + 1
            self.store.set_stop(True, "orchestrator circuit open: repeated task failures")
            self._log("circuit_open", failures_in_window=len(history), circuit_limit=self.circuit_max_restarts)
            # PKL1-RP-OPS-001: opening the circuit is a STOP event -> alert record.
            try:
                event = _alert_events.build_alert_event(
                    "CIRCUIT_OPEN",
                    now=now,
                    summary=f"repeated task failures: {len(history)} in window",
                    scope="orchestrator task loop",
                    source="lab.orchestrator.Orchestrator",
                )
                self._handle_alert(event)
            except Exception as exc:  # noqa: BLE001 - alerting must never break the STOP path
                self.stats["alert_error"] = type(exc).__name__ + ": " + str(exc)[:120]
            return {
                "ok": False,
                "action": "circuit_open",
                "stop": True,
                "task_id": task_id,
                "task_status": completion.get("task_status"),
                "outcome": outcome_name,
                "failures_in_window": len(history),
                "circuit_limit": self.circuit_max_restarts,
            }
        return {
            "ok": True,
            "action": "retry_queued" if outcome_name == "RETRY_QUEUED" else "failed",
            "task_id": task_id,
            "task_status": completion.get("task_status"),
            "outcome": outcome_name,
            "attempt": completion.get("attempt"),
            "defer_seconds": body.get("defer_seconds"),
            "checkpoint": checkpoint_applied,
            "failures_in_window": len(history),
        }

    def run(
        self,
        *,
        max_ticks: int | None = None,
        sleep: Callable[[float], None] | None = None,
        handler: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Persistent polling loop; stops on STOP / circuit open / max_ticks."""
        sleep_fn = sleep or time.sleep
        ticks = 0
        results: list[dict[str, Any]] = []
        while max_ticks is None or ticks < max_ticks:
            outcome = self.tick(handler=handler)
            results.append(outcome)
            ticks += 1
            if str(outcome.get("action") or "").startswith("stopped") or outcome.get("action") == "circuit_open":
                break
            if max_ticks is not None and ticks >= max_ticks:
                break
            sleep_fn(self.interval.current)
        last = results[-1] if results else {"ok": True, "action": "none"}
        return {
            "ok": bool(last.get("ok", True)) if last.get("action") != "circuit_open" else False,
            "ticks": ticks,
            "action": last.get("action"),
            "interval_seconds": self.interval.current,
            "results": results,
        }


def _channel_for(agent_id: str) -> str:
    """Default official channel for a known agent id (never a consumer web session)."""
    name = str(agent_id or "").strip().lower()
    if name.startswith("pickle-1"):
        return "pickle"
    if name.startswith("pickle-2"):
        return "clone_bridge"
    if name.startswith("chatgpt") or name.startswith("claude"):
        # Consumer web sessions have no official channel; caller must use ManualHandoffAdapter.
        return "unsupported"
    if name.startswith("vooy"):
        return "apps_script_bridge"
    if name.startswith("muse"):
        return "apps_script_bridge"
    return "pickle"


# ---------------------------------------------------------------------------
# CLI (read-only / diagnostics only — never runs a real polling loop)
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI lab integrated orchestrator (GPT-DEV-043)")
    parser.add_argument("--state-dir", default="", help="orchestrator state directory (read-only inspection)")
    parser.add_argument("--version", action="store_true", help="print orchestrator version and engine decision")
    parser.add_argument("--status", action="store_true", help="print the exported mini-app snapshot (read-only)")
    parser.add_argument("--contract", action="store_true", help="print the mini-app state snapshot contract")
    args = parser.parse_args(argv)

    if args.version:
        print(
            json.dumps(
                {
                    "ok": True,
                    "version": ORCHESTRATOR_VERSION,
                    "selected": ENGINE_REVIEW["selected"],
                    "engine_review": {k: {"license": v["license"], "adopted": v["adopted"]} for k, v in ENGINE_REVIEW["candidates"].items()},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.contract:
        print(json.dumps(MiniAppStateAdapter.read_contract(), ensure_ascii=False, indent=2))
        return 0
    if args.status:
        if not args.state_dir:
            print(json.dumps({"ok": False, "error": "--state-dir is required with --status"}, ensure_ascii=False))
            return 2
        state_dir = Path(args.state_dir)
        snapshot = MiniAppStateAdapter(state_dir / MiniAppStateAdapter.FILE_NAME).read()
        if snapshot is None:
            print(json.dumps({"ok": True, "snapshot": None, "stop": _autostart.stop_present(state_dir)}, ensure_ascii=False))
            return 0
        print(json.dumps({"ok": True, "snapshot": snapshot}, ensure_ascii=False, indent=2))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
