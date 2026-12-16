import json
import threading
import unittest
import urllib.error
import urllib.request

from lab.errors import ConfigError
from lab.server import create_server, shutdown_server
from tests.support import LabTestCase, make_backend


class ServerTestCase(LabTestCase):
    api_token = None

    def setUp(self):
        super().setUp()
        self.config = self.make_config(api_token=self.api_token)
        self.store = self.make_store(self.backend, self.config)
        self.server = create_server(self.config, self.store, start_poller=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"

    def _stop(self):
        shutdown_server(self.server)
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, headers=None):
        data = None
        request_headers = dict(headers or {})
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=request_headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                status = response.status
                payload = response.read().decode("utf-8")
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            status = exc.code
            payload = exc.read().decode("utf-8")
            content_type = exc.headers.get("Content-Type", "")
        if "application/json" in content_type:
            return status, json.loads(payload)
        return status, payload


class ApiTests(ServerTestCase):
    def test_binds_to_loopback(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_health_and_state(self):
        status, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["version"], "0.4.0")

        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(body["summary"]["agents"], 5)
        self.assertEqual(len(body["agents"]), 5)
        self.assertEqual(len(body["tasks"]), 2)
        self.assertEqual(len(body["messages"]), 1)
        self.assertEqual(body["poller"]["interval_seconds"], 30.0)

    def test_index_page(self):
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("관제센터", body)
        self.assertIn("/api/state", body)

    def test_timeline_and_agents_endpoints(self):
        status, body = self.request("GET", "/api/timeline?research_id=BOOT")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["messages"]), 1)
        status, body = self.request("GET", "/api/agents")
        self.assertEqual(status, 200)
        modes = {agent["agent_id"]: agent["dispatch_mode"] for agent in body["agents"]}
        self.assertEqual(modes["chatgpt"], "QUEUE_ONLY")

    def test_post_message_and_duplicate(self):
        payload = {"sender_id": "pickle-1", "target_id": "chatgpt", "research_id": "R-API",
                   "msg_type": "CHAT", "content": "API 테스트", "dedup_key": "api-k-1"}
        status, body = self.request("POST", "/api/messages", payload)
        self.assertEqual(status, 201)
        self.assertEqual(body["status"], "APPENDED")
        status, body = self.request("POST", "/api/messages", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "DUPLICATE")

        status, body = self.request("POST", "/api/messages", {"sender_id": "pickle-1", "content": ""})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "validation_error")

        status, body = self.request("POST", "/api/messages", {"sender_id": "ghost", "content": "x"})
        self.assertEqual(status, 400)

    def test_debate_limit_returns_202_and_approval_decision(self):
        def debate(n):
            return {"sender_id": "pickle-1", "target_id": "chatgpt", "research_id": "R-API-DEBATE",
                    "msg_type": "QUESTION_AND_COUNTER", "content": f"질문 {n}", "dedup_key": f"api-dbg-{n}"}

        for n in (1, 2, 3):
            status, body = self.request("POST", "/api/messages", debate(n))
            self.assertEqual(status, 201, body)
        status, body = self.request("POST", "/api/messages", debate(4))
        self.assertEqual(status, 202)
        self.assertEqual(body["status"], "PENDING_APPROVAL")
        approval_id = body["approval"]["id"]

        status, body = self.request("GET", "/api/approvals?status=PENDING")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["items"]], [approval_id])

        status, body = self.request("POST", f"/api/approvals/{approval_id}/decision",
                                    {"decision": "APPROVED", "note": "테스트 승인"})
        self.assertEqual(status, 200)
        self.assertEqual(body["approval"]["status"], "APPROVED")

        payload = debate(4)
        payload["approved_item_id"] = approval_id
        status, body = self.request("POST", "/api/messages", payload)
        self.assertEqual(status, 201)
        self.assertTrue(body["approved_override"])
        self.assertEqual(body["round_count"], 4)

        status, body = self.request("POST", f"/api/approvals/{approval_id}/decision", {"decision": "MAYBE"})
        self.assertEqual(status, 400)

    def test_post_task_and_status_update(self):
        payload = {"from_ai": "pickle-1", "to_ai": "피클 2", "research_id": "R-API-TASK",
                   "task_type": "RESEARCH", "instruction": "API 업무", "priority": "HIGH",
                   "dedup_key": "api-task-1"}
        status, body = self.request("POST", "/api/tasks", payload)
        self.assertEqual(status, 201, body)
        self.assertEqual(body["task"]["task_id"], "T-002")
        self.assertEqual(body["target_dispatch_mode"], "AUTO")

        status, body = self.request("POST", "/api/tasks", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "DUPLICATE")

        status, body = self.request("POST", "/api/tasks/T-000/status",
                                    {"status": "DONE", "output_ref": "R-API 완료"})
        self.assertEqual(status, 200)
        self.assertEqual(body["task"]["status"], "DONE")
        self.assertEqual(body["task"]["output_ref"], "R-API 완료")

        status, body = self.request("POST", "/api/tasks/T-000/status", {"status": "NOPE"})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/api/tasks/T-999/status", {"status": "DONE"})
        self.assertEqual(status, 404)

    def test_post_agent_validation_and_conflict(self):
        status, body = self.request("POST", "/api/agents", {
            "agent_id": "pickle-3", "display_name": "Pickle-3", "is_connected": True,
            "connection_type": "Sheets + 30분 자동 점검",
        })
        self.assertEqual(status, 201)
        self.assertEqual(body["agent"]["dispatch_mode"], "AUTO")

        status, body = self.request("POST", "/api/agents", {"agent_id": "pickle-3", "display_name": "중복"})
        self.assertEqual(status, 409)
        status, body = self.request("POST", "/api/agents", {"agent_id": "pkl-two", "display_name": "피클 2"})
        self.assertEqual(status, 409)
        status, body = self.request("POST", "/api/agents", {"agent_id": "Bad Id!", "display_name": "x"})
        self.assertEqual(status, 400)

    def test_refresh_endpoint_and_unknown_routes(self):
        status, body = self.request("POST", "/api/refresh")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        status, body = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)
        status, body = self.request("POST", "/api/nope", {})
        self.assertEqual(status, 404)


class TokenAuthTests(ServerTestCase):
    api_token = "test-token-value"

    def test_token_required_for_all_api_routes(self):
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 401)
        status, body = self.request("GET", "/", headers={"Authorization": "Bearer test-token-value"})
        self.assertEqual(status, 200)

        status, body = self.request("GET", "/api/state", headers={"Authorization": "Bearer test-token-value"})
        self.assertEqual(status, 200)
        status, body = self.request("GET", "/api/state", headers={"X-API-Token": "test-token-value"})
        self.assertEqual(status, 200)
        status, body = self.request("GET", "/api/state", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(status, 401)


class BindingSafetyTests(LabTestCase):
    def test_non_loopback_without_token_refuses_to_bind(self):
        config = self.make_config(host="0.0.0.0", port=0, api_token=None)
        with self.assertRaises(ConfigError):
            create_server(config, self.store, start_poller=False)

    def test_non_loopback_with_token_is_allowed(self):
        config = self.make_config(host="0.0.0.0", port=0, api_token="some-token")
        server = create_server(config, self.store, start_poller=False)
        try:
            self.assertEqual(server.server_address[0], "0.0.0.0")
        finally:
            shutdown_server(server)

    def test_default_config_is_loopback(self):
        self.assertEqual(self.make_config().host, "127.0.0.1")
        self.assertTrue(self.make_config().is_loopback())


if __name__ == "__main__":
    unittest.main()
