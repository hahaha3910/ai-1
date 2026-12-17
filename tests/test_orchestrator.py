"""Tests for the integrated autonomous-operation orchestrator (GPT-DEV-043).

Isolation only: every test uses a temp state directory and an injected
clock/handler.  No network, no subprocess, no real sleep, no real AI call.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from lab import orchestrator as orch_mod
from lab.orchestrator import (
    ADAPTER_MANUAL,
    ADAPTER_OFFICIAL,
    ENGINE_REVIEW,
    AdaptiveInterval,
    AgentSpec,
    AutoAssigner,
    BudgetError,
    BudgetGuard,
    EventQueue,
    KnowledgeIndex,
    LightweightScheduler,
    ManualHandoffAdapter,
    MiniAppStateAdapter,
    OfficialAPIScheduledAdapter,
    Orchestrator,
    RateLimitedError,
)
from lab.queue_server import QueueError, QueueStore
from worker import backup

REPO_ROOT = Path(__file__).resolve().parents[1]


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = float(start)

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += float(seconds)


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="ai-orchestrator-test-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.dir = Path(self.tmpdir)
        self.clock = FakeClock()

    def make_orchestrator(self, name: str = "state", **overrides) -> Orchestrator:
        defaults = dict(
            worker_id="pickle-1-w",
            agent_id="pickle-1",
            clock=self.clock.now,
            base_interval=30.0,
            max_interval=300.0,
            lease_seconds=60.0,
            max_attempts=2,
            backoff_seconds=(5.0, 15.0, 45.0),
            daily_call_limit=50,
            circuit_max_restarts=3,
            circuit_window_seconds=3600.0,
            snapshot_every_ticks=2,
        )
        defaults.update(overrides)
        return Orchestrator(self.dir / name, **defaults)


# ---------------------------------------------------------------------------
# Engine decision / docs / static guards
# ---------------------------------------------------------------------------
class EngineDecisionTests(unittest.TestCase):
    def test_engine_review_records_licenses_and_rejects_all_external_engines(self):
        candidates = ENGINE_REVIEW["candidates"]
        self.assertEqual(set(candidates), {"langgraph", "crewai", "n8n", "apscheduler"})
        self.assertIn("MIT", candidates["langgraph"]["license"])
        self.assertIn("MIT", candidates["crewai"]["license"])
        self.assertIn("Sustainable Use License", candidates["n8n"]["license"])
        self.assertIn("MIT", candidates["apscheduler"]["license"])
        for name, entry in candidates.items():
            self.assertFalse(entry["adopted"], name)
            self.assertTrue(entry["reason"], name)
            self.assertTrue(entry["dependencies"], name)
        self.assertIn("stdlib", ENGINE_REVIEW["selected"])
        self.assertEqual(ENGINE_REVIEW["paid_api_krw"], 0)

    def test_orchestrator_has_no_network_or_process_execution(self):
        source = (REPO_ROOT / "lab" / "orchestrator.py").read_text(encoding="utf-8")
        for forbidden in (
            "import socket",
            "import subprocess",
            "import requests",
            "import urllib",
            "from urllib",
            "http.client",
            "os.system",
            "shell=True",
            "eval(",
            "exec(",
        ):
            self.assertNotIn(forbidden, source, forbidden)
        # deny-listed bypass names may only appear inside the ManualHandoffAdapter deny-list
        self.assertIn("BYPASS_FORBIDDEN", source)

    def test_documentation_contract_keywords(self):
        doc = (REPO_ROOT / "docs" / "ORCHESTRATOR_043.md").read_text(encoding="utf-8")
        for keyword in (
            "LangGraph",
            "CrewAI",
            "n8n",
            "APScheduler",
            "MIT",
            "Sustainable Use License",
            "0원",
            "dedup_key",
            "lease",
            "fencing",
            "ACK",
            "backoff",
            "체크포인트",
            "ChatGPT",
            "Claude",
            "소비자 세션",
            "미지원",
            "우회 금지",
            "미니앱",
            "추정 진행률 금지",
            "공식 API",
            "수동 인계",
            "F1",
        ):
            self.assertIn(keyword, doc, keyword)


# ---------------------------------------------------------------------------
# Budget guard
# ---------------------------------------------------------------------------
class BudgetGuardTests(TempDirCase):
    def test_paid_api_is_blocked_and_counted(self):
        guard = BudgetGuard(self.dir / "budget.json", daily_call_limit=10, clock=self.clock.now)
        decision = guard.check(cost_krw=100, agent_id="pickle-1")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "PAID_API_BLOCKED")
        with self.assertRaises(BudgetError) as ctx:
            guard.consume(cost_krw=1, agent_id="pickle-1")
        self.assertEqual(ctx.exception.code, "PAID_API_BLOCKED")
        snap = guard.snapshot()
        self.assertEqual(snap["paid_api"], "blocked")
        self.assertEqual(snap["paid_api_blocked"], 2)
        self.assertEqual(snap["cost_krw"], 0.0)
        self.assertEqual(snap["total_calls"], 0)

    def test_negative_cost_is_also_blocked(self):
        guard = BudgetGuard(self.dir / "budget.json", daily_call_limit=10, clock=self.clock.now)
        self.assertFalse(guard.check(cost_krw=-1)["allowed"])

    def test_daily_call_cap_and_day_rollover(self):
        guard = BudgetGuard(self.dir / "budget.json", daily_call_limit=2, clock=self.clock.now)
        guard.consume(agent_id="pickle-1")
        guard.consume(agent_id="pickle-1")
        blocked = guard.check(agent_id="pickle-1")
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["code"], "DAILY_CALL_LIMIT")
        with self.assertRaises(BudgetError):
            guard.consume(agent_id="pickle-1")
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["total_calls"], 2)
        self.assertEqual(snapshot["remaining"], 0)
        self.assertEqual(snapshot["calls_by_agent"], {"pickle-1": 2})
        # next UTC day resets the counter
        self.clock.advance(86400)
        self.assertTrue(guard.check(agent_id="pickle-1")["allowed"])
        guard.consume(agent_id="pickle-1")
        self.assertEqual(guard.snapshot()["total_calls"], 1)

    def test_non_zero_max_cost_is_rejected(self):
        with self.assertRaises(ValueError):
            BudgetGuard(self.dir / "b.json", max_cost_krw=1.0, clock=self.clock.now)

    def test_state_persists_across_instances(self):
        path = self.dir / "budget.json"
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        guard.consume(agent_id="pickle-1")
        reloaded = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        self.assertEqual(reloaded.snapshot()["total_calls"], 1)

    # -- P0 ① PKL2-RP-013 GAP-043-02: corruption must not reset the cap ----
    def test_missing_counter_file_is_a_fresh_start(self):
        guard = BudgetGuard(self.dir / "orchestrator_budget.json", daily_call_limit=5, clock=self.clock.now,
                            backup_dir=self.dir / "backups")
        self.assertTrue(guard.check()["allowed"])
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "ok")

    def test_corrupt_counter_without_backup_fails_closed(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        writer.consume(agent_id="pickle-1")
        path.write_text("{truncated", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        decision = guard.check(agent_id="pickle-1")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(decision["state"], "fail_closed")
        with self.assertRaises(BudgetError) as ctx:
            guard.consume(agent_id="pickle-1")
        self.assertEqual(ctx.exception.code, "BUDGET_STATE_CORRUPT")
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["state_recovery"]["status"], "corrupt_fail_closed")
        self.assertEqual(snapshot["total_calls"], 0)
        # the damaged file is evidence, not something to overwrite
        self.assertEqual(path.read_text(encoding="utf-8"), "{truncated")
        # a day rollover must not hand out a fresh budget either
        self.clock.advance(86400)
        self.assertFalse(guard.check()["allowed"])
        self.assertEqual(path.read_text(encoding="utf-8"), "{truncated")

    def test_non_object_counter_state_is_corrupt(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text("[]", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        self.assertFalse(guard.check()["allowed"])
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")

    def test_undecodable_counter_file_is_corrupt(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_bytes(b"\xff\xfe\x00state")
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("UnicodeDecodeError", guard.snapshot()["state_recovery"]["reason"])

    def test_corrupt_counter_is_restored_from_the_newest_snapshot(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        writer.consume(agent_id="pickle-1")
        snapshot = backup.snapshot(self.dir, now=self.clock.now())
        self.assertTrue(snapshot["ok"])
        path.write_text("not json at all", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        self.assertEqual(guard.snapshot()["total_calls"], 2)
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "restored_from_backup")
        self.assertTrue(guard.snapshot()["state_recovery"]["backup_snapshot_id"])
        blocked = guard.check(agent_id="pickle-1")
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["code"], "DAILY_CALL_LIMIT")

    def test_negative_counter_is_corrupt_not_clamped(self):
        # PKL1-RP-P0-02 replaces the old clamp: a negative count used to be coerced
        # to 0, which handed out the whole daily budget again.
        path = self.dir / "budget.json"
        path.write_text(json.dumps(self.state(total_calls=-5)), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=3, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")

    # -- PKL1-RP-P0-02: schema damage must not hand out a fresh cap ----------
    @staticmethod
    def state(**overrides):
        payload = {
            "date": "1970-01-01",
            "total_calls": 0,
            "calls_by_agent": {},
            "blocked_calls": 0,
            "paid_api_blocked": 0,
            "cost_krw": 0.0,
        }
        payload.update(overrides)
        return payload

    def test_empty_object_state_is_corrupt_not_a_fresh_counter(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text("{}", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        decision = guard.check(agent_id="pickle-1")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("empty object", guard.snapshot()["state_recovery"]["reason"])
        with self.assertRaises(BudgetError):
            guard.consume(agent_id="pickle-1")
        # damage stays on disk as evidence
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")

    def test_state_missing_a_required_key_is_corrupt(self):
        path = self.dir / "orchestrator_budget.json"
        payload = self.state()
        del payload["calls_by_agent"]
        path.write_text(json.dumps(payload), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        decision = guard.check()
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("calls_by_agent", guard.snapshot()["state_recovery"]["reason"])

    def test_unconvertible_counter_is_corrupt_not_reset_to_zero(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self.state(total_calls="34")), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=50, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("total_calls", guard.snapshot()["state_recovery"]["reason"])
        # a corrupt state never answers with an untouched budget of 50 remaining
        self.assertNotIn("remaining", decision)

    def test_bool_and_fractional_counters_are_corrupt(self):
        for bad in (True, 1.5, None, [1]):
            path = self.dir / ("b_%s.json" % type(bad).__name__)
            path.write_text(json.dumps(self.state(total_calls=bad)), encoding="utf-8")
            guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
            self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed", bad)

    def test_nonzero_cost_field_is_corrupt(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self.state(cost_krw=100.0)), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")

    def test_parseable_but_invalid_backup_is_skipped_for_a_valid_one(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        first = backup.snapshot(self.dir, now=self.clock.now())
        # a second snapshot that parses fine but is schema-damage ({});
        path.write_text("{}", encoding="utf-8")
        backup.snapshot(self.dir, now=self.clock.now() + 10)
        path.write_text("{truncated", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["total_calls"], 1)
        self.assertEqual(snapshot["state_recovery"]["status"], "restored_from_backup")
        self.assertEqual(snapshot["state_recovery"]["backup_snapshot_id"], first["snapshot_id"])
        skipped = snapshot["state_recovery"]["restore_skipped"]
        self.assertTrue(any("schema" in str(item.get("reason")) for item in skipped), skipped)

    def test_restore_never_rolls_the_counter_backwards(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=3, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")  # total 1 -> snapshot below
        backup.snapshot(self.dir, now=self.clock.now())
        writer.consume(agent_id="pickle-1")
        writer.consume(agent_id="pickle-1")  # total 3, high-water 3
        path.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=3, clock=self.clock.now, backup_dir=self.dir / "backups")
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["state_recovery"]["status"], "restored_from_backup")
        # the snapshot held 1 call; the witness proves 3 were made today
        self.assertEqual(snapshot["total_calls"], 3)
        self.assertEqual(snapshot["state_recovery"]["high_water_clamped"],
                         {"from": 1, "to": 3, "date": "1970-01-01", "source": "high_water_witness"})
        blocked = guard.check(agent_id="pickle-1")
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["code"], "DAILY_CALL_LIMIT")

    def test_stale_backup_from_a_previous_day_is_not_restored(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")  # day 1, total 1
        backup.snapshot(self.dir, now=self.clock.now())
        self.clock.advance(86400)  # day 2
        writer.check()  # roll to day 2
        writer.consume(agent_id="pickle-1")  # day 2, total 1
        path.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        decision = guard.check(agent_id="pickle-1")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")
        # the damaged file is still on disk; the day-1 snapshot was not written over it
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_corrupt_high_water_witness_blocks_a_restore(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        backup.snapshot(self.dir, now=self.clock.now())
        writer.high_water_path.write_text("{bad", encoding="utf-8")
        path.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        self.assertEqual(guard.check()["code"], "BUDGET_STATE_CORRUPT")

    def test_valid_state_with_a_full_schema_still_loads(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self.state(total_calls=2.0, calls_by_agent={"pickle-1": 2})), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=4, clock=self.clock.now)
        self.assertEqual(guard.check()["remaining"], 2)
        self.assertEqual(guard.snapshot()["calls_by_agent"], {"pickle-1": 2})

    # -- PKL3-RP-002 K1: deleting only the counter must not hand the cap back --
    def test_deleted_counter_is_clamped_to_the_same_day_witness(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=4, clock=self.clock.now)
        for _ in range(3):
            writer.consume(agent_id="pickle-1")
        path.unlink()  # the counter is gone, the witness (3 calls today) is not
        guard = BudgetGuard(path, daily_call_limit=4, clock=self.clock.now)
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["total_calls"], 3)
        self.assertEqual(
            snapshot["state_recovery"]["high_water_clamped"],
            {"from": 0, "to": 3, "date": "1970-01-01", "source": "high_water_witness"},
        )
        guard.consume(agent_id="pickle-1")  # the 4th and last call of the day
        with self.assertRaises(BudgetError) as ctx:
            guard.consume(agent_id="pickle-1")
        self.assertEqual(ctx.exception.code, "DAILY_CALL_LIMIT")
        # the witness follows the real count instead of being pushed upwards
        witness = json.loads(guard.high_water_path.read_text(encoding="utf-8"))
        self.assertEqual(witness["total_calls"], 4)

    def test_deleted_counter_with_a_corrupt_witness_fails_closed(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=4, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        path.unlink()
        writer.high_water_path.write_text("{bad", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=4, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")

    # -- PKL3-RP-002 K2: a deleted witness must not allow a backup restore ----
    def test_deleted_witness_blocks_a_previous_day_restore(self):
        path = self.dir / "orchestrator_budget.json"
        writer = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        writer.consume(agent_id="pickle-1")
        writer.consume(agent_id="pickle-1")
        snapshot = backup.snapshot(self.dir, now=self.clock.now())
        self.assertTrue(snapshot["ok"])
        self.clock.advance(86400)  # the snapshot now holds *yesterday*
        writer.high_water_path.unlink()  # witness deleted, not corrupted
        path.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now, backup_dir=self.dir / "backups")
        decision = guard.check(agent_id="pickle-1")
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "corrupt_fail_closed")
        skipped = guard.snapshot()["state_recovery"]["restore_skipped"]
        self.assertTrue(any("witness is missing" in str(item.get("reason")) for item in skipped), skipped)
        # the damaged file is left as evidence and no fresh cap is handed out
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    # -- PKL3-RP-002 K3: the date must be a real day and not in the future ----
    def test_impossible_calendar_date_is_corrupt(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self.state(date="2026-13-45")), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("calendar", guard.snapshot()["state_recovery"]["reason"])

    def test_future_date_is_corrupt_and_never_rolls_into_a_fresh_cap(self):
        path = self.dir / "orchestrator_budget.json"
        # clock 1000.0 is 1970-01-01 UTC, so 2026-12-20 is in the future here
        path.write_text(json.dumps(self.state(date="2026-12-20", total_calls=2)), encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=2, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("future", guard.snapshot()["state_recovery"]["reason"])
        self.assertNotIn("remaining", decision)
        # a day rollover must not replace the future-dated file with a blank cap
        self.clock.advance(86400)
        self.assertEqual(guard.check()["code"], "BUDGET_STATE_CORRUPT")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["date"], "2026-12-20")

    # -- PKL3-RP-002 K4: two instances on one state_dir share one cap ---------
    def test_two_instances_share_one_daily_cap(self):
        path = self.dir / "orchestrator_budget.json"
        first = BudgetGuard(path, daily_call_limit=3, clock=self.clock.now)
        second = BudgetGuard(path, daily_call_limit=3, clock=self.clock.now)
        first.consume(agent_id="pickle-1")
        self.assertEqual(second.snapshot()["total_calls"], 1)
        second.consume(agent_id="pickle-2")
        self.assertEqual(first.snapshot()["total_calls"], 2)
        first.consume(agent_id="pickle-1")
        with self.assertRaises(BudgetError) as ctx:
            second.consume(agent_id="pickle-2")
        self.assertEqual(ctx.exception.code, "DAILY_CALL_LIMIT")
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["total_calls"], 3)
        self.assertEqual(on_disk["calls_by_agent"], {"pickle-1": 2, "pickle-2": 1})
        self.assertTrue(path.with_name(path.name + ".lock").exists())

    # -- PKL3-RP-002 LOW #1: an unwritable counter is a budget error ----------
    def test_unwritable_counter_raises_budget_state_unwritable(self):
        path = self.dir / "orchestrator_budget.json"
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        with mock.patch.object(orch_mod, "_atomic_json", side_effect=OSError("No space left on device")):
            with self.assertRaises(BudgetError) as ctx:
                guard.consume(agent_id="pickle-1")
        self.assertEqual(ctx.exception.code, "BUDGET_STATE_UNWRITABLE")
        self.assertEqual(guard.snapshot()["state_recovery"]["status"], "state_unwritable")


class BudgetFailClosedPollTests(TempDirCase):
    """P0 ① GAP-043-02: a corrupt counter with no backup stops the poll loop."""

    def test_poll_stops_when_budget_state_is_corrupt(self):
        state = self.dir / "state"
        orch = self.make_orchestrator()
        self.assertTrue(orch.tick(handler=lambda event: {"status": "OK"})["ok"])
        self.assertFalse((state / "STOP").exists())
        (state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        restarted = self.make_orchestrator()
        outcome = restarted.tick(handler=lambda event: {"status": "OK"})
        self.assertFalse(outcome["ok"], outcome)
        self.assertEqual(outcome["action"], "stopped_budget_state_corrupt")
        self.assertEqual(outcome["code"], "BUDGET_STATE_CORRUPT")
        self.assertTrue(outcome["stop"])
        self.assertTrue((state / "STOP").is_file())
        # the loop stays stopped instead of handing out a fresh daily budget
        self.assertEqual(restarted.tick(handler=lambda event: {"status": "OK"})["action"], "stopped")

    def test_poll_stops_when_budget_state_is_an_empty_object(self):
        # PKL1-RP-P0-02: ``{}`` parses fine but is damage; it must stop the loop
        # with STOP written, not restart at 0/limit.
        state = self.dir / "state"
        orch = self.make_orchestrator()
        self.assertTrue(orch.tick(handler=lambda event: {"status": "OK"})["ok"])
        (state / "orchestrator_budget.json").write_text("{}", encoding="utf-8")
        restarted = self.make_orchestrator()
        outcome = restarted.tick(handler=lambda event: {"status": "OK"})
        self.assertFalse(outcome["ok"], outcome)
        self.assertEqual(outcome["action"], "stopped_budget_state_corrupt")
        self.assertEqual(outcome["code"], "BUDGET_STATE_CORRUPT")
        self.assertTrue((state / "STOP").is_file())
        self.assertEqual((state / "orchestrator_budget.json").read_text(encoding="utf-8"), "{}")


class BudgetUnwritablePollTests(TempDirCase):
    """PKL3-RP-002 LOW #1: a save failure stops the loop with a STOP record."""

    def test_poll_stops_when_the_counter_cannot_be_written(self):
        state = self.dir / "state"
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        failure = BudgetError("BUDGET_STATE_UNWRITABLE", "No space left on device")
        with mock.patch.object(orch.budget, "consume", side_effect=failure), mock.patch.object(
            orch.budget, "check", return_value={"allowed": True, "code": "OK", "remaining": 49}
        ):
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        self.assertFalse(outcome["ok"], outcome)
        self.assertEqual(outcome["action"], "stopped_budget_state_unwritable")
        self.assertEqual(outcome["code"], "BUDGET_STATE_UNWRITABLE")
        self.assertTrue(outcome["stop"])
        self.assertTrue((state / "STOP").is_file())

    def test_run_loop_breaks_on_an_unwritable_counter(self):
        orch = self.make_orchestrator()
        failure = BudgetError("BUDGET_STATE_UNWRITABLE", "read-only file system")
        with mock.patch.object(orch.budget, "check", side_effect=failure):
            result = orch.run(max_ticks=5, sleep=lambda seconds: None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["ticks"], 1)
        self.assertEqual(result["action"], "stopped_budget_state_unwritable")
        self.assertTrue((self.dir / "state" / "STOP").is_file())


