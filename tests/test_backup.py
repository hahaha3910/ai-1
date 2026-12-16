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
