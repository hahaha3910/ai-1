"""Tests for the quota-resilient Sheets transport (mock, in-memory only).

Every backend here is an invented in-memory double: these are **mock
measurements**, not live Google quota measurements. They prove the transport's
own rules (cache/authority/order/backoff) and say nothing about real API latency.
"""
from __future__ import annotations

import json
import random
import threading
import time
import unittest

from lab.errors import ValidationError
from lab.optimization import TTLCache
from lab.sheets_bridge import MemorySheetsBackend, RateLimitError, SheetsAuthError, SheetsError
from lab.sheets_transport import (
    AuthReadFailed,
    BatchReader,
    CachePolicy,
    CachePolicyViolation,
    DeltaSyncTracker,
    QuotaResilienceMetrics,
    ReadPurpose,
    RetryPolicy,
    SheetsTransport,
    SingleFlight,
    TransportError,
    WriteKind,
    WriteQueue,
)
from tests.support import FakeClock

RANGE_A = "MESSAGES!A1:C3"
RANGE_B = "TASK!A1:J2"
RANGE_C = "AGENTS!A1:H2"


def seeded():
    return {
        "MESSAGES": [
            ["msg_id", "sender_id", "content"],
            ["MSG-1", "pickle-1", "hello"],
            ["MSG-2", "chatgpt", "world"],
        ],
        "TASK": [
            ["id", "status"],
            ["T-1", "OPEN"],
        ],
        "AGENTS": [
            ["agent_id", "name"],
            ["pickle-1", "Pickle-1"],
        ],
    }


class BatchBackend(MemorySheetsBackend):
    """In-memory backend that also offers a batch read path."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.batch_calls: list[list[str]] = []

    def batch_get_values(self, ranges):
        self.batch_calls.append(list(ranges))
        return {range_: super(BatchBackend, self).get_values(range_) for range_ in ranges}


class BlockingBackend(MemorySheetsBackend):
    """Backend whose reads block until ``release`` so concurrency can be observed."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = threading.Event()
        self.release = threading.Event()

    def get_values(self, range_):
        self.started.set()
        self.release.wait(5.0)
        return super().get_values(range_)


def release_soon(backend: BlockingBackend, delay: float = 0.2) -> threading.Thread:
    def run():
        backend.started.wait(2.0)
        time.sleep(delay)
        backend.release.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# Cache policy
# ---------------------------------------------------------------------------

class CachePolicyTests(unittest.TestCase):
    def test_default_policy_is_safe(self):
        policy = CachePolicy()
        self.assertFalse(policy.allow_stale_for_auth)
        self.assertFalse(policy.allow_cache_for_claim)
        self.assertEqual(policy.cacheable_purposes, (ReadPurpose.DISPLAY, ReadPurpose.SYNC))

    def test_stale_auth_cannot_be_enabled(self):
        with self.assertRaises(CachePolicyViolation):
            CachePolicy(allow_stale_for_auth=True)

    def test_cached_claim_cannot_be_enabled(self):
        with self.assertRaises(CachePolicyViolation):
            CachePolicy(allow_cache_for_claim=True)

    def test_delta_tracker_refuses_to_be_an_auth_source(self):
        self.assertRaises(CachePolicyViolation, DeltaSyncTracker().auth_check)

    def test_delta_tracker_refuses_allow_auth_flag(self):
        with self.assertRaises(CachePolicyViolation):
            DeltaSyncTracker(allow_auth=True)


# ---------------------------------------------------------------------------
# Batch reader: cache behaviour
# ---------------------------------------------------------------------------

