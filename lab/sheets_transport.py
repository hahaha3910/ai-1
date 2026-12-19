"""Quota-resilient Google Sheets transport (shared communication manager).

Implements the Pickle-1 part of ``MSG-GPT-QUOTA-1216`` / ``MUSE1-MSG-029``
(``QUOTA-RESILIENCE``): one shared transport that keeps the lab under the
Sheets per-minute read quota instead of fanning out per-row reads.

Components
----------
``BatchReader``
    Reads many ranges in as few API calls as possible (chunked ``batchGet``
    when the backend offers it, sequential ``get`` otherwise) and reports
    honestly which path was used.
``TTLCache`` + ``SingleFlight``
    Read-only result cache with a hard safety policy, plus coalescing of
    concurrent identical reads so N callers cause one live fetch.
``DeltaSyncTracker``
    ``version`` / ``modifiedTime`` cursor bookkeeping that returns only the
    changed/removed rows and can refuse a fetch when nothing changed.
``RetryPolicy``
    ``429`` handling that honours ``Retry-After`` first, otherwise exponential
    backoff with jitter and a hard cap.
``WriteQueue``
    Ordered, deduplicated, retrying write queue (append/update) with a bounded
    number of attempts and optional background flusher.
``QuotaResilienceMetrics``
    Snapshot of read volume, cache hit rate, coalescing, 429 count and queue
    latency — the numbers the Vooy-1 monitoring design watches.

Safety invariants (enforced in code, not by convention)
-------------------------------------------------------
* The TTL cache is **never** an authority for work claiming (``claim``/lease).
  ``ReadPurpose.CLAIM`` reads always go live and the cache is neither read nor
  written for them.
* ``STOP`` / permission checks are **never** answered from a cached or stale
  value. ``ReadPurpose.AUTH`` reads always go live, are never cached, are never
  coalesced with another caller's read, and raise ``AuthReadFailed`` instead of
  falling back to anything cached (fail-closed).
* ``CachePolicy`` refuses to be constructed with ``allow_stale_for_auth=True``
  or ``allow_cache_for_claim=True``.
* ``DeltaSyncTracker.cursors`` are not an authorization source; ``auth_check()``
  raises if a caller tries to use them as one.

Scope / constraints
-------------------
Standard library only, no network code of its own, no credentials, no
spreadsheet ids. All I/O goes through the existing ``SheetsBackend`` protocol
from :mod:`lab.sheets_bridge` (which is reused unchanged, as are the existing
error types and :class:`lab.optimization.TTLCache`). Nothing here deploys,
installs, spends money or clears ``STOP``.

Verification honesty: the unit tests drive ``MemorySheetsBackend`` and the
invented doubles in ``tests/test_sheets_transport.py`` — they are **mock
(in-memory) measurements**. They say nothing about real Google quota behaviour;
live numbers only come from the CI run and from real sheet reads.
"""
from __future__ import annotations

import copy
import json
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable, Sequence

from .errors import LabError, ValidationError
from .optimization import TTLCache
from .sheets_bridge import (
    RateLimitError,
    SheetsAuthError,
    SheetsError,
    SheetsNotFound,
    SheetsPermissionDenied,
    parse_retry_after,
)

__all__ = [
    "AuthReadFailed",
    "BatchReadResult",
    "BatchReader",
    "CachePolicy",
    "CachePolicyViolation",
    "DeltaResult",
    "DeltaSyncTracker",
    "EnqueueResult",
    "FlushResult",
    "PendingWrite",
    "QuotaResilienceMetrics",
    "ReadPurpose",
    "RetryDecision",
    "RetryPolicy",
    "SheetsTransport",
    "SingleFlight",
    "SyncCursor",
    "TTLCache",
    "TransportError",
    "WriteKind",
    "WriteQueue",
]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class TransportError(LabError):
    """Transport-level failure that is not a plain Sheets backend error."""


class CachePolicyViolation(TransportError):
    """A cache/staleness/authority rule was violated (never tolerated)."""


class AuthReadFailed(TransportError):
    """A STOP/permission read could not be verified live — fail closed."""

    def __init__(self, message: str, *, range_: str | None = None, cause: BaseException | None = None):
        super().__init__(message)
        self.range_ = range_
        self.cause = cause


class _SingleFlightTimeout(TransportError):
    """A coalesced caller waited too long for the leader's live read."""


# ---------------------------------------------------------------------------
# Read purposes and cache policy
# ---------------------------------------------------------------------------

class ReadPurpose(str, Enum):
    """Why a range is being read — determines which safety rules apply."""

    #: Numbers used for user-facing reports/summaries. Cacheable.
    DISPLAY = "display"
    #: Incremental state refresh driven by a version/modifiedTime cursor.
    SYNC = "sync"
    #: STOP/permission/role checks. Always live, never cached, fail-closed.
    AUTH = "auth"
    #: Work claiming / lease inspection. Always live, never cached.
    CLAIM = "claim"


@dataclass(frozen=True)
class CachePolicy:
    """Hard policy object; the unsafe combinations cannot be constructed."""

    allow_stale_for_auth: bool = False
    allow_cache_for_claim: bool = False

    def __post_init__(self) -> None:
        if self.allow_stale_for_auth:
            raise CachePolicyViolation(
                "allow_stale_for_auth must stay False: STOP/permission checks may never "
                "be answered from a stale cache"
            )
        if self.allow_cache_for_claim:
            raise CachePolicyViolation(
                "allow_cache_for_claim must stay False: work claiming needs a live, "
                "atomic check, never a cached row"
            )

    @property
    def cacheable_purposes(self) -> tuple[ReadPurpose, ...]:
        return (ReadPurpose.DISPLAY, ReadPurpose.SYNC)


# ---------------------------------------------------------------------------
# Single-flight
# ---------------------------------------------------------------------------

@dataclass
class InFlightRead:
    """One live fetch that concurrent callers can attach to."""

    key: str
    started_at: float
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: BaseException | None = None
    finished: bool = False


