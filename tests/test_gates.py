import unittest

from lab.errors import ConflictError, ValidationError
from lab.store import LabStore
from tests.support import LabTestCase, make_backend


class ApprovalGateTests(LabTestCase):
    def task_payload(self, **overrides):
        payload = {
            "from_ai": "pickle-1",
            "to_ai": "pickle-2",
            "research_id": "R-GATE",
            "task_type": "RESEARCH",
            "instruction": "시장 자료를 조사하라",
            "priority": "MEDIUM",
            "dedup_key": "gate-k-1",
        }
        payload.update(overrides)
        return payload

    def test_normal_task_passes_without_approval(self):
        result = self.store.dispatch_task(self.task_payload())
        self.assertEqual(result["status"], "CREATED")
        self.assertFalse(result["approved_override"])
        self.assertEqual(len(self.store.approvals.list()), 0)

    def test_keyword_install_is_gated_and_not_written(self):
        tasks_before = len(self.backend.logical_rows("TASK"))
        messages_before = len(self.backend.logical_rows("MESSAGES"))
        result = self.store.dispatch_task(self.task_payload(
            instruction="무료 프로그램을 PC에 설치하고 설정하라", dedup_key="gate-install",
        ))
        self.assertEqual(result["status"], "PENDING_APPROVAL")
        self.assertTrue(any("설치" in reason for reason in result["gate_reasons"]))
        approval = result["approval"]
        self.assertEqual(approval["kind"], "TASK_APPROVAL_GATE")
        self.assertEqual(approval["status"], "PENDING")
        self.assertEqual(len(self.backend.logical_rows("TASK")), tasks_before)
        self.assertEqual(len(self.backend.logical_rows("MESSAGES")), messages_before)

        # resending while pending returns the same approval item (no duplicate)
        again = self.store.dispatch_task(self.task_payload(
            instruction="무료 프로그램을 PC에 설치하고 설정하라", dedup_key="gate-install",
        ))
        self.assertEqual(again["status"], "PENDING_APPROVAL")
        self.assertEqual(again["approval"]["id"], approval["id"])
        self.assertEqual(len(self.store.approvals.list("PENDING")), 1)

    def test_gated_by_task_type_explicit_flag_and_cost(self):
        by_type = self.store.dispatch_task(self.task_payload(task_type="INSTALL", dedup_key="g-type"))
        self.assertEqual(by_type["status"], "PENDING_APPROVAL")
        by_flag = self.store.dispatch_task(self.task_payload(requires_approval=True, dedup_key="g-flag"))
        self.assertEqual(by_flag["status"], "PENDING_APPROVAL")
        by_cost = self.store.dispatch_task(self.task_payload(estimated_cost_krw=5000, dedup_key="g-cost"))
        self.assertEqual(by_cost["status"], "PENDING_APPROVAL")
        self.assertTrue(any("비용" in reason for reason in by_cost["gate_reasons"]))
        free_cost = self.store.dispatch_task(self.task_payload(estimated_cost_krw=0, dedup_key="g-free"))
        self.assertEqual(free_cost["status"], "CREATED")

    def test_approved_task_is_created_once_and_consumed(self):
        payload = self.task_payload(instruction="결제 후 보고하라", dedup_key="gate-pay")
        blocked = self.store.dispatch_task(payload)
        self.assertEqual(blocked["status"], "PENDING_APPROVAL")
        approval_id = blocked["approval"]["id"]
        self.store.decide_approval(approval_id, "APPROVED", "사용자 승인")

        tasks_before = len(self.backend.logical_rows("TASK"))
        created = self.store.dispatch_task(payload, approved_item_id=approval_id)
        self.assertEqual(created["status"], "CREATED")
        self.assertTrue(created["approved_override"])
        self.assertEqual(len(self.backend.logical_rows("TASK")), tasks_before + 1)
        self.assertEqual(self.store.approvals.get(approval_id).status, "APPROVED")
        self.assertTrue(self.store.approvals.get(approval_id).consumed_at)

        # same payload again is caught by dedup, and the consumed approval cannot be reused
        dup = self.store.dispatch_task(payload)
        self.assertEqual(dup["status"], "DUPLICATE")

    def test_rejected_or_mismatched_gate_cannot_override(self):
        payload = self.task_payload(instruction="외부에 게시하라", dedup_key="gate-pub")
        blocked = self.store.dispatch_task(payload)
        approval_id = blocked["approval"]["id"]
        self.store.decide_approval(approval_id, "REJECTED")
        with self.assertRaises(ConflictError):
            self.store.dispatch_task(payload, approved_item_id=approval_id)

        other = self.store.dispatch_task(dict(payload, dedup_key="gate-pub-2"))
        self.store.decide_approval(other["approval"]["id"], "APPROVED")
        with self.assertRaises(ConflictError):
            # approval item belongs to a different dedup_key
            self.store.dispatch_task(payload, approved_item_id=other["approval"]["id"])


class DedupLedgerTests(LabTestCase):
    def test_dedup_persists_across_store_restart_and_stale_snapshot(self):
        first = self.store.send_message({
            "sender_id": "pickle-1", "target_id": "ALL", "research_id": "R-LEDGER",
            "msg_type": "CHAT", "content": "원장 확인", "dedup_key": "ledger-k-1",
        })
        self.assertEqual(first["status"], "APPENDED")
        # fresh backend without that message row, same state dir -> ledger still blocks it
        store2 = LabStore(make_backend(), self.config, clock=self.clock)
        duplicate = store2.send_message({
            "sender_id": "pickle-1", "target_id": "ALL", "research_id": "R-LEDGER",
            "msg_type": "CHAT", "content": "원장 확인", "dedup_key": "ledger-k-1",
        })
        self.assertEqual(duplicate["status"], "DUPLICATE")
        self.assertTrue(duplicate["message"].get("ledger_only"))
        self.assertEqual(len(store2.backend.logical_rows("MESSAGES")), len(make_backend().logical_rows("MESSAGES")))

    def test_dedup_ledger_blocks_task_duplicate(self):
        payload = {
            "from_ai": "pickle-1", "to_ai": "pickle-2", "research_id": "R-LEDGER-T",
            "task_type": "RESEARCH", "instruction": "조사하라", "dedup_key": "ledger-task-1",
        }
        first = self.store.dispatch_task(payload)
        self.assertEqual(first["status"], "CREATED")
        store2 = LabStore(make_backend(), self.config, clock=self.clock)
        dup = store2.dispatch_task(payload)
        self.assertEqual(dup["status"], "DUPLICATE")
        self.assertEqual(dup["message"].get("task_id"), first["task"]["task_id"])

    def test_invalid_dedup_key_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.send_message({
                "sender_id": "pickle-1", "content": "x", "dedup_key": "k" * 129,
            })
        with self.assertRaises(ValidationError):
            self.store.send_message({
                "sender_id": "pickle-1", "content": "x", "dedup_key": "bad\nkey",
            })


if __name__ == "__main__":
    unittest.main()
