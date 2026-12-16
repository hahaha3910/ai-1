"""GPT-DEV-035: Apps Script /exec 호환 회귀 테스트.

실제 Windows `--once` 가 HTTP 401 로 실패한 원인(작업자 body 모드가
`<queue_url>/tasks` = `/exec/tasks` 로 요청했고, Apps Script 는 배포 주소
`/exec` 만 서비스하며 확장 경로는 액세스 계층에서 401/HTML 로 끝난다)을
격리된 loopback HTTP 서버로 재현하고, 수정된 `/exec` 단일 엔드포인트 +
`action` 방식과 기존 로컬 큐(경로 방식) 호환이 함께 동작하는지 검증한다.

모든 테스트는 127.0.0.1 의 임시 HTTP 서버만 사용한다(원격 호출 없음).
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from worker.guard import ResourceSnapshot
from worker.local_worker import LocalWorker, WorkerConfig, load_config, read_status
from worker.queue import (
    HttpQueueTransport,
    InMemoryQueueTransport,
    QueueAuthError,
    QueueError,
    detect_api_style,
)

VALID_TOKEN = "tok-exec-valid-0001"
TASKS = [
    {
        "task_id": "T-100",
        "task_type": "status_check",
        "payload": {},
        "dedup_key": "task-t-100",
        "lease_id": "wl_test_0001",
        "fencing_token": 7,
        "attempt": 1,
    }
]


class Probe:
    def __init__(self, free_gb: float = 125.0, ram: float = 70.0) -> None:
        self.free_gb = free_gb
        self.ram = ram

    def snapshot(self) -> ResourceSnapshot:
        return ResourceSnapshot(
            disk_free_gb=self.free_gb,
            disk_total_gb=932.0,
            ram_used_percent=self.ram,
            gpu_available=True,
            gpu_name="RTX 3050",
            captured_at=0.0,
        )


class _Handler(BaseHTTPRequestHandler):
    """Apps Script 와 로컬 큐 서버의 응답 모양을 흉내내는 최소 서버."""

    protocol_version = "HTTP/1.1"
    seen: list[dict] = []

    def log_message(self, *args):  # keep test output clean
        return

    # -- helpers -------------------------------------------------------
    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {"__raw__": raw.decode("utf-8", "replace")}
        return data if isinstance(data, dict) else {"__list__": data}

    def _record(self, body) -> None:
        type(self).seen.append(
            {
                "method": self.command,
                "path": self.path.split("?", 1)[0],
                "query": self.path.split("?", 1)[1] if "?" in self.path else "",
                "body": body,
                "auth": self.headers.get("Authorization"),
                "content_type": self.headers.get("Content-Type"),
            }
        )

    def _json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _html(self, text: str, status: int) -> None:
        raw = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, status: int, location: str) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- routes --------------------------------------------------------
    def do_GET(self):  # noqa: N802 - stdlib naming
        path = self.path.split("?", 1)[0]
        self._record(None)
        if path == "/echo":
            # Google 의 302 이후 홉(script.googleusercontent.com/echo) 흉내
            return self._json({"ok": True, "stop": False, "tasks": TASKS})
        if path == "/api/tasks":
            if (self.headers.get("Authorization") or "") != "Bearer " + VALID_TOKEN:
                return self._json({"ok": False, "code": "TOKEN_MISSING", "message": "no token"}, 401)
            return self._json({"ok": True, "stop": False, "tasks": TASKS})
        return self._json({"ok": False, "code": "NOT_FOUND", "message": "없는 경로"}, 404)

    def do_POST(self):  # noqa: N802 - stdlib naming
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        self._record(body)

        if path == "/exec":
            return self._apps_script(body)
        if path == "/exec/tasks":
            # 실제 사용자 PC 가 받은 응답: 확장 경로에서 액세스 계층이 401 HTML
            return self._html("<html><body>Unauthorized</body></html>", 401)
        if path == "/r302/exec":
            return self._redirect(302, "/echo?key=one-time")
        if path == "/r307/exec":
            return self._redirect(307, "/exec")
        if path == "/html/exec":
            return self._html("<html><body>Sign in - Google Accounts</body></html>", 200)
        if path == "/unknown/exec":
            return self._json({"ok": False, "code": "UNKNOWN_ACTION", "message": "알 수 없는 action 입니다."})
        if path == "/api/tasks":
            if body.get("worker_token") != VALID_TOKEN:
                return self._json({"ok": False, "code": "TOKEN_MISSING", "message": "no token"}, 401)
            return self._json({"ok": True, "stop": False, "tasks": TASKS})
        if path in ("/api/heartbeat", "/api/results"):
            return self._json({"ok": True})
        return self._json({"ok": False, "code": "NOT_FOUND", "message": "없는 경로"}, 404)

    def _apps_script(self, body: dict) -> None:
        if body.get("worker_token") != VALID_TOKEN:
            return self._json({"ok": False, "code": "WORKER_TOKEN_INVALID", "message": "등록되지 않은 작업자 토큰입니다."})
        action = str(body.get("action") or "").lower()
        if action == "tasks":
            return self._json({"ok": True, "stop": False, "tasks": TASKS, "server_time": "2026-12-16 18:00"})
        if action == "heartbeat":
            if not body.get("lease_id") and not body.get("task_id"):
                return self._json({"ok": False, "code": "MISSING_FIELD", "message": "lease_id 또는 task_id 가 필요합니다."})
            return self._json({"ok": True, "stop": False})
        if action == "results":
            return self._json({"ok": True, "status": "OK", "task_id": body.get("task_id")})
        if action == "stopped":
            return self._json({"ok": True, "stop": True, "tasks": [], "leases": []})
        return self._json({"ok": False, "code": "UNKNOWN_ACTION", "message": f"알 수 없는 action: {action}"})


class ExecServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _Handler.seen = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        _Handler.seen = []

    @property
    def seen(self) -> list[dict]:
        return _Handler.seen

    # -- 1. /exec 자동 인식 + action 방식 --------------------------------
    def test_exec_url_is_detected_and_uses_single_endpoint_with_action(self):
        transport = HttpQueueTransport(f"{self.base}/exec", VALID_TOKEN, auth_mode="body")
        self.assertEqual(transport.api_style, "exec")
        tasks = transport.poll("win-pc-01", limit=1)
        self.assertEqual(tasks[0]["task_id"], "T-100")

        first = self.seen[0]
        self.assertEqual(first["method"], "POST")
        self.assertEqual(first["path"], "/exec")  # /exec/tasks 가 아니다
        self.assertEqual(first["body"]["action"], "tasks")
        self.assertEqual(first["body"]["worker_token"], VALID_TOKEN)
        self.assertEqual(first["body"]["worker_id"], "win-pc-01")
        self.assertEqual(first["body"]["limit"], 1)
        self.assertIsNone(first["auth"], "Apps Script 모드에서는 Authorization 헤더를 보내지 않는다")
        self.assertNotIn(VALID_TOKEN, first["query"])

    def test_exec_heartbeat_and_results_use_their_own_actions(self):
        transport = HttpQueueTransport(f"{self.base}/exec", VALID_TOKEN, auth_mode="body")
        transport.heartbeat("win-pc-01", {"status": "IDLE", "lease_id": "lease-1", "task_id": "T-100"})
        transport.submit("win-pc-01", {"task_id": "T-100", "attempt": 2, "status": "OK"})
        self.assertEqual([item["body"]["action"] for item in self.seen], ["heartbeat", "results"])
        self.assertEqual({item["path"] for item in self.seen}, {"/exec"})
        self.assertEqual(self.seen[1]["body"]["attempt"], 2)
        self.assertEqual(self.seen[1]["body"]["worker_token"], VALID_TOKEN)

    def test_dev_url_is_detected_too(self):
        self.assertEqual(detect_api_style("https://script.google.com/macros/s/EXAMPLE/dev"), "exec")
        self.assertEqual(detect_api_style("https://script.google.com/macros/s/EXAMPLE/exec"), "exec")
        self.assertEqual(detect_api_style("https://script.google.com/macros/s/EXAMPLE/exec/"), "exec")
        self.assertEqual(detect_api_style("http://127.0.0.1:8787"), "routes")
        self.assertEqual(detect_api_style("https://queue.example/api"), "routes")

    # -- 2. 기존 원인 재현: /exec/tasks 는 401 ---------------------------
    def test_suffix_path_on_apps_script_is_reported_as_auth_failure(self):
        """수정 전 동작(경로 방식)을 그대로 쓰면 HTTP 401 이 난다 — 그 사실을 명시적 오류로 남긴다."""
        transport = HttpQueueTransport(f"{self.base}/exec", VALID_TOKEN, auth_mode="body", api_style="routes")
        with self.assertRaises(QueueAuthError) as ctx:
            transport.poll("win-pc-01", limit=1)
        message = str(ctx.exception)
        self.assertIn("401", message)
        self.assertIn("/exec", message)
        self.assertIn("api_style", message)
        self.assertEqual(self.seen[0]["path"], "/exec/tasks")

    # -- 3. 리다이렉트 ---------------------------------------------------
    def test_302_redirect_is_followed_with_get(self):
        transport = HttpQueueTransport(f"{self.base}/r302/exec", VALID_TOKEN, auth_mode="body")
        tasks = transport.poll("win-pc-01", limit=1)
        self.assertEqual(tasks[0]["task_id"], "T-100")
        self.assertTrue(transport.redirected)
        self.assertEqual([item["method"] for item in self.seen], ["POST", "GET"])
        self.assertEqual(self.seen[0]["body"]["action"], "tasks")
        self.assertEqual(self.seen[1]["path"], "/echo")
        # 마지막 홉의 호스트만 기억하고 쿼리(일회용 키)는 남기지 않는다
        self.assertEqual(transport.final_host, "127.0.0.1")

    def test_307_redirect_resends_post_body(self):
        transport = HttpQueueTransport(f"{self.base}/r307/exec", VALID_TOKEN, auth_mode="body")
        tasks = transport.poll("win-pc-01", limit=1)
        self.assertEqual(tasks[0]["task_id"], "T-100")
        self.assertEqual([item["method"] for item in self.seen], ["POST", "POST"])
        self.assertEqual(self.seen[1]["path"], "/exec")
        self.assertEqual(self.seen[1]["body"]["action"], "tasks")
        self.assertEqual(self.seen[1]["body"]["worker_token"], VALID_TOKEN)

    # -- 4. 응답 검증(ok/stop/code, 비JSON) ------------------------------
    def test_html_response_raises_clear_error_without_leaking_body(self):
        transport = HttpQueueTransport(f"{self.base}/html/exec", VALID_TOKEN, auth_mode="body")
        with self.assertRaises(QueueError) as ctx:
            transport.poll("win-pc-01", limit=1)
        message = str(ctx.exception)
        self.assertIn("text/html", message)
        self.assertIn("api_style=exec", message)
        self.assertNotIn("Sign in", message)
        self.assertEqual(ctx.exception.code, "NOT_JSON")

    def test_ok_false_carries_server_code(self):
        transport = HttpQueueTransport(f"{self.base}/unknown/exec", VALID_TOKEN, auth_mode="body")
        with self.assertRaises(QueueError) as ctx:
            transport.poll("win-pc-01", limit=1)
        self.assertEqual(ctx.exception.code, "UNKNOWN_ACTION")
        self.assertIn("UNKNOWN_ACTION", str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, QueueAuthError)

    def test_wrong_token_is_rejected_with_code(self):
        transport = HttpQueueTransport(f"{self.base}/exec", "tok-wrong-value", auth_mode="body")
        with self.assertRaises(QueueAuthError) as ctx:
            transport.poll("win-pc-01", limit=1)
        self.assertEqual(getattr(ctx.exception, "code", ""), "WORKER_TOKEN_INVALID")

    def test_stop_true_sets_stop_signal(self):
        transport = HttpQueueTransport(f"{self.base}/exec", VALID_TOKEN, auth_mode="body")
        self.assertFalse(transport.stop_signal)
        response = transport.call_action("stopped")
        self.assertTrue(response["stop"])
        self.assertTrue(transport.stop_signal)
        with self.assertRaises(ValueError):
            HttpQueueTransport(f"{self.base}/api", VALID_TOKEN).call_action("stopped")

    # -- 5. 기존 로컬 큐 호환 유지 ---------------------------------------
    def test_routes_style_body_and_header_modes_still_work(self):
        body_transport = HttpQueueTransport(f"{self.base}/api", VALID_TOKEN, auth_mode="body")
        self.assertEqual(body_transport.api_style, "routes")
        self.assertEqual(body_transport.poll("win-pc-01", limit=1)[0]["task_id"], "T-100")
        self.assertEqual(self.seen[0]["method"], "POST")
        self.assertEqual(self.seen[0]["path"], "/api/tasks")
        self.assertEqual(self.seen[0]["body"]["worker_token"], VALID_TOKEN)
        self.assertIsNone(self.seen[0]["auth"])

        _Handler.seen = []
        header_transport = HttpQueueTransport(f"{self.base}/api", VALID_TOKEN)
        self.assertEqual(header_transport.poll("win-pc-01", limit=1)[0]["task_id"], "T-100")
        self.assertEqual(self.seen[0]["method"], "GET")
        self.assertEqual(self.seen[0]["path"], "/api/tasks")
        self.assertEqual(self.seen[0]["auth"], "Bearer " + VALID_TOKEN)
        self.assertIsNone(self.seen[0]["body"])

    def test_worker_end_to_end_in_exec_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = WorkerConfig(
                worker_id="win-pc-01",
                agent_id="pickle-1",
                work_dir=tmp,
                queue_url=f"{self.base}/exec",
                auth_mode="body",
                poll_interval_seconds=30.0,
            )
            transport = HttpQueueTransport(config.queue_url, VALID_TOKEN, auth_mode="body")
            worker = LocalWorker(config, transport, probe=Probe())
            outcome = worker.poll_once()
            self.assertTrue(outcome["ok"])
            self.assertEqual(outcome["results"][0]["result"]["status"], "OK")

            paths = {item["path"] for item in self.seen}
            self.assertEqual(paths, {"/exec"})
            actions = [item["body"].get("action") for item in self.seen]
            self.assertIn("tasks", actions)
            self.assertIn("heartbeat", actions)
            self.assertIn("results", actions)
            poll_body = [item["body"] for item in self.seen if item["body"].get("action") == "tasks"][0]
            self.assertEqual(poll_body["agent_id"], "pickle-1")  # 브리지는 agent_id 필수
            heartbeat_body = [item["body"] for item in self.seen if item["body"].get("action") == "heartbeat"][0]
            # v0.6.4: heartbeat 에도 신원·lease·fencing_token 을 일관되게 보낸다
            self.assertEqual(heartbeat_body["worker_id"], "win-pc-01")
            self.assertEqual(heartbeat_body["agent_id"], "pickle-1")
            self.assertEqual(heartbeat_body["lease_id"], "wl_test_0001")
            self.assertEqual(heartbeat_body["fencing_token"], 7)
            result_body = [item["body"] for item in self.seen if item["body"].get("action") == "results"][0]
            self.assertEqual(result_body["task_id"], "T-100")
            self.assertEqual(result_body["worker_token"], VALID_TOKEN)
            # 브리지가 발급한 lease/fencing 을 결과에 그대로 돌려준다
            self.assertEqual(result_body["lease_id"], "wl_test_0001")
            self.assertEqual(result_body["fencing_token"], 7)
            self.assertEqual(result_body["agent_id"], "pickle-1")
            self.assertEqual(result_body["dedup_key"], "task-t-100")

            log_text = (Path(tmp) / "logs" / "worker.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("heartbeat_failed", log_text)
            self.assertNotIn("heartbeat_unsupported", log_text)
            self.assertNotIn(VALID_TOKEN, log_text)


class ServerStopCase(unittest.TestCase):
    def test_server_stop_flag_stops_the_worker_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = InMemoryQueueTransport()
            transport.server_stop = True
            config = WorkerConfig(worker_id="win-pc-01", work_dir=tmp, poll_interval_seconds=30.0)
            worker = LocalWorker(config, transport, probe=Probe())
            outcome = worker.poll_once()
            self.assertTrue(outcome["stopped"])
            self.assertTrue(outcome.get("server_stop"))
            self.assertEqual(outcome["results"], [])
            self.assertTrue((Path(tmp) / "STOP").exists())


class ApiStyleConfigTests(unittest.TestCase):
    def test_config_validation_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(WorkerConfig(work_dir=tmp).api_style, "auto")
            self.assertEqual(WorkerConfig(work_dir=tmp, api_style="EXEC").api_style, "exec")
            with self.assertRaises(ValueError):
                WorkerConfig(work_dir=tmp, api_style="path")

            config_path = Path(tmp) / "config.json"
            config_path.write_text(
                json.dumps({"worker_id": "win-pc-01", "queue_url": "https://example.invalid/exec", "auth_mode": "body"}),
                encoding="utf-8",
            )
            config = load_config(config_path, environ={})
            self.assertEqual(config.api_style, "auto")
            self.assertEqual(read_status(config)["api_style_resolved"], "exec")
            overridden = load_config(config_path, environ={"AI_LAB_WORKER_API_STYLE": "routes"})
            self.assertEqual(overridden.api_style, "routes")

    def test_example_config_includes_api_style(self):
        example = Path(__file__).resolve().parents[1] / "worker" / "config.example.json"
        data = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual(data.get("api_style"), "auto")


if __name__ == "__main__":
    unittest.main()