class BatchReaderCacheTests(unittest.TestCase):
    def test_second_read_is_a_cache_hit(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=60)
        first = reader.read([RANGE_A])
        second = reader.read([RANGE_A])
        self.assertEqual(backend.read_count, 1)
        self.assertTrue(first.cache_misses)
        self.assertEqual(second.cache_hits, [RANGE_A])
        self.assertEqual(second.values[RANGE_A][1][0], "MSG-1")

    def test_force_refresh_bypasses_the_cache(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=60)
        reader.read([RANGE_A])
        reader.read([RANGE_A], force_refresh=True)
        self.assertEqual(backend.read_count, 2)

    def test_expired_entry_is_refetched(self):
        clock = FakeClock()
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=10, clock=clock.now)
        reader.read([RANGE_A])
        clock.advance(11)
        result = reader.read([RANGE_A])
        self.assertEqual(backend.read_count, 2)
        self.assertEqual(result.cache_hits, [])

    def test_invalidate_by_range_forces_a_live_read(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A, RANGE_B])
        marked = reader.invalidate([RANGE_A])
        self.assertGreaterEqual(marked, 1)
        reader.read([RANGE_A, RANGE_B])
        self.assertEqual(backend.read_count, 3)  # 2 live + 1 refetched range

    def test_invalidate_all_bumps_generation(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A])
        reader.invalidate()
        result = reader.read([RANGE_A])
        self.assertEqual(backend.read_count, 2)
        self.assertEqual(result.cache_hits, [])

    def test_cached_value_is_a_copy(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        first = reader.read([RANGE_A])
        first.values[RANGE_A][1][0] = "tampered"
        second = reader.read([RANGE_A])
        self.assertEqual(second.values[RANGE_A][1][0], "MSG-1")

    def test_duplicate_ranges_are_read_once(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=60)
        result = reader.read([RANGE_A, RANGE_A, " " + RANGE_A + " "])
        self.assertEqual(list(result.values), [RANGE_A])
        self.assertEqual(backend.read_count, 1)

    def test_empty_or_malformed_ranges_are_rejected(self):
        reader = BatchReader(MemorySheetsBackend(seeded()))
        with self.assertRaises(ValidationError):
            reader.read([])
        with self.assertRaises(ValidationError):
            reader.read(RANGE_A)  # a bare string is ambiguous
        with self.assertRaises(ValidationError):
            reader.read(["   "])

    def test_unknown_purpose_is_rejected(self):
        reader = BatchReader(MemorySheetsBackend(seeded()))
        with self.assertRaises(ValidationError):
            reader.read([RANGE_A], purpose="everything")


# ---------------------------------------------------------------------------
# Batch reader: API call shape
# ---------------------------------------------------------------------------

class BatchReaderBatchCallTests(unittest.TestCase):
    def test_batch_backend_is_called_once_for_three_ranges(self):
        backend = BatchBackend(seeded())
        reader = BatchReader(backend, max_ranges_per_batch=10)
        result = reader.read([RANGE_A, RANGE_B, RANGE_C])
        self.assertEqual(len(backend.batch_calls), 1)
        self.assertEqual(backend.batch_calls[0], [RANGE_A, RANGE_B, RANGE_C])
        self.assertEqual(result.batch_calls, 1)
        self.assertEqual(result.single_calls, 0)
        self.assertEqual(set(result.values), {RANGE_A, RANGE_B, RANGE_C})

    def test_ranges_are_chunked(self):
        backend = BatchBackend(seeded())
        reader = BatchReader(backend, max_ranges_per_batch=2)
        result = reader.read([RANGE_A, RANGE_B, RANGE_C])
        self.assertEqual(len(backend.batch_calls), 2)
        self.assertEqual([len(chunk) for chunk in backend.batch_calls], [2, 1])
        self.assertEqual(result.batch_calls, 2)

    def test_single_range_still_uses_the_batch_path(self):
        backend = BatchBackend(seeded())
        reader = BatchReader(backend, max_ranges_per_batch=10)
        result = reader.read([RANGE_A])
        self.assertEqual(backend.batch_calls, [[RANGE_A]])
        self.assertEqual(result.batch_calls, 1)
        self.assertNotIn("single_range_batch_skipped", result.degraded_reasons)

    def test_backend_without_batch_degrades_honestly(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend)
        result = reader.read([RANGE_A, RANGE_B])
        self.assertIn("backend_without_batch_get", result.degraded_reasons)
        self.assertEqual(result.single_calls, 2)

    def test_batch_response_with_wrong_length_raises(self):
        class ShortBatch(MemorySheetsBackend):
            def batch_get_values(self, ranges):
                return []

        reader = BatchReader(ShortBatch(seeded()))
        with self.assertRaises(TransportError):
            reader.read([RANGE_A, RANGE_B])

    def test_batch_response_missing_a_range_raises(self):
        class MissingBatch(MemorySheetsBackend):
            def batch_get_values(self, ranges):
                return {ranges[0]: [["only"]]}

        reader = BatchReader(MissingBatch(seeded()))
        with self.assertRaises(TransportError):
            reader.read([RANGE_A, RANGE_B])


# ---------------------------------------------------------------------------
# Authority: AUTH and CLAIM must never use the cache
# ---------------------------------------------------------------------------

class AuthorityTests(unittest.TestCase):
    def test_auth_reads_always_go_live(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A])  # warm the display cache
        first = reader.read([RANGE_A], purpose=ReadPurpose.AUTH)
        second = reader.read([RANGE_A], purpose=ReadPurpose.AUTH)
        self.assertEqual(backend.read_count, 3)
        self.assertTrue(first.cache_bypassed)
        self.assertTrue(second.cache_bypassed)
        self.assertIn("auth_reads_bypass_cache", second.degraded_reasons)

    def test_auth_reads_do_not_write_the_cache(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A], purpose=ReadPurpose.AUTH)
        self.assertEqual(reader.cache.stats()["entries"], 0)

    def test_auth_read_failure_fails_closed_and_never_falls_back(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A])  # a cached display value exists
        backend.fail_read_tabs = {"MESSAGES"}
        with self.assertRaises(AuthReadFailed):
            reader.read([RANGE_A], purpose=ReadPurpose.AUTH)

    def test_auth_reads_are_not_coalesced(self):
        backend = BlockingBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)

        def leader():
            reader.read([RANGE_A], purpose=ReadPurpose.AUTH)

        thread = threading.Thread(target=leader, daemon=True)
        thread.start()
        backend.started.wait(2.0)
        release_soon(backend)
        reader.read([RANGE_A], purpose=ReadPurpose.AUTH)
        thread.join(5.0)
        self.assertEqual(backend.read_count, 2)
        self.assertEqual(reader.singleflight.stats()["merged"], 0)

    def test_claim_read_ignores_a_warm_cache(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A])
        result = reader.read([RANGE_A], purpose=ReadPurpose.CLAIM)
        self.assertEqual(backend.read_count, 2)
        self.assertTrue(result.cache_bypassed)
        self.assertFalse(result.claim_atomic)
        self.assertIn("atomic_claim_unavailable", result.degraded_reasons)

    def test_claim_read_is_never_cached(self):
        backend = MemorySheetsBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)
        reader.read([RANGE_A], purpose=ReadPurpose.CLAIM)
        self.assertEqual(reader.cache.stats()["entries"], 0)

    def test_claim_atomic_flag_follows_the_backend(self):
        class ClaimingBackend(MemorySheetsBackend):
            supports_atomic_claim = True

        reader = BatchReader(ClaimingBackend(seeded()))
        result = reader.read([RANGE_A], purpose=ReadPurpose.CLAIM)
        self.assertTrue(result.claim_atomic)

    def test_claim_backend_with_claim_row_is_atomic(self):
        class ClaimRowBackend(MemorySheetsBackend):
            def claim_row(self, range_, owner):  # pragma: no cover - presence only
                return True

        reader = BatchReader(ClaimRowBackend(seeded()))
        self.assertTrue(reader.read([RANGE_A], purpose=ReadPurpose.CLAIM).claim_atomic)

    def test_metrics_show_zero_cache_served_for_authority(self):
        transport = SheetsTransport(MemorySheetsBackend(seeded()), ttl_seconds=600)
        transport.read_display([RANGE_A])
        transport.read_for_claim(RANGE_A)
        transport.stop_state("TASK!B2:B2")
        authority = transport.snapshot()["authority"]
        self.assertEqual(authority["auth_cache_served"], 0)
        self.assertEqual(authority["claim_cache_served"], 0)
        self.assertEqual(authority["claim_live_reads"], 1)
        self.assertEqual(authority["auth_live_reads"], 1)


