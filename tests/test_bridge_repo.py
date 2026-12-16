"""Static checks for the public-safe Apps Script bridge copy (bridge/Code.gs, v1.3.0).

The runnable Apps Script mock tests live outside this repository (they need the real
spreadsheet id for the fake sheet). These checks make sure the repository copy stays
free of secrets and keeps the v1.3 POST-body-only auth rules (GPT-DEV-034).
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE = REPO_ROOT / "bridge"
CODE = BRIDGE / "Code.gs"
README = BRIDGE / "README.md"

WORKER_ROUTE_SCOPES = {
    "tasks": "worker:poll",
    "lease": "worker:poll",
    "heartbeat": "worker:poll",
    "checkpoint": "worker:poll",
    "results": "worker:report",
    "complete": "worker:report",
    "handoff": "worker:report",
    "handoff/accept": "worker:poll",
    "handoff/cancel": "worker:report",
}


class BridgeRepoSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.code = CODE.read_text(encoding="utf-8")
        cls.readme = README.read_text(encoding="utf-8")

    def test_bridge_files_exist(self):
        self.assertTrue(CODE.is_file())
        self.assertTrue(README.is_file())
        self.assertGreater(len(self.code), 50_000, "bridge/Code.gs must be the full web app")

    def test_no_hardcoded_spreadsheet_id(self):
        self.assertNotRegex(self.code, r"\b1[A-Za-z0-9_-]{25,}\b")
        self.assertNotIn("SPREADSHEET_ID: '1", self.code)
        self.assertIn("SPREADSHEET_ID: ''", self.code)
        self.assertIn("getProperty(CONFIG.PROPS.SPREADSHEET_ID)", self.code)

    def test_do_get_returns_only_public_status(self):
        self.assertIn("function publicStatus_()", self.code)
        self.assertIn("service: 'ai-lab-worker-bridge'", self.code)
        self.assertIn("note: 'use POST body'", self.code)
        do_get = re.search(r"function doGet\(e\) \{(.*?)\n\}", self.code, re.S)
        self.assertIsNotNone(do_get)
        body = do_get.group(1)
        self.assertIn("publicStatus_()", body)
        self.assertNotIn("authenticate", body)
        self.assertNotIn("query", body)
        # GET 경로는 어떤 인증도 하지 않고 비비밀 상태만 반환한다
        self.assertIn("if (method !== 'POST')", self.code)

    def test_worker_routes_are_post_body_only(self):
        self.assertNotIn("allow_get", self.code)
        route_block = re.search(r"const WORKER_ROUTES = \{(.*?)\n\};", self.code, re.S)
        self.assertIsNotNone(route_block)
        found = dict(re.findall(r"'([a-z/]+)': \{ action: '[a-z_]+', scope: '([a-z:]+)' \}", route_block.group(1)))
        self.assertEqual(found, WORKER_ROUTE_SCOPES)
        self.assertIn("WORKER_TOKEN_IN_QUERY", self.code)
        self.assertIn("has_(query, 'worker_token')", self.code)
        # 쿼리 토큰을 인증에 쓰는 코드가 남아 있으면 안 된다
        self.assertNotIn('query.get("worker_token")', self.code)
        self.assertNotIn("params.worker_token || params.token", self.code)

    def test_worker_handlers_validate_expiry_scope_and_worker_binding(self):
        auth = re.search(r"function authenticateWorker_\(params, requiredScope\) \{(.*?)\n\}", self.code, re.S)
        self.assertIsNotNone(auth)
        block = auth.group(1)
        self.assertIn("str_(params && params.worker_token)", block)
        self.assertIn("WORKER_TOKEN_REQUIRED", block)
        self.assertIn("WORKER_TOKEN_EXPIRED", block)
        self.assertIn("WORKER_SCOPE_DENIED", block)
        self.assertIn("WORKER_ID_MISMATCH", block)
        self.assertIn("expires_at", block)

    def test_readme_documents_required_properties_and_approval(self):
        for key in ("LAB_SPREADSHEET_ID", "LAB_API_KEY", "LAB_WORKER_TOKENS"):
            self.assertIn(key, self.readme)
        self.assertIn("사용자 승인", self.readme)
        self.assertIn("auth_mode", self.readme)
        self.assertIn("POST", self.readme)
        # README 에도 시트 ID·실제 배포 URL 이 없어야 한다
        self.assertNotRegex(self.readme, r"\b1[A-Za-z0-9_-]{25,}\b")
        self.assertNotIn("script.google.com/macros/s/", self.readme)


if __name__ == "__main__":
    unittest.main()
