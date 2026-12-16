import json
import threading
import unittest
import urllib.error
import urllib.request

from lab.server import create_server, shutdown_server
from tests.support import LabTestCase


class V05ServerTests(LabTestCase):
    def setUp(self):
        super().setUp()
        self.config = self.make_config(api_token=None)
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

    def request(self, method, path, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_gated_task_returns_202_then_201_after_approval(self):
        payload = {
            "from_ai": "pickle-1", "to_ai": "pickle-2", "research_id": "R-HTTP-GATE",
            "task_type": "RESEARCH", "instruction": "PC에 프로그램을 설치하라",
            "priority": "HIGH", "dedup_key": "http-gate-1",
        }
        status, body = self.request("POST", "/api/tasks", payload)
        self.assertEqual(status, 202)
        self.assertEqual(body["status"], "PENDING_APPROVAL")
        approval_id = body["approval"]["id"]

        status, body = self.request("POST", f"/api/approvals/{approval_id}/decision",
                                    {"decision": "APPROVED", "note": "ok"})
        self.assertEqual(status, 200)
        status, body = self.request("POST", "/api/tasks", dict(payload, approved_item_id=approval_id))
        self.assertEqual(status, 201)
        self.assertEqual(body["status"], "CREATED")
        self.assertTrue(body["approved_override"])
        status, body = self.request("POST", "/api/tasks", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "DUPLICATE")

    def test_checkpoint_endpoints(self):
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        status, body = self.request("POST", "/api/checkpoints", {"label": "http-cp"})
        self.assertEqual(status, 201)
        checkpoint_id = body["checkpoint"]["id"]
        status, body = self.request("GET", "/api/checkpoints")
        self.assertEqual(status, 200)
        self.assertEqual(body["checkpoints"][0]["id"], checkpoint_id)
        status, body = self.request("POST", f"/api/checkpoints/{checkpoint_id}/restore")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "RESTORED")


if __name__ == "__main__":
    unittest.main()
