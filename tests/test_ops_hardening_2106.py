"""PKL1-RP-OPS-001 / GPT-LAB-1218-21-06 ③ ops-hardening tests.

Synthetic only: temporary folders, FakeClock, in-memory backends and invented
values.  No network, no real sheet, no real alert delivery (실발송 0건).
Covers the four gaps left after PKL1-RP-P0-04:

1. STOP restart persistence + fail-closed on damaged/unreadable/permission errors
   (temp-dir fallback marker was write-only; ``Path.exists()`` swallowed errors).
2. Usage ledger monotonic non-decreasing across corruption / concurrent writes /
   old-snapshot restores (all counters witnessed, clamp persisted, alert event).
3. Sheets transport read 429 retry wiring + ``coalesced_reads`` / ``429_retries``
   / ``dedup_skipped_writes`` metrics aliases.
4. Standard alert event schema + in-memory outbox (dedup / ACK / retry / flood
   caps / consent status) aligned with VOOY1-RP-005-FIELDS, VOOY1-RP-PKLVOOY002,
   PKL3-RP-008 and MUSE1-RP-025.
"""
from __future__ import annotations

import json
import os
import random
import re
import tempfile
import threading
import time
import unicodedata
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from lab import alert_events
from lab import stop_state
from lab.budget_state import witness_regressions, read_high_water
from lab.orchestrator import BudgetError, BudgetGuard, Orchestrator, _BudgetStateLock  # noqa: F401
from lab.queue_server import QueueError, QueueStore
from lab.sheets_bridge import MemorySheetsBackend, RateLimitError
from lab.sheets_transport import RetryPolicy, SheetsTransport, WriteQueue
from tests.support import FakeClock
from worker import autostart, backup
from worker.guard import ResourceSnapshot
from worker.local_worker import LocalWorker, WorkerConfig, read_status
from worker.local_worker import main as worker_main
from worker.queue import InMemoryQueueTransport

KST = alert_events.KST
RANGE_A = "MESSAGES!A1:C3"


def kst_epoch(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=KST).timestamp()


def counter_payload(*, date: str, total: int = 0, blocked: int = 0, paid: int = 0, agents: dict | None = None) -> dict:
    return {
        "date": date,
        "total_calls": total,
        "calls_by_agent": dict(agents or {}),
        "blocked_calls": blocked,
        "paid_api_blocked": paid,
        "cost_krw": 0.0,
    }


def witness_payload(*, date: str, total: int = 0, blocked: int = 0, paid: int = 0, agents: dict | None = None, schema: int = 2) -> dict:
    return {
        "schema": schema,
        "date": date,
        "total_calls": total,
        "blocked_calls": blocked,
        "paid_api_blocked": paid,
        "calls_by_agent": dict(agents or {}),
        "updated_at": "2026-12-18T00:00:00+00:00",
    }


def seeded_tabs() -> dict:
    return {
        "MESSAGES": [["msg_id", "sender", "content"], ["MSG-1", "pickle-1", "hello"]],
        "CONFIG": [["STOP"], ["FALSE"]],
    }


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.state = self.dir / "state"
        self.state.mkdir()


# ---------------------------------------------------------------------------
# 1. STOP restart persistence / fail-closed
# ---------------------------------------------------------------------------
class StopStateHardeningTests(TempDirCase):
    def _remove_fallback(self) -> None:
        for path in (stop_state.stop_fallback_path(self.state),):
            if path.exists():
                path.unlink()

    def test_corrupt_or_odd_stop_entry_still_means_stop(self):
        stop_path = self.state / "STOP"
        stop_path.write_text("{broken json", encoding="utf-8")
        status = stop_state.stop_status(self.state)
        self.assertTrue(status["stop"])
        self.assertTrue(status["present"])
        self.assertIn("broken", status["detail"])  # damaged content is still evidence, never "no STOP"
        # a directory named STOP / a dangling symlink is still a marker (no fail-open)
        stop_path.unlink()
        stop_path.mkdir()
        self.assertTrue(stop_state.stop_present(self.state))
        stop_path.rmdir()
        if hasattr(os, "symlink"):
            os.symlink(str(self.state / "missing-target"), str(stop_path))
            self.assertTrue(stop_state.stop_present(self.state))
            stop_path.unlink()

    def test_stat_permission_error_is_fail_closed_stop(self):
        real_lstat = os.lstat

        def flaky_lstat(path, *args, **kwargs):
            if Path(path).name == "STOP":
                raise PermissionError("ACL denied")
            return real_lstat(path, *args, **kwargs)

        with mock.patch("lab.stop_state.os.lstat", side_effect=flaky_lstat):
            status = stop_state.stop_status(self.state)
            self.assertTrue(status["stop"])
            self.assertTrue(status["unreadable"])
            self.assertIn("stop_stat_failed", status["reason"])
            self.assertTrue(stop_state.stop_present(self.state))
            self.assertTrue(autostart.stop_present(self.state))
            store = QueueStore(self.state, clock=lambda: 1000.0)
            self.assertTrue(store.stop_requested())

    def test_autostart_and_supervisor_honour_stat_failure(self):
        work = self.dir / "work"
        work.mkdir()
        real_lstat = os.lstat

        def flaky_lstat(path, *args, **kwargs):
            if Path(path).name == "STOP":
                raise PermissionError("ACL denied")
            return real_lstat(path, *args, **kwargs)

        with mock.patch("lab.stop_state.os.lstat", side_effect=flaky_lstat):
            called = []
            sup = autostart.Supervisor(work, work / "config.json", spawn=lambda: called.append(1) or 0, sleep=lambda s: None)
            result = sup.run()
        self.assertEqual(result["action"], "stopped")
        self.assertEqual(called, [])

    @unittest.skipUnless(hasattr(os, "chmod") and os.name != "nt", "needs a POSIX read-only directory")
    def test_fallback_stop_survives_restart_and_resume_clears_both(self):
        self.addCleanup(self._remove_fallback)
        os.chmod(self.state, 0o500)
        try:
            written = backup.write_stop_files(self.state, "state dir read-only halt")
        finally:
            os.chmod(self.state, 0o700)
        self.assertEqual(len(written), 1)
        fallback = Path(written[0])
        self.assertEqual(fallback, stop_state.stop_fallback_path(self.state))
        self.assertFalse((self.state / "STOP").exists())
        # a fresh process/instance after the halt sees STOP (used to be fail-open)
        self.assertTrue(stop_state.stop_present(self.state))
        self.assertTrue(backup.stop_marker_present(self.state))
        store = QueueStore(self.state, clock=lambda: 1000.0)
        self.assertTrue(store.stop_requested())
        orch = Orchestrator(self.state, clock=lambda: 1000.0)
        calls = []
        outcome = orch.tick(handler=lambda env: calls.append(env) or {"status": "OK"})
        self.assertEqual(outcome["action"], "stopped")
        self.assertEqual(calls, [])
        # resume must clear the state-dir marker, stop_dir marker and temp fallback together
        cleared = backup.clear_stop_markers(self.state)
        self.assertTrue(cleared["ok"])
        self.assertIn(str(fallback), cleared["removed"])
        self.assertFalse(fallback.exists())
        self.assertFalse(stop_state.stop_present(self.state))
        self.assertTrue(orch.tick(handler=lambda env: {"status": "OK"})["ok"])

    def test_queue_store_resume_clears_temp_fallback(self):
        self.addCleanup(self._remove_fallback)
        fallback = stop_state.stop_fallback_path(self.state)
        stop_state._atomic_json(fallback, {"reason": "hidden fallback"})
        store = QueueStore(self.state, clock=lambda: 1000.0)
        self.assertTrue(store.stop_requested())
        self.assertEqual(store.stop_detail()["fallback_present"], True)
        result = store.set_stop(False)
        self.assertFalse(result["stop"])
        self.assertFalse(fallback.exists())
        # a plain state-dir STOP still works as before
        store.set_stop(True, "manual")
        self.assertTrue((self.state / "STOP").is_file())
        self.assertTrue(store.stop_requested())

    def test_failed_clear_stays_stopped(self):
        self.addCleanup(self._remove_fallback)
        self.state.joinpath("STOP").write_text("{}", encoding="utf-8")
        fallback = stop_state.stop_fallback_path(self.state)
        stop_state._atomic_json(fallback, {"reason": "x"})
        real_unlink = os.unlink

        def flaky_unlink(path, *args, **kwargs):
            if str(path) == str(fallback):
                raise PermissionError("locked")
            return real_unlink(path, *args, **kwargs)

        with mock.patch("lab.stop_state.os.unlink", side_effect=flaky_unlink):
            result = stop_state.clear_stop_markers(self.state)
            self.assertFalse(result["ok"])
            self.assertTrue(result["failed"])
            store = QueueStore(self.state, clock=lambda: 1000.0)
            with self.assertRaises(QueueError) as ctx:
                store.set_stop(False)
            self.assertEqual(ctx.exception.code, "STOP_CLEAR_FAILED")
            self.assertTrue(store.stop_requested())

    def test_orchestrator_halt_writes_stop_to_state_and_stop_dir(self):
        self.addCleanup(self._remove_fallback)
        stop_dir = self.dir / "worker"
        stop_dir.mkdir()
        orch = Orchestrator(self.state, clock=lambda: 1000.0, stop_dir=stop_dir)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        restarted = Orchestrator(self.state, clock=lambda: 1000.0, stop_dir=stop_dir)
        outcome = restarted.tick(handler=lambda env: {"status": "OK"})
        self.assertEqual(outcome["code"], "BUDGET_STATE_CORRUPT")
        self.assertTrue((self.state / "STOP").is_file())
        self.assertTrue((stop_dir / "STOP").is_file())
        # a fresh instance still sees the halt; the symlinked instance was never running
        self.assertFalse(orch.is_stopped() is None)


