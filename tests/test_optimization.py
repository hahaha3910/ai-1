import tempfile
import unittest
from datetime import date
from pathlib import Path

from lab.optimization import (
    DailyCallBudget,
    RetryPolicy,
    RoleRouter,
    TTLCache,
    delta_bytes,
    diff_records,
    estimate_tokens,
    run_benchmark,
)
from tests.support import FakeClock


class TTLCacheTests(unittest.TestCase):
    def test_get_set_metadata_and_expiry(self):
        clock = FakeClock(100.0)
        cache = TTLCache(ttl_seconds=10.0, max_size=2, clock=clock.now)
        info = cache.set("a", {"v": 1}, source="sheets", version="sha-abc")
        self.assertEqual(info["source"], "sheets")
        self.assertEqual(info["version"], "sha-abc")
        self.assertEqual(cache.get("a"), {"v": 1})
        meta = cache.info("a")
        self.assertEqual(meta["version"], "sha-abc")
        self.assertFalse(meta["expired"])

        clock.advance(11.0)
        self.assertTrue(cache.info("a")["expired"])
        self.assertIsNone(cache.get("a"))
        self.assertIsNone(cache.info("a"))
        self.assertEqual(cache.stats()["hits"], 1)
        self.assertEqual(cache.stats()["misses"], 1)

    def test_eviction_keeps_max_size(self):
        clock = FakeClock(1.0)
        cache = TTLCache(ttl_seconds=100.0, max_size=2, clock=clock.now)
        cache.set("a", 1)
        clock.advance(1.0)
        cache.set("b", 2)
        clock.advance(1.0)
        cache.set("c", 3)
        self.assertEqual(cache.stats()["evictions"], 1)
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.get("c"), 3)


class DailyCallBudgetTests(unittest.TestCase):
    def test_budget_reserve_and_exhaustion(self):
        budget = DailyCallBudget(daily_limit=10, reserve_for_user=3)
        self.assertEqual(budget.usable_limit, 7)
        for _ in range(7):
            self.assertTrue(budget.consume(1)["ok"])
        blocked = budget.consume(1)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["status"], "BUDGET_EXHAUSTED")
        self.assertIn("대기", blocked["message"])
        self.assertEqual(budget.usable_remaining(), 0)
        self.assertEqual(budget.remaining(), 3)  # headroom reserved for the user

    def test_budget_rollover_and_persistence(self):
        today = [date(2026, 12, 16)]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "budget.json"
        budget = DailyCallBudget(daily_limit=5, reserve_for_user=1, path=path, today=lambda: today[0])
        budget.consume(2)
        reloaded = DailyCallBudget(daily_limit=5, reserve_for_user=1, path=path, today=lambda: today[0])
        self.assertEqual(reloaded.used, 2)
        today[0] = date(2026, 12, 17)
        self.assertEqual(reloaded.remaining(), 5)  # rollover resets the day's usage
        self.assertEqual(reloaded.used, 0)
        self.assertTrue(reloaded.can_call(4))
        self.assertFalse(reloaded.can_call(5))


class HelperTests(unittest.TestCase):
    def test_diff_records_only_changed(self):
        previous = {f"r{i}": {"id": i, "value": i, "note": "unchanged note text"} for i in range(10)}
        current = {key: dict(value) for key, value in previous.items()}
        current["r3"]["value"] = 99
        current["r10"] = {"id": 10, "value": 10, "note": "new record"}
        delta = diff_records(previous, current)
        self.assertEqual(set(delta["changed"].keys()), {"r3", "r10"})
        self.assertEqual(delta["removed"], [])
        self.assertEqual(delta["summary"]["unchanged"], 9)

        full = len(json_dumps(current))
        partial = delta_bytes(previous, current)
        self.assertLess(partial, full)

    def test_retry_policy_bounded(self):
        policy = RetryPolicy(max_attempts=2, base_delay=30.0, factor=2.0, max_delay=50.0)
        self.assertTrue(policy.should_retry(1))
        self.assertFalse(policy.should_retry(2))
        self.assertFalse(policy.should_retry(3))
        self.assertEqual(policy.delay(1), 30.0)
        self.assertEqual(policy.delay(2), 50.0)
        self.assertEqual(policy.delay(99), 50.0)

    def test_role_router_and_early_stop(self):
        router = RoleRouter(max_debate_rounds=3)
        self.assertEqual(router.choose_role("CALC"), "local_python")
        self.assertEqual(router.choose_role("VALIDATION"), "validator")
        self.assertEqual(router.register_call("RESEARCH"), "researcher")
        self.assertFalse(router.should_stop_debate([]))
        self.assertTrue(router.should_stop_debate([{"round": 1, "consensus": True}]))
        self.assertTrue(router.should_stop_debate([{"round": 1, "verdict": "REJECTED"}]))
        self.assertFalse(router.should_stop_debate([{"round": 1, "consensus": False}]))
        self.assertTrue(router.should_stop_debate([{"round": 1}, {"round": 2}, {"round": 3}]))

    def test_estimate_tokens_is_labelled_estimate(self):
        self.assertEqual(estimate_tokens("abcd" * 10), 10)


class BenchmarkTests(unittest.TestCase):
    def test_benchmark_reduces_calls_tokens_and_keeps_quality(self):
        result = run_benchmark()
        self.assertTrue(result["quality_equal"])
        self.assertEqual(result["before"]["quality"], 1.0)
        self.assertEqual(result["after"]["quality"], 1.0)
        self.assertEqual(result["before"]["cost_krw"], 0.0)
        self.assertEqual(result["after"]["cost_krw"], 0.0)
        self.assertLess(result["after"]["calls"], result["before"]["calls"])
        self.assertLess(result["after"]["tokens_estimate"], result["before"]["tokens_estimate"])
        self.assertGreater(result["reduction_pct"]["calls"], 50.0)
        self.assertGreater(result["reduction_pct"]["tokens_estimate"], 50.0)
        self.assertEqual(result["workload"]["duplicates"], 5)
        self.assertEqual(result["workload"]["ambiguous_ai_rows"], 3)
        self.assertTrue(result["after"]["early_stopped_debate"])
        self.assertGreaterEqual(result["after"]["cache_hits"], 1)
        self.assertTrue(any("추정" in note for note in result["notes"]))


def json_dumps(value):
    import json
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


if __name__ == "__main__":
    unittest.main()
