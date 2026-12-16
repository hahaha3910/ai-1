import unittest

from lab.approvals import ApprovalQueue
from lab.errors import AtomicWriteError, ConflictError, NotFoundError, ValidationError
from lab.store import LabStore
from tests.support import LabTestCase, make_backend


class StateTests(LabTestCase):
    def test_initial_state(self):
        state = self.store.state()
        self.assertTrue(state["loaded"])
        self.assertEqual(state["version"], "0.4.0")
        self.assertEqual(state["summary"]["agents"], 5)
        self.assertEqual(state["summary"]["tasks"], 2)
        self.assertEqual(state["summary"]["messages"], 1)
        self.assertEqual(len(state["agents"]), 5)
        self.assertIn("etags", state["poller"])
        self.assertIn("TASK", state["poller"]["etags"])

    def test_agent_dispatch_badges(self):
        agents = {agent["agent_id"]: agent for agent in self.store.list_agents()}
        self.assertEqual(agents["pickle-1"]["dispatch_mode"], "AUTO")
        self.assertTrue(agents["pickle-1"]["auto_invocable"])
        self.assertEqual(agents["pickle-2"]["dispatch_mode"], "AUTO")
        self.assertEqual(agents["vooy-1"]["dispatch_mode"], "AUTO")
        self.assertEqual(agents["chatgpt"]["dispatch_mode"], "QUEUE_ONLY")
        self.assertFalse(agents["chatgpt"]["auto_invocable"])
        self.assertEqual(agents["vooy"]["dispatch_mode"], "UNCONNECTED")
        self.assertEqual(agents["chatgpt"]["dispatch_label"], "큐 등록만 (수동 호출)")

    def test_timeline_filters(self):
        self.store.send_message({"sender_id": "pickle-1", "target_id": "chatgpt",
                                 "research_id": "R-9", "msg_type": "CHAT", "content": "안녕하세요"})
        boot = self.store.timeline(research_id="BOOT")
        self.assertEqual([m["msg_id"] for m in boot], ["MSG-001"])
        r9 = self.store.timeline(research_id="r-9")
        self.assertEqual(len(r9), 1)
        self.assertEqual(r9[0]["content"], "안녕하세요")
        self.assertGreaterEqual(len(self.store.timeline(agent_id="피클 2")), 1)  # ALL broadcast included

    def test_refresh_detects_task_completion_in_sheet(self):
        self.store.state()  # initial load
        self.backend.tabs["TASK"][1][8] = "DONE"  # T-000 written as DONE by another AI
        self.clock.advance(30)
        result = self.store.refresh()
        self.assertTrue(result["ok"])
        types = [event["type"] for event in result["events"]]
        self.assertIn("TASK_COMPLETED", types)
        statuses = {t["task_id"]: t["status"] for t in self.store.state()["tasks"]}
        self.assertEqual(statuses["T-000"], "DONE")


class AgentRegistrationStoreTests(LabTestCase):
    def test_register_agent_appends_to_agents_tab(self):
        result = self.store.register_agent({
            "agent_id": "pickle-3",
            "display_name": "Pickle-3 (피클 3)",
            "role": "보조 연구원",
            "connection_type": "Google Drive/Sheets + 30분 자동 점검",
            "is_connected": True,
            "capabilities": "시트 읽기/쓰기",
        })
        self.assertEqual(result["status"], "CREATED")
        self.assertEqual(result["agent"]["dispatch_mode"], "AUTO")
        self.assertIn("pickle3", result["agent"]["aliases"])
        rows = self.backend.logical_rows("AGENTS")
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[-1][0], "pickle-3")
        # duplicate id
        with self.assertRaises(ConflictError):
            self.store.register_agent({"agent_id": "pickle-3", "display_name": "다른 이름"})
        # alias collision with existing agent
        with self.assertRaises(ConflictError):
            self.store.register_agent({"agent_id": "pkl-two", "display_name": "피클 2"})
        self.assertEqual(len(self.backend.logical_rows("AGENTS")), 7)