# ---------------------------------------------------------------------------
# 2. Usage ledger monotonic non-decreasing
# ---------------------------------------------------------------------------
class LedgerMonotonicTests(TempDirCase):
    TODAY = "1970-01-01"

    def _paths(self):
        counter = self.state / "orchestrator_budget.json"
        witness = self.state / "orchestrator_budget.hw.json"
        return counter, witness

    def test_same_day_lower_snapshot_is_held_back_on_whole_snapshot_restore(self):
        counter, witness = self._paths()
        # a valid queue file is present at snapshot time so the snapshot can repair it
        (self.state / "queue_state.json").write_text(json.dumps({"version": 1, "tasks": {}, "order": []}), encoding="utf-8")
        # earlier snapshot of the same day with 2 calls
        counter.write_text(json.dumps(counter_payload(date=self.TODAY, total=2, agents={"pickle-1": 2})), encoding="utf-8")
        witness.write_text(json.dumps(witness_payload(date=self.TODAY, total=2, agents={"pickle-1": 2})), encoding="utf-8")
        backup.snapshot(self.state, now=1000.0)
        # usage advanced to 5 today
        counter.write_text(json.dumps(counter_payload(date=self.TODAY, total=5, agents={"pickle-1": 5})), encoding="utf-8")
        witness.write_text(json.dumps(witness_payload(date=self.TODAY, total=5, agents={"pickle-1": 5})), encoding="utf-8")
        # the live counter is damaged and another file needs repair
        counter.write_text("{broken", encoding="utf-8")
        (self.state / "queue_state.json").write_text("{broken", encoding="utf-8")
        result = backup.recover(self.state, now=1010.0)
        self.assertTrue(result["ok"], result)
        held = {item["key"]: item["reason"] for item in result["protected_skipped"]}
        self.assertIn("orchestrator_budget.json", held)
        self.assertIn("decrease recorded usage", held["orchestrator_budget.json"])
        # the lower snapshot was NOT written over the damaged counter
        self.assertEqual(counter.read_text(encoding="utf-8"), "{broken")

    def test_budget_guard_clamps_and_persists_same_day_rollback_with_alert(self):
        counter, _witness = self._paths()
        clock = FakeClock(1000.0)
        guard = BudgetGuard(counter, daily_call_limit=3, clock=clock.now)
        guard.consume(agent_id="pickle-1")  # total 1 -> snapshot below
        backup.snapshot(self.state, now=clock.now())
        guard.consume(agent_id="pickle-1")
        guard.consume(agent_id="pickle-1")  # total 3, witness 3
        counter.write_text("{broken", encoding="utf-8")
        restored = BudgetGuard(counter, daily_call_limit=3, clock=clock.now, backup_dir=self.state / "backups")
        # immediately after construction the clamped count is already on disk again
        self.assertEqual(json.loads(counter.read_text(encoding="utf-8"))["total_calls"], 3)
        snap = restored.snapshot()
        self.assertEqual(snap["total_calls"], 3)
        # the clamped value is persisted on disk inside the locked write, not just in memory
        on_disk = json.loads(counter.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["total_calls"], 3)
        monotonic = snap["state_recovery"]["monotonic"]
        self.assertEqual(monotonic["regressions"][0]["field"], "total_calls")
        self.assertEqual(monotonic["regressions"][0]["candidate"], 1)
        self.assertEqual(monotonic["regressions"][0]["recorded"], 3)
        codes = [event["code"] for event in restored.alerts]
        self.assertIn("LEDGER_REGRESSION", codes)
        event = [e for e in restored.alerts if e["code"] == "LEDGER_REGRESSION"][0]
        self.assertEqual(alert_events.validate_alert_event(event), [])
        self.assertFalse(event["delivery"]["sent"])
        self.assertTrue(event["user_action_required"])
        self.assertEqual(event["state"], "LEDGER_DAMAGED")

    def test_valid_counter_below_witness_is_clamped_persisted_and_alerted(self):
        counter, witness = self._paths()
        counter.write_text(json.dumps(counter_payload(date=self.TODAY, total=2, agents={"pickle-1": 2})), encoding="utf-8")
        witness.write_text(json.dumps(witness_payload(date=self.TODAY, total=5, blocked=1, paid=1, agents={"pickle-1": 5})), encoding="utf-8")
        guard = BudgetGuard(counter, daily_call_limit=10, clock=lambda: 1000.0)
        decision = guard.check(agent_id="pickle-1")
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["remaining"], 5)  # 10 - 5 (recorded), not 10 - 2
        snap = guard.snapshot()
        self.assertEqual(snap["total_calls"], 5)
        self.assertEqual(json.loads(counter.read_text(encoding="utf-8"))["total_calls"], 5)
        self.assertTrue(any(e["code"] == "LEDGER_REGRESSION" for e in guard.alerts))

    def test_extended_witness_clamps_blocked_and_agent_counters(self):
        counter, witness = self._paths()
        counter.write_text(
            json.dumps(counter_payload(date=self.TODAY, total=5, blocked=0, paid=0, agents={"pickle-1": 1})),
            encoding="utf-8",
        )
        witness.write_text(
            json.dumps(witness_payload(date=self.TODAY, total=5, blocked=4, paid=3, agents={"pickle-1": 5, "pickle-2": 2})),
            encoding="utf-8",
        )
        guard = BudgetGuard(counter, daily_call_limit=10, clock=lambda: 1000.0)
        snap = guard.snapshot()
        self.assertEqual(snap["blocked_calls"], 4)
        self.assertEqual(snap["paid_api_blocked"], 3)
        self.assertEqual(snap["calls_by_agent"], {"pickle-1": 5, "pickle-2": 2})
        on_disk = json.loads(counter.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["blocked_calls"], 4)
        self.assertEqual(on_disk["calls_by_agent"], {"pickle-1": 5, "pickle-2": 2})
        fields = snap["state_recovery"]["high_water_clamped_fields"]
        self.assertIn("blocked_calls", fields)
        self.assertIn("calls_by_agent[pickle-2]", fields)

    def test_deleted_counter_clamps_from_extended_witness_and_alerts(self):
        counter, witness = self._paths()
        witness.write_text(json.dumps(witness_payload(date=self.TODAY, total=3, agents={"pickle-1": 3})), encoding="utf-8")
        guard = BudgetGuard(counter, daily_call_limit=5, clock=lambda: 1000.0)
        snap = guard.snapshot()
        self.assertEqual(snap["total_calls"], 3)
        self.assertEqual(snap["calls_by_agent"], {"pickle-1": 3})
        self.assertEqual(json.loads(counter.read_text(encoding="utf-8"))["total_calls"], 3)
        self.assertTrue(any(e["code"] == "LEDGER_REGRESSION" for e in guard.alerts))
        self.assertEqual(len(guard.alerts), 1)

    def test_witness_write_failure_is_fail_closed(self):
        counter, witness = self._paths()
        guard = BudgetGuard(counter, daily_call_limit=5, clock=lambda: 1000.0)
        import lab.orchestrator as orch_mod

        real_atomic_json = orch_mod._atomic_json

        def fail_witness(path, payload):
            if str(path).endswith(".hw.json"):
                raise OSError("disk full")
            return real_atomic_json(path, payload)

        with mock.patch.object(orch_mod, "_atomic_json", side_effect=fail_witness):
            with self.assertRaises(BudgetError) as ctx:
                guard.consume(agent_id="pickle-1")
        self.assertEqual(ctx.exception.code, "BUDGET_STATE_UNWRITABLE")
        snap = guard.snapshot()
        self.assertEqual(snap["state_recovery"]["status"], "state_unwritable")
        self.assertTrue(str(snap["state_recovery"]["high_water"]).startswith("write_failed"))
        self.assertTrue(any(e["code"] == "BUDGET_STATE_UNWRITABLE" for e in guard.alerts))

    def test_corrupt_counter_without_backup_fails_closed_and_emits_alert(self):
        counter, _witness = self._paths()
        counter.write_text("{broken", encoding="utf-8")
        guard = BudgetGuard(counter, daily_call_limit=5, clock=lambda: 1000.0)
        decision = guard.check()
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["code"], "BUDGET_STATE_CORRUPT")
        event = [e for e in guard.alerts if e["code"] == "BUDGET_STATE_CORRUPT"][0]
        self.assertEqual(alert_events.validate_alert_event(event), [])
        self.assertEqual(event["state"], "LEDGER_DAMAGED")
        self.assertTrue(event["ack"]["required"])
        self.assertEqual(event["ack"]["status"], "UNACKED")
        self.assertTrue(event["title"].startswith("[P0] BUDGET_STATE_CORRUPT"))

    def test_concurrent_consumes_do_not_lose_usage(self):
        counter, witness = self._paths()
        fixed_now = 1000.0
        errors: list[BaseException] = []
        barrier = threading.Barrier(4)

        def worker(index: int) -> None:
            try:
                guard = BudgetGuard(counter, daily_call_limit=100, clock=lambda: fixed_now)
                barrier.wait(timeout=5.0)
                for _ in range(15):
                    guard.consume(agent_id="agent-%d" % index)
            except BaseException as exc:  # noqa: BLE001 - collected for assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30.0)
        self.assertEqual(errors, [])
        on_disk = json.loads(counter.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["total_calls"], 60)
        self.assertEqual(sum(on_disk["calls_by_agent"].values()), 60)
        hw = json.loads(witness.read_text(encoding="utf-8"))
        self.assertEqual(hw["total_calls"], 60)
        self.assertEqual(hw["calls_by_agent"], on_disk["calls_by_agent"])

    def test_witness_regressions_helper_and_backward_compatible_schema1(self):
        old = {"schema": 1, "date": self.TODAY, "total_calls": 4}
        status, parsed, reason = read_high_water(self._write_json("old.hw.json", old), today=self.TODAY)
        self.assertEqual(status, "ok", reason)
        self.assertEqual(parsed["total_calls"], 4)
        self.assertEqual(parsed["blocked_calls"], 0)
        self.assertEqual(parsed["calls_by_agent"], {})
        regressed = witness_regressions(
            counter_payload(date=self.TODAY, total=3, blocked=0, paid=1, agents={"a": 1}),
            {"date": self.TODAY, "total_calls": 4, "blocked_calls": 1, "paid_api_blocked": 1, "calls_by_agent": {"a": 2}},
        )
        fields = sorted(item["field"] for item in regressed)
        self.assertEqual(fields, ["blocked_calls", "calls_by_agent[a]", "total_calls"])
        # different day is not a same-day regression
        self.assertEqual(witness_regressions(counter_payload(date="1970-01-02", total=0), parsed), [])

    def _write_json(self, name: str, payload: dict) -> Path:
        path = self.dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path


