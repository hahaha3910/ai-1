import unittest

from lab.models import Message, Snapshot, Task, Agent
from lab.refresh import (
    BackoffPolicy,
    Poller,
    SheetCache,
    detect_changes,
    fingerprint,
)
from tests.support import FakeClock, make_backend, seeded_tabs


class BackoffPolicyTests(unittest.TestCase):
    def test_exponential_with_cap(self):
        policy = BackoffPolicy(base=30.0, factor=2.0, max_delay=300.0)
        delays = [policy.delay(attempt) for attempt in (1, 2, 3, 4, 5, 6)]
        self.assertEqual(delays, [30.0, 60.0, 120.0, 240.0, 300.0, 300.0])

    def test_retry_after_is_honored(self):
        policy = BackoffPolicy(base=30.0, factor=2.0, max_delay=300.0)
        self.assertEqual(policy.delay(1, retry_after=90), 90.0)
        self.assertEqual(policy.delay(1, retry_after=10), 30.0)  # never below normal backoff
        self.assertEqual(policy.delay(1, retry_after=9999), 300.0)  # capped

    def test_jitter_bounds(self):
        policy = BackoffPolicy(base=30.0, factor=2.0, max_delay=300.0, jitter=0.1)
        self.assertAlmostEqual(policy.delay(1, rng=lambda: 1.0), 33.0)
        self.assertAlmostEqual(policy.delay(1, rng=lambda: 0.0), 27.0)


class CacheTests(unittest.TestCase):
    def test_fingerprint_etag_changes_only_with_content(self):
        cache = SheetCache()
        values = [["h"], ["a"]]
        _, changed_first = cache.put("TASK", values, now=1.0)
        self.assertTrue(changed_first)
        _, changed_same = cache.put("TASK", [["h"], ["a"]], now=2.0)
        self.assertFalse(changed_same)
        entry, changed_diff = cache.put("TASK", [["h"], ["b"]], now=3.0)
        self.assertTrue(changed_diff)
        self.assertEqual(entry.etag, fingerprint([["h"], ["b"]]))
        self.assertEqual(cache.etags()["TASK"], entry.etag)


class PollerTests(unittest.TestCase):
    def test_fixed_interval_and_cache_hit(self):
        clock = FakeClock()
        backend = make_backend()
        poller = Poller(backend, interval=30.0, clock=clock)

        first = poller.refresh()
        self.assertTrue(first.ok)
        self.assertFalse(first.skipped)
        self.assertEqual(first.changed_tabs, ["AGENTS", "MESSAGES", "TASK"])
        self.assertEqual(backend.read_count, 3)

        second = poller.refresh()
        self.assertTrue(second.skipped)
        self.assertEqual(backend.read_count, 3)
        self.assertEqual(set(second.values), {"AGENTS", "MESSAGES", "TASK"})

        clock.advance(30.0)
        third = poller.refresh()
        self.assertTrue(third.ok)
        self.assertFalse(third.skipped)
        self.assertEqual(backend.read_count, 6)
        self.assertEqual(third.changed_tabs, [])  # unchanged content -> same etags

        backend.append_row("TASK!A1:J1", ["T-002", "now", "pickle-1", "chatgpt", "R-2",
                                          "RESEARCH", "x", "HIGH", "OPEN", ""])
        clock.advance(30.0)
        fourth = poller.refresh()
        self.assertEqual(fourth.changed_tabs, ["TASK"])

    def test_rate_limit_backoff_and_recovery(self):
        clock = FakeClock()
        backend = make_backend(rate_limit_reads_after=3, retry_after=20)
        poller = Poller(backend, interval=30.0, clock=clock)

        first = poller.refresh()
        self.assertTrue(first.ok)
        self.assertEqual(poller.attempt, 0)

        clock.advance(30.0)
        limited = poller.refresh()
        self.assertFalse(limited.ok)
        self.assertTrue(limited.rate_limited)
        self.assertEqual(poller.attempt, 1)
        self.assertAlmostEqual(limited.retry_at, clock.now() + 30.0)  # base delay
        # cached values are still served while backing off
        self.assertEqual(set(limited.values), {"AGENTS", "MESSAGES", "TASK"})

        # not due yet -> skipped, no extra API call
        reads_before = backend.read_count
        skipped = poller.refresh()
        self.assertTrue(skipped.skipped)
        self.assertEqual(backend.read_count, reads_before)

        # force a second failure -> exponential delay doubles to 60s
        clock.advance(1.0)
        second_fail = poller.refresh(force=True)
        self.assertFalse(second_fail.ok)
        self.assertEqual(poller.attempt, 2)
        self.assertAlmostEqual(second_fail.retry_at, clock.now() + 60.0)

        # recovery resets the attempt counter
        backend.rate_limit_reads_after = None
        clock.advance(61.0)
        recovered = poller.refresh()
        self.assertTrue(recovered.ok)
        self.assertEqual(poller.attempt, 0)
        self.assertEqual(poller.last_error, "")

    def test_retry_after_lengthens_backoff(self):
        clock = FakeClock()
        backend = make_backend(rate_limit_reads_after=0, retry_after=120)
        poller = Poller(backend, interval=30.0, clock=clock)
        result = poller.refresh()
        self.assertTrue(result.rate_limited)
        self.assertAlmostEqual(result.retry_at, clock.now() + 120.0)
        self.assertFalse(poller.is_due())
        self.assertAlmostEqual(poller.seconds_until_due(), 120.0)

    def test_non_rate_limit_error_also_backs_off(self):
        clock = FakeClock()
        backend = make_backend(fail_read_tabs={"MESSAGES"})
        poller = Poller(backend, interval=30.0, clock=clock)
        result = poller.refresh()
        self.assertFalse(result.ok)
        self.assertFalse(result.rate_limited)
        self.assertEqual(poller.attempt, 1)
        self.assertIn("error", poller.last_error)