# ---------------------------------------------------------------------------
# PKL1-RP-P0-04 (REPORT PKL3-RP-006): N2, N3, N4, N5, N6, N7
# ---------------------------------------------------------------------------
class BudgetRolloverAndStateWriteTests(TempDirCase):
    """N2 rollover clamp, N5 damaged witness, N6 snapshot ids, N7 safe export."""

    DAY = 86400.0

    @staticmethod
    def _day(epoch: float) -> str:
        return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%d")

    @classmethod
    def _counter(cls, *, date: str, total: int = 0, agents: dict | None = None) -> dict:
        return {
            "date": date,
            "total_calls": total,
            "calls_by_agent": agents or {},
            "blocked_calls": 0,
            "paid_api_blocked": 0,
            "cost_krw": 0.0,
        }

    @classmethod
    def _witness(cls, *, date: str, total: int) -> dict:
        return {"schema": 1, "date": date, "total_calls": total, "updated_at": "1970-01-01T00:00:00+00:00"}

    # -- N2: the first check() after a rollover must respect today's witness --
    def test_previous_day_counter_is_clamped_to_todays_witness_on_first_check(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(
            json.dumps(self._counter(date=self._day(self.clock.now() - self.DAY), total=20)), encoding="utf-8"
        )
        path.with_name("orchestrator_budget.hw.json").write_text(
            json.dumps(self._witness(date=self._day(self.clock.now()), total=180)), encoding="utf-8"
        )
        guard = BudgetGuard(path, daily_call_limit=200, clock=self.clock.now)
        decision = guard.check()
        self.assertTrue(decision["allowed"], decision)
        # 180 calls were already made today, so 20 remain — not the whole cap.
        self.assertEqual(decision["remaining"], 20)
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["total_calls"], 180)
        self.assertEqual(snapshot["state_recovery"]["rollover_clamped"]["to"], 180)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["total_calls"], 180)

    def test_rollover_with_an_explicit_moment_is_clamped_too(self):
        # White box: ``check(now=...)``/``snapshot(now=...)`` can roll the day inside
        # ``_roll`` without a reload, so the clamp must live there as well.
        path = self.dir / "orchestrator_budget.json"
        guard = BudgetGuard(path, daily_call_limit=200, clock=self.clock.now)
        guard.consume(agent_id="pickle-1")
        today = self._day(self.clock.now())
        path.with_name("orchestrator_budget.hw.json").write_text(
            json.dumps(self._witness(date=today, total=150)), encoding="utf-8"
        )
        stale = guard._blank(self._day(self.clock.now() - self.DAY))
        stale["total_calls"] = 3
        with mock.patch.object(guard, "_reload", return_value=stale):
            snapshot = guard.snapshot()
        self.assertEqual(snapshot["date"], today)
        self.assertEqual(snapshot["total_calls"], 150)
        self.assertEqual(snapshot["remaining"], 50)
        self.assertEqual(snapshot["state_recovery"]["rollover_clamped"]["to"], 150)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["total_calls"], 150)

    def test_next_day_without_a_witness_still_starts_from_zero(self):
        path = self.dir / "orchestrator_budget.json"
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        for _ in range(3):
            guard.consume(agent_id="pickle-1")
        self.clock.advance(self.DAY)
        snapshot = guard.snapshot()
        self.assertEqual(snapshot["total_calls"], 0)
        self.assertEqual(snapshot["remaining"], 5)
        self.assertNotIn("rollover_clamped", snapshot["state_recovery"])

    # -- N5: a damaged / future-dated witness beside a valid counter ----------
    def test_corrupt_witness_beside_a_valid_counter_fails_closed(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self._counter(date=self._day(self.clock.now()), total=2)), encoding="utf-8")
        path.with_name("orchestrator_budget.hw.json").write_text("{bad", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        decision = guard.check()
        self.assertFalse(decision["allowed"], decision)
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("witness", guard.snapshot()["state_recovery"]["reason"])
        with self.assertRaises(BudgetError):
            guard.consume(agent_id="pickle-1")

    def test_future_dated_witness_beside_a_valid_counter_fails_closed(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text(json.dumps(self._counter(date=self._day(self.clock.now()), total=2)), encoding="utf-8")
        path.with_name("orchestrator_budget.hw.json").write_text(
            json.dumps(self._witness(date="2026-12-20", total=2)), encoding="utf-8"
        )
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now)
        decision = guard.check()
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        self.assertIn("future", guard.snapshot()["state_recovery"]["reason"])

    # -- N6: restore_skipped entries name the snapshot they came from ---------
    def test_restore_skipped_records_the_real_snapshot_id(self):
        path = self.dir / "orchestrator_budget.json"
        path.write_text("{}", encoding="utf-8")  # parseable, schema damage
        backup.snapshot(self.dir, now=self.clock.now())
        backup.snapshot(self.dir, now=self.clock.now() + 10)
        path.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(path, daily_call_limit=5, clock=self.clock.now, backup_dir=self.dir / "backups")
        recovery = guard.snapshot()["state_recovery"]
        skipped = recovery["restore_skipped"]
        self.assertEqual(recovery["status"], "corrupt_fail_closed")
        self.assertEqual(len(skipped), 2, skipped)
        real = {item.name for item in backup._snapshot_dirs(self.dir / "backups")}
        for item in skipped:
            self.assertTrue(str(item.get("snapshot_id") or ""), item)
            self.assertIn(item["snapshot_id"], real)
            self.assertIn("schema", str(item["reason"]))

    # -- N7: a failing budget snapshot must not break the exported state ------
    def test_budget_snapshot_error_still_exports_the_state(self):
        orch = self.make_orchestrator()
        with mock.patch.object(
            orch.budget, "snapshot", side_effect=BudgetError("BUDGET_STATE_LOCKED", "lock busy")
        ):
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        self.assertEqual(outcome["action"], "idle")
        doc = orch.state_adapter.read()
        MiniAppStateAdapter.validate(doc)
        self.assertEqual(doc["budget"]["error"], "BUDGET_STATE_LOCKED")
        self.assertEqual(doc["budget"]["paid_api"], "blocked")

    def test_budget_snapshot_crash_is_contained(self):
        orch = self.make_orchestrator()
        with mock.patch.object(orch.budget, "snapshot", side_effect=RuntimeError("boom")):
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        self.assertEqual(outcome["action"], "idle")
        doc = orch.state_adapter.read()
        MiniAppStateAdapter.validate(doc)
        self.assertEqual(doc["budget"]["error"], "RuntimeError")


class StateWriteStopTests(TempDirCase):
    """N3/N4: a read-only state dir ends the loop with a STOP record, never bare OSError."""

    def test_lease_save_error_stops_the_loop_with_stop(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        with mock.patch.object(
            orch.store, "lease_tasks", side_effect=PermissionError("read-only file system")
        ):
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        self.assertFalse(outcome["ok"], outcome)
        self.assertEqual(outcome["action"], "stopped_state_unwritable")
        self.assertEqual(outcome["code"], "STATE_UNWRITABLE")
        self.assertTrue(outcome["stop"])
        self.assertTrue((self.dir / "state" / "STOP").is_file())
        # the instance remembers the halt even after the file is gone
        (self.dir / "state" / "STOP").unlink()
        self.assertEqual(orch.tick(handler=lambda event: {"status": "OK"})["action"], "stopped")

    def test_state_export_error_stops_the_loop_with_stop(self):
        orch = self.make_orchestrator()
        with mock.patch.object(
            orch.state_adapter, "export", side_effect=OSError("read-only file system")
        ):
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        self.assertEqual(outcome["action"], "stopped_state_unwritable")
        self.assertEqual(outcome["code"], "STATE_UNWRITABLE")
        self.assertTrue((self.dir / "state" / "STOP").is_file())

    def test_run_loop_breaks_on_a_state_write_failure(self):
        orch = self.make_orchestrator()
        with mock.patch.object(
            orch.state_adapter, "export", side_effect=PermissionError("read-only file system")
        ):
            result = orch.run(max_ticks=5, sleep=lambda seconds: None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["ticks"], 1)
        self.assertEqual(result["action"], "stopped_state_unwritable")

    @unittest.skipUnless(hasattr(os, "chmod") and os.name != "nt", "needs a POSIX read-only directory")
    def test_real_read_only_state_dir_leaves_a_stop_trace_and_does_not_raise(self):
        orch = self.make_orchestrator()
        state = self.dir / "state"
        before = set(Path(tempfile.gettempdir()).glob("ai-lab-STOP-*.json"))
        os.chmod(state, 0o500)  # r-x: no writes at all
        try:
            outcome = orch.tick(handler=lambda event: {"status": "OK"})
        finally:
            os.chmod(state, 0o700)
        traces = sorted(set(Path(tempfile.gettempdir()).glob("ai-lab-STOP-*.json")) - before)
        self.addCleanup(lambda: [path.unlink() for path in traces if path.exists()])
        self.assertTrue(str(outcome["action"]).startswith("stopped"), outcome)
        self.assertTrue(outcome["stop"])
        self.assertTrue(traces, "a halted loop must leave a trace somewhere")
        payload = json.loads(traces[-1].read_text(encoding="utf-8"))
        self.assertEqual(payload["intended_path"], str(state / "STOP"))
        self.assertEqual(payload["state_dir"], str(state.resolve()))
        self.assertTrue(outcome["stop_fallback"])
        self.assertEqual(orch.tick(handler=lambda event: {"status": "OK"})["action"], "stopped")


# ---------------------------------------------------------------------------
# Adaptive interval
# ---------------------------------------------------------------------------
class AdaptiveIntervalTests(unittest.TestCase):
    def test_backoff_on_429_and_recovery_on_success(self):
        interval = AdaptiveInterval(30.0, max_seconds=300.0)
        self.assertEqual(interval.current, 30.0)
        self.assertEqual(interval.on_rate_limited(), 60.0)
        self.assertEqual(interval.on_rate_limited(), 120.0)
        self.assertEqual(interval.on_rate_limited(), 240.0)
        self.assertEqual(interval.on_rate_limited(), 300.0)  # capped
        self.assertEqual(interval.rate_limit_events, 4)
        self.assertEqual(interval.on_success(), 150.0)
        self.assertEqual(interval.on_success(), 75.0)
        self.assertEqual(interval.on_success(), 37.5)
        self.assertEqual(interval.on_success(), 30.0)
        self.assertEqual(interval.on_success(), 30.0)

    def test_retry_after_is_respected(self):
        interval = AdaptiveInterval(30.0, max_seconds=600.0)
        self.assertEqual(interval.on_rate_limited(retry_after=200.0), 200.0)
        self.assertEqual(interval.on_rate_limited(retry_after=5.0), 400.0)

    def test_invalid_bounds(self):
        with self.assertRaises(ValueError):
            AdaptiveInterval(0)
        with self.assertRaises(ValueError):
            AdaptiveInterval(100, max_seconds=50)


# ---------------------------------------------------------------------------
# Event queue (dedup_key idempotency)
# ---------------------------------------------------------------------------
class EventQueueTests(TempDirCase):
    def test_derived_dedup_key_is_idempotent(self):
        store = QueueStore(self.dir / "q", clock=self.clock.now)
        queue = EventQueue(store, ledger_path=self.dir / "events.json", clock=self.clock.now)
        first = queue.submit(task_type="safe_compute", payload={"x": 1})
        second = queue.submit(task_type="safe_compute", payload={"x": 1})
        self.assertEqual(first["status"], "QUEUED")
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["task_id"], first["task_id"])
        self.assertEqual(store.status()["tasks"], 1)

    def test_explicit_dedup_key_dedups_across_event_ids(self):
        store = QueueStore(self.dir / "q", clock=self.clock.now)
        queue = EventQueue(store, ledger_path=self.dir / "events.json", clock=self.clock.now)
        first = queue.submit(task_type="job-a", event_id="EVT-1001", dedup_key="dedup-key-0001", payload={"a": 1})
        second = queue.submit(task_type="job-b", event_id="EVT-1002", dedup_key="dedup-key-0001", payload={"a": 2})
        self.assertEqual(first["status"], "QUEUED")
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertEqual(second["task_id"], "EVT-1001")
        self.assertEqual(store.status()["tasks"], 1)
        self.assertEqual(queue.summary()["duplicates"], 1)

    def test_ledger_survives_restart(self):
        store = QueueStore(self.dir / "q", clock=self.clock.now)
        ledger = self.dir / "events.json"
        queue = EventQueue(store, ledger_path=ledger, clock=self.clock.now)
        queue.submit(task_type="safe_compute", payload={"x": 1})
        again = EventQueue(store, ledger_path=ledger, clock=self.clock.now).submit(
            task_type="safe_compute", payload={"x": 1}
        )
        self.assertEqual(again["status"], "DUPLICATE")
        self.assertEqual(store.status()["tasks"], 1)


# ---------------------------------------------------------------------------
# Orchestrator polling loop: lease/ACK/fencing, retry, STOP, circuit, budget
# ---------------------------------------------------------------------------
class OrchestratorPollingTests(TempDirCase):
    def test_enqueue_lease_ack_done_end_to_end(self):
        orch = self.make_orchestrator()
        submitted = orch.enqueue_event(task_type="safe_compute", payload={"x": 1, "y": 2})
        seen = {}

        def handler(envelope):
            seen.update(envelope)
            return {"status": "OK", "result": {"sum": 3}}

        outcome = orch.tick(handler=handler)
        self.assertEqual(outcome["action"], "done")
        self.assertEqual(outcome["task_status"], "done")
        task = orch.store.task(submitted["task_id"])["task"]
        self.assertEqual(task["status"], "done")
        self.assertIn("lease_id", task)
        # the handler received the lease + fencing token issued by QueueStore
        self.assertTrue(str(seen["lease_id"]).startswith("ls_"))
        self.assertGreaterEqual(int(seen["fencing_token"]), 1)
        self.assertEqual(seen["attempt"], 1)
        self.assertEqual(seen["payload"], {"x": 1, "y": 2})
        completed = orch.store._state["completed"][submitted["dedup_key"]]
        self.assertEqual(completed["result"], {"sum": 3})
        self.assertEqual(completed["status"], "OK")
        self.assertEqual(orch.budget.snapshot()["total_calls"], 1)
        self.assertEqual(orch.stats["succeeded"], 1)

    def test_stale_fencing_token_is_rejected_by_reused_queue(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        leased = orch.store.lease_tasks("pickle-1-w", limit=1, agent_id="pickle-1")
        task = leased["tasks"][0]
        with self.assertRaises(QueueError) as ctx:
            orch.store.complete(
                {
                    "worker_id": "pickle-1-w",
                    "task_id": task["task_id"],
                    "lease_id": task["lease_id"],
                    "fencing_token": int(task["fencing_token"]) + 99,
                    "attempt": task["attempt"],
                    "status": "OK",
                    "result": {},
                }
            )
        self.assertEqual(ctx.exception.code, "FENCING_MISMATCH")

    def test_stop_flag_fails_closed_before_leasing(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        orch.store.set_stop(True, "test-stop")
        calls = []

        def handler(envelope):
            calls.append(envelope)
            return {"status": "OK"}

        outcome = orch.tick(handler=handler)
        self.assertEqual(outcome["action"], "stopped")
        self.assertTrue(outcome["stop"])
        self.assertEqual(calls, [])
        self.assertEqual(orch.store.status()["counts"], {"queued": 1})
        snapshot = orch.state_adapter.read()
        self.assertTrue(snapshot["stop"])
        self.assertEqual(snapshot["queue"]["counts"], {"queued": 1})

        # a plain STOP file (autostart convention) is honoured too
        orch.store.set_stop(False)
        (orch.state_dir / "STOP").write_text("{}", encoding="utf-8")
        self.assertEqual(orch.tick(handler=handler)["action"], "stopped")
        (orch.state_dir / "STOP").unlink()
        done = orch.tick(handler=handler)
        self.assertEqual(done["action"], "done")
        self.assertEqual(len(calls), 1)

    def test_retry_backoff_and_checkpoint_resume(self):
        orch = self.make_orchestrator(max_attempts=2)
        submitted = orch.enqueue_event(task_type="long_job", payload={"step": 0})
        received = []

        def handler(envelope):
            received.append(dict(envelope))
            if envelope["attempt"] == 1:
                return {"status": "ERROR", "error": "boom", "checkpoint": {"step": 1}}
            return {"status": "OK", "result": {"resumed_from": envelope["checkpoint"]}}

        first = orch.tick(handler=handler)
        self.assertEqual(first["action"], "retry_queued")
        self.assertEqual(first["outcome"], "RETRY_QUEUED")
        self.assertEqual(first["defer_seconds"], 5.0)  # backoff[attempt=1 -> 5s]
        self.assertEqual(first["attempt"], 2)
        self.assertTrue(first["checkpoint"])
        task = orch.store.task(submitted["task_id"])["task"]
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["checkpoint"]["data"], {"step": 1})

        # not yet due: lease is empty until available_after passes
        self.clock.advance(4.0)
        self.assertEqual(orch.tick(handler=handler)["action"], "idle")

        self.clock.advance(1.0)
        second = orch.tick(handler=handler)
        self.assertEqual(second["action"], "done")
        self.assertEqual(second["attempt"], 2)
        self.assertEqual(received[1]["checkpoint"]["data"], {"step": 1})
        self.assertEqual(orch.store.task(submitted["task_id"])["task"]["status"], "done")
        self.assertEqual(orch.stats["failed"], 1)
        self.assertEqual(orch.stats["succeeded"], 1)

    def test_exponential_backoff_sequence_and_terminal_failure(self):
        orch = self.make_orchestrator(max_attempts=3, circuit_max_restarts=10)
        orch.enqueue_event(task_type="always_fails", payload={})

        def handler(envelope):
            raise RuntimeError("engine down")

        outcomes = []
        for _ in range(3):
            outcomes.append(orch.tick(handler=handler))
            self.clock.advance(100.0)
        self.assertEqual(outcomes[0]["outcome"], "RETRY_QUEUED")
        self.assertEqual(outcomes[0]["defer_seconds"], 5.0)
        self.assertEqual(outcomes[1]["outcome"], "RETRY_QUEUED")
        self.assertEqual(outcomes[1]["defer_seconds"], 15.0)
        self.assertEqual(outcomes[2]["outcome"], "FAILED")
        self.assertEqual(outcomes[2]["task_status"], "failed")
        self.assertEqual(orch.store.status()["counts"], {"failed": 1})

    def test_missing_handler_fails_safely(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="nobody_handles_this", payload={})
        outcome = orch.tick()
        self.assertEqual(outcome["action"], "retry_queued")
        self.assertEqual(orch.stats["failed"], 1)

    def test_rate_limit_from_lease_adapts_interval(self):
        orch = self.make_orchestrator()
        original = orch.store.lease_tasks

        def raiser(*args, **kwargs):
            raise QueueError("RATE_LIMITED", "429 too many requests", 429)

        orch.store.lease_tasks = raiser
        first = orch.tick(handler=lambda e: {"status": "OK"})
        self.assertEqual(first["action"], "rate_limited")
        self.assertEqual(first["interval_seconds"], 60.0)
        second = orch.tick(handler=lambda e: {"status": "OK"})
        self.assertEqual(second["interval_seconds"], 120.0)
        del orch.store.lease_tasks
        self.assertNotIn("lease_tasks", orch.store.__dict__)
        # success halves the excess back towards base
        idle = orch.tick(handler=lambda e: {"status": "OK"})
        self.assertEqual(idle["action"], "idle")
        self.assertEqual(orch.interval.current, 60.0)
        orch.tick(handler=lambda e: {"status": "OK"})
        self.assertEqual(orch.interval.current, 30.0)

    def test_rate_limit_from_handler_uses_retry_after(self):
        orch = self.make_orchestrator(max_attempts=2)
        orch.enqueue_event(task_type="rate_limited_job", payload={})

        def handler(envelope):
            raise RateLimitedError("upstream 429", retry_after=90.0)

        outcome = orch.tick(handler=handler)
        self.assertEqual(outcome["action"], "retry_queued")
        self.assertEqual(outcome["interval_seconds"], 90.0)
        self.assertEqual(outcome["defer_seconds"], 90.0)
        self.assertEqual(orch.interval.rate_limit_events, 1)

    def test_daily_budget_cap_blocks_then_rolls_over(self):
        orch = self.make_orchestrator(daily_call_limit=2)
        for i in range(3):
            orch.enqueue_event(task_type="safe_compute", payload={"i": i})
        ok = lambda envelope: {"status": "OK", "result": {"i": envelope["payload"]["i"]}}
        self.assertEqual(orch.tick(handler=ok)["action"], "done")
        self.assertEqual(orch.tick(handler=ok)["action"], "done")
        blocked = orch.tick(handler=ok)
        self.assertEqual(blocked["action"], "budget_blocked")
        self.assertEqual(blocked["code"], "DAILY_CALL_LIMIT")
        self.assertFalse(blocked["ok"])
        self.assertEqual(orch.store.status()["counts"], {"done": 2, "queued": 1})
        self.clock.advance(86400)
        self.assertEqual(orch.tick(handler=ok)["action"], "done")
        self.assertEqual(orch.budget.snapshot()["total_calls"], 1)

    def test_handler_cost_is_blocked_by_zero_won_guard(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="paid_job", payload={})
        outcome = orch.tick(handler=lambda e: {"status": "OK", "cost_krw": 5})
        self.assertEqual(outcome["action"], "retry_queued")  # treated as failure
        self.assertGreaterEqual(orch.budget.snapshot()["paid_api_blocked"], 1)
        self.assertEqual(orch.budget.snapshot()["cost_krw"], 0.0)

    def test_circuit_breaker_opens_stop_after_repeated_failures(self):
        orch = self.make_orchestrator(max_attempts=1, circuit_max_restarts=2)
        for i in range(3):
            orch.enqueue_event(task_type="bad_job", payload={"i": i})

        def handler(envelope):
            raise RuntimeError("crash")

        first = orch.tick(handler=handler)
        self.assertEqual(first["action"], "failed")
        self.assertEqual(first["failures_in_window"], 1)
        self.clock.advance(1)
        second = orch.tick(handler=handler)
        self.assertEqual(second["action"], "failed")
        self.assertEqual(second["failures_in_window"], 2)
        self.clock.advance(1)
        third = orch.tick(handler=handler)
        self.assertEqual(third["action"], "circuit_open")
        self.assertTrue(third["stop"])
        self.assertTrue((orch.state_dir / "STOP").exists())
        self.assertEqual(orch.tick(handler=handler)["action"], "stopped")

    def test_run_loop_sleeps_adaptive_interval_and_stops_on_stop(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        sleeps = []
        result = orch.run(max_ticks=3, sleep=sleeps.append, handler=lambda e: {"status": "OK"})
        self.assertEqual(result["ticks"], 3)
        self.assertEqual(result["action"], "idle")
        self.assertEqual(len(sleeps), 2)  # no sleep after the final tick
        self.assertEqual(sleeps, [30.0, 30.0])

        stopped = self.make_orchestrator("state2")
        stopped.store.set_stop(True, "stop")
        sleeps2 = []
        result2 = stopped.run(max_ticks=5, sleep=sleeps2.append, handler=lambda e: {"status": "OK"})
        self.assertEqual(result2["ticks"], 1)
        self.assertEqual(result2["action"], "stopped")
        self.assertEqual(sleeps2, [])

    def test_scheduled_job_runs_inside_tick(self):
        orch = self.make_orchestrator()
        counter = {"n": 0}
        orch.scheduler.add_job(lambda: counter.__setitem__("n", counter["n"] + 1) or {"n": counter["n"]}, "interval", seconds=10, id="heartbeat")
        self.assertEqual(orch.tick(handler=lambda e: {"status": "OK"})["action"], "idle")
        self.assertEqual(counter["n"], 0)  # next_run = now + 10
        self.clock.advance(10)
        self.assertEqual(orch.tick(handler=lambda e: {"status": "OK"})["action"], "idle")
        self.assertEqual(counter["n"], 1)
        self.clock.advance(25)
        orch.tick(handler=lambda e: {"status": "OK"})
        self.assertEqual(counter["n"], 2)  # missed runs are skipped, not replayed


# ---------------------------------------------------------------------------
# Checkpoint snapshots & recovery (worker.backup reuse)
# ---------------------------------------------------------------------------
class CheckpointRecoveryTests(TempDirCase):
    def test_snapshot_restores_corrupt_queue_state(self):
        orch = self.make_orchestrator(snapshot_every_ticks=0)
        submitted = orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        orch.tick(handler=lambda e: {"status": "OK", "result": {"done": True}})
        snap = orch.save_state_snapshot()
        self.assertTrue(snap["ok"])
        self.assertGreaterEqual(snap["files"], 1)

        # corrupt the queue state after the snapshot
        orch.enqueue_event(task_type="safe_compute", payload={"x": 2})
        (orch.state_dir / "queue_state.json").write_text("{not valid json", encoding="utf-8")

        recovered = orch.recover_state()
        self.assertEqual(recovered["status"], "restored")
        self.assertEqual(recovered["snapshot_id"], snap["snapshot_id"])
        # QueueStore was reloaded from the restored file: the first task is done again present
        task = orch.store.task(submitted["task_id"])["task"]
        self.assertEqual(task["status"], "done")
        self.assertEqual(orch.tick(handler=lambda e: {"status": "OK"})["action"], "idle")

    def test_corruption_without_backup_stops_fail_closed(self):
        orch = self.make_orchestrator(snapshot_every_ticks=0)
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        (orch.state_dir / "queue_state.json").write_text("garbage", encoding="utf-8")
        result = orch.recover_state()
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "stopped_no_backup")
        self.assertTrue((orch.state_dir / "STOP").exists())
        self.assertEqual(orch.tick(handler=lambda e: {"status": "OK"})["action"], "stopped")


# ---------------------------------------------------------------------------
# Adapters: official / manual (ChatGPT·Claude consumer session) / mini-app
# ---------------------------------------------------------------------------
class OfficialAdapterTests(TempDirCase):
    def test_queue_mode_enqueues_and_dedups(self):
        store = QueueStore(self.dir / "q", clock=self.clock.now)
        events = EventQueue(store, ledger_path=self.dir / "events.json", clock=self.clock.now)
        adapter = OfficialAPIScheduledAdapter(events, clock=self.clock.now)
        first = adapter.dispatch({"task_type": "safe_compute", "payload": {"n": 1}}, agent_id="pickle-1", channel="pickle")
        self.assertTrue(first["ok"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["delivery"], "official_api_scheduled")
        second = adapter.dispatch({"task_type": "safe_compute", "payload": {"n": 1}}, agent_id="pickle-1", channel="pickle")
        self.assertEqual(second["status"], "duplicate")
        self.assertTrue(second["duplicate"])
        self.assertEqual(store.status()["tasks"], 1)

    def test_schedule_mode_records_without_executing(self):
        adapter = OfficialAPIScheduledAdapter(None, schedule_path=self.dir / "schedule.json", clock=self.clock.now)
        result = adapter.dispatch({"task_type": "daily_digest", "payload": {"day": 1}}, agent_id="pickle-1", channel="github")
        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["schedule"]["status"], "SCHEDULED_PENDING_EXECUTION")
        self.assertFalse(result["schedule"]["executed"])
        self.assertEqual(result["schedule"]["cost_krw"], 0)
        again = adapter.dispatch({"task_type": "daily_digest", "payload": {"day": 1}}, agent_id="pickle-1", channel="github")
        self.assertEqual(again["status"], "duplicate")
        reloaded = OfficialAPIScheduledAdapter(None, schedule_path=self.dir / "schedule.json", clock=self.clock.now)
        self.assertEqual(len(reloaded._schedules), 1)

    def test_unknown_channel_and_paid_cost_rejected(self):
        adapter = OfficialAPIScheduledAdapter(None, clock=self.clock.now)
        self.assertEqual(adapter.dispatch({"task_type": "x"}, agent_id="chatgpt", channel="unsupported")["code"], "UNSUPPORTED_CHANNEL")
        self.assertEqual(adapter.dispatch({"task_type": "x", "cost_krw": 3}, agent_id="pickle-1", channel="pickle")["code"], "PAID_API_BLOCKED")
        describe = adapter.describe()
        self.assertTrue(describe["automatic_call_supported"])
        self.assertIn("github", describe["channels"])


class ManualHandoffAdapterTests(TempDirCase):
    def test_capability_explicitly_states_no_automatic_call_and_forbids_bypass(self):
        adapter = ManualHandoffAdapter(self.dir / "manual.json", clock=self.clock.now)
        cap = adapter.capability("chatgpt")
        self.assertFalse(cap["automatic_call_supported"])
        self.assertEqual(cap["code"], "CONSUMER_SESSION_AUTO_UNSUPPORTED")
        self.assertIn("forbidden", cap["bypass_policy"])
        self.assertIn("chatgpt", cap["consumer_web_targets"])
        self.assertIn("claude", cap["consumer_web_targets"])
        self.assertTrue(cap["alternatives"])
        describe = adapter.describe()
        self.assertFalse(describe["automatic_call_supported"])
        self.assertEqual(describe["bypass_policy"], "forbidden")

    def test_dispatch_builds_messages_and_task_rows(self):
        path = self.dir / "manual.json"
        adapter = ManualHandoffAdapter(path, clock=self.clock.now)
        result = adapter.dispatch(
            {"task_type": "SECURITY_REVIEW", "instruction": "Code.gs 검토", "research_id": "R-043"},
            target="chatgpt",
            from_ai="pickle-1",
            priority="HIGH",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "queued_manual")
        self.assertEqual(result["code"], "MANUAL_HANDOFF_QUEUED")
        self.assertEqual(result["delivery"], "manual_handoff")
        self.assertFalse(result["automatic_call_supported"])
        msg_row = result["messages_row"]
        task_row = result["task_row"]
        self.assertEqual(len(msg_row), 9)   # MESSAGES: msg_id..dedup_key
        self.assertEqual(len(task_row), 10)  # TASK: id..output_ref
        self.assertEqual(msg_row[0], "MSG-MAN-" + msg_row[0].split("-")[-1])
        self.assertEqual(msg_row[3], "ChatGPT")
        self.assertEqual(msg_row[5], "MANUAL_HANDOFF")
        self.assertEqual(task_row[3], "ChatGPT")
        self.assertEqual(task_row[5], "SECURITY_REVIEW")
        self.assertEqual(task_row[8], "OPEN")
        self.assertFalse(result["entry"]["executed"])
        self.assertEqual(adapter.pending_count(), 1)

        # duplicate request -> same hand-off entry, nothing duplicated
        again = adapter.dispatch(
            {"task_type": "SECURITY_REVIEW", "instruction": "Code.gs 검토", "research_id": "R-043"},
            target="chatgpt",
            from_ai="pickle-1",
            priority="HIGH",
        )
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(adapter.pending_count(), 1)
        reloaded = ManualHandoffAdapter(path, clock=self.clock.now)
        self.assertEqual(reloaded.pending_count(), 1)

    def test_auto_invocation_requires_explicit_unsupported_error(self):
        adapter = ManualHandoffAdapter(None, clock=self.clock.now)
        result = adapter.dispatch({"task_type": "x", "instruction": "do"}, target="claude", require_auto=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["code"], "CONSUMER_SESSION_AUTO_UNSUPPORTED")
        self.assertEqual(adapter.pending_count(), 0)

    def test_browser_session_and_limit_bypass_are_forbidden(self):
        adapter = ManualHandoffAdapter(None, clock=self.clock.now)
        for envelope in (
            {"task_type": "x", "browser_automation": True},
            {"task_type": "x", "payload": {"cookies": "abc"}},
            {"task_type": "x", "rate_limit_bypass": True},
            {"task_type": "x", "limit_bypass": "yes"},
            {"task_type": "x", "nested": {"stealth": True}},
        ):
            result = adapter.dispatch(envelope, target="chatgpt")
            self.assertFalse(result["ok"], envelope)
            self.assertEqual(result["code"], "BYPASS_FORBIDDEN", envelope)
            self.assertEqual(result["status"], "forbidden")
        self.assertEqual(adapter.pending_count(), 0)

    def test_paid_cost_rejected(self):
        adapter = ManualHandoffAdapter(None, clock=self.clock.now)
        result = adapter.dispatch({"task_type": "x", "cost_krw": 10, "instruction": "hi"}, target="chatgpt")
        self.assertEqual(result["code"], "PAID_API_BLOCKED")


class AgentDispatchTests(TempDirCase):
    def test_dispatch_routes_by_adapter_and_blocks_consumer_session_as_official(self):
        orch = self.make_orchestrator()
        pickle_agent = {"agent_id": "pickle-1", "adapter": "pickle", "connected": True}
        result = orch.dispatch_agent(pickle_agent, {"task_type": "safe_compute", "payload": {"x": 1}})
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "queued")
        self.assertEqual(orch.store.status()["counts"], {"queued": 1})

        chatgpt = {"agent_id": "chatgpt", "adapter": "manual_handoff", "connected": True}
        manual = orch.dispatch_agent(chatgpt, {"task_type": "REVIEW", "instruction": "검토 요청"})
        self.assertEqual(manual["status"], "queued_manual")
        self.assertEqual(manual["target"], "chatgpt")
        self.assertEqual(orch.manual_adapter.pending_count(), 1)

        # an agent declaring ChatGPT as an official API channel is not routed automatically
        mislabelled = {"agent_id": "chatgpt", "adapter": "official_api", "connected": True}
        rejected = orch.dispatch_agent(mislabelled, {"task_type": "REVIEW", "instruction": "x"})
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["code"], "UNSUPPORTED_CHANNEL")

        # manual auto-call request is refused with the unsupported code
        forced = orch.dispatch_agent(chatgpt, {"task_type": "REVIEW", "instruction": "x", "require_auto": True})
        self.assertEqual(forced["code"], "CONSUMER_SESSION_AUTO_UNSUPPORTED")

        offline = {"agent_id": "vooy-1", "adapter": "official_api", "connected": False}
        self.assertEqual(orch.dispatch_agent(offline, {"task_type": "x"})["code"], "AGENT_UNREACHABLE")

        paid = orch.dispatch_agent(pickle_agent, {"task_type": "x", "cost_krw": 100})
        self.assertEqual(paid["code"], "PAID_API_BLOCKED")

    def test_manual_handoff_blocks_foreign_bypass_envelope(self):
        orch = self.make_orchestrator()
        chatgpt = {"agent_id": "claude-1", "adapter": "manual_handoff", "connected": True}
        result = orch.dispatch_agent(chatgpt, {"task_type": "x", "instruction": "hi", "browser_bypass": True})
        self.assertEqual(result["code"], "BYPASS_FORBIDDEN")
        self.assertEqual(orch.manual_adapter.pending_count(), 0)


