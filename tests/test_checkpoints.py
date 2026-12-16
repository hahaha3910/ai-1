import json
import tempfile
import unittest
from pathlib import Path

from lab.checkpoints import CheckpointCorruptError, CheckpointManager
from lab.errors import NotFoundError, ValidationError
from tests.support import LabTestCase


class CheckpointManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.manager = CheckpointManager(self.dir, max_items=2)

    def test_create_get_list_verify(self):
        cp = self.manager.create("first", {"tasks": [1, 2], "label": "가"})
        self.assertTrue(cp.id.startswith("CP-"))
        fetched = self.manager.get(cp.id)
        self.assertEqual(fetched.payload, {"tasks": [1, 2], "label": "가"})
        self.assertTrue(self.manager.verify(cp.id))
        listed = self.manager.list()
        self.assertEqual(listed[0]["id"], cp.id)
        self.assertEqual(listed[0]["keys"], ["label", "tasks"])
        self.assertEqual(self.manager.latest().id, cp.id)

    def test_tampered_checkpoint_is_detected(self):
        cp = self.manager.create("tamper", {"value": 1})
        path = self.dir / "checkpoints" / f"{cp.id}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["payload"]["value"] = 999
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(CheckpointCorruptError):
            self.manager.get(cp.id)
        self.assertFalse(self.manager.verify(cp.id))
        # corrupt checkpoints are skipped in listing
        self.assertEqual(self.manager.list(), [])

    def test_restore_keeps_pre_restore_checkpoint(self):
        cp = self.manager.create("good", {"state": "old"})
        restored = self.manager.restore(cp.id, current={"state": "current"})
        self.assertEqual(restored["payload"], {"state": "old"})
        listed = self.manager.list()
        labels = [item["label"] for item in listed]
        self.assertTrue(any("pre-restore" in label for label in labels), labels)
        latest = self.manager.latest()
        self.assertEqual(latest.payload, {"state": "current"})

    def test_prune_only_own_checkpoints(self):
        manager = CheckpointManager(self.dir, max_items=2)
        ids = [manager.create(f"c{n}", {"n": n}).id for n in range(4)]
        remaining = [item["id"] for item in manager.list()]
        self.assertEqual(len(remaining), 2)
        self.assertIn(ids[-1], remaining)
        self.assertIn(ids[-2], remaining)
        # unrelated files are never touched by prune
        other = self.dir / "checkpoints" / "notes.txt"
        other.write_text("keep", encoding="utf-8")
        manager.prune()
        self.assertTrue(other.exists())

    def test_invalid_id_and_missing(self):
        with self.assertRaises(ValidationError):
            self.manager.get("../escape")
        with self.assertRaises(NotFoundError):
            self.manager.get("CP-missing-1")
        with self.assertRaises(ValidationError):
            self.manager.create("x", ["not", "dict"])  # type: ignore[arg-type]

    def test_explicit_delete(self):
        cp = self.manager.create("temp", {"a": 1})
        self.assertTrue(self.manager.delete(cp.id))
        self.assertFalse(self.manager.delete(cp.id))
        self.assertEqual(self.manager.list(), [])


class StoreCheckpointTests(LabTestCase):
    def test_store_checkpoint_and_restore_local_state(self):
        self.store.state()
        created = self.store.create_checkpoint("before-change")
        checkpoint_id = created["checkpoint"]["id"]
        self.assertEqual(created["status"], "CREATED")
        self.assertEqual(len(self.store.list_checkpoints()), 1)

        # change local state: add one message
        self.store.send_message({
            "sender_id": "pickle-1", "target_id": "chatgpt", "research_id": "R-CP",
            "msg_type": "CHAT", "content": "checkpoint 이후 추가", "dedup_key": "cp-msg-1",
        })
        self.assertEqual(len(self.store.state()["messages"]), 2)

        restored = self.store.restore_checkpoint(checkpoint_id)
        self.assertEqual(restored["status"], "RESTORED")
        self.assertEqual(restored["counts"]["messages"], 1)
        self.assertEqual(len(self.store.state()["messages"]), 1)
        # pre-restore checkpoint was saved automatically (2 checkpoints now)
        self.assertEqual(len(self.store.list_checkpoints()), 2)
        types = [event.type for event in self.store.events]
        self.assertIn("CHECKPOINT_CREATED", types)
        self.assertIn("CHECKPOINT_RESTORED", types)


if __name__ == "__main__":
    unittest.main()