# ---------------------------------------------------------------------------
# 3. Sheets transport: read 429 retry + metrics aliases
# ---------------------------------------------------------------------------
class FlakySingleBackend(MemorySheetsBackend):
    def __init__(self, tabs, failures):
        super().__init__(tabs)
        self.failures = list(failures)

    def get_values(self, range_):
        if self.failures:
            item = self.failures.pop(0)
            if item is not None:
                self.calls.append(("get_values_fail", range_))
                raise item
        return super().get_values(range_)


class FlakyBatchBackend(MemorySheetsBackend):
    def __init__(self, tabs, failures):
        super().__init__(tabs)
        self.failures = list(failures)
        self.batch_attempts = 0

    def batch_get_values(self, ranges):
        self.batch_attempts += 1
        if self.failures:
            item = self.failures.pop(0)
            if item is not None:
                raise item
        # Before 3.12 (PEP 709) a comprehension has its own scope, where zero-argument
        # super() raises TypeError; bind the parent method first so 3.11 works too.
        read_one = super().get_values
        return {range_: read_one(range_) for range_ in ranges}


class BlockingReadBackend(MemorySheetsBackend):
    def __init__(self, tabs):
        super().__init__(tabs)
        self.started = threading.Event()
        self.release = threading.Event()

    def get_values(self, range_):
        self.started.set()
        self.release.wait(5.0)
        return super().get_values(range_)


class SheetsTransportOpsTests(unittest.TestCase):
    def _policy(self, sleeps, max_attempts=4):
        return RetryPolicy(max_attempts=max_attempts, sleep=lambda d: sleeps.append(d), random_source=random.Random(0))

    def test_read_429_is_retried_with_retry_after_and_counted(self):
        sleeps: list[float] = []
        backend = FlakySingleBackend(seeded_tabs(), [RateLimitError("429", retry_after=2.0), None])
        transport = SheetsTransport(backend, retry_policy=self._policy(sleeps, max_attempts=3))
        result = transport.read_display([RANGE_A])
        self.assertEqual(result.rows(RANGE_A)[0][0], "msg_id")
        self.assertEqual(sleeps, [2.0])
        snap = transport.snapshot()
        self.assertEqual(snap["429_retries"], 1)
        self.assertEqual(snap["retry"]["rate_limit_429_retries"], 1)
        self.assertEqual(snap["retry"]["rate_limit_429"], 1)
        self.assertEqual(snap["reads"]["single_range_calls"], 2)  # honest: both attempts counted

    def test_read_429_exhaustion_raises_after_max_attempts(self):
        sleeps: list[float] = []
        backend = FlakySingleBackend(seeded_tabs(), [RateLimitError("429", retry_after=1.5)] * 5)
        transport = SheetsTransport(backend, retry_policy=self._policy(sleeps, max_attempts=3))
        with self.assertRaises(RateLimitError):
            transport.read_display([RANGE_A])
        self.assertEqual(sleeps, [1.5, 1.5])
        snap = transport.snapshot()
        self.assertEqual(snap["429_retries"], 2)
        self.assertEqual(snap["reads"]["single_range_calls"], 3)

    def test_batch_read_429_is_retried_too(self):
        sleeps: list[float] = []
        backend = FlakyBatchBackend(seeded_tabs(), [RateLimitError("429", retry_after=0.5), None])
        transport = SheetsTransport(backend, retry_policy=self._policy(sleeps, max_attempts=3))
        result = transport.read_display([RANGE_A])
        self.assertEqual(result.rows(RANGE_A)[1][0], "MSG-1")
        self.assertEqual(backend.batch_attempts, 2)
        self.assertEqual(sleeps, [0.5])
        snap = transport.snapshot()
        self.assertEqual(snap["429_retries"], 1)
        self.assertEqual(snap["reads"]["batch_calls"], 2)

    def test_stop_state_read_429_fails_closed_not_cached(self):
        sleeps: list[float] = []
        backend = FlakySingleBackend(seeded_tabs(), [None, RateLimitError("429", retry_after=1.0), RateLimitError("429", retry_after=1.0), RateLimitError("429", retry_after=1.0)])
        transport = SheetsTransport(backend, retry_policy=self._policy(sleeps, max_attempts=2))
        transport.read_display(["CONFIG!A2:A2"])  # warm cache must not matter for AUTH
        state = transport.stop_state("CONFIG!A2:A2")
        self.assertFalse(state["verified"])
        self.assertFalse(state["proceed_allowed"])
        self.assertIsNone(state["stopped"])
        self.assertEqual(state["reason"], "auth_read_failed")
        self.assertEqual(len(sleeps), 1)

    def test_coalesced_reads_metric_alias(self):
        backend = BlockingReadBackend(seeded_tabs())
        transport = SheetsTransport(backend, ttl_seconds=60)

        def release_soon():
            backend.started.wait(2.0)
            time.sleep(0.2)
            backend.release.set()

        holder: list = []

        def follower():
            holder.append(transport.read_display([RANGE_A]))

        releaser = threading.Thread(target=release_soon, daemon=True)
        releaser.start()
        thread = threading.Thread(target=follower, daemon=True)
        thread.start()
        backend.started.wait(2.0)
        leader = transport.read_display([RANGE_A])
        thread.join(5.0)
        self.assertEqual(leader.merged_requests, 1)
        snap = transport.snapshot()
        self.assertGreaterEqual(snap["coalesced_reads"], 1)
        self.assertEqual(snap["coalesced_reads"], snap["reads"]["coalesced_reads"])
        self.assertEqual(snap["coalesced_reads"], snap["reads"]["singleflight_merged"])
        self.assertEqual(snap["reads"]["live_ranges"], 1)

    def test_dedup_skipped_writes_metric_alias(self):
        sleeps: list[float] = []
        backend = MemorySheetsBackend(seeded_tabs())
        queue = WriteQueue(backend, retry_policy=self._policy(sleeps))
        first = queue.enqueue("MESSAGES!A1", ["row-1"], dedup_key="dedup-1")
        second = queue.enqueue("MESSAGES!A1", ["row-1"], dedup_key="dedup-1")
        self.assertEqual(first.status, "QUEUED")
        self.assertEqual(second.status, "DUPLICATE")
        snap = queue.metrics.snapshot()
        self.assertEqual(snap["dedup_skipped_writes"], 1)
        self.assertEqual(snap["writes"]["dedup_skipped"], 1)
        self.assertEqual(snap["writes"]["deduplicated"], 1)
        self.assertEqual(snap["writes"]["enqueued"], 1)