def result_degraded(result):  # pragma: no cover - helper kept simple
    return result.degraded_reasons


# ---------------------------------------------------------------------------
# Single-flight
# ---------------------------------------------------------------------------

class SingleFlightTests(unittest.TestCase):
    def test_concurrent_identical_reads_share_one_live_fetch(self):
        backend = BlockingBackend(seeded())
        reader = BatchReader(backend, ttl_seconds=600)

        def follower():
            return reader.read([RANGE_A])

        thread = threading.Thread(target=follower, daemon=True)
        thread.start()
        backend.started.wait(2.0)
        release_soon(backend)
        result = reader.read([RANGE_A])
        thread.join(5.0)
        self.assertEqual(backend.read_count, 1)
        self.assertEqual(result.merged_requests, 1)
        self.assertEqual(reader.singleflight.stats()["merged"], 1)

    def test_leader_error_reaches_the_follower(self):
        flights = SingleFlight()
        leader, call = flights.acquire("k")
        self.assertTrue(leader)
        result: list[BaseException] = []

        def follower():
            try:
                flights.wait(call, timeout=5)
            except BaseException as exc:  # noqa: BLE001 - asserted below
                result.append(exc)

        thread = threading.Thread(target=follower, daemon=True)
        thread.start()
        flights.finish("k", error=SheetsError("boom"))
        thread.join(5.0)
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], SheetsError)

    def test_run_is_sequential_and_not_coalesced(self):
        flights = SingleFlight()
        calls: list[int] = []
        self.assertEqual(flights.run("k", lambda: calls.append(1) or "v"), "v")
        self.assertEqual(flights.run("k", lambda: calls.append(1) or "v"), "v")
        self.assertEqual(len(calls), 2)  # sequential calls are not coalesced

    def test_wait_times_out_when_the_leader_never_finishes(self):
        flights = SingleFlight()
        leader, call = flights.acquire("k")
        self.assertTrue(leader)
        with self.assertRaises(TransportError):
            flights.wait(call, timeout=0.01)
        self.assertEqual(flights.stats()["timeouts"], 1)