class AutoAssignerTests(TempDirCase):
    def test_idle_detection_skill_match_no_duplicates_and_manual_fallback(self):
        assigner = AutoAssigner(self.dir / "assign.json", clock=self.clock.now)
        agents = [
            {"agent_id": "pickle-1", "adapter": "official_api", "connected": True, "idle": True, "skills": ["research", "code"]},
            {"agent_id": "pickle-2", "adapter": "official_api", "connected": True, "idle": True, "skills": ["code", "test"]},
            {"agent_id": "vooy-1", "adapter": "official_api", "connected": True, "idle": False, "skills": ["audit"]},
            {"agent_id": "chatgpt", "adapter": "manual_handoff", "connected": True, "idle": True, "skills": ["research"]},
            {"agent_id": "claude-1", "adapter": "manual", "connected": True, "idle": True, "skills": []},
        ]
        items = [
            {"work_id": "W-001", "required_skills": ["code"]},
            {"work_id": "W-002", "required_skills": ["test"]},
            {"work_id": "W-003", "required_skills": ["research"]},
            {"work_id": "W-004", "required_skills": ["welding"]},
        ]
        results = assigner.assign(items, agents)
        by_id = {r["work_id"]: r for r in results}
        self.assertEqual(by_id["W-001"]["status"], "ASSIGNED")
        self.assertEqual(by_id["W-001"]["assigned_to"], "pickle-1")
        self.assertEqual(by_id["W-002"]["assigned_to"], "pickle-2")
        # pickle-1 became busy after W-001 -> research goes to the manual-capable agent queue
        self.assertEqual(by_id["W-003"]["status"], "MANUAL_QUEUED")
        self.assertEqual(by_id["W-003"]["assigned_to"], "chatgpt")
        self.assertEqual(by_id["W-004"]["status"], "UNASSIGNED")
        self.assertEqual({r["work_id"] for r in results if r["status"] == "ASSIGNED"}, {"W-001", "W-002"})

        # asking again never double-assigns
        again = assigner.assign(items, agents)
        again_by_id = {r["work_id"]: r for r in again}
        for wid in ("W-001", "W-002", "W-003"):
            self.assertEqual(again_by_id[wid]["status"], "DUPLICATE")
            self.assertEqual(again_by_id[wid]["assigned_to"], by_id[wid]["assigned_to"])
        self.assertEqual(again_by_id["W-004"]["status"], "UNASSIGNED")

        # busy-only agents produce an explicit unassigned reason
        busy_only = [{"agent_id": "pickle-1", "adapter": "official_api", "connected": True, "idle": False, "skills": ["code"]}]
        result = assigner.assign([{"work_id": "W-005", "required_skills": ["code"]}], busy_only)
        self.assertEqual(result[0]["status"], "UNASSIGNED")
        self.assertEqual(result[0]["reason"], "all_capable_agents_busy")

        # ledger survives restart
        reloaded = AutoAssigner(self.dir / "assign.json", clock=self.clock.now)
        self.assertEqual(len(reloaded.assigned()), 3)

    def test_assign_work_with_dispatch_queues_official_and_manual(self):
        orch = self.make_orchestrator()
        agents = [
            {"agent_id": "pickle-1", "adapter": "official_api", "connected": True, "idle": True, "skills": ["code"]},
            {"agent_id": "chatgpt", "adapter": "manual_handoff", "connected": True, "idle": True, "skills": ["research"]},
        ]
        items = [
            {"work_id": "W-101", "task_type": "safe_compute", "required_skills": ["code"], "payload": {"x": 1}},
            {"work_id": "W-102", "task_type": "review", "required_skills": ["research"], "instruction": "검토 부탁"},
        ]
        results = orch.assign_work(items, agents, dispatch=True)
        self.assertEqual(results[0]["status"], "ASSIGNED")
        self.assertEqual(results[0]["dispatch"]["status"], "queued")
        self.assertEqual(results[1]["status"], "MANUAL_QUEUED")
        self.assertEqual(results[1]["dispatch"]["status"], "queued_manual")
        self.assertEqual(orch.store.status()["counts"], {"queued": 1})
        self.assertEqual(orch.manual_adapter.pending_count(), 1)
        # the queued task is processed by the normal polling loop
        self.assertEqual(orch.tick(handler=lambda e: {"status": "OK"})["action"], "done")