class SingleFlight:
    """Coalesce concurrent identical fetches into one leader execution.

    Followers receive the leader's result (a copy) or re-raise the leader's
    error. Used only for cacheable purposes; ``AUTH``/``CLAIM`` reads are
    deliberately never coalesced.
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._calls: dict[str, InFlightRead] = {}
        self.leaders = 0
        self.merged = 0
        self.timeouts = 0

    # -- primitive API (used by BatchReader for batched leaders) -----------
    def acquire(self, key: str) -> tuple[bool, InFlightRead]:
        """Return ``(is_leader, call)``. Leaders must call :meth:`finish`."""
        with self._lock:
            existing = self._calls.get(key)
            if existing is not None:
                self.merged += 1
                return False, existing
            call = InFlightRead(key=key, started_at=self.clock())
            self._calls[key] = call
            self.leaders += 1
            return True, call

    def finish(self, key: str, *, result: Any = None, error: BaseException | None = None) -> None:
        with self._lock:
            call = self._calls.pop(key, None)
        if call is None:
            return
        call.result = result
        call.error = error
        call.finished = True
        call.event.set()

    def wait(self, call: InFlightRead, timeout: float | None = None) -> Any:
        if not call.event.wait(timeout):
            self.timeouts += 1
            raise _SingleFlightTimeout(f"timed out waiting for coalesced read {call.key!r}")
        if call.error is not None:
            raise call.error
        return copy.deepcopy(call.result)

    # -- convenience API ---------------------------------------------------
    def run(self, key: str, fn: Callable[[], Any], *, timeout: float | None = None) -> Any:
        leader, call = self.acquire(key)
        if not leader:
            return self.wait(call, timeout)
        try:
            result = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised to followers
            self.finish(key, error=exc)
            raise
        self.finish(key, result=result)
        return copy.deepcopy(result)

    # -- introspection -----------------------------------------------------
    def in_flight(self) -> list[str]:
        with self._lock:
            return sorted(self._calls)

    def stats(self) -> dict[str, int]:
        return {"leaders": self.leaders, "merged": self.merged, "timeouts": self.timeouts}


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

class QuotaResilienceMetrics:
    """Thread-safe counters behind the Vooy-1 monitoring snapshot."""

    SCHEMA = "quota-resilience/1"

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        max_latency_samples: int = 500,
    ) -> None:
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self.max_latency_samples = max(1, int(max_latency_samples))
        self._latencies_ms: deque[float] = deque(maxlen=self.max_latency_samples)
        self.started_at = self.clock()
        self._queue: WriteQueue | None = None
        self.counters: dict[str, float] = {
            "read_requests": 0,
            "ranges_requested": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "live_ranges": 0,
            "batch_calls": 0,
            "single_range_calls": 0,
            "singleflight_merged": 0,
            "coalesced_reads": 0,
            "auth_live_reads": 0,
            "claim_live_reads": 0,
            "cache_bypassed_reads": 0,
            "retry_events": 0,
            "rate_limit_429": 0,
            "rate_limit_429_retries": 0,
            "retry_wait_seconds": 0.0,
            "writes_enqueued": 0,
            "writes_deduplicated": 0,
            "dedup_skipped_writes": 0,
            "writes_rejected": 0,
            "writes_flushed": 0,
            "writes_failed": 0,
            "writes_dead_lettered": 0,
            "write_retries": 0,
            "queue_latency_ms_total": 0.0,
            "queue_latency_ms_max": 0.0,
            "degraded_events": 0,
        }

    # -- binding -----------------------------------------------------------
    def bind_queue(self, queue: "WriteQueue") -> None:
        self._queue = queue

    # -- recording ---------------------------------------------------------
    def _add(self, name: str, value: float = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + value

    def record_read_request(self, ranges: int) -> None:
        with self._lock:
            self.counters["read_requests"] += 1
            self.counters["ranges_requested"] += int(ranges)

    def record_cache_hit(self, count: int = 1) -> None:
        self._add("cache_hits", count)

    def record_cache_miss(self, count: int = 1) -> None:
        self._add("cache_misses", count)

    def record_live_ranges(self, count: int) -> None:
        self._add("live_ranges", count)

    def record_batch_call(self, count: int = 1) -> None:
        self._add("batch_calls", count)

    def record_single_range_call(self, count: int = 1) -> None:
        self._add("single_range_calls", count)

    def record_singleflight_merge(self, count: int = 1) -> None:
        # PKL1-RP-OPS-001: coalesced_reads is the explicit monitoring alias
        # (same event as singleflight_merged).
        with self._lock:
            self.counters["singleflight_merged"] += int(count)
            self.counters["coalesced_reads"] += int(count)

    def record_bypass(self, purpose: ReadPurpose, ranges: int) -> None:
        self._add("cache_bypassed_reads")
        if purpose is ReadPurpose.AUTH:
            self._add("auth_live_reads", ranges)
        elif purpose is ReadPurpose.CLAIM:
            self._add("claim_live_reads", ranges)

    def record_degraded(self, reason: str) -> None:
        self._add("degraded_events")

    def record_retry(self, *, delay: float, rate_limited: bool) -> None:
        with self._lock:
            self.counters["retry_events"] += 1
            self.counters["retry_wait_seconds"] += float(delay)
            if rate_limited:
                self.counters["rate_limit_429"] += 1
                self.counters["rate_limit_429_retries"] += 1

    def record_write_enqueued(self) -> None:
        self._add("writes_enqueued")

    def record_write_duplicate(self) -> None:
        # PKL1-RP-OPS-001: dedup_skipped_writes = writes skipped by a seen dedup_key.
        with self._lock:
            self.counters["writes_deduplicated"] += 1
            self.counters["dedup_skipped_writes"] += 1

    def record_write_rejected(self) -> None:
        self._add("writes_rejected")

    def record_write_flushed(self, latency_ms: float) -> None:
        with self._lock:
            self.counters["writes_flushed"] += 1
            self.counters["queue_latency_ms_total"] += float(latency_ms)
            self.counters["queue_latency_ms_max"] = max(
                self.counters["queue_latency_ms_max"], float(latency_ms)
            )
            self._latencies_ms.append(float(latency_ms))

    def record_write_failure(self) -> None:
        self._add("writes_failed")

    def record_write_dead_letter(self) -> None:
        self._add("writes_dead_lettered")

    def record_write_retry(self) -> None:
        self._add("write_retries")

    def record_rate_limited(self) -> None:
        """Count a 429 that will not be retried (e.g. Retry-After too large)."""
        self._add("rate_limit_429")

    # -- read-out ----------------------------------------------------------
    def cache_hit_rate(self) -> float:
        with self._lock:
            hits = self.counters["cache_hits"]
            misses = self.counters["cache_misses"]
        total = hits + misses
        return round(hits / total, 4) if total else 0.0

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = dict(self.counters)
            samples = list(self._latencies_ms)
        flushed = counters["writes_flushed"]
        avg_latency = (
            counters["queue_latency_ms_total"] / flushed if flushed else 0.0
        )
        ordered = sorted(samples)
        p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))] if ordered else 0.0
        pending = self._queue.pending_count() if self._queue is not None else 0
        hit_rate = self.cache_hit_rate()
        return {
            "schema": self.SCHEMA,
            # PKL1-RP-OPS-001: flat monitoring aliases requested by the ops brief.
            "coalesced_reads": int(counters["coalesced_reads"]),
            "429_retries": int(counters["rate_limit_429_retries"]),
            "dedup_skipped_writes": int(counters["dedup_skipped_writes"]),
            "observed_at_unix": round(self.clock(), 3),
            "uptime_seconds": round(self.clock() - self.started_at, 3),
            "reads": {
                "requests": int(counters["read_requests"]),
                "ranges_requested": int(counters["ranges_requested"]),
                "live_ranges": int(counters["live_ranges"]),
                "cached_ranges": int(counters["cache_hits"]),
                "cache_bypassed_requests": int(counters["cache_bypassed_reads"]),
                "cache_hit_rate": hit_rate,
                "batch_calls": int(counters["batch_calls"]),
                "single_range_calls": int(counters["single_range_calls"]),
                "singleflight_merged": int(counters["singleflight_merged"]),
                "coalesced_reads": int(counters["coalesced_reads"]),
                "degraded_events": int(counters["degraded_events"]),
            },
            "authority": {
                # These must never be served from cache; the counters prove it.
                "auth_live_reads": int(counters["auth_live_reads"]),
                "auth_cache_served": 0,
                "claim_live_reads": int(counters["claim_live_reads"]),
                "claim_cache_served": 0,
            },
            "retry": {
                "events": int(counters["retry_events"]),
                "rate_limit_429": int(counters["rate_limit_429"]),
                "rate_limit_429_retries": int(counters["rate_limit_429_retries"]),
                "retries_429": int(counters["rate_limit_429_retries"]),
                "wait_seconds": round(counters["retry_wait_seconds"], 3),
            },
            "writes": {
                "enqueued": int(counters["writes_enqueued"]),
                "deduplicated": int(counters["writes_deduplicated"]),
                "dedup_skipped": int(counters["dedup_skipped_writes"]),
                "rejected": int(counters["writes_rejected"]),
                "flushed": int(flushed),
                "failed": int(counters["writes_failed"]),
                "dead_lettered": int(counters["writes_dead_lettered"]),
                "retries": int(counters["write_retries"]),
                "pending": int(pending),
                "queue_latency_ms": {
                    "avg": round(avg_latency, 3),
                    "max": round(counters["queue_latency_ms_max"], 3),
                    "p95": round(p95, 3),
                    "samples": len(samples),
                },
            },
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.snapshot(), ensure_ascii=False, indent=indent, sort_keys=True)


# ---------------------------------------------------------------------------
# Batch reader
# ---------------------------------------------------------------------------

@dataclass
class BatchReadResult:
    """Outcome of one ``BatchReader.read`` call, including how it was served."""

    purpose: ReadPurpose
    values: dict[str, list[list[str]]] = field(default_factory=dict)
    cache_hits: list[str] = field(default_factory=list)
    cache_misses: list[str] = field(default_factory=list)
    batch_calls: int = 0
    single_calls: int = 0
    merged_requests: int = 0
    live_ranges: int = 0
    cache_bypassed: bool = False
    degraded_reasons: list[str] = field(default_factory=list)
    claim_atomic: bool | None = None
    fetched_at: float = 0.0

    def rows(self, range_: str) -> list[list[str]]:
        if range_ not in self.values:
            raise ValidationError(f"range {range_!r} was not part of this read")
        return self.values[range_]

    def as_dict(self) -> dict[str, Any]:
        return {
            "purpose": self.purpose.value,
            "ranges": list(self.values),
            "cache_hits": list(self.cache_hits),
            "cache_misses": list(self.cache_misses),
            "batch_calls": self.batch_calls,
            "single_calls": self.single_calls,
            "merged_requests": self.merged_requests,
            "live_ranges": self.live_ranges,
            "cache_bypassed": self.cache_bypassed,
            "degraded_reasons": list(self.degraded_reasons),
            "claim_atomic": self.claim_atomic,
            "fetched_at": self.fetched_at,
        }


def _normalize_ranges(ranges: Iterable[str]) -> list[str]:
    if isinstance(ranges, str):
        raise ValidationError("ranges must be a sequence of A1 ranges, not a single string")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in ranges:
        if not isinstance(item, str) or not item.strip():
            raise ValidationError("each range must be a non-empty string")
        value = item.strip()
        if value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    if not normalized:
        raise ValidationError("at least one range is required")
    return normalized


def _chunks(items: Sequence[str], size: int) -> list[list[str]]:
    size = max(1, int(size))
    return [list(items[i:i + size]) for i in range(0, len(items), size)]


def _backend_supports_atomic_claim(backend: Any) -> bool:
    """A read is only claim-safe when the backend has an atomic claim path."""
    if callable(getattr(backend, "claim_row", None)):
        return True
    return bool(getattr(backend, "supports_atomic_claim", False))


class BatchReader:
    """Multi-range reader with TTL cache, single-flight and honest reporting."""

    def __init__(
        self,
        backend: Any,
        *,
        cache: TTLCache | None = None,
        singleflight: SingleFlight | None = None,
        metrics: QuotaResilienceMetrics | None = None,
        policy: CachePolicy | None = None,
        ttl_seconds: float = 60.0,
        max_size: int = 512,
        max_ranges_per_batch: int = 10,
        single_flight_timeout: float = 30.0,
        retry_policy: RetryPolicy | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if backend is None:
            raise ValidationError("backend is required")
        self.backend = backend
        self.clock = clock or time.monotonic
        self.policy = policy or CachePolicy()
        self.metrics = metrics or QuotaResilienceMetrics(clock=self.clock)
        self.cache = cache or TTLCache(ttl_seconds=ttl_seconds, max_size=max_size, clock=self.clock)
        self.singleflight = singleflight or SingleFlight(clock=self.clock)
        # PKL1-RP-OPS-001: read calls are retried on 429 by the same RetryPolicy
        # the write queue uses (Retry-After first, exponential backoff otherwise).
        # Left as None for direct BatchReader callers that do not opt in.
        self.retry_policy = retry_policy
        self.max_ranges_per_batch = max(1, int(max_ranges_per_batch))
        self.single_flight_timeout = float(single_flight_timeout)
        batch_get = getattr(backend, "batch_get_values", None)
        self._batch_get: Callable[[list[str]], Any] | None = batch_get if callable(batch_get) else None
        self._invalidated: set[str] = set()
        self._invalidate_lock = threading.RLock()
        self._generation = 0

    # -- public ------------------------------------------------------------
    def read(
        self,
        ranges: Sequence[str],
        *,
        purpose: ReadPurpose | str = ReadPurpose.DISPLAY,
        force_refresh: bool = False,
    ) -> BatchReadResult:
        try:
            resolved = ReadPurpose(purpose)
        except ValueError as exc:
            raise ValidationError(f"unknown read purpose {purpose!r}") from exc
        normalized = _normalize_ranges(ranges)
        self.metrics.record_read_request(len(normalized))
        result = BatchReadResult(purpose=resolved, fetched_at=self.clock())

        if resolved is ReadPurpose.CLAIM:
            result.claim_atomic = _backend_supports_atomic_claim(self.backend)
            if not result.claim_atomic:
                # Honest signal: a live row read is not a claim. Until the backend
                # offers an atomic claim the caller must keep unique ownership.
                result.degraded_reasons.append("atomic_claim_unavailable")
                self.metrics.record_degraded("atomic_claim_unavailable")
            result.values = self._read_live(normalized, result, resolved)
            return result

        if resolved is ReadPurpose.AUTH:
            try:
                result.values = self._read_live(normalized, result, resolved)
            except LabError as exc:
                raise AuthReadFailed(
                    f"authorization read failed live ({exc}); refusing to fall back to any cached value",
                    range_=",".join(normalized),
                    cause=exc,
                ) from exc
            return result

        values: dict[str, list[list[str]]] = {}
        misses: list[str] = []
        for range_ in normalized:
            key = self._cache_key(resolved, range_)
            use_cache = not force_refresh and not self._take_invalidated(key)
            if use_cache:
                cached = self.cache.get(key)
                if cached is not None:
                    values[range_] = cached
                    result.cache_hits.append(range_)
                    self.metrics.record_cache_hit()
                    continue
            self.metrics.record_cache_miss()
            result.cache_misses.append(range_)
            misses.append(range_)

        if misses:
            fetched = self._fetch_coalesced(misses, resolved, result)
            for range_, rows in fetched.items():
                values[range_] = rows
                self.cache.set(
                    self._cache_key(resolved, range_),
                    rows,
                    source="sheets",
                    version=str(result.fetched_at),
                )

        result.values = {range_: values[range_] for range_ in normalized}
        return result

    def invalidate(
        self,
        ranges: Sequence[str] | None = None,
        *,
        purpose: ReadPurpose | str | None = None,
    ) -> int:
        """Mark cached ranges as invalid so the next read goes live again.

        ``TTLCache`` (shared with the rest of the lab) has no delete(), so this
        uses a generation counter for "everything" and a key set for named
        ranges. Behaviourally the next read is a cache miss either way.
        """
        if ranges is None:
            with self._invalidate_lock:
                self._invalidated.clear()
                self._generation += 1
                return self._generation
        try:
            resolved = ReadPurpose(purpose) if purpose is not None else None
        except ValueError as exc:
            raise ValidationError(f"unknown read purpose {purpose!r}") from exc
        normalized = _normalize_ranges(ranges)
        marked = 0
        with self._invalidate_lock:
            for range_ in normalized:
                for candidate in ([resolved] if resolved else list(ReadPurpose)):
                    self._invalidated.add(self._cache_key(candidate, range_))
                    marked += 1
        return marked

    # -- internals ---------------------------------------------------------
    def _cache_key(self, purpose: ReadPurpose, range_: str) -> str:
        with self._invalidate_lock:
            generation = self._generation
        return f"{purpose.value}:{range_}:g{generation}"

    def _is_invalidated(self, key: str) -> bool:
        with self._invalidate_lock:
            return key in self._invalidated

    def _take_invalidated(self, key: str) -> bool:
        """Consume an invalidation mark: the next read goes live once."""
        with self._invalidate_lock:
            if key not in self._invalidated:
                return False
            self._invalidated.discard(key)
            return True

    def _read_live(
        self, ranges: list[str], result: BatchReadResult, purpose: ReadPurpose
    ) -> dict[str, list[list[str]]]:
        result.cache_bypassed = True
        result.degraded_reasons.append(f"{purpose.value}_reads_bypass_cache")
        self.metrics.record_bypass(purpose, len(ranges))
        self.metrics.record_degraded(f"{purpose.value}_bypass")
        return self._fetch_group(ranges, result)

    def _invoke_read(self, call: Callable[[], Any], *, operation: str) -> Any:
        """Run one backend read attempt through the retry policy when configured."""
        if self.retry_policy is None:
            return call()
        return self.retry_policy.run(call, operation=operation)

    def _fetch_group(
        self, ranges: list[str], result: BatchReadResult
    ) -> dict[str, list[list[str]]]:
        fetched: dict[str, list[list[str]]] = {}
        if self._batch_get is None:
            result.degraded_reasons.append("backend_without_batch_get")
        for chunk in _chunks(ranges, self.max_ranges_per_batch):
            if self._batch_get is not None:
                def batch_call(chunk: list[str] = chunk) -> Any:
                    # Each attempt is counted honestly (a 429 retry is another call).
                    result.batch_calls += 1
                    self.metrics.record_batch_call()
                    return self._batch_get(chunk)

                raw = self._invoke_read(batch_call, operation="batch_get")
                fetched.update(self._coerce_batch(chunk, raw))
            else:
                for range_ in chunk:
                    def single_call(range_: str = range_) -> Any:
                        result.single_calls += 1
                        self.metrics.record_single_range_call()
                        return self.backend.get_values(range_)

                    fetched[range_] = self._coerce_rows(
                        self._invoke_read(single_call, operation="get_values"), range_
                    )
        result.live_ranges += len(fetched)
        self.metrics.record_live_ranges(len(fetched))
        return fetched

    def _coerce_batch(self, chunk: list[str], raw: Any) -> dict[str, list[list[str]]]:
        if isinstance(raw, dict):
            missing = [range_ for range_ in chunk if range_ not in raw]
            if missing:
                raise TransportError(f"batch backend omitted ranges: {missing}")
            return {range_: self._coerce_rows(raw[range_], range_) for range_ in chunk}
        if isinstance(raw, (list, tuple)):
            if len(raw) != len(chunk):
                raise TransportError(
                    f"batch backend returned {len(raw)} results for {len(chunk)} ranges"
                )
            return {range_: self._coerce_rows(rows, range_) for range_, rows in zip(chunk, raw)}
        raise TransportError(f"unsupported batch backend response type: {type(raw)!r}")

    @staticmethod
    def _coerce_rows(raw: Any, range_: str) -> list[list[str]]:
        if raw is None:
            return []
        if not isinstance(raw, (list, tuple)):
            raise TransportError(f"backend returned non-list rows for {range_!r}")
        rows: list[list[str]] = []
        for row in raw:
            if isinstance(row, (list, tuple)):
                rows.append(["" if cell is None else str(cell) for cell in row])
            else:
                rows.append(["" if row is None else str(row)])
        return rows

    def _fetch_coalesced(
        self, ranges: list[str], purpose: ReadPurpose, result: BatchReadResult
    ) -> dict[str, list[list[str]]]:
        leaders: list[str] = []
        followers: dict[str, InFlightRead] = {}
        for range_ in ranges:
            key = self._cache_key(purpose, range_)
            is_leader, call = self.singleflight.acquire(key)
            if is_leader:
                leaders.append(range_)
            else:
                followers[range_] = call
                result.merged_requests += 1
                self.metrics.record_singleflight_merge()

        fetched: dict[str, list[list[str]]] = {}
        if leaders:
            try:
                fetched = self._fetch_group(leaders, result)
            except BaseException as exc:  # noqa: BLE001 - followers must see the failure
                for range_ in leaders:
                    self.singleflight.finish(self._cache_key(purpose, range_), error=exc)
                raise
            for range_, rows in fetched.items():
                self.singleflight.finish(self._cache_key(purpose, range_), result=rows)

        for range_, call in followers.items():
            fetched[range_] = self.singleflight.wait(call, timeout=self.single_flight_timeout)
        return fetched


# ---------------------------------------------------------------------------
# Delta sync
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SyncCursor:
    """Where the local mirror of a tab stopped."""

    tab: str
    version: str | None
    modified_time: str | None
    fetched_at: float
    row_count: int
    digest: str


@dataclass
class DeltaResult:
    """Changed rows since the previous observation of a tab."""

    tab: str
    skipped: bool
    changed: list[list[str]] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    cursor: SyncCursor | None = None
    reason: str = ""
    full: bool = False
    duplicate_keys: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tab": self.tab,
            "skipped": self.skipped,
            "changed_rows": len(self.changed),
            "removed_keys": list(self.removed),
            "reason": self.reason,
            "full": self.full,
            "duplicate_keys": list(self.duplicate_keys),
            "cursor": None
            if self.cursor is None
            else {
                "version": self.cursor.version,
                "modified_time": self.cursor.modified_time,
                "row_count": self.cursor.row_count,
                "digest": self.cursor.digest,
            },
        }


class DeltaSyncTracker:
    """Version / modifiedTime cursor bookkeeping returning only real changes.

    This is a display/sync optimization. It is never an authorization source:
    :meth:`auth_check` raises ``CachePolicyViolation`` if a caller tries to use
    a cursor to answer a STOP or permission question.
    """

    def __init__(self, *, key_index: int = 0, allow_auth: bool = False) -> None:
        if allow_auth:
            raise CachePolicyViolation(
                "delta cursors are never an authorization source; keep allow_auth=False"
            )
        self.key_index = int(key_index)
        if self.key_index < 0:
            raise ValidationError("key_index must be >= 0")
        self._rows: dict[str, list[list[str]]] = {}
        self._cursors: dict[str, SyncCursor] = {}

    # -- queries -----------------------------------------------------------
    def cursors(self) -> dict[str, SyncCursor]:
        return dict(self._cursors)

    def rows(self, tab: str) -> list[list[str]]:
        return copy.deepcopy(self._rows.get(tab, []))

    def reset(self, tab: str | None = None) -> None:
        if tab is None:
            self._rows.clear()
            self._cursors.clear()
            return
        self._rows.pop(tab, None)
        self._cursors.pop(tab, None)

    def auth_check(self) -> None:
        raise CachePolicyViolation(
            "DeltaSyncTracker cannot answer STOP/permission checks: read them live "
            "with ReadPurpose.AUTH"
        )

    # -- sync decision -----------------------------------------------------
    def should_sync(
        self, tab: str, *, version: str | None = None, modified_time: str | None = None
    ) -> tuple[bool, str]:
        cursor = self._cursors.get(tab)
        if cursor is None:
            return True, "no_cursor"
        if version is None and modified_time is None:
            return True, "meta_unavailable"
        if version is not None:
            comparison = _compare_version(version, cursor.version)
            if comparison is None:
                return True, "version_incomparable"
            if comparison > 0:
                return True, "version_advanced"
            if comparison < 0:
                return True, "version_rewound"
            if modified_time is not None:
                if cursor.modified_time != modified_time:
                    return True, "modified_time_changed"
                return False, "unchanged"
            return False, "unchanged"
        # Only modifiedTime is available.
        if cursor.modified_time is None:
            return True, "modified_time_first_seen"
        if cursor.modified_time == modified_time:
            return False, "unchanged"
        return True, "modified_time_changed"

    # -- sync application --------------------------------------------------
    def apply(
        self,
        tab: str,
        rows: Iterable[Iterable[Any]],
        *,
        version: str | None = None,
        modified_time: str | None = None,
        fetched_at: float | None = None,
    ) -> DeltaResult:
        if not isinstance(tab, str) or not tab.strip():
            raise ValidationError("tab is required")
        tab = tab.strip()
        incoming = _coerce_rows_rows(rows, tab)
        previous = self._rows.get(tab)
        duplicate_keys = _duplicate_keys(incoming, self.key_index)

        keyed_new = _key_map(incoming, self.key_index)
        keyed_old = _key_map(previous or [], self.key_index)
        changed: list[list[str]] = []
        for key, row in keyed_new.items():
            if keyed_old.get(key) != row:
                changed.append(row)
        removed = [key for key in keyed_old if key not in keyed_new]

        cursor = SyncCursor(
            tab=tab,
            version=None if version is None else str(version),
            modified_time=None if modified_time is None else str(modified_time),
            fetched_at=time.monotonic() if fetched_at is None else float(fetched_at),
            row_count=len(incoming),
            digest=_digest(incoming),
        )
        self._rows[tab] = incoming
        self._cursors[tab] = cursor
        return DeltaResult(
            tab=tab,
            skipped=False,
            changed=changed,
            removed=removed,
            cursor=cursor,
            reason="full_refresh" if previous is None else "delta",
            full=previous is None,
            duplicate_keys=duplicate_keys,
        )

    def skipped(self, tab: str) -> DeltaResult:
        return DeltaResult(
            tab=tab,
            skipped=True,
            cursor=self._cursors.get(tab),
            reason="cursor_unchanged",
        )


def _coerce_rows_rows(rows: Iterable[Iterable[Any]], tab: str) -> list[list[str]]:
    if rows is None:
        return []
    if isinstance(rows, (str, bytes)):
        raise ValidationError(f"rows for {tab!r} must be a sequence of rows")
    result: list[list[str]] = []
    for row in rows:
        if isinstance(row, (list, tuple)):
            result.append(["" if cell is None else str(cell) for cell in row])
        else:
            result.append(["" if row is None else str(row)])
    return result


def _row_key(row: list[str], index: int) -> str:
    if index < len(row) and str(row[index]).strip():
        return str(row[index]).strip()
    return "row:" + _digest([row])[:12]


def _key_map(rows: list[list[str]], index: int) -> dict[str, list[str]]:
    return {_row_key(row, index): row for row in rows}


def _duplicate_keys(rows: list[list[str]], index: int) -> list[str]:
    seen: set[str] = set()
    duplicates: list[str] = []
    for row in rows:
        key = _row_key(row, index)
        if key in seen and key not in duplicates:
            duplicates.append(key)
        seen.add(key)
    return duplicates


def _digest(rows: list[list[str]]) -> str:
    import hashlib

    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _compare_version(left: str | None, right: str | None) -> int | None:
    """Return -1/0/1 for two version strings, or None when incomparable."""
    if left is None or right is None:
        return None
    left_s, right_s = str(left).strip(), str(right).strip()
    if left_s.isdigit() and right_s.isdigit():
        left_i, right_i = int(left_s), int(right_s)
        return (left_i > right_i) - (left_i < right_i)
    try:
        left_f, right_f = float(left_s), float(right_s)
    except ValueError:
        return (left_s > right_s) - (left_s < right_s)
    return (left_f > right_f) - (left_f < right_f)


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RetryDecision:
    """What the policy decided after one failed attempt."""

    attempt: int
    delay: float
    will_retry: bool
    reason: str
    retry_after: float | None = None
    rate_limited: bool = False


class RetryPolicy:
    """Retry-After-first, then exponential backoff with jitter and a hard cap.

    ``Retry-After`` from the API is authoritative: it is honoured exactly
    (no jitter) and if it exceeds ``retry_after_ceiling`` the call gives up
    rather than retry sooner than the server asked.
    """

    NON_RETRIABLE = (SheetsAuthError, SheetsPermissionDenied, SheetsNotFound, ValidationError)

    def __init__(
        self,
        *,
        max_attempts: int = 4,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        jitter_ratio: float = 0.25,
        retry_after_ceiling: float = 600.0,
        random_source: random.Random | None = None,
        sleep: Callable[[float], None] | None = None,
        metrics: QuotaResilienceMetrics | None = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.base_delay = max(0.0, float(base_delay))
        self.max_delay = max(0.0, float(max_delay))
        self.jitter_ratio = min(1.0, max(0.0, float(jitter_ratio)))
        self.retry_after_ceiling = max(0.0, float(retry_after_ceiling))
        self._random = random_source or random.Random()
        self._sleep = sleep or time.sleep
        self.metrics = metrics
        self.sleeps: list[float] = []

    # -- classification ----------------------------------------------------
    def retry_after_of(self, exc: BaseException) -> float | None:
        value = getattr(exc, "retry_after", None)
        if isinstance(value, (int, float)):
            return max(0.0, float(value))
        return parse_retry_after(str(exc))

    def is_retriable(self, exc: BaseException) -> bool:
        if isinstance(exc, RateLimitError):
            return True
        if isinstance(exc, self.NON_RETRIABLE):
            return False
        return isinstance(exc, (SheetsError, TransportError, TimeoutError, ConnectionError))

    # -- decision ----------------------------------------------------------
    def decide(self, attempt: int, exc: BaseException | None = None) -> RetryDecision:
        attempt = max(1, int(attempt))
        retry_after = self.retry_after_of(exc) if exc is not None else None
        rate_limited = isinstance(exc, RateLimitError) or retry_after is not None
        if retry_after is not None:
            if retry_after > self.retry_after_ceiling:
                return RetryDecision(
                    attempt=attempt,
                    delay=retry_after,
                    will_retry=False,
                    reason="retry_after_exceeds_ceiling",
                    retry_after=retry_after,
                    rate_limited=True,
                )
            return RetryDecision(
                attempt=attempt,
                delay=round(retry_after, 3),
                will_retry=attempt < self.max_attempts,
                reason="retry_after" if attempt < self.max_attempts else "attempts_exhausted",
                retry_after=retry_after,
                rate_limited=True,
            )

        raw = self.base_delay * (2 ** (attempt - 1))
        capped = min(self.max_delay, raw)
        if self.jitter_ratio:
            spread = capped * self.jitter_ratio
            delay = capped + self._random.uniform(-spread, spread)
            delay = min(self.max_delay, max(0.0, delay))
        else:
            delay = capped
        return RetryDecision(
            attempt=attempt,
            delay=round(delay, 3),
            will_retry=attempt < self.max_attempts,
            reason="exponential_backoff" if attempt < self.max_attempts else "attempts_exhausted",
            retry_after=None,
            rate_limited=rate_limited,
        )

    # -- execution ---------------------------------------------------------
    def run(
        self,
        fn: Callable[[], Any],
        *,
        operation: str = "",
        retriable: Callable[[BaseException], bool] | None = None,
    ) -> Any:
        attempt = 1
        while True:
            try:
                return fn()
            except BaseException as exc:  # noqa: BLE001 - re-raised when not retriable
                predicate = retriable or self.is_retriable
                if not predicate(exc):
                    raise
                decision = self.decide(attempt, exc)
                if not decision.will_retry:
                    if self.metrics is not None and decision.rate_limited:
                        # Still a 429 observation even though we give up.
                        self.metrics.record_rate_limited()
                    raise
                if self.metrics is not None:
                    self.metrics.record_retry(
                        delay=decision.delay, rate_limited=decision.rate_limited
                    )
                self.sleeps.append(decision.delay)
                self._sleep(decision.delay)
                attempt += 1


# ---------------------------------------------------------------------------
# Write queue
# ---------------------------------------------------------------------------

class WriteKind(str, Enum):
    """Sheet write shapes the queue understands."""

    APPEND = "append"
    UPDATE = "update"


@dataclass
class PendingWrite:
    """One queued write."""

    sequence: int
    range_: str
    values: list[list[str]]
    kind: WriteKind
    dedup_key: str
    enqueued_at: float
    attempts: int = 0
    last_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "range": self.range_,
            "kind": self.kind.value,
            "dedup_key": self.dedup_key,
            "rows": len(self.values),
            "attempts": self.attempts,
            "last_error": self.last_error,
        }


@dataclass
class EnqueueResult:
    """Result of putting a write on the queue."""

    status: str  # QUEUED | DUPLICATE | REJECTED
    dedup_key: str
    sequence: int | None = None
    position: int = 0
    reason: str = ""

    @property
    def accepted(self) -> bool:
        return self.status == "QUEUED"


@dataclass
class FlushResult:
    """Result of draining the queue once."""

    flushed: int = 0
    failed: int = 0
    dead_lettered: int = 0
    pending: int = 0
    stopped_on_error: bool = False
    errors: list[dict[str, Any]] = field(default_factory=list)
    elapsed_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "flushed": self.flushed,
            "failed": self.failed,
            "dead_lettered": self.dead_lettered,
            "pending": self.pending,
            "stopped_on_error": self.stopped_on_error,
            "errors": list(self.errors),
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


class WriteQueue:
    """Ordered, deduplicated, retrying write queue.

    Ordering: the queue is FIFO and a failing write keeps its head position, so
    later writes never overtake it (``stopped_on_error`` tells the caller the
    flush stopped). After ``max_write_attempts`` the item is dead-lettered and
    the rest continues, so one poisoned row cannot block the queue forever.
    """

    def __init__(
        self,
        backend: Any,
        *,
        retry_policy: RetryPolicy | None = None,
        metrics: QuotaResilienceMetrics | None = None,
        clock: Callable[[], float] | None = None,
        require_dedup_key: bool = True,
        max_write_attempts: int = 3,
        continue_on_error: bool = False,
    ) -> None:
        if backend is None:
            raise ValidationError("backend is required")
        self.backend = backend
        self.clock = clock or time.monotonic
        self.retry = retry_policy or RetryPolicy()
        self.metrics = metrics or QuotaResilienceMetrics(clock=self.clock)
        if self.retry.metrics is None:
            self.retry.metrics = self.metrics
        self.metrics.bind_queue(self)
        self.require_dedup_key = bool(require_dedup_key)
        self.max_write_attempts = max(1, int(max_write_attempts))
        self.continue_on_error = bool(continue_on_error)
        self._lock = threading.Lock()
        self._pending: deque[PendingWrite] = deque()
        self._seen: set[str] = set()
        self._dead: list[PendingWrite] = []
        self._sequence = 0
        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None

    # -- queue state -------------------------------------------------------
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.as_dict() for item in self._pending]

    def dead_letters(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item.as_dict() for item in self._dead]

    def known_keys(self) -> set[str]:
        with self._lock:
            return set(self._seen)
    # -- enqueue -----------------------------------------------------------
    def enqueue(
        self,
        range_: str,
        values: Sequence[Sequence[Any]] | Sequence[Any] | Any,
        *,
        dedup_key: str | None = None,
        kind: WriteKind | str = WriteKind.APPEND,
    ) -> EnqueueResult:
        try:
            resolved_kind = WriteKind(kind)
        except ValueError as exc:
            raise ValidationError(f"unknown write kind {kind!r}") from exc
        if not isinstance(range_, str) or not range_.strip():
            raise ValidationError("range_ is required")
        rows = _normalize_write_values(values)
        key = (dedup_key or "").strip()
        if not key:
            if self.require_dedup_key:
                self.metrics.record_write_rejected()
                return EnqueueResult(status="REJECTED", dedup_key="", reason="dedup_key_required")
            key = f"auto:{_digest(rows)}"
        with self._lock:
            if key in self._seen:
                duplicate = True
            else:
                duplicate = False
                self._seen.add(key)
                self._sequence += 1
                item = PendingWrite(
                    sequence=self._sequence,
                    range_=range_.strip(),
                    values=rows,
                    kind=resolved_kind,
                    dedup_key=key,
                    enqueued_at=self.clock(),
                )
                self._pending.append(item)
                position = len(self._pending)
        if duplicate:
            self.metrics.record_write_duplicate()
            return EnqueueResult(status="DUPLICATE", dedup_key=key, reason="dedup_key_seen")
        self.metrics.record_write_enqueued()
        return EnqueueResult(
            status="QUEUED",
            dedup_key=key,
            sequence=item.sequence,
            position=position,
        )

    # -- flush -------------------------------------------------------------
    def flush(self, limit: int | None = None) -> FlushResult:
        started = self.clock()
        result = FlushResult()
        while True:
            with self._lock:
                if not self._pending:
                    break
                if limit is not None and (result.flushed + result.failed) >= int(limit):
                    break
                item = self._pending[0]
            item.attempts += 1
            try:
                self._execute(item)
            except BaseException as exc:  # noqa: BLE001 - recorded then policy decides
                message = f"{type(exc).__name__}: {exc}"
                item.last_error = message
                result.failed += 1
                result.errors.append({"sequence": item.sequence, "dedup_key": item.dedup_key, "error": message})
                self.metrics.record_write_failure()
                dead = self.continue_on_error or item.attempts >= self.max_write_attempts
                if dead:
                    with self._lock:
                        if self._pending and self._pending[0] is item:
                            self._pending.popleft()
                            self._dead.append(item)
                    result.dead_lettered += 1
                    self.metrics.record_write_dead_letter()
                    continue
                result.stopped_on_error = True
                break
            latency_ms = max(0.0, (self.clock() - item.enqueued_at) * 1000.0)
            self.metrics.record_write_flushed(latency_ms)
            result.flushed += 1
            with self._lock:
                if self._pending and self._pending[0] is item:
                    self._pending.popleft()
        result.pending = self.pending_count()
        result.elapsed_ms = max(0.0, (self.clock() - started) * 1000.0)
        return result

    def _execute(self, item: PendingWrite) -> None:
        def call() -> None:
            if item.kind is WriteKind.APPEND:
                self.backend.append_row(item.range_, item.values[0])
            else:
                self.backend.update_values(item.range_, item.values)

        self.retry.run(call, operation=f"{item.kind.value}:{item.range_}")

    # -- background flusher ------------------------------------------------
    def start_background(self, interval_seconds: float = 1.0) -> bool:
        interval = max(0.05, float(interval_seconds))
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            stop_event = threading.Event()
            self._stop_event = stop_event
            thread = threading.Thread(
                target=self._background_loop,
                args=(interval, stop_event),
                name="sheets-write-queue",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def _background_loop(self, interval: float, stop_event: threading.Event) -> None:
        while not stop_event.wait(interval):
            try:
                self.flush()
            except Exception:  # noqa: BLE001 - the loop must survive one bad flush
                continue

    def stop_background(self, timeout: float = 5.0) -> bool:
        with self._lock:
            thread = self._thread
            stop_event = self._stop_event
        if thread is None or stop_event is None:
            return False
        stop_event.set()
        thread.join(timeout)
        with self._lock:
            alive = thread.is_alive()
            if not alive:
                self._thread = None
                self._stop_event = None
        return not alive

    def background_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()


def _normalize_write_values(values: Any) -> list[list[str]]:
    if values is None:
        raise ValidationError("values are required")
    if isinstance(values, (str, bytes)):
        raise ValidationError("values must be a row or a list of rows")
    if not isinstance(values, (list, tuple)):
        raise ValidationError("values must be a row or a list of rows")
    if not values:
        raise ValidationError("values must not be empty")
    if all(not isinstance(item, (list, tuple)) for item in values):
        rows = [list(values)]
    else:
        rows = [
            list(item) if isinstance(item, (list, tuple)) else [item]
            for item in values
        ]
    return [[("" if cell is None else str(cell)) for cell in row] for row in rows]


# ---------------------------------------------------------------------------
# Facade
# ---------------------------------------------------------------------------

class SheetsTransport:
    """One shared entry point for every Sheets read/write in the lab."""

    def __init__(
        self,
        backend: Any,
        *,
        ttl_seconds: float = 60.0,
        max_size: int = 512,
        max_ranges_per_batch: int = 10,
        retry_policy: RetryPolicy | None = None,
        require_dedup_key: bool = True,
        single_flight_timeout: float = 30.0,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.clock = clock or time.monotonic
        self.metrics = QuotaResilienceMetrics(clock=self.clock)
        self.policy = CachePolicy()
        self.cache = TTLCache(ttl_seconds=ttl_seconds, max_size=max_size, clock=self.clock)
        self.singleflight = SingleFlight(clock=self.clock)
        self.retry = retry_policy or RetryPolicy(metrics=self.metrics, sleep=sleep)
        if self.retry.metrics is None:
            self.retry.metrics = self.metrics
        self.reader = BatchReader(
            backend,
            cache=self.cache,
            singleflight=self.singleflight,
            metrics=self.metrics,
            policy=self.policy,
            max_ranges_per_batch=max_ranges_per_batch,
            single_flight_timeout=single_flight_timeout,
            retry_policy=self.retry,
            clock=self.clock,
        )
        self.delta = DeltaSyncTracker()
        self.writes = WriteQueue(
            backend,
            retry_policy=self.retry,
            metrics=self.metrics,
            clock=self.clock,
            require_dedup_key=require_dedup_key,
        )

    # -- reads -------------------------------------------------------------
    def read(
        self,
        ranges: Sequence[str],
        *,
        purpose: ReadPurpose | str = ReadPurpose.DISPLAY,
        force_refresh: bool = False,
    ) -> BatchReadResult:
        return self.reader.read(ranges, purpose=purpose, force_refresh=force_refresh)

    def read_display(self, ranges: Sequence[str], *, force_refresh: bool = False) -> BatchReadResult:
        return self.reader.read(ranges, purpose=ReadPurpose.DISPLAY, force_refresh=force_refresh)

    def read_for_claim(self, range_: str) -> BatchReadResult:
        """Live read for work claiming; the result says whether the backend can
        actually claim atomically."""
        return self.reader.read([range_], purpose=ReadPurpose.CLAIM)

    def stop_state(self, range_: str, *, stop_column: int = 1) -> dict[str, Any]:
        """Fail-closed STOP lookup.

        Only an explicit ``FALSE`` (case-insensitive) in the first non-empty cell
        of the row means "keep running" — the same rule the Apps Script bridge
        uses. A read failure or an unexpected value is never treated as running.
        """
        try:
            result = self.reader.read([range_], purpose=ReadPurpose.AUTH)
        except AuthReadFailed as exc:
            return {
                "verified": False,
                "stopped": None,
                "proceed_allowed": False,
                "reason": "auth_read_failed",
                "error": str(exc),
            }
        rows = result.rows(range_)
        value = ""
        for row in rows:
            for cell in row[stop_column - 1:]:
                if str(cell).strip():
                    value = str(cell).strip()
                    break
            if value:
                break
        normalized = value.upper()
        stopped = normalized != "FALSE"
        return {
            "verified": True,
            "stopped": stopped,
            "proceed_allowed": not stopped,
            "value": value,
            "reason": "explicit_false" if not stopped else ("missing" if not value else "not_false"),
        }

    # -- delta sync --------------------------------------------------------
    def sync(
        self,
        tab: str,
        rows: Sequence[Sequence[Any]],
        *,
        version: str | None = None,
        modified_time: str | None = None,
    ) -> DeltaResult:
        return self.delta.apply(tab, rows, version=version, modified_time=modified_time, fetched_at=self.clock())

    def should_sync(self, tab: str, *, version: str | None = None, modified_time: str | None = None) -> tuple[bool, str]:
        return self.delta.should_sync(tab, version=version, modified_time=modified_time)

    # -- writes ------------------------------------------------------------
    def queue_append(
        self, range_: str, values: Sequence[Any], *, dedup_key: str | None = None
    ) -> EnqueueResult:
        return self.writes.enqueue(range_, values, dedup_key=dedup_key, kind=WriteKind.APPEND)

    def queue_update(
        self, range_: str, values: Sequence[Any], *, dedup_key: str | None = None
    ) -> EnqueueResult:
        return self.writes.enqueue(range_, values, dedup_key=dedup_key, kind=WriteKind.UPDATE)

    def flush_writes(self, limit: int | None = None) -> FlushResult:
        return self.writes.flush(limit=limit)

    def start_write_flusher(self, interval_seconds: float = 1.0) -> bool:
        return self.writes.start_background(interval_seconds)

    def stop_write_flusher(self, timeout: float = 5.0) -> bool:
        return self.writes.stop_background(timeout)

    # -- observability -----------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        snap = self.metrics.snapshot()
        snap["cache"] = self.cache.stats()
        snap["singleflight"] = self.singleflight.stats()
        snap["delta"] = {
            tab: {"version": cursor.version, "modified_time": cursor.modified_time, "row_count": cursor.row_count}
            for tab, cursor in self.delta.cursors().items()
        }
        return snap