# ---------------------------------------------------------------------------
# Delta sync
# ---------------------------------------------------------------------------

class DeltaSyncTests(unittest.TestCase):
    def setUp(self):
        self.tracker = DeltaSyncTracker()

    def test_first_sync_is_a_full_refresh(self):
        result = self.tracker.apply("TASK", [["T-1", "OPEN"]], version="1", modified_time="2026-12-16T00:00:00Z")
        self.assertTrue(result.full)
        self.assertEqual(result.reason, "full_refresh")
        self.assertEqual(result.changed, [["T-1", "OPEN"]])
        self.assertEqual(result.cursor.version, "1")

    def test_unchanged_meta_skips_the_fetch(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="3", modified_time="t1")
        should, reason = self.tracker.should_sync("TASK", version="3", modified_time="t1")
        self.assertFalse(should)
        self.assertEqual(reason, "unchanged")

    def test_new_tab_must_sync(self):
        self.assertEqual(self.tracker.should_sync("TASK", version="1"), (True, "no_cursor"))

    def test_missing_meta_never_skips(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="3", modified_time="t1")
        self.assertEqual(self.tracker.should_sync("TASK"), (True, "meta_unavailable"))

    def test_version_advance_and_delta_rows(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"], ["T-2", "OPEN"]], version="1", modified_time="t1")
        should, reason = self.tracker.should_sync("TASK", version="2", modified_time="t2")
        self.assertTrue(should)
        self.assertEqual(reason, "version_advanced")
        result = self.tracker.apply(
            "TASK", [["T-1", "DONE"], ["T-3", "OPEN"]], version="2", modified_time="t2"
        )
        self.assertEqual(result.changed, [["T-1", "DONE"], ["T-3", "OPEN"]])
        self.assertEqual(result.removed, ["T-2"])
        self.assertFalse(result.full)

    def test_rewound_version_forces_a_full_sync(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="5", modified_time="t5")
        self.assertEqual(self.tracker.should_sync("TASK", version="4"), (True, "version_rewound"))

    def test_modified_time_change_is_detected(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="1", modified_time="t1")
        self.assertEqual(
            self.tracker.should_sync("TASK", version="1", modified_time="t2"),
            (True, "modified_time_changed"),
        )

    def test_modified_time_only_cursor(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], modified_time="t1")
        self.assertEqual(self.tracker.should_sync("TASK", modified_time="t1"), (False, "unchanged"))
        self.assertEqual(
            self.tracker.should_sync("TASK", modified_time="t9"),
            (True, "modified_time_changed"),
        )

    def test_non_numeric_versions_compare_as_strings(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="v1-b")
        self.assertEqual(self.tracker.should_sync("TASK", version="v1-a"), (True, "version_rewound"))
        self.assertEqual(self.tracker.should_sync("TASK", version="v1-c"), (True, "version_advanced"))

    def test_duplicate_row_keys_are_reported(self):
        result = self.tracker.apply("TASK", [["T-1", "OPEN"], ["T-1", "DONE"]], version="1")
        self.assertEqual(result.duplicate_keys, ["T-1"])

    def test_skip_result_carries_the_cursor(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="1")
        skipped = self.tracker.skipped("TASK")
        self.assertTrue(skipped.skipped)
        self.assertEqual(skipped.cursor.version, "1")

    def test_reset_clears_state(self):
        self.tracker.apply("TASK", [["T-1", "OPEN"]], version="1")
        self.tracker.reset("TASK")
        self.assertEqual(self.tracker.should_sync("TASK", version="1"), (True, "no_cursor"))


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------