# ---------------------------------------------------------------------------
# Knowledge index (RESEARCH / KNOWLEDGE sharing)
# ---------------------------------------------------------------------------
class KnowledgeIndexTests(TempDirCase):
    def test_snapshot_counts_tags_search_and_reload(self):
        index = KnowledgeIndex(self.dir / "knowledge_index.json", clock=self.clock.now)
        research = [
            {"research_id": "R-001", "title": "queue lease design", "keywords": "queue, lease, fencing"},
            {"research_id": "R-002", "title": "n8n license", "tags": ["license", "n8n"]},
            {"title": "no id row is skipped"},
        ]
        knowledge = [
            {"knowledge_id": "K-001", "rule_or_finding": "0원 원칙: 유료 API 차단", "tags": "budget, zero-cost"},
            {"rule_or_finding": "no id gets a deterministic hash id", "keywords": "dedup"},
        ]
        snapshot = index.build_snapshot(research, knowledge)
        self.assertEqual(snapshot["counts"], {"research": 2, "knowledge": 2, "total": 4})
        self.assertEqual(snapshot["tag_index"]["queue"], ["R-001"])
        self.assertIn("R-001", index.search("lease"))
        self.assertEqual(index.search(tags=["license", "n8n"]), ["R-002"])
        self.assertEqual(index.search(kind="KNOWLEDGE", tags=["budget"]), ["K-001"])
        self.assertEqual(index.summary()["counts"]["total"], 4)

        reloaded = KnowledgeIndex(self.dir / "knowledge_index.json", clock=self.clock.now)
        self.assertEqual(reloaded.search("fencing"), ["R-001"])
        self.assertEqual(reloaded.summary()["built_at"], snapshot["built_at"])

    def test_empty_input_produces_zero_counts_without_invented_entries(self):
        index = KnowledgeIndex(self.dir / "knowledge_index.json", clock=self.clock.now)
        snapshot = index.build_snapshot([], [])
        self.assertEqual(snapshot["counts"], {"research": 0, "knowledge": 0, "total": 0})
        self.assertEqual(snapshot["entries"], [])
        self.assertEqual(index.search("anything"), [])
        self.assertEqual(index.summary()["built_at"], snapshot["built_at"])

    def test_orchestrator_builds_index_and_exports_counts(self):
        orch = self.make_orchestrator()
        orch.build_knowledge_index(
            [{"research_id": "R-043", "title": "orchestrator", "tags": "engine"}],
            [{"knowledge_id": "K-043", "rule_or_finding": "stdlib 오케스트레이터 채택", "tags": "engine, decision"}],
        )
        self.assertTrue((orch.state_dir / "knowledge_index.json").exists())
        snapshot = orch.state_adapter.read()
        self.assertEqual(snapshot["knowledge_index"]["counts"], {"research": 1, "knowledge": 1, "total": 2})