# ---------------------------------------------------------------------------
# 4. Alert event schema + in-memory outbox
# ---------------------------------------------------------------------------
class AlertEventSchemaTests(unittest.TestCase):
    def test_p0_stop_event_matches_vooy_field_table(self):
        moment = kst_epoch(2026, 12, 18, 21, 5)
        event = alert_events.build_alert_event(
            "STOP_ACTIVE",
            now=moment,
            summary="state dir read-only halt",
            scope="orchestrator state_dir",
            next_check_at=moment + 1800,
        )
        self.assertEqual(event["schema"], "lab-alert-event/1")
        self.assertEqual(event["title"], "[P0] STOP_ACTIVE state dir read-only halt")
        lines = event["body"].split("\n")
        self.assertEqual(len(lines), 6)
        for line, label in zip(lines, ("발생 시각", "심각도", "영향 범위", "지금 필요한 조치", "자동 조치 결과", "다음 확인 시각")):
            self.assertTrue(line.startswith(label + ":"), line)
        self.assertIn("2026-12-18 21:05 KST", event["body"])
        self.assertEqual(event["occurred_at"], "2026-12-18T21:05:00+09:00")
        self.assertEqual(event["dedupe_key"], "alert:STOP_ACTIVE:20261218T21")
        self.assertEqual(event["day_kst"], "2026-12-18")
        self.assertEqual(event["state"], "STOP")
        self.assertEqual(event["run_mode"], "stop")
        self.assertIn("긴급 정지", event["state_label"])
        self.assertTrue(event["user_action_required"])
        self.assertEqual(event["ack"], {"required": True, "status": "UNACKED", "acked_at": None, "acked_by": None})
        self.assertEqual(event["delivery"]["status"], "NOT_SENT")
        self.assertIs(event["delivery"]["sent"], False)
        self.assertIs(event["delivery"]["live_verified"], False)
        self.assertEqual(alert_events.validate_alert_event(event), [])
        roundtrip = json.loads(alert_events.serialize_alert_event(event))
        self.assertEqual(roundtrip["dedupe_key"], event["dedupe_key"])
        self.assertEqual(alert_events.validate_alert_event(roundtrip), [])

    def test_all_operational_codes_build_valid_events(self):
        moment = kst_epoch(2026, 12, 18, 12, 0)
        expectations = {
            "TOKEN_EXPIRED": (True, "TOKEN_EXPIRED", "P1"),
            "STATE_CORRUPT": (True, "STATE_CORRUPT", "P0"),
            "STATE_UNWRITABLE": (True, "STATE_UNWRITABLE", "P0"),
            "BUDGET_STATE_CORRUPT": (True, "LEDGER_DAMAGED", "P0"),
            "BUDGET_STATE_UNWRITABLE": (True, "LEDGER_DAMAGED", "P0"),
            "BUDGET_STATE_LOCKED": (True, "LEDGER_DAMAGED", "P0"),
            "LEDGER_REGRESSION": (True, "LEDGER_DAMAGED", "P0"),
            "RATE_LIMITED": (False, "RATE_LIMITED", "P1"),
            "DAILY_CALL_LIMIT": (False, "BUDGET_LIMIT", "P1"),
            "PAID_API_BLOCKED": (False, "BUDGET_PAID_BLOCKED", "P1"),
            "TASK_ERROR": (False, "ERROR", "P1"),
            "CONSENT_REQUIRED": (True, "CONSENT_REQUIRED", "P1"),
            "CONSENT_REVOKED": (False, "CONSENT_REVOKED", "P1"),
            "TTL_EXPIRED": (True, "TTL_EXPIRED", "P1"),
            "WINDOW_CHANGED": (True, "WINDOW_CHANGED", "P1"),
            "SENSITIVE_WINDOW": (True, "SENSITIVE_WINDOW", "P1"),
            "EGRESS_BLOCKED": (True, "EGRESS_BLOCKED", "P1"),
        }
        for code, (action_required, state, severity) in expectations.items():
            event = alert_events.build_alert_event(code, now=moment)
            self.assertEqual(alert_events.validate_alert_event(event), [], code)
            self.assertEqual(event["user_action_required"], action_required, code)
            self.assertEqual(event["state"], state, code)
            self.assertEqual(event["severity"], severity, code)
            self.assertEqual(event["ack"]["required"], action_required, code)
            self.assertFalse(event["delivery"]["sent"], code)

    def test_consent_and_revocation_status_fields(self):
        moment = kst_epoch(2026, 12, 18, 12, 0)
        revoked = alert_events.build_alert_event(
            "CONSENT_REVOKED", now=moment, consent_revoked_at="2026-12-18T12:00:00+09:00", consent_scope="single-window-readonly"
        )
        self.assertEqual(revoked["consent"]["status"], "revoked")
        self.assertEqual(revoked["consent"]["revoked_at"], "2026-12-18T12:00:00+09:00")
        self.assertEqual(revoked["consent"]["scope"], "single-window-readonly")
        self.assertEqual(revoked["ack"]["status"], "NOT_REQUIRED")
        required = alert_events.build_alert_event("CONSENT_REQUIRED", now=moment)
        self.assertEqual(required["consent"]["status"], "required")
        self.assertEqual(required["ack"]["status"], "UNACKED")
        granted = alert_events.build_alert_event("CONSENT_GRANTED", now=moment)
        self.assertEqual(granted["consent"]["status"], "granted")
        self.assertEqual(alert_events.validate_alert_event(revoked), [])
        with self.assertRaises(ValueError):
            alert_events.build_alert_event("STOP_ACTIVE", now=moment, consent_status="bogus")

    def test_secret_like_text_is_masked_before_it_reaches_the_event(self):
        moment = kst_epoch(2026, 12, 18, 12, 0)
        long_token = "A" * 44
        fake_mail = "someone" + "@" + "example.com"
        fake_phone = "010" + "-1234-" + "5678"
        event = alert_events.build_alert_event(
            "TOKEN_EXPIRED",
            now=moment,
            summary="mail " + fake_mail + " phone " + fake_phone,
            scope="Bearer abcdefgh1234 token=" + long_token,
            required_action="password=mysecret 재인증",
        )
        serialized = json.dumps(event, ensure_ascii=False)
        self.assertNotIn(fake_mail, serialized)
        self.assertNotIn(fake_phone, serialized)
        self.assertNotIn(long_token, serialized)
        self.assertNotIn("mysecret", serialized)
        self.assertIn("[REDACTED]", serialized)
        self.assertEqual(alert_events.validate_alert_event(event), [])

    def test_length_limits_and_dedupe_hour_bucket(self):
        moment = kst_epoch(2026, 12, 18, 21, 5)
        event = alert_events.build_alert_event(
            "STATE_CORRUPT", now=moment, summary="가" * 200, scope="나" * 300, required_action="다" * 300,
            auto_action_result="라" * 300, next_check_at="마" * 200,
        )
        self.assertLessEqual(len(event["title"]), 120)
        self.assertLessEqual(len(event["body"]), 400)
        self.assertEqual(event["body"].count("\n") + 1, 6)
        self.assertEqual(alert_events.validate_alert_event(event), [])
        later_same_hour = alert_events.build_alert_event("STATE_CORRUPT", now=kst_epoch(2026, 12, 18, 21, 59))
        next_hour = alert_events.build_alert_event("STATE_CORRUPT", now=kst_epoch(2026, 12, 18, 22, 0))
        self.assertEqual(event["dedupe_key"], later_same_hour["dedupe_key"])
        self.assertNotEqual(event["dedupe_key"], next_hour["dedupe_key"])
        self.assertEqual(next_hour["dedupe_key"], "alert:STATE_CORRUPT:20261218T22")

    def test_validation_rejects_claimed_delivery_or_broken_body(self):
        moment = kst_epoch(2026, 12, 18, 12, 0)
        event = alert_events.build_alert_event("STOP_ACTIVE", now=moment)
        bad = json.loads(json.dumps(event))
        bad["delivery"]["sent"] = True
        self.assertTrue(any("sent=false" in p for p in alert_events.validate_alert_event(bad)))
        bad_body = json.loads(json.dumps(event))
        bad_body["body"] = "\n".join(bad_body["body"].split("\n")[:-1])
        self.assertTrue(any("6 lines" in p for p in alert_events.validate_alert_event(bad_body)))
        with self.assertRaises(ValueError):
            alert_events.build_alert_event("bad code!", now=moment)

    def test_no_network_or_process_imports_in_alert_module(self):
        source = (Path(__file__).resolve().parents[1] / "lab" / "alert_events.py").read_text(encoding="utf-8")
        for forbidden in ("import socket", "import subprocess", "import smtplib", "import requests", "urllib", "http.client", "os.system", "smtplib"):
            self.assertNotIn(forbidden, source, forbidden)