class MessageTests(LabTestCase):
    def base_message(self, **overrides):
        payload = {
            "sender_id": "pickle-1",
            "target_id": "chatgpt",
            "research_id": "R-10",
            "msg_type": "CHAT",
            "content": "진행 상황 공유합니다",
            "dedup_key": "k-1",
        }
        payload.update(overrides)
        return payload

    def test_send_message_and_dedup(self):
        first = self.store.send_message(self.base_message())
        self.assertEqual(first["status"], "APPENDED")
        self.assertEqual(first["message"]["dedup_key"], "k-1")
        rows_after_first = len(self.backend.logical_rows("MESSAGES"))

        second = self.store.send_message(self.base_message())
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["message"]["msg_id"], first["message"]["msg_id"])
        self.assertEqual(len(self.backend.logical_rows("MESSAGES")), rows_after_first)

    def test_auto_dedup_without_key(self):
        payload = self.base_message()
        payload.pop("dedup_key")
        first = self.store.send_message(payload)
        second = self.store.send_message(dict(payload))
        self.assertEqual(first["status"], "APPENDED")
        self.assertEqual(second["status"], "DUPLICATE")

    def test_sender_target_alias_resolution_and_validation(self):
        result = self.store.send_message({
            "sender_id": "피클 1", "target_id": "피클 2", "research_id": "R-11",
            "msg_type": "CHAT", "content": "별칭 확인",
        })
        self.assertEqual(result["message"]["sender_id"], "pickle-1")
        self.assertEqual(result["message"]["target_id"], "pickle-2")
        with self.assertRaises(ValidationError):
            self.store.send_message({"sender_id": "ghost", "content": "x"})
        with self.assertRaises(ValidationError):
            self.store.send_message({"sender_id": "pickle-1", "target_id": "ghost", "content": "x"})
        with self.assertRaises(ValidationError):
            self.store.send_message({"sender_id": "pickle-1", "content": "   "})

    def test_debate_round_cap_and_approval_flow(self):
        def debate(n, content):
            return {
                "sender_id": "pickle-1",
                "target_id": "chatgpt",
                "research_id": "R-DEBATE",
                "msg_type": "QUESTION_AND_COUNTER",
                "content": content,
                "dedup_key": f"dbg-{n}",
            }

        for n in (1, 2, 3):
            result = self.store.send_message(debate(n, f"라운드 {n} 질문"))
            self.assertEqual(result["status"], "APPENDED", n)
            self.assertEqual(result["round_count"], n)

        rows_before = len(self.backend.logical_rows("MESSAGES"))
        blocked = self.store.send_message(debate(4, "라운드 4 질문"))
        self.assertEqual(blocked["status"], "PENDING_APPROVAL")
        self.assertEqual(len(self.backend.logical_rows("MESSAGES")), rows_before)
        approval_id = blocked["approval"]["id"]
        # resending while pending does not create a second approval item
        again = self.store.send_message(debate(4, "라운드 4 질문"))
        self.assertEqual(again["approval"]["id"], approval_id)
        self.assertEqual(len(self.store.approvals.list("PENDING")), 1)

        # approving the item lets the same message through exactly once
        decided = self.store.decide_approval(approval_id, "APPROVED", "사용자 승인")
        self.assertEqual(decided.status, "APPROVED")
        sent = self.store.send_message(debate(4, "라운드 4 질문"), approved_item_id=approval_id)
        self.assertEqual(sent["status"], "APPENDED")
        self.assertTrue(sent["approved_override"])
        self.assertEqual(sent["round_count"], 4)
        self.assertEqual(len(self.backend.logical_rows("MESSAGES")), rows_before + 1)

        # another attempt reuses nothing: it is blocked again
        blocked_again = self.store.send_message(debate(5, "라운드 5 질문"))
        self.assertEqual(blocked_again["status"], "PENDING_APPROVAL")

    def test_rejected_or_mismatched_approval_cannot_override(self):
        payload = {
            "sender_id": "pickle-1", "target_id": "chatgpt", "research_id": "R-DEBATE2",
            "msg_type": "DEBATE", "content": "토론 시작", "dedup_key": "dbg-x",
        }
        for n in range(3):
            payload_n = dict(payload, dedup_key=f"dbg-x-{n}", content=f"토론 {n}")
            self.assertEqual(self.store.send_message(payload_n)["status"], "APPENDED")
        blocked = self.store.send_message(payload)
        item = self.store.decide_approval(blocked["approval"]["id"], "REJECTED")
        self.assertEqual(item.status, "REJECTED")
        with self.assertRaises(ConflictError):
            self.store.send_message(payload, approved_item_id=blocked["approval"]["id"])

        blocked2 = self.store.send_message(dict(payload, dedup_key="dbg-y", content="다른 내용"))
        self.store.decide_approval(blocked2["approval"]["id"], "APPROVED")
        with self.assertRaises(ConflictError):
            # dedup_key of the approval item does not match this message
            self.store.send_message(payload, approved_item_id=blocked2["approval"]["id"])

    def test_approvals_persist_in_state_file(self):
        payload = {"sender_id": "pickle-1", "target_id": "chatgpt", "research_id": "R-PERSIST",
                   "msg_type": "CHAT", "content": "x", "round_count": 4, "dedup_key": "persist-1"}
        result = self.store.send_message(payload)
        self.assertEqual(result["status"], "PENDING_APPROVAL")
        path = f"{self.tmpdir}/approvals.json"
        reloaded = ApprovalQueue(path)
        self.assertEqual(len(reloaded.list("PENDING")), 1)
        self.assertEqual(reloaded.list("PENDING")[0].id, result["approval"]["id"])
        # a second store using the same state dir sees the same pending item
        store2 = LabStore(make_backend(), self.config, clock=self.clock)
        self.assertEqual(len(store2.approvals.list("PENDING")), 1)