class RetryPolicyTests(unittest.TestCase):
    def make(self, **kwargs):
        kwargs.setdefault("jitter_ratio", 0.0)
        kwargs.setdefault("sleep", lambda _seconds: None)
        return RetryPolicy(**kwargs)

    def test_retry_after_is_honoured_exactly_without_jitter(self):
        policy = self.make(jitter_ratio=0.5)
        decision = policy.decide(1, RateLimitError("quota", retry_after=17.0))
        self.assertEqual(decision.delay, 17.0)
        self.assertTrue(decision.rate_limited)
        self.assertTrue(decision.will_retry)
        self.assertEqual(decision.reason, "retry_after")

    def test_retry_after_beyond_ceiling_gives_up(self):
        policy = self.make(retry_after_ceiling=60.0)
        decision = policy.decide(1, RateLimitError("quota", retry_after=120.0))
        self.assertFalse(decision.will_retry)
        self.assertEqual(decision.reason, "retry_after_exceeds_ceiling")

    def test_exponential_backoff_without_jitter(self):
        policy = self.make(base_delay=1.0, max_attempts=5)
        self.assertEqual([policy.decide(n).delay for n in (1, 2, 3)], [1.0, 2.0, 4.0])

    def test_backoff_is_capped(self):
        policy = self.make(base_delay=1.0, max_delay=3.0, max_attempts=6)
        self.assertEqual(policy.decide(5).delay, 3.0)

    def test_jitter_stays_within_bounds(self):
        policy = self.make(base_delay=4.0, jitter_ratio=0.25, random_source=random.Random(7))
        delays = [policy.decide(1).delay for _ in range(20)]
        self.assertTrue(all(3.0 <= d <= 5.0 for d in delays), delays)
        self.assertGreater(len(set(delays)), 1)

    def test_last_attempt_is_not_retried(self):
        policy = self.make(max_attempts=3)
        self.assertTrue(policy.decide(2).will_retry)
        self.assertFalse(policy.decide(3).will_retry)
        self.assertEqual(policy.decide(3).reason, "attempts_exhausted")

    def test_auth_error_is_not_retriable(self):
        policy = self.make()
        self.assertFalse(policy.is_retriable(SheetsAuthError("sign in again")))
        self.assertTrue(policy.is_retriable(RateLimitError("quota")))
        self.assertTrue(policy.is_retriable(SheetsError("temporary")))

    def test_run_retries_transient_failures_then_succeeds(self):
        metrics = QuotaResilienceMetrics()
        policy = self.make(metrics=metrics, max_attempts=4)
        attempts = {"n": 0}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise RateLimitError("quota", retry_after=2.0)
            return "ok"

        self.assertEqual(policy.run(flaky), "ok")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(policy.sleeps, [2.0, 2.0])
        self.assertEqual(metrics.snapshot()["retry"]["rate_limit_429"], 2)

    def test_run_reraises_the_last_error_after_exhaustion(self):
        policy = self.make(max_attempts=2)

        def always():
            raise SheetsError("still broken")

        with self.assertRaises(SheetsError):
            policy.run(always)

    def test_run_does_not_retry_auth_errors(self):
        policy = self.make()
        calls = {"n": 0}

        def auth_fail():
            calls["n"] += 1
            raise SheetsAuthError("expired")

        with self.assertRaises(SheetsAuthError):
            policy.run(auth_fail)
        self.assertEqual(calls["n"], 1)

    def test_rate_limit_without_retry_after_uses_backoff(self):
        metrics = QuotaResilienceMetrics()
        policy = self.make(metrics=metrics, base_delay=0.5, max_attempts=2)
        with self.assertRaises(RateLimitError):
            policy.run(lambda: (_ for _ in ()).throw(RateLimitError("quota")))
        self.assertEqual(policy.sleeps, [0.5])
        snapshot = metrics.snapshot()["retry"]
        self.assertEqual(snapshot["rate_limit_429"], 2)  # retried once, then counted on give-up
        self.assertEqual(snapshot["events"], 1)


# ---------------------------------------------------------------------------
# Write queue
# ---------------------------------------------------------------------------