# ---------------------------------------------------------------------------
# Mini-app state snapshot contract
# ---------------------------------------------------------------------------
class MiniAppStateAdapterTests(TempDirCase):
    def test_build_export_validate_read(self):
        adapter = MiniAppStateAdapter(self.dir / MiniAppStateAdapter.FILE_NAME)
        doc = MiniAppStateAdapter.build(
            generated_at="2026-12-16T12:00:00+00:00",
            stop=False,
            queue={"tasks": 1, "counts": {"done": 1}, "leases": 0, "handoffs_pending": 0},
            budget={"total_calls": 1, "daily_call_limit": 10, "cost_krw": 0.0},
            poll={"outcome": "done", "ticks": 1},
            adapters={"manual_handoff": {"automatic_call_supported": False}},
        )
        exported = adapter.export(doc)
        self.assertTrue(exported["ok"])
        loaded = adapter.read()
        self.assertEqual(loaded["schema"], "orchestrator-state/1")
        self.assertTrue(loaded["read_only"])
        self.assertEqual(loaded["queue"]["counts"], {"done": 1})
        MiniAppStateAdapter.validate(loaded)

    def test_estimated_progress_fields_are_rejected(self):
        adapter = MiniAppStateAdapter(self.dir / "state.json")
        base = MiniAppStateAdapter.build(
            generated_at="2026-12-16T12:00:00+00:00",
            stop=False,
            queue={},
            budget={},
            poll={},
            adapters={},
        )
        for key in ("estimated_progress", "projected_completion", "eta_seconds", "predicted_percent", "guess_rate"):
            bad = dict(base)
            bad[key] = 50
            with self.assertRaises(ValueError, msg=key):
                MiniAppStateAdapter.validate(bad)
        nested = dict(base)
        nested["poll"] = {"estimated_progress": 10}
        with self.assertRaises(ValueError):
            MiniAppStateAdapter.validate(nested)
        # export refuses the same document and writes nothing
        bad = dict(base, estimated_progress=50)
        with self.assertRaises(ValueError):
            adapter.export(bad)
        self.assertFalse((self.dir / "state.json").exists())

    def test_validate_rejects_wrong_schema_missing_keys_or_writable(self):
        base = MiniAppStateAdapter.build(
            generated_at="x", stop=False, queue={}, budget={}, poll={}, adapters={}
        )
        with self.assertRaises(ValueError):
            MiniAppStateAdapter.validate(dict(base, schema="other/1"))
        missing = dict(base)
        missing.pop("queue")
        with self.assertRaises(ValueError):
            MiniAppStateAdapter.validate(missing)
        with self.assertRaises(ValueError):
            MiniAppStateAdapter.validate(dict(base, read_only=False))

    def test_read_contract_declares_read_only_and_forbidden_fields(self):
        contract = MiniAppStateAdapter.read_contract()
        self.assertEqual(contract["schema"], "orchestrator-state/1")
        self.assertTrue(contract["read_only"])
        self.assertIn("actual measured counts only", " ".join(contract["rules"]))
        self.assertIn("forbidden", " ".join(contract["rules"]))

    def test_orchestrator_snapshot_reflects_actual_counts_only(self):
        orch = self.make_orchestrator()
        orch.enqueue_event(task_type="safe_compute", payload={"x": 1})
        orch.tick(handler=lambda e: {"status": "OK"})
        snapshot = orch.state_adapter.read()
        MiniAppStateAdapter.validate(snapshot)
        self.assertEqual(snapshot["queue"]["counts"], {"done": 1})
        self.assertEqual(snapshot["budget"]["total_calls"], 1)
        self.assertEqual(snapshot["budget"]["cost_krw"], 0.0)
        self.assertEqual(snapshot["poll"]["outcome"], "done")
        self.assertEqual(snapshot["poll"]["ticks"], 1)
        self.assertFalse(snapshot["stop"])
        self.assertIn("official_api_scheduled", snapshot["adapters"])
        self.assertIn("manual_handoff", snapshot["adapters"])
        self.assertEqual(snapshot["manual_queue"]["pending"], 0)