class TaskDispatchTests(LabTestCase):
    def payload(self, **overrides):
        payload = {
            "from_ai": "pickle-1",
            "to_ai": "pickle-2",
            "research_id": "R-200",
            "task_type": "RESEARCH",
            "instruction": "새 조사 과제를 수행하라",
            "priority": "HIGH",
            "dedup_key": "task-k-1",
        }
        payload.update(overrides)
        return payload

    def test_atomic_registration_success(self):
        tasks_before = len(self.backend.logical_rows("TASK"))
        messages_before = len(self.backend.logical_rows("MESSAGES"))
        result = self.store.dispatch_task(self.payload())
        self.assertEqual(result["status"], "CREATED")
        self.assertEqual(result["task"]["task_id"], "T-002")  # T-000, T-001 already exist
        self.assertEqual(result["task"]["to_ai"], "pickle-2")
        self.assertEqual(result["task"]["status"], "OPEN")
        self.assertEqual(result["target_dispatch_mode"], "AUTO")
        self.assertTrue(result["auto_invocable"])
        self.assertEqual(len(self.backend.logical_rows("TASK")), tasks_before + 1)
        self.assertEqual(len(self.backend.logical_rows("MESSAGES")), messages_before + 1)
        sent = self.backend.logical_rows("MESSAGES")[-1]
        self.assertEqual(sent[5], "TASK_ASSIGN")
        self.assertIn("[T-002]", sent[6])
        self.assertEqual(sent[8], "task-k-1")
        # dedup: same dedup_key returns the existing record, no extra rows
        duplicate = self.store.dispatch_task(self.payload())
        self.assertEqual(duplicate["status"], "DUPLICATE")
        self.assertEqual(len(self.backend.logical_rows("TASK")), tasks_before + 1)

    def test_alias_target_and_queue_only_flag(self):
        chatgpt = self.store.dispatch_task(self.payload(to_ai="ChatGPT", dedup_key="task-k-2"))
        self.assertEqual(chatgpt["task"]["to_ai"], "chatgpt")
        self.assertEqual(chatgpt["target_dispatch_mode"], "QUEUE_ONLY")
        self.assertFalse(chatgpt["auto_invocable"])
        self.assertEqual(chatgpt["target_dispatch_label"], "큐 등록만 (수동 호출)")

        vooy = self.store.dispatch_task(self.payload(to_ai="부이", dedup_key="task-k-3"))
        self.assertEqual(vooy["task"]["to_ai"], "vooy")
        self.assertEqual(vooy["target_dispatch_mode"], "UNCONNECTED")

        alias_target = self.store.dispatch_task(self.payload(to_ai="피클 2", dedup_key="task-k-4"))
        self.assertEqual(alias_target["task"]["to_ai"], "pickle-2")

    def test_unknown_target_or_bad_input(self):
        with self.assertRaises(ValidationError):
            self.store.dispatch_task(self.payload(to_ai="nobody"))
        with self.assertRaises(ValidationError):
            self.store.dispatch_task(self.payload(instruction="  "))
        with self.assertRaises(ValidationError):
            self.store.dispatch_task(self.payload(priority="URGENT"))

    def test_messages_failure_rolls_back_task_row(self):
        failing_backend = make_backend(fail_append_tabs={"MESSAGES"})
        store = self.make_store(failing_backend, self.config)
        store.state()
        tasks_before = failing_backend.logical_rows("TASK")
        messages_before = failing_backend.logical_rows("MESSAGES")

        with self.assertRaises(AtomicWriteError) as ctx:
            store.dispatch_task(self.payload(dedup_key="task-rollback"))
        error = ctx.exception
        self.assertTrue(error.rolled_back)
        self.assertEqual(error.task_id, "T-002")
        self.assertIn("TASK!A4:J4", failing_backend.cleared_ranges)
        self.assertEqual(failing_backend.logical_rows("TASK"), tasks_before)
        self.assertEqual(failing_backend.logical_rows("MESSAGES"), messages_before)
        # snapshot was not mutated by the failed attempt
        self.assertNotIn("T-002", [t["task_id"] for t in store.state()["tasks"]])

    def test_rollback_failure_is_reported(self):
        failing_backend = make_backend(fail_append_tabs={"MESSAGES"})

        def broken_clear(_range_):
            raise RuntimeError("clear failed")

        failing_backend.clear_range = broken_clear
        store = self.make_store(failing_backend, self.config)
        store.state()
        with self.assertRaises(AtomicWriteError) as ctx:
            store.dispatch_task(self.payload(dedup_key="task-rollback-2"))
        self.assertFalse(ctx.exception.rolled_back)
        self.assertIn("clear failed", ctx.exception.rollback_error)


class TaskStatusTests(LabTestCase):
    def test_update_task_status_and_completion_event(self):
        result = self.store.update_task_status("T-000", "IN_PROGRESS")
        self.assertEqual(result["task"]["status"], "IN_PROGRESS")
        self.assertEqual(self.backend.tabs["TASK"][1][8], "IN_PROGRESS")

        result = self.store.update_task_status("T-000", "DONE", "R-200 완료")
        self.assertEqual(result["task"]["status"], "DONE")
        self.assertEqual(result["task"]["output_ref"], "R-200 완료")
        self.assertEqual(self.backend.tabs["TASK"][1][8], "DONE")
        self.assertEqual(self.backend.tabs["TASK"][1][9], "R-200 완료")
        types = [event.type for event in self.store.events]
        self.assertIn("TASK_COMPLETED", types)

    def test_unknown_task_and_invalid_status(self):
        with self.assertRaises(NotFoundError):
            self.store.update_task_status("T-999", "DONE")
        with self.assertRaises(ValidationError):
            self.store.update_task_status("T-000", "FINISHED")


if __name__ == "__main__":
    unittest.main()