class AlertOutboxTests(unittest.TestCase):
    def _event(self, code: str, moment: float, **kwargs):
        return alert_events.build_alert_event(code, now=moment, **kwargs)

    def test_dedupe_same_code_hourly_and_timer_not_refreshed_when_suppressed(self):
        outbox = alert_events.AlertOutbox(clock=lambda: kst_epoch(2026, 12, 18, 10, 0))
        t0 = kst_epoch(2026, 12, 18, 10, 0)
        first = outbox.submit(self._event("RATE_LIMITED", t0), now=t0)
        self.assertEqual(first["decision"], "EMIT")
        dup = outbox.submit(self._event("RATE_LIMITED", t0 + 600), now=t0 + 600)
        self.assertEqual(dup["decision"], "SUPPRESSED_DUPLICATE")
        # 10:40 suppression must not refresh the timer -> 11:00 (60 min from 10:00) emits
        dup2 = outbox.submit(self._event("RATE_LIMITED", t0 + 2400), now=t0 + 2400)
        self.assertEqual(dup2["decision"], "SUPPRESSED_DUPLICATE")
        later = outbox.submit(self._event("RATE_LIMITED", t0 + 3600), now=t0 + 3600)
        self.assertEqual(later["decision"], "EMIT")
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], 2)
        self.assertEqual(snap["suppressed"]["duplicate"], 2)
        self.assertEqual(snap["sent"], 0)
        self.assertFalse(snap["live_verified"])

    def test_daily_cap_and_p0_reserved_slot(self):
        outbox = alert_events.AlertOutbox(max_per_day=5, p0_reserve=1)
        base = kst_epoch(2026, 12, 19, 9, 0)
        # four different P1 codes fill slots 1-4
        for index, code in enumerate(("RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED")):
            decision = outbox.submit(self._event(code, base + index * 60), now=base + index * 60)
            self.assertEqual(decision["decision"], "EMIT", code)
        # the last slot is reserved for P0: a P1 is held back
        held = outbox.submit(self._event("WINDOW_CHANGED", base + 400), now=base + 400)
        self.assertEqual(held["decision"], "SUPPRESSED_P0_RESERVED")
        # P0 may take the reserved 5th slot
        p0 = outbox.submit(self._event("STOP_ACTIVE", base + 500), now=base + 500)
        self.assertEqual(p0["decision"], "EMIT")
        # daily cap reached
        capped = outbox.submit(self._event("STATE_CORRUPT", base + 600), now=base + 600)
        self.assertEqual(capped["decision"], "SUPPRESSED_DAILY_CAP")
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], 5)
        self.assertEqual(snap["suppressed"]["p0_reserved"], 1)
        self.assertEqual(snap["suppressed"]["daily_cap"], 1)

    def test_night_window_is_p0_only(self):
        outbox = alert_events.AlertOutbox()
        night = kst_epoch(2026, 12, 19, 23, 0)
        held = outbox.submit(self._event("RATE_LIMITED", night), now=night)
        self.assertEqual(held["decision"], "HELD_NIGHT")
        p0 = outbox.submit(self._event("STOP_ACTIVE", night), now=night)
        self.assertEqual(p0["decision"], "EMIT")
        early = kst_epoch(2026, 12, 20, 7, 59)
        self.assertEqual(outbox.submit(self._event("TASK_ERROR", early), now=early)["decision"], "HELD_NIGHT")
        morning = kst_epoch(2026, 12, 20, 8, 0)
        self.assertEqual(outbox.submit(self._event("TASK_ERROR", morning), now=morning)["decision"], "EMIT")
        self.assertEqual(outbox.snapshot()["suppressed"]["night"], 2)

    def test_ack_and_retry_bookkeeping_never_marks_sent(self):
        outbox = alert_events.AlertOutbox(max_attempts=3, retry_backoff_seconds=(60, 300, 900))
        moment = kst_epoch(2026, 12, 18, 12, 0)
        emitted = outbox.submit(self._event("STOP_ACTIVE", moment, summary="halt"), now=moment)
        event_id = emitted["event_id"]
        self.assertEqual(len(outbox.pending()), 1)
        first = outbox.schedule_retry(event_id, now=moment + 10)
        self.assertEqual(first["status"], "RETRY_SCHEDULED")
        self.assertEqual(first["attempt"], 1)
        second = outbox.schedule_retry(event_id, now=moment + 80)
        self.assertEqual(second["status"], "RETRY_SCHEDULED")
        third = outbox.schedule_retry(event_id, now=moment + 400)
        self.assertEqual(third["status"], "DEAD_LETTER")
        self.assertEqual(outbox.pending(), [])
        self.assertEqual(outbox.get(event_id)["delivery"]["sent"], False)
        # a second event: ACK closes it
        other = outbox.submit(self._event("STATE_UNWRITABLE", moment + 5), now=moment + 5)
        acked = outbox.ack(other["event_id"], by="operator", now=moment + 20)
        self.assertEqual(acked["status"], "ACKED")
        self.assertEqual(outbox.get(other["event_id"])["ack"]["status"], "ACKED")
        self.assertEqual(outbox.get(other["event_id"])["ack"]["acked_by"], "operator")
        self.assertFalse(outbox.schedule_retry(other["event_id"], now=moment + 30)["ok"])
        self.assertFalse(outbox.ack("alr-unknown")["ok"])
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], 2)
        self.assertEqual(snap["acked"], 1)
        self.assertEqual(snap["dead_lettered"], 1)
        self.assertEqual(snap["sent"], 0)

    def test_hourly_cap_non_critical_emits_one_bundled_summary(self):
        outbox = alert_events.AlertOutbox()
        base = kst_epoch(2026, 12, 19, 10, 0)
        codes = (
            "RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED", "WINDOW_CHANGED",
            "SENSITIVE_WINDOW", "TTL_EXPIRED", "CONSENT_REQUIRED", "DAILY_CALL_LIMIT", "PAID_API_BLOCKED",
        )
        decisions = []
        for index, code in enumerate(codes):
            moment = base + index * 30
            decisions.append(outbox.submit(self._event(code, moment), now=moment))
        # first five non-P0 alerts fill the KST hour bucket
        self.assertEqual([d["decision"] for d in decisions[:5]], ["EMIT"] * 5)
        # overflow (6th..10th) is capped and folded into ONE hourly bundled summary
        self.assertEqual([d["decision"] for d in decisions[5:]], ["SUPPRESSED_HOURLY_CAP"] * 5)
        self.assertTrue(decisions[5]["digest_created"])
        self.assertFalse(decisions[6]["digest_created"])
        self.assertEqual(decisions[5]["digest_event_id"], decisions[6]["digest_event_id"])
        self.assertEqual(decisions[5]["digest_count"], 1)
        self.assertEqual(decisions[9]["digest_count"], 5)
        self.assertTrue(all(d.get("sent") is False for d in decisions))
        digest = outbox.get_digest("20261219T10")
        self.assertEqual(digest["hour_bucket"], "20261219T10")
        self.assertEqual(digest["count"], 5)
        self.assertEqual(digest["codes"]["SENSITIVE_WINDOW"], 1)
        self.assertEqual(digest["event"]["code"], "ALERT_DIGEST")
        self.assertEqual(digest["event"]["dedupe_key"], "alert:ALERT_DIGEST:20261219T10")
        self.assertIs(digest["event"]["delivery"]["sent"], False)
        self.assertIs(digest["event"]["delivery"]["live_verified"], False)
        self.assertEqual(alert_events.validate_alert_event(digest["event"]), [])
        self.assertIn("5건", digest["event"]["title"])
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], 5)
        self.assertEqual(snap["suppressed"]["hourly_cap"], 5)
        self.assertEqual(snap["digests_emitted"], 1)
        self.assertEqual(snap["sent"], 0)
        self.assertFalse(snap["live_verified"])
        self.assertEqual(snap["policy"]["max_per_hour"], 5)
        self.assertEqual(snap["policy"]["hourly_exempt_severities"], ["P0"])
        self.assertEqual(snap["policy"]["dedup_window_seconds"], 3600)
        self.assertEqual(len(outbox.digests()), 1)
        self.assertIs(outbox.digests()[0]["event"]["delivery"]["sent"], False)

    def test_hourly_cap_exempts_p0_critical(self):
        outbox = alert_events.AlertOutbox()
        base = kst_epoch(2026, 12, 19, 13, 0)
        for index, code in enumerate(
            ("RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED", "WINDOW_CHANGED")
        ):
            moment = base + index * 10
            self.assertEqual(outbox.submit(self._event(code, moment), now=moment)["decision"], "EMIT", code)
        capped = base + 60
        self.assertEqual(
            outbox.submit(self._event("SENSITIVE_WINDOW", capped), now=capped)["decision"],
            "SUPPRESSED_HOURLY_CAP",
        )
        # P0 (critical) is exempt from the hourly cap even when the hour is full
        p0_a = base + 70
        self.assertEqual(outbox.submit(self._event("STOP_ACTIVE", p0_a), now=p0_a)["decision"], "EMIT")
        p0_b = base + 80
        self.assertEqual(outbox.submit(self._event("STATE_CORRUPT", p0_b), now=p0_b)["decision"], "EMIT")
        snap = outbox.snapshot()
        # P0 does not consume the non-P0 hourly counter
        self.assertEqual(snap["emitted_this_hour"]["20261219T13"], 5)
        self.assertEqual(snap["emitted"], 7)
        self.assertIs(snap["hourly_digests"][0]["sent"], False)

    def test_hourly_cap_resets_at_kst_hour_boundary_and_dedupe_stays_3600s(self):
        outbox = alert_events.AlertOutbox()
        base = kst_epoch(2026, 12, 19, 10, 0)
        for index, code in enumerate(
            ("RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED", "WINDOW_CHANGED")
        ):
            moment = base + index
            self.assertEqual(outbox.submit(self._event(code, moment), now=moment)["decision"], "EMIT", code)
        over = base + 1800
        self.assertEqual(
            outbox.submit(self._event("SENSITIVE_WINDOW", over), now=over)["decision"],
            "SUPPRESSED_HOURLY_CAP",
        )
        next_hour = kst_epoch(2026, 12, 19, 11, 0)
        self.assertEqual(outbox.snapshot()["emitted_this_hour"]["20261219T10"], 5)
        # dedup (3600s rolling) still applies: emitted 10:00:01 -> 11:00:00 is 3599s later
        dup = outbox.submit(self._event("TOKEN_EXPIRED", next_hour), now=next_hour)
        self.assertEqual(dup["decision"], "SUPPRESSED_DUPLICATE")
        self.assertEqual(
            outbox.submit(self._event("TOKEN_EXPIRED", next_hour + 1), now=next_hour + 1)["decision"], "EMIT"
        )
        # new KST hour bucket resets the hourly counter for a fresh code
        fresh = next_hour + 2
        self.assertEqual(outbox.submit(self._event("TTL_EXPIRED", fresh), now=fresh)["decision"], "EMIT")
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted_this_hour"]["20261219T11"], 2)
        self.assertEqual(snap["emitted_this_hour"]["20261219T10"], 5)
        self.assertEqual(snap["suppressed"]["duplicate"], 1)
        self.assertEqual(snap["suppressed"]["hourly_cap"], 1)

    def test_daily_outer_cap_default_and_legacy_explicit_values(self):
        default = alert_events.AlertOutbox()
        self.assertEqual(default.snapshot()["policy"]["max_per_day"], 20)
        self.assertEqual(default.snapshot()["policy"]["p0_reserve"], 1)
        self.assertEqual(default.snapshot()["policy"]["dedup_window_seconds"], 3600)
        with self.assertRaises(ValueError):
            alert_events.AlertOutbox(max_per_hour=0)
        # hourly cap + daily outer bound with an explicit legacy daily=5 / reserve=1
        outbox = alert_events.AlertOutbox(max_per_hour=1, max_per_day=5, p0_reserve=1)
        for index in range(4):
            moment = kst_epoch(2026, 12, 19, 8 + index, 0)
            self.assertEqual(
                outbox.submit(self._event("TASK_ERROR", moment, summary="slot " + str(index)), now=moment)["decision"],
                "EMIT",
            )
        noon = kst_epoch(2026, 12, 19, 12, 0)
        self.assertEqual(
            outbox.submit(self._event("RATE_LIMITED", noon), now=noon)["decision"], "SUPPRESSED_P0_RESERVED"
        )
        p0 = alert_events.build_alert_event("STOP_ACTIVE", now=noon)
        self.assertEqual(outbox.submit(p0, now=noon)["decision"], "EMIT")
        capped = alert_events.build_alert_event("STATE_CORRUPT", now=noon + 5)
        self.assertEqual(outbox.submit(capped, now=noon + 5)["decision"], "SUPPRESSED_DAILY_CAP")
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], 5)
        self.assertEqual(snap["suppressed"]["p0_reserved"], 1)
        self.assertEqual(snap["suppressed"]["daily_cap"], 1)

    def test_invalid_event_is_refused_by_outbox(self):
        outbox = alert_events.AlertOutbox()
        moment = kst_epoch(2026, 12, 18, 12, 0)
        event = self._event("STOP_ACTIVE", moment)
        event["schema"] = "other/1"
        with self.assertRaises(ValueError):
            outbox.submit(event, now=moment)