# ---------------------------------------------------------------------------
# Lightweight scheduler (APScheduler-compatible subset)
# ---------------------------------------------------------------------------
class LightweightSchedulerTests(TempDirCase):
    def test_interval_job_runs_when_due_and_reschedules(self):
        scheduler = LightweightScheduler(clock=self.clock.now)
        calls = []
        job_id = scheduler.add_job(lambda **kw: calls.append(kw) or {"n": len(calls)}, "interval", seconds=10, id="job-a", kwargs={"k": 1})
        self.assertEqual(job_id, "job-a")
        self.assertEqual(scheduler.run_pending(), [])
        self.clock.advance(10)
        ran = scheduler.run_pending()
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0]["job_id"], "job-a")
        self.assertEqual(calls, [{"k": 1}])
        job = scheduler.get_job("job-a")
        self.assertEqual(job["runs"], 1)
        self.assertEqual(job["next_run_time"], 1020.0)
        self.clock.advance(35)  # missed several intervals: run once, skip the rest
        ran = scheduler.run_pending()
        self.assertEqual(len(ran), 1)
        self.assertEqual(scheduler.get_job("job-a")["next_run_time"], 1050.0)
        scheduler.remove_job("job-a")
        self.assertIsNone(scheduler.get_job("job-a"))
        with self.assertRaises(KeyError):
            scheduler.remove_job("missing")

    def test_rejects_non_interval_trigger_and_bad_seconds(self):
        scheduler = LightweightScheduler(clock=self.clock.now)
        with self.assertRaises(ValueError):
            scheduler.add_job(lambda: None, "cron", seconds=10)
        with self.assertRaises(ValueError):
            scheduler.add_job(lambda: None, "interval", seconds=0)
        scheduler.add_job(lambda: None, "interval", seconds=5, id="dup", replace_existing=True)
        with self.assertRaises(ValueError):
            scheduler.add_job(lambda: None, "interval", seconds=5, id="dup", replace_existing=False)

    def test_job_error_is_isolated(self):
        scheduler = LightweightScheduler(clock=self.clock.now)
        scheduler.add_job(lambda: 1 / 0, "interval", seconds=5, id="boom")
        self.clock.advance(5)
        ran = scheduler.run_pending()
        self.assertEqual(ran[0]["outcome"], {"error": "ZeroDivisionError"})
        self.assertEqual(scheduler.get_job("boom")["runs"], 1)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
class OrchestratorCliTests(TempDirCase):
    def run_cli(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = orch_mod.main(argv)
        return code, buffer.getvalue()

    def test_version_and_contract_cli(self):
        code, out = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["version"], orch_mod.ORCHESTRATOR_VERSION)
        self.assertIn("langgraph", payload["engine_review"])
        code, out = self.run_cli(["--contract"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["schema"], "orchestrator-state/1")

    def test_status_cli_is_read_only(self):
        state = self.dir / "cli-state"
        code, out = self.run_cli(["--status", "--state-dir", str(state)])
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(out)["snapshot"])
        self.assertFalse(state.exists())

        orch = Orchestrator(state, worker_id="pickle-1-w", agent_id="pickle-1", clock=self.clock.now, snapshot_every_ticks=0)
        orch.tick(handler=lambda e: {"status": "OK"})
        before = (state / "orchestrator_state.json").read_text(encoding="utf-8")
        code, out = self.run_cli(["--status", "--state-dir", str(state)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["snapshot"]["schema"], "orchestrator-state/1")
        self.assertEqual((state / "orchestrator_state.json").read_text(encoding="utf-8"), before)

    def test_no_args_prints_help_and_returns_2(self):
        code, _ = self.run_cli([])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
