"""GPT-DEV-038: local state snapshot backup and corruption recovery (worker/backup.py + scripts/backup_state.py)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts import backup_state
from worker import backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "queue-state"
        self.worker_dir = self.root / "AiLabWorker"
        (self.state / "checkpoints").mkdir(parents=True)
        (self.state / "logs").mkdir(parents=True)
        (self.worker_dir / "logs").mkdir(parents=True)
        self._write_state()

    def _write_state(self, marker="v1"):
        (self.state / "queue_state.json").write_text(json.dumps({"version": 1, "marker": marker}), encoding="utf-8")
        (self.state / "handoff.json").write_text(json.dumps({"schema": 1, "leases": {"T-1": {"owner": marker}}}), encoding="utf-8")
        (self.state / "checkpoints" / "CP-0001.json").write_text(json.dumps({"id": "CP-0001", "payload": {"m": marker}}), encoding="utf-8")
        (self.state / "logs" / "queue.jsonl").write_text('{"event":"start"}\n', encoding="utf-8")
        (self.worker_dir / "logs" / "worker.jsonl").write_text('{"event":"poll"}\n', encoding="utf-8")

    # ------------------------------------------------------------------
    def test_snapshot_copies_all_protected_files_with_manifest(self):
        result = backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0)
        self.assertTrue(result["ok"])
        self.assertEqual(result["files"], 5)
        snap = Path(result["path"])
        self.assertTrue((snap / "manifest.json").is_file())
        for key in ("queue_state.json", "handoff.json", "checkpoints/CP-0001.json",
                    "logs/queue.jsonl", "worker-logs/worker.jsonl"):
            self.assertTrue((snap / key).is_file(), key)
        verified = backup.verify_snapshot(snap)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["files"], 5)

    def test_prune_keeps_only_configured_number_of_snapshots(self):
        for i in range(4):
            backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0 + i, keep=2)
        snaps = backup._snapshot_dirs(self.state / "backups")
        self.assertEqual(len(snaps), 2)

    def test_detect_corrupt_finds_broken_json_only(self):
        self.assertEqual(backup.detect_corrupt(self.state, self.worker_dir), [])
        (self.state / "queue_state.json").write_text("{broken", encoding="utf-8")
        corrupt = backup.detect_corrupt(self.state, self.worker_dir)
        self.assertEqual([c["key"] for c in corrupt], ["queue_state.json"])
        # logs are not JSON state: a weird log line must not trigger corruption
        (self.state / "logs" / "queue.jsonl").write_text("not json", encoding="utf-8")
        self.assertEqual(len(backup.detect_corrupt(self.state, self.worker_dir)), 1)

    def test_recover_restores_latest_good_snapshot_and_keeps_damaged_copy(self):
        backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0)
        self._write_state(marker="v2")
        backup.snapshot(self.state, worker_dir=self.worker_dir, now=2000.0)
        self._write_state(marker="v3")
        (self.state / "queue_state.json").write_text("{truncated", encoding="utf-8")
        (self.state / "handoff.json").write_text("[[[", encoding="utf-8")

        result = backup.recover(self.state, worker_dir=self.worker_dir, now=3000.0)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "restored")
        restored = json.loads((self.state / "queue_state.json").read_text(encoding="utf-8"))
        self.assertEqual(restored["marker"], "v2")
        self.assertEqual(json.loads((self.state / "handoff.json").read_text(encoding="utf-8"))["leases"]["T-1"]["owner"], "v2")
        self.assertTrue(result["kept_originals"], "damaged files must be preserved aside")
        self.assertEqual(backup.detect_corrupt(self.state, self.worker_dir), [])

    def test_recover_skips_snapshot_with_tampered_file(self):
        first = backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0)
        self._write_state(marker="v2")
        backup.snapshot(self.state, worker_dir=self.worker_dir, now=2000.0)
        # tamper with the newest snapshot's queue_state.json -> hash mismatch
        newest = sorted(backup._snapshot_dirs(self.state / "backups"))[-1]
        (newest / "queue_state.json").write_text('{"version":1,"marker":"evil"}', encoding="utf-8")
        self.assertFalse(backup.verify_snapshot(newest)["ok"])
        good = backup.latest_good_snapshot(self.state / "backups")
        self.assertEqual(good.name, Path(first["path"]).name)
        (self.state / "queue_state.json").write_text("{bad", encoding="utf-8")
        result = backup.recover(self.state, worker_dir=self.worker_dir, now=3000.0)
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads((self.state / "queue_state.json").read_text(encoding="utf-8"))["marker"], "v1")

    def test_recover_fail_closed_writes_stop_and_leaves_state_untouched(self):
        backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0)
        (self.state / "queue_state.json").write_text("{bad", encoding="utf-8")
        result = backup.recover(self.state, worker_dir=self.worker_dir, fail_closed=True, now=2000.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "stopped_fail_closed")
        self.assertTrue((self.state / "STOP").is_file())
        self.assertTrue((self.worker_dir / "STOP").is_file())
        # not restored
        self.assertEqual((self.state / "queue_state.json").read_text(encoding="utf-8"), "{bad")

    def test_recover_without_any_good_snapshot_stops_fail_closed(self):
        (self.state / "queue_state.json").write_text("{bad", encoding="utf-8")
        result = backup.recover(self.state, worker_dir=self.worker_dir, now=2000.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "stopped_no_backup")
        self.assertTrue((self.state / "STOP").is_file())

    def test_verify_snapshot_rejects_path_traversal_entries(self):
        snap = Path(backup.snapshot(self.state, worker_dir=self.worker_dir, now=1000.0)["path"])
        manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"]["../outside.json"] = {"sha256": "0" * 64, "size": 0}
        (snap / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        verified = backup.verify_snapshot(snap)
        self.assertFalse(verified["ok"])
        self.assertTrue(any("unsafe_path" in e for e in verified["errors"]), verified["errors"])


class OrchestratorLedgerProtectionTests(unittest.TestCase):
    """P0 ① PKL2-RP-013 GAP-043-01: orchestrator ledgers are backup-protected."""

    LEDGERS = (
        "orchestrator_events.json",
        "orchestrator_budget.json",
        "orchestrator_assignments.json",
        "manual_handoff_queue.json",
        "knowledge_index.json",
        "orchestrator_schedule.json",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir(parents=True)
        (self.state / "queue_state.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        for name in self.LEDGERS:
            (self.state / name).write_text(json.dumps({"schema": 1, "marker": "v1"}), encoding="utf-8")

    def test_ledger_files_are_in_the_protected_list(self):
        for name in self.LEDGERS:
            self.assertIn(name, backup.PROTECTED_ROOT_JSON, name)
        self.assertEqual(len(set(backup.PROTECTED_ROOT_JSON)), len(backup.PROTECTED_ROOT_JSON))
        # the two pre-existing protected files stay protected
        self.assertIn("queue_state.json", backup.PROTECTED_ROOT_JSON)
        self.assertIn("handoff.json", backup.PROTECTED_ROOT_JSON)

    def test_snapshot_includes_ledgers_and_detects_their_corruption(self):
        result = backup.snapshot(self.state, now=1000.0)
        snap = Path(result["path"])
        for name in self.LEDGERS:
            self.assertTrue((snap / name).is_file(), name)
        self.assertEqual(result["files"], 1 + len(self.LEDGERS))
        self.assertEqual(backup.detect_corrupt(self.state), [])
        (self.state / "orchestrator_events.json").write_text("{truncated", encoding="utf-8")
        corrupt = backup.detect_corrupt(self.state)
        self.assertEqual([c["key"] for c in corrupt], ["orchestrator_events.json"])
        # GAP-043-01: an unprotected ledger used to answer "healthy" here
        recovered = backup.recover(self.state, now=2000.0)
        self.assertTrue(recovered["ok"], recovered)
        self.assertEqual(recovered["status"], "restored")
        self.assertEqual(backup.detect_corrupt(self.state), [])

    def test_restore_file_repairs_one_ledger_and_keeps_the_damaged_copy(self):
        backup.snapshot(self.state, now=1000.0)
        for name in self.LEDGERS:
            (self.state / name).write_text(json.dumps({"schema": 1, "marker": "v2"}), encoding="utf-8")
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        result = backup.restore_file(self.state / "backups", "orchestrator_budget.json", self.state, now=2000.0)
        self.assertIsNotNone(result)
        self.assertTrue(result["ok"])
        self.assertEqual(
            json.loads((self.state / "orchestrator_budget.json").read_text(encoding="utf-8"))["marker"], "v1"
        )
        self.assertTrue(result["kept_original"])
        self.assertTrue(Path(result["kept_original"]).is_file())
        self.assertEqual(Path(result["kept_original"]).read_text(encoding="utf-8"), "{broken")
        # only the named file is rolled back; other ledgers keep their newer content
        self.assertEqual(
            json.loads((self.state / "orchestrator_events.json").read_text(encoding="utf-8"))["marker"], "v2"
        )

    def test_restore_file_returns_none_without_a_snapshot(self):
        self.assertIsNone(
            backup.restore_file(self.state / "backups", "orchestrator_budget.json", self.state, now=1000.0)
        )

    def test_restore_file_skips_a_snapshot_taken_after_the_damage(self):
        backup.snapshot(self.state, now=1000.0)  # verified-good copy (marker v1)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        backup.snapshot(self.state, now=2000.0)  # newest snapshot holds the broken bytes
        result = backup.restore_file(self.state / "backups", "orchestrator_budget.json", self.state, now=3000.0)
        self.assertIsNotNone(result, "must fall back to the older parseable snapshot")
        self.assertEqual(
            json.loads((self.state / "orchestrator_budget.json").read_text(encoding="utf-8"))["marker"], "v1"
        )

    def test_restore_file_rejects_an_unprotected_key(self):
        backup.snapshot(self.state, now=1000.0)
        with self.assertRaises(backup.BackupError):
            backup.restore_file(self.state / "backups", "../escape.json", self.state, now=2000.0)

    # -- PKL1-RP-P0-02: a recovery copy must pass the caller's schema ---------
    def test_restore_file_applies_a_validator_callback(self):
        # newest snapshot parses but fails the schema, older one satisfies it
        backup.snapshot(self.state, now=1000.0)  # marker v1
        (self.state / "orchestrator_budget.json").write_text(json.dumps({"schema": 2}), encoding="utf-8")
        backup.snapshot(self.state, now=1500.0)  # parseable, schema 2 -> rejected
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        seen: list[dict] = []

        def validator(payload):
            seen.append(payload)
            if not isinstance(payload, dict) or payload.get("schema") != 1:
                return "schema must be 1"
            return None

        result = backup.restore_file(
            self.state / "backups", "orchestrator_budget.json", self.state, now=2000.0, validator=validator
        )
        self.assertIsNotNone(result)
        self.assertTrue(result["validated"])
        restored = json.loads((self.state / "orchestrator_budget.json").read_text(encoding="utf-8"))
        self.assertEqual(restored["marker"], "v1")
        self.assertEqual([item["reason"] for item in result["skipped"] if item["snapshot_id"] == result["snapshot_id"]], [])
        self.assertTrue(any("schema: schema must be 1" in str(item.get("reason")) for item in result["skipped"]))
        self.assertTrue(seen)

    def test_restore_file_returns_none_when_no_snapshot_passes_the_validator(self):
        backup.snapshot(self.state, now=1000.0)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        result = backup.restore_file(
            self.state / "backups",
            "orchestrator_budget.json",
            self.state,
            now=2000.0,
            validator=lambda payload: "always invalid",
        )
        self.assertIsNone(result)
        # nothing was written: the damaged file is still the evidence
        self.assertEqual((self.state / "orchestrator_budget.json").read_text(encoding="utf-8"), "{broken")

    def test_restore_file_treats_a_validator_exception_as_a_rejection(self):
        backup.snapshot(self.state, now=1000.0)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")

        def boom(payload):
            raise ValueError("cannot judge")

        self.assertIsNone(
            backup.restore_file(
                self.state / "backups", "orchestrator_budget.json", self.state, now=2000.0, validator=boom
            )
        )
        self.assertEqual((self.state / "orchestrator_budget.json").read_text(encoding="utf-8"), "{broken")

    def test_restore_file_without_a_validator_keeps_the_parse_only_contract(self):
        backup.snapshot(self.state, now=1000.0)
        (self.state / "orchestrator_budget.json").write_text("{broken", encoding="utf-8")
        result = backup.restore_file(self.state / "backups", "orchestrator_budget.json", self.state, now=2000.0)
        self.assertIsNotNone(result)
        self.assertFalse(result["validated"])


class BackupStateCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.worker_dir = self.root / "worker"
        self.state.mkdir()
        self.worker_dir.mkdir()
        (self.state / "queue_state.json").write_text('{"version":1,"tasks":{}}', encoding="utf-8")

    def _run(self, *args):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = backup_state.main(["--state-dir", str(self.state), "--worker-dir", str(self.worker_dir), *args])
        return code, buffer.getvalue()

    def test_snapshot_then_check_then_recover(self):
        code, out = self._run("--snapshot")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])
        code, out = self._run("--check")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["ok"])

        (self.state / "queue_state.json").write_text("{broken", encoding="utf-8")
        code, out = self._run("--check")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["status"], "corrupt")

        code, out = self._run("--recover")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["restored"])
        self.assertEqual(json.loads((self.state / "queue_state.json").read_text(encoding="utf-8"))["version"], 1)

    def test_fail_closed_option_exits_3_and_writes_stop(self):
        self._run("--snapshot")
        (self.state / "queue_state.json").write_text("{broken", encoding="utf-8")
        code, out = self._run("--recover", "--fail-closed")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out)["status"], "stopped_fail_closed")
        self.assertTrue((self.state / "STOP").is_file())

    def test_default_pass_recovers_then_snapshots(self):
        self._run("--snapshot")
        (self.state / "queue_state.json").write_text("{broken", encoding="utf-8")
        code, out = self._run()
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["recover"]["restored"])
        self.assertTrue(data["snapshot"]["ok"])


if __name__ == "__main__":
    unittest.main()
