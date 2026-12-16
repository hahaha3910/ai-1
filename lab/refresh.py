"""30-second refresh loop with 429-aware exponential backoff and fingerprint cache.

Google Sheets ``values.get`` does not return an HTTP ETag header, so v0.4
computes a SHA-256 fingerprint over the canonical JSON of each tab and treats
it as a local ETag/version: unchanged tabs are recognised from the cache and
no change events are emitted for them.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .models import Event, Snapshot
from .sheets_bridge import RateLimitError, SheetsError


class Clock(Protocol):
    def now(self) -> float:
        ...


class SystemClock:
    def now(self) -> float:
        return time.time()


@dataclass
class BackoffPolicy:
    """Exponential backoff: base, base*factor, base*factor^2 ... capped."""

    base: float = 30.0
    factor: float = 2.0
    max_delay: float = 600.0
    jitter: float = 0.0

    def delay(
        self,
        attempt: int,
        retry_after: float | None = None,
        rng: Callable[[], float] | None = None,
    ) -> float:
        attempt = max(1, int(attempt))
        value = min(self.max_delay, self.base * (self.factor ** (attempt - 1)))
        if retry_after is not None:
            # Honor the server's Retry-After when it asks for more.
            try:
                retry_value = float(retry_after)
            except (TypeError, ValueError):
                retry_value = 0.0
            if retry_value > 0:
                value = max(value, min(retry_value, self.max_delay))
        if self.jitter > 0:
            source = rng() if rng is not None else random.random()
            value *= 1.0 + (source * 2.0 - 1.0) * self.jitter
        return max(0.0, value)


def fingerprint(values: list[list[str]]) -> str:
    canonical = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class CacheEntry:
    values: list[list[str]]
    etag: str
    fetched_at: float


class SheetCache:
    """Per-tab cache storing the ETag-style content fingerprint."""

    def __init__(self) -> None:
        self._entries: dict[str, CacheEntry] = {}

    def get(self, tab: str) -> CacheEntry | None:
        return self._entries.get(tab)

    def etags(self) -> dict[str, str]:
        return {tab: entry.etag for tab, entry in self._entries.items()}

    def put(self, tab: str, values: list[list[str]], now: float) -> tuple[CacheEntry, bool]:
        new_etag = fingerprint(values)
        old = self._entries.get(tab)
        changed = old is None or old.etag != new_etag
        entry = CacheEntry(values=values, etag=new_etag, fetched_at=now)
        self._entries[tab] = entry
        return entry, changed

    def values(self) -> dict[str, list[list[str]]]:
        return {tab: entry.values for tab, entry in self._entries.items()}


@dataclass
class RefreshResult:
    ok: bool
    skipped: bool = False
    rate_limited: bool = False
    error: str | None = None
    fetched_at: float = 0.0
    retry_at: float = 0.0
    changed_tabs: list[str] = field(default_factory=list)
    values: dict[str, list[list[str]]] = field(default_factory=dict)


class Poller:
    """Reads the watched tabs every ``interval`` seconds, with backoff on 429."""

    def __init__(
        self,
        backend,
        tabs: tuple[str, ...] = ("AGENTS", "MESSAGES", "TASK"),
        interval: float = 30.0,
        *,
        policy: BackoffPolicy | None = None,
        clock: Clock | None = None,
        cache: SheetCache | None = None,
        rng: Callable[[], float] | None = None,
        slice_range: str = "A1:Z500",
    ) -> None:
        self.backend = backend
        self.tabs = tuple(tabs)
        self.interval = float(interval)
        self.clock = clock or SystemClock()
        self.policy = policy or BackoffPolicy(
            base=max(1.0, self.interval),
            factor=2.0,
            max_delay=max(600.0, self.interval * 12),
        )
        self.cache = cache or SheetCache()
        self.rng = rng
        self.slice_range = slice_range
        self.attempt = 0
        self.last_attempt_at = 0.0
        self.last_success_at = 0.0
        self.next_allowed_at = 0.0
        self.last_error = ""
        self.last_result: RefreshResult | None = None

    def is_due(self, now: float | None = None) -> bool:
        current = self.clock.now() if now is None else now
        return current >= self.next_allowed_at

    def seconds_until_due(self, now: float | None = None) -> float:
        current = self.clock.now() if now is None else now
        return max(0.0, self.next_allowed_at - current)

    def refresh(self, force: bool = False) -> RefreshResult:
        now = self.clock.now()
        if not force and now < self.next_allowed_at:
            return RefreshResult(
                ok=True,
                skipped=True,
                fetched_at=self.last_success_at,
                retry_at=self.next_allowed_at,
                values=self._cached_values(),
            )
        self.last_attempt_at = now
        try:
            fetched: dict[str, list[list[str]]] = {}
            changed: list[str] = []
            for tab in self.tabs:
                values = self.backend.get_values(f"{tab}!{self.slice_range}")
                _, is_changed = self.cache.put(tab, values, now)
                if is_changed:
                    changed.append(tab)
                fetched[tab] = values
        except RateLimitError as exc:
            return self._fail(now, exc, rate_limited=True, retry_after=exc.retry_after)
        except SheetsError as exc:
            return self._fail(now, exc, rate_limited=False, retry_after=None)

        self.attempt = 0
        self.last_success_at = now
        self.last_error = ""
        self.next_allowed_at = now + self.interval
        result = RefreshResult(
            ok=True,
            fetched_at=now,
            retry_at=self.next_allowed_at,
            changed_tabs=changed,
            values=fetched,
        )
        self.last_result = result
        return result

    def _fail(
        self,
        now: float,
        exc: Exception,
        *,
        rate_limited: bool,
        retry_after: float | None,
    ) -> RefreshResult:
        self.attempt += 1
        delay = self.policy.delay(self.attempt, retry_after, rng=self.rng)
        self.next_allowed_at = now + delay
        prefix = "rate_limited" if rate_limited else "error"
        self.last_error = f"{prefix}: {exc}"
        result = RefreshResult(
            ok=False,
            rate_limited=rate_limited,
            error=self.last_error,
            fetched_at=self.last_success_at,
            retry_at=self.next_allowed_at,
            values=self._cached_values(),
        )
        self.last_result = result
        return result

    def _cached_values(self) -> dict[str, list[list[str]]]:
        return {tab: entry.values for tab in self.tabs if (entry := self.cache.get(tab)) is not None}

    def status(self) -> dict:
        return {
            "interval_seconds": self.interval,
            "attempt": self.attempt,
            "last_attempt_at": self.last_attempt_at,
            "last_success_at": self.last_success_at,
            "next_refresh_at": self.next_allowed_at,
            "last_error": self.last_error,
            "backoff_active": self.attempt > 0,
            "etags": self.cache.etags(),
        }


# --------------------------------------------------------------------------
# Change detection: new messages, task completion, agent changes
# --------------------------------------------------------------------------

_AGENT_FIELDS = ("display_name", "role", "connection_type", "is_connected", "capabilities", "notes")


def detect_changes(previous: Snapshot | None, current: Snapshot, at: str = "") -> list[Event]:
    """Compare two snapshots and describe what changed."""
    if previous is None:
        return []
    events: list[Event] = []

    prev_agents = {agent.agent_id: agent for agent in previous.agents}
    for agent in current.agents:
        old = prev_agents.get(agent.agent_id)
        if old is None:
            events.append(Event(
                type="NEW_AGENT",
                at=at,
                payload={"agent_id": agent.agent_id, "display_name": agent.display_name},
            ))
            continue
        changed_fields = [f for f in _AGENT_FIELDS if getattr(old, f) != getattr(agent, f)]
        if changed_fields:
            events.append(Event(
                type="AGENT_UPDATED",
                at=at,
                payload={"agent_id": agent.agent_id, "fields": changed_fields},
            ))

    prev_tasks = {task.task_id: task for task in previous.tasks}
    for task in current.tasks:
        old_task = prev_tasks.get(task.task_id)
        if old_task is None:
            events.append(Event(
                type="NEW_TASK",
                at=at,
                payload={
                    "task_id": task.task_id,
                    "from_ai": task.from_ai,
                    "to_ai": task.to_ai,
                    "status": task.status,
                    "research_id": task.research_id,
                },
            ))
            continue
        old_status = (old_task.status or "").upper()
        new_status = (task.status or "").upper()
        if old_status != new_status:
            events.append(Event(
                type="TASK_STATUS_CHANGED",
                at=at,
                payload={"task_id": task.task_id, "old_status": old_task.status, "new_status": task.status},
            ))
            if new_status == "DONE" and old_status != "DONE":
                events.append(Event(
                    type="TASK_COMPLETED",
                    at=at,
                    payload={
                        "task_id": task.task_id,
                        "to_ai": task.to_ai,
                        "output_ref": task.output_ref,
                    },
                ))

    prev_msg_ids = {message.msg_id for message in previous.messages}
    for message in current.messages:
        if message.msg_id not in prev_msg_ids:
            events.append(Event(
                type="NEW_MESSAGE",
                at=at,
                payload={
                    "msg_id": message.msg_id,
                    "sender_id": message.sender_id,
                    "target_id": message.target_id,
                    "research_id": message.research_id,
                    "msg_type": message.msg_type,
                    "round_count": message.round_count,
                },
            ))
    return events
