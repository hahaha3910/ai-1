import json
import tempfile
import threading
import unittest
from pathlib import Path

from tests.support import FakeClock
from worker.handoff import (
    CheckpointCorrupt,
    HandoffError,
    HandoffStore,
    LeaseConflict,
    normalize_attempt,
)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.clock = FakeClock(1000.0)
        self.store = HandoffStore(self.dir, clock=self.clock.now, lease_ttl_seconds=60.0)

    def test_lease_is_exclusive_and_idempotent_for_same_owner(self):
        lease = self.store.acquire("T-hand", "pickle-1")
        self.assertEqual(lease["owner"], "pickle-1")
        self.assertEqual(lease["fencing_token"], 1)
        again = self.store.acquire("T-hand", "pickle-1")
        self.assertEqual(again["fencing_token"], 1)
        with self.assertRaises(LeaseConflict):
            self.store.acquire("T-hand", "pickle-2")
        with self.assertRaises(HandoffError):
            self.store.acquire("T-hand", "ghost")

    def test_expired_lease_is_reclaimed_with_new_fencing_token(self):
        self.store.acquire("T-exp", "pickle-1")
        self.clock.advance(61.0)
        self.assertIsNone(self.store.holder("T-exp"))
        lease = self.store.acquire("T-exp", "pickle-2")
        self.assertEqual(lease["owner"], "pickle-2")
        self.assertEqual(lease["fencing_token"], 2)
        # stale owner cannot renew or save a checkpoint with the old token
        with self.assertRaises(HandoffError):
            self.store.renew("T-exp", "pickle-1", 1)
        with self.assertRaises(LeaseConflict):
            self.store.save_checkpoint("T-exp", "pickle-1", progress="stale")

    def test_attempt_field_defaults_and_propagates(self):
        self.assertEqual(normalize_attempt(None), 1)
        self.assertEqual(normalize_attempt(""), 1)
        self.assertEqual(normalize_attempt(3), 3)
        for bad in (0, -1, "abc", True):
            with self.assertRaises(HandoffError):
                normalize_attempt(bad)

        lease = self.store.acquire("T-att", "pickle-1", attempt=2)
        self.assertEqual(lease["attempt"], 2)
        default_cp = self.store.save_checkpoint("T-att", "pickle-1", progress="p1")
        self.assertEqual(default_cp["attempt"], 2)  # inherits the lease attempt
        explicit_cp = self.store.save_checkpoint("T-att", "pickle-1", progress="p2", attempt=4)
        self.assertEqual(explicit_cp["attempt"], 4)
        self.assertEqual(self.store.get_checkpoint(explicit_cp["checkpoint_id"])["attempt"], 4)

        offer = self.store.handoff("T-att", "pickle-1", "pickle-2", "retry", dedup_key="att-key", attempt=5)
        self.assertEqual(offer["handoff"]["attempt"], 5)
        self.assertEqual(offer["checkpoint"]["attempt"], 5)
        accepted = self.store.accept(offer["handoff"]["handoff_id"], "pickle-2")
        self.assertEqual(accepted["lease"]["attempt"], 5)
        self.assertEqual(accepted["resume"]["attempt"], 5)

        wait = self.store.route("T-att", "pickle-1", available={"pickle-1": False, "pickle-2": False}, attempt=3)
        self.assertEqual(wait["attempt"], 3)
        keep = self.store.route("T-att", "pickle-1", available={"pickle-1": True, "pickle-2": True}, attempt=2)
        self.assertEqual(keep["attempt"], 2)

        # changing attempt after save breaks the checksum
        path_text = self.store.path.read_text(encoding="utf-8")
        self.store.path.write_text(path_text.replace('"attempt": 4', '"attempt": 9', 1), encoding="utf-8")
        reloaded = HandoffStore(self.dir, clock=self.clock.now)
        with self.assertRaises(CheckpointCorrupt):
            reloaded.get_checkpoint(explicit_cp["checkpoint_id"])

    def test_checkpoint_requires_active_lease_and_is_checksummed(self):
        with self.assertRaises(HandoffError):
            self.store.save_checkpoint("T-cp", "pickle-1", progress="no lease")
        self.store.acquire("T-cp", "pickle-1")
        cp = self.store.save_checkpoint(
            "T-cp", "pickle-1", progress="50%", remaining=["step-2"], files=["out/a.txt"],
            test_status="passed", state={"cursor": 5}, dedup_key="cp-key",
        )
        self.assertTrue(cp["checkpoint_id"].startswith("HCK-"))
        loaded = self.store.get_checkpoint(cp["checkpoint_id"])
        self.assertEqual(loaded["remaining"], ["step-2"])
        self.assertEqual(loaded["state"], {"cursor": 5})

        # tamper with the stored file -> checksum mismatch on reload
        self.store.path.write_text(self.store.path.read_text(encoding="utf-8").replace("50%", "99%"), encoding="utf-8")
        reloaded = HandoffStore(self.dir, clock=self.clock.now)
        with self.assertRaises(CheckpointCorrupt):
            reloaded.get_checkpoint(cp["checkpoint_id"])

    def test_handoff_accept_resume_complete_flow(self):
        lease = self.store.acquire("T-flow", "pickle-1")
        offer = self.store.handoff(
            "T-flow", "pickle-1", "pickle-2", "quota shortage",
            progress="3/5", remaining=["finish-build", "verify"], files=["build/out.mp4"],
            test_status="passed", state={"cursor": 3}, dedup_key="flow-key",
        )
        handoff_id = offer["handoff"]["handoff_id"]
        self.assertEqual(offer["handoff"]["status"], "OFFERED")
        self.assertEqual(offer["checkpoint"]["progress"], "3/5")
        self.assertIsNone(self.store.holder("T-flow"))  # lease released for handover

        # the wrong owner cannot accept
        with self.assertRaises(HandoffError):
            self.store.accept(handoff_id, "pickle-1")

        accepted = self.store.accept(handoff_id, "pickle-2")
        self.assertFalse(accepted["duplicate_accept"])
        self.assertEqual(accepted["handoff"]["status"], "ACCEPTED")
        self.assertEqual(accepted["lease"]["owner"], "pickle-2")
        self.assertGreater(accepted["lease"]["fencing_token"], lease["fencing_token"])
        self.assertEqual(accepted["resume"]["remaining"], ["finish-build", "verify"])
        self.assertEqual(accepted["resume"]["state"], {"cursor": 3})

        # duplicate accept is idempotent and does not create a second lease
        again = self.store.accept(handoff_id, "pickle-2")
        self.assertTrue(again["duplicate_accept"])
        self.assertEqual(again["lease"]["fencing_token"], accepted["lease"]["fencing_token"])

        # pickle-1 can no longer save checkpoints on this task
        with self.assertRaises(HandoffError):
            self.store.save_checkpoint("T-flow", "pickle-1", progress="late")

        # complete marks done, releases lease and records dedup
        completed = self.store.complete(handoff_id, "pickle-2", result_ref="report-1")
        self.assertEqual(completed["status"], "COMPLETED")
        self.assertIsNone(self.store.holder("T-flow"))
        self.assertTrue(self.store.is_duplicate("T-flow", "flow-key"))
        self.assertFalse(self.store.is_duplicate("T-other", "other-key"))

    def test_completed_task_cannot_be_handed_off_again(self):
        self.store.acquire("T-done", "pickle-1")
        offer = self.store.handoff("T-done", "pickle-1", "pickle-2", "reason", dedup_key="done-key")
        self.store.accept(offer["handoff"]["handoff_id"], "pickle-2")
        self.store.complete(offer["handoff"]["handoff_id"], "pickle-2")
        self.store.acquire("T-done", "pickle-1")
        with self.assertRaises(HandoffError):
            self.store.handoff("T-done", "pickle-1", "pickle-2", "again", dedup_key="done-key")

    def test_both_unavailable_waits_and_reports(self):
        keep = self.store.route("T-r", "pickle-1", available={"pickle-1": True, "pickle-2": True})
        self.assertEqual(keep["action"], "KEEP")
        move = self.store.route("T-r", "pickle-1", available={"pickle-1": False, "pickle-2": True}, reason="quota")
        self.assertEqual(move["action"], "HANDOFF")
        self.assertEqual(move["to_owner"], "pickle-2")
        wait = self.store.route("T-r", "pickle-1", available={"pickle-1": False, "pickle-2": False}, reason="both down")
        self.assertEqual(wait["action"], "WAIT")
        self.assertEqual(wait["status"], "WAITING")
        self.assertTrue(wait["reported"])
        self.assertIn("대기", wait["message"])
        events = self.store.events()
        self.assertTrue(any(event["type"] == "BOTH_UNAVAILABLE_WAITING" for event in events))

    def test_concurrent_acquire_only_one_winner(self):
        barrier = threading.Barrier(8)
        created = []
        conflicts = []
        lock = threading.Lock()

        def worker(index):
            owner = "pickle-1" if index % 2 == 0 else "pickle-2"
            barrier.wait()
            try:
                lease = self.store.acquire("T-race", owner)
                with lock:
                    if not lease.get("reused"):
                        created.append((owner, lease["fencing_token"]))
            except LeaseConflict as exc:
                with lock:
                    conflicts.append(str(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        # exactly one thread created the lease; same-owner calls are idempotent reuses
        self.assertEqual(len(created), 1, created)
        self.assertEqual(created[0][1], 1)
        self.assertGreaterEqual(len(conflicts), 1)
        self.assertEqual(self.store.holder("T-race"), created[0][0])

    def test_state_persists_across_reload(self):
        self.store.acquire("T-persist", "pickle-1")
        offer = self.store.handoff("T-persist", "pickle-1", "pickle-2", "offline", dedup_key="persist-key")
        reloaded = HandoffStore(self.dir, clock=self.clock.now)
        record = reloaded.get_handoff(offer["handoff"]["handoff_id"])
        self.assertEqual(record["status"], "OFFERED")
        accepted = reloaded.accept(record["handoff_id"], "pickle-2")
        self.assertEqual(accepted["lease"]["owner"], "pickle-2")
        saved = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertIn("checkpoints", saved)


if __name__ == "__main__":
    unittest.main()