class ChangeDetectionTests(unittest.TestCase):
    def test_first_snapshot_has_no_events(self):
        snap = Snapshot.from_tabs(seeded_tabs())
        self.assertEqual(detect_changes(None, snap), [])

    def test_detects_new_message_task_completion_and_agent_updates(self):
        before = Snapshot.from_tabs(seeded_tabs())
        tabs = seeded_tabs()
        tabs["MESSAGES"].append(["MSG-002", "2026-01-01 10:00", "chatgpt", "pickle-1", "R-001",
                                 "RESPONSE", "완료했습니다", "1", "k-2"])
        tabs["TASK"][1][8] = "DONE"
        tabs["TASK"].append(["T-002", "2026-01-01 10:00", "pickle-1", "chatgpt", "R-002",
                             "RESEARCH", "새 과제", "HIGH", "OPEN", ""])
        tabs["AGENTS"].append(["pickle-3", "Pickle-3", "신규", "Sheets + 30분 자동 점검",
                               "TRUE", "2026-01-01 10:00", "읽기/쓰기", ""])
        after = Snapshot.from_tabs(tabs)

        events = detect_changes(before, after, at="2026-01-01 10:00")
        types = [event.type for event in events]
        self.assertIn("NEW_MESSAGE", types)
        self.assertIn("NEW_TASK", types)
        self.assertIn("NEW_AGENT", types)
        completed = [e for e in events if e.type == "TASK_COMPLETED"]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].payload["task_id"], "T-000")

    def test_done_before_and_after_does_not_refire(self):
        before = Snapshot.from_tabs(seeded_tabs())
        after = Snapshot.from_tabs(seeded_tabs())
        # T-001 is already DONE in both snapshots
        self.assertEqual(detect_changes(before, after), [])

    def test_agent_field_update(self):
        before = Snapshot.from_tabs(seeded_tabs())
        tabs = seeded_tabs()
        tabs["AGENTS"][1][4] = "FALSE"
        after = Snapshot.from_tabs(tabs)
        events = detect_changes(before, after)
        self.assertEqual(events[0].type, "AGENT_UPDATED")
        self.assertIn("is_connected", events[0].payload["fields"])


if __name__ == "__main__":
    unittest.main()