class OrchestratorAlertIntegrationTests(TempDirCase):
    def test_stop_path_emits_synthetic_alert_into_outbox_and_log(self):
        clock = FakeClock(1000.0)
        orch = Orchestrator(self.state, clock=clock.now)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        restarted = Orchestrator(self.state, clock=clock.now)
        outcome = restarted.tick(handler=lambda env: {"status": "OK"})
        self.assertEqual(outcome["action"], "stopped_budget_state_corrupt")
        snap = restarted.alert_snapshot()
        self.assertGreaterEqual(snap["emitted"], 1)
        self.assertEqual(snap["sent"], 0)
        self.assertFalse(snap["live_verified"])
        self.assertIn("BUDGET_STATE_CORRUPT", snap["last_codes"])
        for event in restarted.alerts:
            self.assertEqual(alert_events.validate_alert_event(event), [])
            self.assertFalse(event["delivery"]["sent"])
        log_lines = (self.state / "logs" / "orchestrator.jsonl").read_text(encoding="utf-8").splitlines()
        alert_lines = [json.loads(line) for line in log_lines if json.loads(line).get("event") == "alert_event"]
        self.assertTrue(alert_lines)
        self.assertTrue(all(item.get("sent") is False for item in alert_lines))
        self.assertTrue(any(item.get("code") == "BUDGET_STATE_CORRUPT" for item in alert_lines))

    def test_circuit_open_emits_circuit_alert_and_stops(self):
        clock = FakeClock(1000.0)
        orch = Orchestrator(self.state, clock=clock.now, max_attempts=1, circuit_max_restarts=0)
        orch.enqueue_event(task_type="failing", payload={"x": 1})
        outcome = orch.tick(handler=lambda env: {"status": "ERROR", "error": "boom"})
        self.assertEqual(outcome["action"], "circuit_open")
        codes = [item["code"] for item in orch.alerts]
        self.assertIn("CIRCUIT_OPEN", codes)
        event = [item for item in orch.alerts if item["code"] == "CIRCUIT_OPEN"][0]
        self.assertEqual(alert_events.validate_alert_event(event), [])
        self.assertEqual(event["state"], "STOP")
        self.assertEqual(event["run_mode"], "stop")
        self.assertEqual(orch.alert_snapshot()["sent"], 0)
        self.assertTrue((self.state / "STOP").is_file())

    def test_ledger_regression_alert_is_routed_to_orchestrator_outbox(self):
        clock = FakeClock(1000.0)
        counter = self.state / "orchestrator_budget.json"
        today = datetime.fromtimestamp(1000.0, timezone.utc).strftime("%Y-%m-%d")
        counter.write_text(json.dumps(counter_payload(date=today, total=1)), encoding="utf-8")
        (self.state / "orchestrator_budget.hw.json").write_text(
            json.dumps(witness_payload(date=today, total=4)), encoding="utf-8"
        )
        orch = Orchestrator(self.state, clock=clock.now)
        self.assertEqual(orch.budget.snapshot()["total_calls"], 4)
        codes = [item["code"] for item in orch.alerts]
        self.assertIn("LEDGER_REGRESSION", codes)
        snap = orch.alert_snapshot()
        self.assertIn("LEDGER_REGRESSION", snap["last_codes"])
        self.assertEqual(snap["sent"], 0)


# ---------------------------------------------------------------------------
# 5. PKL3-RP-043 follow-up: custom stop_file (STOP-17) + alert masking P2s
# ---------------------------------------------------------------------------
class _StaticProbe:
    def snapshot(self) -> ResourceSnapshot:
        return ResourceSnapshot(
            disk_free_gb=120.0, disk_total_gb=500.0, ram_used_percent=10.0,
            gpu_available=False, gpu_name="", captured_at=0.0,
        )


class CustomStopFileTests(TempDirCase):
    def _make_worker(self, stop_file: str):
        work = self.dir / "worker"
        config = WorkerConfig(
            worker_id="win-pc-01", agent_id="pickle-1", work_dir=str(work),
            stop_file=stop_file, poll_interval_seconds=30.0, heartbeat_interval_seconds=60.0,
            daily_call_budget=5, reserve_for_user=2, cache_ttl_seconds=300.0,
        )
        worker = LocalWorker(
            config, InMemoryQueueTransport(), probe=_StaticProbe(),
            clock=lambda: 1000.0, sleep=lambda _seconds: None,
        )
        return worker, config, work

    def test_custom_stop_file_marker_is_honoured_fail_closed(self):
        worker, _config, work = self._make_worker("HALT")
        self.assertFalse(worker.is_stopped())
        halt = work / "HALT"
        halt.write_text("{}", encoding="utf-8")
        self.assertTrue(worker.is_stopped())
        # a stopped worker must not poll the queue
        outcome = worker.poll_once()
        self.assertTrue(outcome.get("stopped"))
        self.assertEqual(worker.transport.pending, [])
        # damaged content, a directory and a dangling symlink still mean STOP
        halt.write_text("{broken", encoding="utf-8")
        self.assertTrue(worker.is_stopped())
        halt.unlink()
        halt.mkdir()
        self.assertTrue(worker.is_stopped())
        halt.rmdir()
        if hasattr(os, "symlink"):
            os.symlink(str(work / "missing-target"), str(halt))
            self.assertTrue(worker.is_stopped())
            halt.unlink()
        self.assertFalse(worker.is_stopped())
        # request_stop writes STOP + HALT; resume clears both together
        worker.request_stop("custom marker")
        self.assertTrue(halt.is_file())
        self.assertTrue((work / "STOP").is_file())
        self.assertTrue(worker.resume())
        self.assertFalse(halt.exists())
        self.assertFalse((work / "STOP").exists())
        self.assertFalse(worker.is_stopped())

    def test_custom_stop_file_relative_subpath_and_absolute_path(self):
        worker, _config, work = self._make_worker("cfg/HALT")
        halt = work / "cfg" / "HALT"
        halt.parent.mkdir(parents=True, exist_ok=True)
        halt.write_text("{}\n", encoding="utf-8")
        self.assertTrue(worker.is_stopped())
        status = read_status(worker.config)
        self.assertTrue(status["stop_flag"])
        self.assertTrue(status["stop_present"])
        self.assertEqual(status["stop_file_path"], str(halt))
        # absolute path is used as-is (not anchored under work_dir)
        outside = self.dir / "elsewhere" / "HALT_ABS"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("{}", encoding="utf-8")
        worker2, _config2, _work2 = self._make_worker(str(outside))
        self.assertEqual(worker2.stop_flag_path(), outside)
        self.assertTrue(worker2.is_stopped())
        worker2.request_stop("abs")
        self.assertTrue(worker2.resume())
        self.assertFalse(outside.exists())

    def test_custom_stop_file_cli_stop_and_resume(self):
        work = self.dir / "cli-worker"
        work.mkdir()
        config_path = self.dir / "worker.json"
        config_path.write_text(
            json.dumps({"work_dir": str(work), "stop_file": "HALT", "queue_url": ""}), encoding="utf-8"
        )
        self.assertEqual(worker_main(["--config", str(config_path), "--stop"]), 0)
        self.assertTrue((work / "HALT").is_file())
        self.assertTrue(stop_state.stop_present(work, extra_markers=[work / "HALT"]))
        self.assertEqual(worker_main(["--config", str(config_path), "--resume"]), 0)
        self.assertFalse((work / "HALT").exists())
        self.assertFalse(stop_state.stop_present(work, extra_markers=[work / "HALT"]))

    def test_custom_stop_file_stat_failure_is_fail_closed(self):
        worker, _config, work = self._make_worker("HALT")
        real_lstat = os.lstat

        def flaky_lstat(path, *args, **kwargs):
            if Path(path).name == "HALT":
                raise PermissionError("ACL denied")
            return real_lstat(path, *args, **kwargs)

        with mock.patch("lab.stop_state.os.lstat", side_effect=flaky_lstat):
            self.assertTrue(worker.is_stopped())
            self.assertTrue(stop_state.stop_present(work, extra_markers=[work / "HALT"]))