class WriteQueueTests(unittest.TestCase):
    def make_queue(self, backend=None, **kwargs):
        backend = backend or MemorySheetsBackend(seeded())
        kwargs.setdefault("retry_policy", RetryPolicy(sleep=lambda _s: None, max_attempts=1))
        queue = WriteQueue(backend, **kwargs)
        return backend, queue

    def test_flush_preserves_insertion_order(self):
        backend, queue = self.make_queue()
        queue.enqueue("MESSAGES!A1", ["first"], dedup_key="k1")
        queue.enqueue("TASK!A1", ["second"], dedup_key="k2")
        result = queue.flush()
        self.assertEqual(result.flushed, 2)
        self.assertEqual(result.pending, 0)
        self.assertEqual([call[0] for call in backend.calls], ["append_row", "append_row"])
        self.assertEqual(backend.logical_rows("MESSAGES")[-1], ["first"])
        self.assertEqual(backend.logical_rows("TASK")[-1], ["second"])

    def test_dedup_key_blocks_a_duplicate(self):
        backend, queue = self.make_queue()
        first = queue.enqueue("MESSAGES!A1", ["row"], dedup_key="dup-1")
        second = queue.enqueue("MESSAGES!A1", ["row"], dedup_key="dup-1")
        self.assertTrue(first.accepted)
        self.assertEqual(second.status, "DUPLICATE")
        queue.flush()
        self.assertEqual(backend.append_count, 1)

    def test_dedup_survives_a_flush(self):
        _backend, queue = self.make_queue()
        queue.enqueue("MESSAGES!A1", ["row"], dedup_key="dup-2")
        queue.flush()
        self.assertEqual(queue.enqueue("MESSAGES!A1", ["row"], dedup_key="dup-2").status, "DUPLICATE")

    def test_missing_dedup_key_is_rejected_by_default(self):
        _backend, queue = self.make_queue()
        result = queue.enqueue("MESSAGES!A1", ["row"])
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.reason, "dedup_key_required")
        self.assertEqual(queue.pending_count(), 0)

    def test_missing_dedup_key_can_be_allowed(self):
        _backend, queue = self.make_queue(require_dedup_key=False)
        self.assertTrue(queue.enqueue("MESSAGES!A1", ["row"]).accepted)

    def test_failed_write_keeps_its_place_in_line(self):
        backend, queue = self.make_queue(backend=MemorySheetsBackend(seeded(), fail_append_tabs={"TASK"}))
        queue.enqueue("TASK!A1", ["blocked"], dedup_key="b1")
        queue.enqueue("MESSAGES!A1", ["after"], dedup_key="b2")
        result = queue.flush()
        self.assertTrue(result.stopped_on_error)
        self.assertEqual(result.flushed, 0)
        self.assertEqual(queue.pending_count(), 2)
        self.assertEqual([item["dedup_key"] for item in queue.pending()], ["b1", "b2"])
        self.assertNotIn(["after"], backend.logical_rows("MESSAGES"))

    def test_poisoned_write_is_dead_lettered_after_max_attempts(self):
        backend = MemorySheetsBackend(seeded(), fail_append_tabs={"TASK"})
        queue = WriteQueue(backend, retry_policy=RetryPolicy(sleep=lambda _s: None, max_attempts=1), max_write_attempts=2)
        queue.enqueue("TASK!A1", ["poison"], dedup_key="p1")
        queue.enqueue("MESSAGES!A1", ["after"], dedup_key="p2")
        queue.flush()
        self.assertEqual(queue.pending_count(), 2)  # poison still at head after attempt 1
        result = queue.flush()
        self.assertEqual(result.dead_lettered, 1)
        self.assertEqual(result.flushed, 1)
        self.assertEqual(queue.pending_count(), 0)
        self.assertEqual(queue.dead_letters()[0]["dedup_key"], "p1")
        self.assertEqual(backend.logical_rows("MESSAGES")[-1], ["after"])

    def test_update_write_uses_update_values(self):
        backend, queue = self.make_queue()
        queue.enqueue("TASK!B2", [["DONE"]], dedup_key="u1", kind=WriteKind.UPDATE)
        queue.flush()
        self.assertEqual(backend.logical_rows("TASK")[1], ["T-1", "DONE"])

    def test_queue_latency_is_measured(self):
        clock = FakeClock()
        backend = MemorySheetsBackend(seeded())
        queue = WriteQueue(
            backend,
            retry_policy=RetryPolicy(sleep=lambda _s: None, max_attempts=1),
            clock=clock.now,
        )
        queue.enqueue("MESSAGES!A1", ["row"], dedup_key="l1")
        clock.advance(0.25)
        queue.flush()
        snapshot = queue.metrics.snapshot()["writes"]
        self.assertEqual(snapshot["flushed"], 1)
        self.assertAlmostEqual(snapshot["queue_latency_ms"]["avg"], 250.0, places=3)

    def test_background_flusher_drains_the_queue(self):
        backend, queue = self.make_queue()
        self.assertTrue(queue.start_background(0.05))
        queue.enqueue("MESSAGES!A1", ["async"], dedup_key="a1")
        deadline = time.monotonic() + 5.0
        while queue.pending_count() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(queue.stop_background(5.0))
        self.assertEqual(queue.pending_count(), 0)
        self.assertEqual(backend.logical_rows("MESSAGES")[-1], ["async"])

    def test_write_retries_a_rate_limited_append(self):
        backend = MemorySheetsBackend(seeded(), rate_limit_reads_after=None)
        policy = RetryPolicy(sleep=lambda _s: None, max_attempts=2)
        queue = WriteQueue(backend, retry_policy=policy)
        calls = {"n": 0}
        original = backend.append_row

        def flaky_append(range_, values):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RateLimitError("quota", retry_after=1.0)
            return original(range_, values)

        backend.append_row = flaky_append
        queue.enqueue("MESSAGES!A1", ["retried"], dedup_key="r1")
        result = queue.flush()
        self.assertEqual(result.flushed, 1)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(queue.metrics.snapshot()["retry"]["events"], 1)

    def test_unknown_write_kind_is_rejected(self):
        _backend, queue = self.make_queue()
        with self.assertRaises(ValidationError):
            queue.enqueue("MESSAGES!A1", ["row"], dedup_key="x", kind="upsert")


