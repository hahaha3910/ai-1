"""Static checks for the public-safe Apps Script bridge copy (bridge/Code.gs, v1.4.0).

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
        # v1.4.0 (GPT-DEV-037): worker_id·agent_id 필수 바인딩, agent_id 불일치 거부
        self.assertIn("TOKEN_BINDING_MISSING", block)
        self.assertIn("WORKER_AGENT_MISMATCH", block)
        self.assertIn("tokenAgent", block)
        self.assertIn("requestedAgent", block)

    def test_worker_handlers_require_lease_fencing_and_target_filter(self):
        # v1.4.0: lease_id·fencing_token 필수 검증과 선택 target_worker_id 필터가 저장소 사본에도 있다
        self.assertIn("LEASE_REQUIRED", self.code)
        self.assertIn("WORKER_FENCING_MISMATCH", self.code)
        self.assertIn("REQUIRE_FENCING: true", self.code)
        self.assertIn("'target_worker_id'", self.code)
        self.assertIn("cTarget", self.code)
        self.assertIn("workerFindDone_", self.code)
        self.assertIn("TOKEN_BINDING_MISSING", self.code)

    def test_readme_documents_required_properties_and_approval(self):
        for key in ("LAB_SPREADSHEET_ID", "LAB_API_KEY", "LAB_WORKER_TOKENS"):
            self.assertIn(key, self.readme)
        self.assertIn("사용자 승인", self.readme)
        self.assertIn("auth_mode", self.readme)
        self.assertIn("POST", self.readme)
        # v1.4.0 문서: 필수 바인딩 플래그와 마이그레이션 문서 참조
        self.assertIn("--worker-id", self.readme)
        self.assertIn("--agent-id", self.readme)
        self.assertIn("SECURITY_HARDENING_037.md", self.readme)
        self.assertIn("TOKEN_BINDING_MISSING", self.readme)
        # README 에도 시트 ID·실제 배포 URL 이 없어야 한다
        self.assertNotRegex(self.readme, r"\b1[A-Za-z0-9_-]{25,}\b")
        self.assertNotIn("script.google.com/macros/s/", self.readme)

    # ---- v1.4.2 (CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001 P2 4건) -------------
    def test_version_is_142(self):
        self.assertIn("VERSION: '1.4.2'", self.code)
        self.assertIn("Code.gs)  v1.4.2", self.code)
        self.assertIn("v1.4.2", self.readme)
        self.assertIn("SECURITY_HARDENING_038.md", self.readme)
        self.assertIn("BRIDGE_P2_HARDENING_1221.md", self.readme)
        # v1.4.1 가드레일은 그대로 유지
        self.assertIn("v1.4.1", self.code)

    def test_stop_is_fail_closed(self):
        stop_fn = re.search(r"function workerStopActive_\(\) \{(.*?)\n\}", self.code, re.S)
        self.assertIsNotNone(stop_fn)
        block = stop_fn.group(1)
        self.assertIn("!== 'FALSE'", block)
        self.assertIn("fail-closed", block)
        # v1.4.0 의 이전(정확히 TRUE 만 정지) 동작이 남아 있으면 안 된다
        self.assertNotIn("=== 'TRUE'", block)

    def test_worker_enqueue_and_task_update_guards(self):
        self.assertIn("WORKER_ENQUEUE_FORBIDDEN", self.code)
        self.assertIn("ENQUEUE_API_KEY", self.code)
        self.assertIn("CALLER_IDENTITY_REQUIRED", self.code)
        self.assertIn("TASK_CORE_FIELD_IMMUTABLE", self.code)
        # 워커 실행 task_type 만 제한하고 일반 R&D TASK 는 그대로 둔다
        guard = re.search(r"CONFIG\.WORKER\.ALLOWED_TASKS\.indexOf\(low_\(row\.task_type\)\) >= 0\) \{(.*?)\n    \}", self.code, re.S)
        self.assertIsNotNone(guard)
        self.assertIn("WORKER_ENQUEUE_FORBIDDEN", guard.group(1))

    def test_handoff_and_completion_integrity_guards(self):
        for code_name in (
            "WORKER_STOPPED", "WORKER_TASK_TERMINAL", "WORKER_ACTIVE_LEASE_EXISTS",
            "WORKER_HANDOFF_EXPIRED", "WORKER_ATTEMPT_EXCEEDED", "WORKER_HANDOFF_FORBIDDEN",
            "STATUS_REQUIRED", "INVALID_STATUS", "LEASE_TASK_MISMATCH", "DEDUP_KEY_MISMATCH",
            "DUPLICATE_NOT_TERMINAL",
        ):
            self.assertIn(code_name, self.code, code_name)
        self.assertIn("HANDOFF_TTL_SECONDS", self.code)
        self.assertIn("RESULT_STATUSES", self.code)
        # accept 는 STOP 이면 즉시 거부한다
        accept = re.search(r"function workerHandoffAccept_\(params, auth\) \{(.*?)\n\}", self.code, re.S)
        self.assertIsNotNone(accept)
        self.assertIn("workerStopActive_()", accept.group(1))
        self.assertIn("WORKER_STOPPED", accept.group(1))


if __name__ == "__main__":
    unittest.main()