class AlertMaskingRegressionTests(unittest.TestCase):
    def _assert_masked(self, text: str, secret: str) -> None:
        masked = alert_events.sanitize_alert_text(text, limit=400)
        self.assertNotIn(secret, masked)
        self.assertIn("[REDACTED]", masked)

    def test_intl_hangul_adjacent_zero_width_phone_masking(self):
        plus82 = "+82 10-" + "1234-" + "5678"
        self._assert_masked("연락 " + plus82 + " 로 연락", plus82)
        plus82_dash = "+82-010-" + "2345-" + "6789"
        self._assert_masked("국제 " + plus82_dash, plus82_dash)
        adjacent = "010-" + "5678-" + "1234"
        self._assert_masked("연락처" + adjacent + "입니다", adjacent)
        dotted = "02-" + "555-" + "6666"
        self._assert_masked("사무실 " + dotted, dotted)
        zero_width = "010\u200b-" + "2222\u00ad-" + "3333"
        self._assert_masked("제로폭 " + zero_width, "2222")

    def test_resident_registration_number_masking(self):
        with_hyphen = "900101-" + "1234567"
        self._assert_masked("주민 " + with_hyphen + " 확인", with_hyphen)
        without_hyphen = "850505" + "2345678"
        self._assert_masked("주민 " + without_hyphen, without_hyphen)
        foreigner = "900101-" + "5234567"
        self._assert_masked("외국인 " + foreigner, foreigner)

    def test_local_file_path_masking(self):
        win = "C:\\" + "Users\\" + "alice\\" + "secret.txt"
        self._assert_masked("파일 " + win + " 열기", win)
        unc = "\\\\" + "fileserver\\" + "share\\" + "credit.csv"
        self._assert_masked("공유 " + unc, unc)
        for posix in (
            "/Users/" + "alice/.ssh/id_rsa",
            "/home/" + "bob/.bashrc",
            "/var/" + "log/app.log",
            "/etc/" + "passwd",
            "/tmp/" + "upload.bin",
        ):
            self._assert_masked("경로 " + posix, posix)

    def test_cloud_tokens_jwt_and_korean_password_masking(self):
        aws = "AKIA" + "IOSFODNN7EXAMPLE"
        self._assert_masked("AWS " + aws, aws)
        slack_bot = "xoxb-" + "123456789012-abcdefghijk"
        self._assert_masked("Slack " + slack_bot, slack_bot)
        slack_user = "xoxp-" + "223344556677-zyxwvutsrq"
        self._assert_masked("Slack " + slack_user, slack_user)
        google = "ya29." + "a0AfH6SMBx1234567890"
        self._assert_masked("Google " + google, google)
        jwt = (
            "eyJ" + "hbGciOiJIUzI1NiJ9."
            + "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            + "SflKxwRJSMeKKF2Q" + "T4fwpMeJf36POk6yJV"
        )
        self._assert_masked("JWT " + jwt, "hbGciOiJIUzI1NiJ9")
        for text, secret in (
            ("비밀번호=" + "abc123456", "abc123456"),
            ("비번:" + "pass9876", "pass9876"),
            ("비밀번호는 " + "hunter2" + " 입니다", "hunter2"),
        ):
            self._assert_masked(text, secret)

    def test_masked_event_validates_and_unmasked_event_is_rejected(self):
        moment = kst_epoch(2026, 12, 18, 12, 0)
        secret_text = (
            "연락처010-" + "1234-" + "5678 "
            + "C:\\" + "Users\\" + "alice\\" + "x.txt "
            + "900101-" + "1234567 "
            + "AKIA" + "IOSFODNN7EXAMPLE "
            + "비밀번호=" + "abc123456"
        )
        event = alert_events.build_alert_event("TASK_ERROR", now=moment, summary=secret_text, scope=secret_text)
        self.assertEqual(alert_events.validate_alert_event(event), [])
        serialized = json.dumps(event, ensure_ascii=False)
        for leaked in ("1234-" + "5678", "alice", "1234567", "IOSFODNN7EXAMPLE", "abc123456"):
            self.assertNotIn(leaked, serialized)
        # a hand-built event that bypasses sanitize is rejected by the validator
        bad_phone = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad_phone["fields"]["impact_scope"] = "연락처010-" + "1234-" + "5678"
        self.assertTrue(any("phone" in p for p in alert_events.validate_alert_event(bad_phone)))
        bad_path = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad_path["fields"]["impact_scope"] = "C:\\" + "Users\\" + "alice\\" + "x.txt"
        self.assertTrue(any("path" in p for p in alert_events.validate_alert_event(bad_path)))
        bad_rrn = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad_rrn["fields"]["impact_scope"] = "900101-" + "1234567"
        self.assertTrue(any("resident_number" in p for p in alert_events.validate_alert_event(bad_rrn)))
        bad_kv = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad_kv["fields"]["impact_scope"] = "비밀번호=" + "abc123456"
        self.assertTrue(any("kr_secret_kv" in p for p in alert_events.validate_alert_event(bad_kv)))