# ---------------------------------------------------------------------------
# Metrics snapshot
# ---------------------------------------------------------------------------

class MetricsTests(unittest.TestCase):
    def test_snapshot_shape_and_hit_rate(self):
        metrics = QuotaResilienceMetrics()
        metrics.record_read_request(2)
        metrics.record_cache_hit(2)
        metrics.record_cache_miss(2)
        snapshot = metrics.snapshot()
        self.assertEqual(snapshot["schema"], "quota-resilience/1")
        self.assertEqual(snapshot["reads"]["cache_hit_rate"], 0.5)
        self.assertEqual(snapshot["authority"]["auth_cache_served"], 0)
        self.assertEqual(snapshot["writes"]["pending"], 0)

    def test_snapshot_json_is_parseable(self):
        metrics = QuotaResilienceMetrics()
        payload = json.loads(metrics.to_json())
        self.assertEqual(payload["schema"], "quota-resilience/1")

    def test_pending_writes_are_reported(self):
        backend = MemorySheetsBackend(seeded())
        metrics = QuotaResilienceMetrics()
        queue = WriteQueue(backend, metrics=metrics, retry_policy=RetryPolicy(sleep=lambda _s: None))
        queue.enqueue("MESSAGES!A1", ["row"], dedup_key="m1")
        self.assertEqual(metrics.snapshot()["writes"]["pending"], 1)

    def test_transport_snapshot_includes_cache_and_delta(self):
        transport = SheetsTransport(MemorySheetsBackend(seeded()), ttl_seconds=60)
        transport.read_display([RANGE_A])
        transport.sync("TASK", [["T-1", "OPEN"]], version="1")
        snapshot = transport.snapshot()
        self.assertIn("cache", snapshot)
        self.assertIn("singleflight", snapshot)
        self.assertEqual(snapshot["delta"]["TASK"]["version"], "1")


# ---------------------------------------------------------------------------
# Facade: STOP fail-closed and end-to-end behaviour
# ---------------------------------------------------------------------------