class AlertMaskingNormalizationTests(unittest.TestCase):
    """PKL3-RP-044 P2 5 items (AMN-03/06/08/15/22) + over-masking regression."""

    def _assert_masked(self, text: str, secret: str) -> str:
        masked = alert_events.sanitize_alert_text(text, limit=400)
        self.assertNotIn(secret, masked)
        self.assertIn("[REDACTED]", masked)
        return masked

    def test_control_char_whitespace_does_not_bypass_phone_or_rrn(self):
        for sep in ("\n", "\t", "\r\n", "\x0b", "\x01", "\x1f"):
            phone = "010-" + sep + "1234-" + "5678"
            self._assert_masked("연락 " + phone + " 끝", "1234-")
            rrn = "900101" + sep + "1234567"
            self._assert_masked("주민 " + rrn, "1234567")
        mixed = "010 - " + "1234 - " + "5678"
        self._assert_masked("연락 " + mixed, "1234 -")
        # runs of whitespace / control chars collapse to one space
        self.assertEqual(alert_events.sanitize_alert_text("a    b\t\t\nc", limit=100), "a b c")

    def test_fullwidth_nfkc_digits_and_punctuation_are_masked(self):
        fw_phone = "\uff10\uff11\uff10-\uff11\uff12\uff13\uff14-\uff15\uff16\uff17\uff18"
        masked = self._assert_masked("연락 " + fw_phone, "\uff11\uff12\uff13")
        self.assertNotIn(fw_phone, masked)
        fw_rrn = "\uff19\uff10\uff10\uff11\uff10\uff11-\uff11\uff12\uff13\uff14\uff15\uff16\uff17"
        self._assert_masked("주민 " + fw_rrn, "\uff11\uff12\uff13\uff14")
        self._assert_masked("주민 900101\uff0d1234567", "1234567")

    def test_nfd_hangul_keywords_are_recomposed_and_masked(self):
        nfd_secret_word = unicodedata.normalize("NFD", "비밀번호")
        self.assertNotEqual(nfd_secret_word, "비밀번호")
        self._assert_masked(nfd_secret_word + "=" + "abc123456", "abc123456")
        self._assert_masked(unicodedata.normalize("NFD", "패스워드") + ": " + "pass9876", "pass9876")
        self._assert_masked(nfd_secret_word + "는 " + "hunter2", "hunter2")

    def test_rrn_and_phone_separator_variants(self):
        for text, secret in (
            ("900101." + "1234567", "1234567"),
            ("900101 - " + "1234567", "1234567"),
            ("900101/" + "1234567", "1234567"),
            ("900101\u2013" + "1234567", "1234567"),
            ("+82 10 - " + "1234 - 5678", "1234"),
        ):
            self._assert_masked(text, secret)

    def test_percent_encoded_tokens_are_decoded_and_masked(self):
        self._assert_masked("%2Fhome%2Falice%2Fid_rsa", "alice")
        self._assert_masked("C%3A%5CUsers%5Calice%5Csecret.txt", "alice")
        self._assert_masked("url %2FUsers%2Fbob%2F.ssh%2Fid_rsa end", "bob")
        # benign percent text is not altered
        self.assertEqual(alert_events.sanitize_alert_text("진행률 100%25 완료", limit=100), "진행률 100%25 완료")

    def test_validator_rejects_normalisation_and_escape_bypass(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        probes = [
            "010-\n1234-" + "5678",
            "010-\\n1234-" + "5678",  # literal JSON-escaped newline
            "010-\x011234-" + "5678",
            "010-\u000b1234-" + "5678",
            "\uff19\uff10\uff10\uff11\uff10\uff11-\uff11\uff12\uff13\uff14\uff15\uff16\uff17",
            "900101." + "1234567",
            "900101 - " + "1234567",
            "900101\uff0d1234567",
            "%2Fhome%2Falice%2Fid_rsa",
            "C%3A%5CUsers%5Calice%5Csecret.txt",
            unicodedata.normalize("NFD", "비밀번호") + "=" + "abc123456",
        ]
        for probe in probes:
            bad = alert_events.build_alert_event("TASK_ERROR", now=moment)
            bad["fields"]["impact_scope"] = probe
            self.assertTrue(alert_events.validate_alert_event(bad), repr(probe))
        nested = alert_events.build_alert_event("TASK_ERROR", now=moment)
        nested["evidence"] = {"detail": [{"raw": "010-\n1234-" + "5678"}]}
        self.assertTrue(alert_events.validate_alert_event(nested))

    def test_normal_text_is_not_over_masked(self):
        normal_texts = [
            "일일 호출 상한에 도달했습니다.",
            "2026-12-19 15:09 KST 갱신",
            "오류 3건 · 재시도 2회 · 남은 예산 4/5건",
            "TASK 189 DONE (feat/ops-hardening-2106@15f9afe)",
            "v0.7.6 · 573 passed, 6 subtests passed",
            "금액 1,234,567원 (0원 유지)",
            "비율 99.9%, 응답 429회, 대기 3600초",
            "alert:STOP_ACTIVE:20261219T09",
            "PKL1-RP-OPS-002 / GPT-LAB-1218-21-06",
            "https://example.com/report/2026-12",
            "일자 2026.12.19 / 14자리 20261219090000",
            "010 없음, 02-123 부분 숫자",
            "update_20261219_1509 UTC",
            "경로 아님: /status /report/summary",
            "id alr-1051442186ca1d34",
        ]
        for text in normal_texts:
            masked = alert_events.sanitize_alert_text(text, limit=400)
            self.assertEqual(masked, text, text)
            self.assertNotIn("[REDACTED]", masked, text)
        # full-width benign text is NFKC-normalised but never redacted
        compat = alert_events.sanitize_alert_text("ＡＢＣ １２３", limit=100)
        self.assertEqual(compat, "ABC 123")
        self.assertNotIn("[REDACTED]", compat)
        # mobile without leading 0 still masked when it has a separator
        self._assert_masked("연락 10-" + "1234-" + "5678", "1234-")


class AlertMaskingRound2Tests(unittest.TestCase):
    """PKL2-RP-039 / PKL3-RP-045 follow-up (2차 보강):

    * B9 — random hex ``event_id`` self-rejection (~0.5% alert loss)
    * AMN-22 — multi percent encoding (%252F/%25252F/％２Ｆ) and nested escapes
    * AMN-02 — non-whitespace Cc inside a digit group is removed, not spaced
    * AlertOutbox._records stays bounded by ``max_records``
    """

    def _assert_masked(self, text: str, secret: str) -> str:
        masked = alert_events.sanitize_alert_text(text, limit=400)
        self.assertNotIn(secret, masked)
        self.assertIn("[REDACTED]", masked)
        return masked

    def test_random_event_ids_never_self_reject_b9(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        rng = random.Random(20261219)
        ids = ["alr-" + "".join(rng.choice("0123456789abcdef") for _ in range(16)) for _ in range(1000)]
        raw_hits = [
            eid for eid in ids
            if alert_events._KR_PHONE_RE.search(eid) or alert_events._RRN_RE.search(eid)
        ]
        # the corpus really hits the old ~0.5% failure mode on the raw regexes
        self.assertGreater(len(raw_hits), 0)
        # known ids that used to be self-rejected by validate_alert_event before the fix
        ids.extend([
            "alr-22f7444642937262", "alr-abca037034283e00", "alr-d8ca0822658261ce",
            "alr-65a065885920de51", "alr-97f03677438968d9",
        ])
        for eid in ids:
            event = alert_events.build_alert_event("TASK_ERROR", now=moment, event_id=eid)
            self.assertEqual(alert_events.validate_alert_event(event), [], eid)
        # default hash-derived event ids over many random timestamps too
        for index in range(200):
            event = alert_events.build_alert_event(
                "TASK_ERROR", now=moment + index * 137.0, summary="합성 요약 " + str(index)
            )
            self.assertEqual(alert_events.validate_alert_event(event), [])
        # an id that raw-hit the regex still goes through the outbox (no ValueError loss)
        outbox = alert_events.AlertOutbox()
        event = alert_events.build_alert_event("TASK_ERROR", now=moment, event_id=raw_hits[0])
        self.assertEqual(outbox.submit(event, now=moment)["decision"], "EMIT")

    def test_event_id_and_dedupe_key_strict_format_validation(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        for bad_id in ("bad id!", "a" * 65, "id/with/slash"):
            with self.assertRaises(ValueError):
                alert_events.build_alert_event("TASK_ERROR", now=moment, event_id=bad_id)
        for bad_key in ("alert:TASK_ERROR:free text", "alert:TASK_ERROR:20261218T21x"):
            with self.assertRaises(ValueError):
                alert_events.build_alert_event("TASK_ERROR", now=moment, dedupe_key=bad_key)
        bad = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad["event_id"] = "bad id!"
        self.assertTrue(any("event_id" in p for p in alert_events.validate_alert_event(bad)))
        bad_key_event = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad_key_event["dedupe_key"] = "alert:TASK_ERROR:free text"
        self.assertTrue(any("dedupe_key" in p for p in alert_events.validate_alert_event(bad_key_event)))
        # a phone-shaped event_id is still caught by the PII scan (no free-text hiding)
        phone_id = alert_events.build_alert_event("TASK_ERROR", now=moment, event_id="010-" + "1234-" + "5678")
        self.assertTrue(any("phone" in p for p in alert_events.validate_alert_event(phone_id)))

    def test_hex_digest_phone_rrn_false_positive_is_suppressed_but_real_pii_kept(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        for text, label in (
            ("010" + "1234" + "5678", "phone"),
            ("900101" + "1234567", "resident_number"),
        ):
            bad = alert_events.build_alert_event("TASK_ERROR", now=moment)
            bad["fields"]["impact_scope"] = text
            self.assertTrue(any(label in p for p in alert_events.validate_alert_event(bad)), text)
        # 40-char hex digest whose 13-digit window matches the RRN regex is not
        # reported as phone/resident_number (the long-token rule still applies)
        rng = random.Random(7)
        digest = next(
            candidate
            for candidate in (
                "".join(rng.choice("0123456789abcdef") for _ in range(40)) for _ in range(20000)
            )
            if alert_events._RRN_RE.search(candidate) or alert_events._KR_PHONE_RE.search(candidate)
        )
        event = alert_events.build_alert_event("TASK_ERROR", now=moment)
        event["evidence"] = {"commit": digest}
        problems = alert_events.validate_alert_event(event)
        self.assertFalse(any("phone" in p or "resident_number" in p for p in problems), problems)

    def test_multi_percent_and_fullwidth_percent_encoding_are_masked(self):
        cases = (
            ("%252Fhome%252Falice%252Fid_rsa", "alice"),
            ("%25252Fhome%25252Fbob%25252F.ssh%25252Fid_rsa", "bob"),
            ("％２ＦUsers％２Ｆcarol％２Ｆ.ssh％２Ｆid_rsa", "carol"),
            ("C%253A%255CUsers%255Calice%255Csecret.txt", "alice"),
            ("%252Fvar%252Flog%252Fapp.log", "app.log"),
            ("010%252D12%2534%252D5678", "5678"),
        )
        for text, secret in cases:
            self._assert_masked(text, secret)

    def test_validator_rejects_multi_percent_and_nested_escape_bypass(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        backslash_n = chr(92) + "n"
        probes = [
            "%252Fhome%252Falice%252Fid_rsa",
            "%25252Fhome%25252Fbob%25252Fx",
            "％２ＦUsers％２Ｆcarol％２Ｆ.ssh％２Ｆid_rsa",
            "C%253A%255CUsers%255Calice%255Csecret.txt",
            "%252Fvar%252Flog%252Fapp.log",
            "010-%5Cn1234-" + "5678",
            "010-%255Cn1234-" + "5678",
            "010-" + backslash_n + "1234-" + "5678",
            "010-" + chr(92) * 2 + "n1234-" + "5678",
            "010-12" + chr(7) + "34-" + "5678",
        ]
        for probe in probes:
            bad = alert_events.build_alert_event("TASK_ERROR", now=moment)
            bad["fields"]["impact_scope"] = probe
            self.assertTrue(alert_events.validate_alert_event(bad), repr(probe))

    def test_control_char_inside_digit_group_is_removed_not_spaced_amn02(self):
        moment = kst_epoch(2026, 12, 19, 12, 0)
        for cc in (chr(7), chr(1), chr(0x1B)):
            text = "연락 010-12" + cc + "34-" + "5678 끝"
            self.assertEqual(alert_events.sanitize_alert_text(text, limit=100), "연락 [REDACTED] 끝")
        rrn = "주민 900101" + chr(7) + "1234567"
        self.assertEqual(alert_events.sanitize_alert_text(rrn, limit=100), "주민 [REDACTED]")
        bad = alert_events.build_alert_event("TASK_ERROR", now=moment)
        bad["fields"]["impact_scope"] = "연락 010-12" + chr(7) + "34-" + "5678"
        self.assertTrue(any("phone" in p for p in alert_events.validate_alert_event(bad)))
        # whitespace control characters still act as separators (AMN-03 kept)
        self.assertEqual(alert_events.sanitize_alert_text("a    b\t\t\nc", limit=100), "a b c")

    def test_outbox_records_respect_max_records_cap(self):
        outbox = alert_events.AlertOutbox(max_records=5)
        base = kst_epoch(2026, 12, 19, 8, 0)
        ids = []
        for hour in range(12):
            moment = base + hour * 3600
            decision = outbox.submit(alert_events.build_alert_event("RATE_LIMITED", now=moment), now=moment)
            self.assertEqual(decision["decision"], "EMIT")
            ids.append(decision["event_id"])
        self.assertEqual(outbox.emitted, 12)
        self.assertEqual(len(outbox._order), 5)
        self.assertEqual(len(outbox._records), 5)
        self.assertLessEqual(len(outbox._records), outbox.max_records)
        for old in ids[:-5]:
            self.assertIsNone(outbox.get(old))
        self.assertIsNotNone(outbox.get(ids[-1]))
        self.assertEqual(len(outbox.pending()), 5)


if __name__ == "__main__":
    unittest.main()