class StopStateTests(unittest.TestCase):
    def make(self, rows, **backend_kwargs):
        backend = MemorySheetsBackend({"CONFIG": rows}, **backend_kwargs)
        return SheetsTransport(backend)

    def test_explicit_false_allows_running(self):
        state = self.make([["STOP"], ["FALSE"]]).stop_state("CONFIG!A2:A2")
        self.assertTrue(state["verified"])
        self.assertFalse(state["stopped"])
        self.assertTrue(state["proceed_allowed"])
        self.assertEqual(state["reason"], "explicit_false")

    def test_true_stops(self):
        state = self.make([["STOP"], ["TRUE"]]).stop_state("CONFIG!A2:A2")
        self.assertTrue(state["stopped"])
        self.assertFalse(state["proceed_allowed"])
        self.assertEqual(state["reason"], "not_false")

    def test_missing_value_stops_fail_closed(self):
        state = self.make([["STOP"], [""]]).stop_state("CONFIG!A2:A2")
        self.assertTrue(state["stopped"])
        self.assertFalse(state["proceed_allowed"])
        self.assertEqual(state["reason"], "missing")

    def test_lowercase_false_is_accepted(self):
        state = self.make([["STOP"], [" false "]]).stop_state("CONFIG!A2:A2")
        self.assertFalse(state["stopped"])

    def test_read_failure_never_allows_running(self):
        backend = MemorySheetsBackend({"CONFIG": [["STOP"], ["FALSE"]]})
        transport = SheetsTransport(backend)
        transport.read_display(["CONFIG!A2:A2"])  # warm the cache: must not matter
        backend.fail_read_tabs = {"CONFIG"}
        state = transport.stop_state("CONFIG!A2:A2")
        self.assertFalse(state["verified"])
        self.assertIsNone(state["stopped"])
        self.assertFalse(state["proceed_allowed"])
        self.assertEqual(state["reason"], "auth_read_failed")

    def test_stop_state_ignores_cached_true_value(self):
        backend = MemorySheetsBackend({"CONFIG": [["STOP"], ["FALSE"]]})
        transport = SheetsTransport(backend, ttl_seconds=600)
        transport.read_display(["CONFIG!A2:A2"])
        backend.tabs["CONFIG"][1] = ["TRUE"]
        state = transport.stop_state("CONFIG!A2:A2")
        self.assertTrue(state["stopped"])
        self.assertFalse(state["proceed_allowed"])


class TransportEndToEndTests(unittest.TestCase):
    def test_twenty_consumers_over_five_ranges_stay_near_five_live_reads(self):
        tabs = {
            "TAB": [["id", "value"]] + [[f"R{i}", f"v{i}"] for i in range(20)],
        }
        backend = MemorySheetsBackend(tabs)
        transport = SheetsTransport(backend, ttl_seconds=300)
        ranges = [f"TAB!A1:B{i}" for i in range(2, 7)]
        errors: list[BaseException] = []

        def consumer():
            try:
                transport.read_display(ranges)
            except BaseException as exc:  # noqa: BLE001 - collected
                errors.append(exc)

        threads = [threading.Thread(target=consumer, daemon=True) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10.0)
        self.assertEqual(errors, [])
        # 5 distinct ranges: at most 5 live reads no matter how many consumers.
        self.assertLessEqual(backend.read_count, 5)
        snapshot = transport.snapshot()
        self.assertEqual(snapshot["reads"]["ranges_requested"], 100)
        self.assertEqual(snapshot["authority"]["claim_cache_served"], 0)

    def test_queue_and_flush_through_the_facade(self):
        backend = MemorySheetsBackend(seeded())
        transport = SheetsTransport(backend)
        self.assertTrue(transport.queue_append("MESSAGES!A1", ["facade"], dedup_key="f1").accepted)
        self.assertEqual(transport.queue_append("MESSAGES!A1", ["facade"], dedup_key="f1").status, "DUPLICATE")
        result = transport.flush_writes()
        self.assertEqual(result.flushed, 1)
        self.assertEqual(backend.logical_rows("MESSAGES")[-1], ["facade"])

    def test_delta_sync_through_the_facade(self):
        transport = SheetsTransport(MemorySheetsBackend(seeded()))
        first = transport.sync("TASK", [["T-1", "OPEN"]], version="1")
        self.assertTrue(first.full)
        self.assertFalse(transport.should_sync("TASK", version="1")[0])
        second = transport.sync("TASK", [["T-1", "DONE"]], version="2")
        self.assertEqual(second.changed, [["T-1", "DONE"]])

    def test_reusable_ttl_cache_instance_is_accepted(self):
        cache = TTLCache(ttl_seconds=30)
        reader = BatchReader(MemorySheetsBackend(seeded()), cache=cache)
        reader.read([RANGE_A])
        self.assertEqual(cache.stats()["entries"], 1)
        self.assertIs(reader.cache, cache)


if __name__ == "__main__":
    unittest.main()
