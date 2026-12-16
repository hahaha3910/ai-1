"""Tests for the authenticated worker queue server (GPT-DEV-032).

Isolated: a real loopback server on port 0, a fake clock, temporary state
folders and tokens generated at runtime. No network, no user account, no
secret is written anywhere.
"""
from __future__ import annotations

import json
import secrets
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lab.queue_server import (
    MAX_LEASE_SECONDS,
    QueueError,
    QueueStore,
    TokenRegistry,
    create_server,
    load_token_registry,
    sha256_hex,
)

SCOPE_POLL = "worker:poll"
SCOPE_REPORT = "worker:report"


def _raw_token() -> str:
    return "wt-" + secrets.token_urlsafe(32)


def _entry(raw: str, *, ttl: float = 3600.0, scopes=(SCOPE_POLL, SCOPE_REPORT),
           worker_id: str = "win-pc-01", agent_id: str = "pickle-1", revoked: bool = False, token_id: str = "wt-test") -> dict:
    # v0.6.4 (GPT-DEV-037): worker_id·agent_id 바인딩은 필수 — 기본값은 win-pc-01/pickle-1
    entry = {
        "token_id": token_id,
        "sha256": sha256_hex(raw),
        "expires_at": time.time() + ttl,
        "scopes": list(scopes),
        "worker_id": worker_id,
        "agent_id": agent_id,
    }
    if revoked:
        entry["revoked"] = True
    return entry


def _unbound_entry(raw: str, *, token_id: str = "wt-unbound") -> dict:
    """바인딩이 없는 구버전 토큰 항목 (거부 검증용)."""
    return {
        "token_id": token_id,
        "sha256": sha256_hex(raw),
        "expires_at": time.time() + 3600,
        "scopes": [SCOPE_POLL, SCOPE_REPORT],
    }


def _task(task_id: str = "T-900", **kw) -> dict:
    task = {
        "task_id": task_id,
        "task_type": "safe_compute",
        "payload": {"op": "sum", "numbers": [1, 2, 3]},
        "dedup_key": "task-" + task_id.lower(),
    }
    task.update(kw)
    return task


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class QueueServerTestCase(unittest.TestCase):
    max_attempts = 2
    require_fencing = False

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.clock = FakeClock()
        self.poll_token = _raw_token()
        self.report_token = _raw_token()
        self.pc2_token = _raw_token()
        self.pc2_pickle2_token = _raw_token()
        self.pc96_token = _raw_token()
        self.kwargs = {}
        self.store = QueueStore(
            self.state_dir,
            clock=self.clock,
            lease_seconds=600.0,
            max_attempts=self.max_attempts,
            require_fencing=self.require_fencing,
            **self.kwargs,
        )
        registry = TokenRegistry.from_data(
            {
                "tokens": [
                    _entry(self.poll_token, scopes=(SCOPE_POLL,), token_id="wt-poll"),
                    _entry(self.report_token, scopes=(SCOPE_POLL, SCOPE_REPORT), token_id="wt-report"),
                    _entry(self.pc2_token, scopes=(SCOPE_POLL, SCOPE_REPORT), worker_id="win-pc-02",
                           agent_id="pickle-1", token_id="wt-pc2"),
                    _entry(self.pc2_pickle2_token, scopes=(SCOPE_POLL, SCOPE_REPORT), worker_id="win-pc-02",
                           agent_id="pickle-2", token_id="wt-pc2-p2"),
                    _entry(self.pc96_token, scopes=(SCOPE_POLL, SCOPE_REPORT), worker_id="win-pc-96",
                           agent_id="pickle-1", token_id="wt-pc96"),
                ]
            }
        )
        self.server = create_server(self.store, registry, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    # ------------------------------------------------------------------
    def call(self, method: str, path: str, body: dict | None = None, token: str | None = None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        if token is not None:
            request.add_header("Authorization", "Bearer " + token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                raw = response.read().decode("utf-8")
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, (json.loads(raw) if raw else {})

    def poll(self, worker: str = "win-pc-01", limit: int = 1, token: str | None = None):
        token = token or self.poll_token
        return self.call("GET", f"/tasks?worker_id={worker}&limit={limit}", token=token)

    def lease(self, worker: str = "win-pc-01", limit: int = 1, token: str | None = None):
        return self.call("POST", "/lease", {"worker_id": worker, "limit": limit}, token=token or self.poll_token)

    def complete(self, **body):
        body.setdefault("worker_id", "win-pc-01")
        body.setdefault("status", "OK")
        return self.call("POST", "/results", body, token=body.pop("_token", None) or self.report_token)


class HealthAndAuthTests(QueueServerTestCase):
    def test_health_needs_no_token(self):
        status, payload = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["service"], "ai-lab-queue")

    def test_status_requires_report_scope(self):
        status, payload = self.call("GET", "/status")
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_MISSING")
        status, payload = self.call("GET", "/status", token=self.poll_token)
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], "SCOPE_DENIED")
        status, payload = self.call("GET", "/status", token=self.report_token)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_missing_token_rejected(self):
        status, payload = self.call("GET", "/tasks?worker_id=win-pc-01&limit=1", token="")
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_MISSING")

    def test_unknown_token_rejected(self):
        status, payload = self.poll(token=_raw_token())
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_UNKNOWN")

    def test_short_token_rejected(self):
        status, payload = self.poll(token="abc")
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_INVALID")

    def test_expired_token_rejected(self):
        raw = _raw_token()
        registry = TokenRegistry.from_data({"tokens": [_entry(raw, ttl=-5)]})
        with self.assertRaises(Exception) as ctx:
            registry.verify(raw, SCOPE_POLL)
        self.assertEqual(getattr(ctx.exception, "code", ""), "TOKEN_EXPIRED")

    def test_revoked_token_rejected(self):
        raw = _raw_token()
        registry = TokenRegistry.from_data({"tokens": [_entry(raw, revoked=True)]})
        with self.assertRaises(Exception) as ctx:
            registry.verify(raw, SCOPE_POLL)
        self.assertEqual(getattr(ctx.exception, "code", ""), "TOKEN_REVOKED")

    def test_body_worker_token_accepted_on_post_only(self):
        """Apps Script 브리지처럼 헤더를 못 쓰는 클라이언트는 POST JSON 본문 worker_token 만 쓴다."""
        self.store.enqueue(_task())
        status, payload = self.call(
            "POST", "/results",
            {"worker_token": self.report_token, "worker_id": "win-pc-01", "task_id": "T-900", "attempt": 1},
        )
        self.assertEqual(payload["code"], "LEASE_REQUIRED")  # 인증은 통과, 필수 lease_id 누락 (v0.6.4)
        status, payload = self.call(
            "POST", "/tasks",
            {"worker_token": self.poll_token, "worker_id": "win-pc-01", "limit": 1},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["tasks"]), 1)
        self.assertEqual(payload["tasks"][0]["task_id"], "T-900")
        self.assertNotIn(self.poll_token, json.dumps(payload))

    def test_query_worker_token_rejected(self):
        """v1.3: URL 쿼리 worker_token 은 수용하지 않는다 (TOKEN_MISSING 401)."""
        self.store.enqueue(_task())
        status, payload = self.call(
            "GET", f"/tasks?worker_id=win-pc-01&limit=1&worker_token={self.poll_token}"
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_MISSING")
        # Bearer 헤더가 함께 있어도 쿼리 토큰이 섞이면 거부 (토큰을 URL 에 두지 않는다)
        status, payload = self.call(
            "GET", f"/tasks?worker_id=win-pc-01&limit=1&worker_token={self.poll_token}", token=self.poll_token
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["code"], "TOKEN_MISSING")
        # 아무 작업도 lease 되지 않았다
        self.assertEqual(self.store.status()["counts"].get("queued"), 1)
        self.assertEqual(self.store.status()["leases"], 0)

    def test_scope_denied_on_results(self):
        self.store.enqueue(_task())
        self.poll()
        status, payload = self.complete(task_id="T-900", attempt=1, _token=self.poll_token)
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], "SCOPE_DENIED")

    def test_worker_id_binding(self):
        raw = _raw_token()
        registry = TokenRegistry.from_data({"tokens": [_entry(raw, worker_id="win-pc-01")]})
        with self.assertRaises(Exception) as ctx:
            registry.verify(raw, SCOPE_POLL, worker_id="other-pc")
        self.assertEqual(getattr(ctx.exception, "code", ""), "WORKER_ID_MISMATCH")
        self.assertEqual(registry.verify(raw, SCOPE_POLL, worker_id="win-pc-01").worker_id, "win-pc-01")

    def test_token_never_in_errors_or_metadata(self):
        status, payload = self.poll()
        self.assertEqual(status, 200)
        self.assertNotIn(self.poll_token, json.dumps(payload))
        status, payload = self.call("GET", "/status", token=self.report_token)
        self.assertNotIn(self.poll_token, json.dumps(payload))
        self.assertNotIn("sha256", json.dumps(payload))


class RegistryTests(unittest.TestCase):
    def test_plaintext_token_entry_rejected(self):
        raw = _raw_token()
        with self.assertRaises(ValueError):
            load_token_registry({"tokens": [{"token_id": "wt-1", "token": raw, "expires_at": time.time() + 60}]})
        with self.assertRaises(ValueError):
            load_token_registry({"tokens": [{"token_id": "wt-1", "sha256": raw[:64], "expires_at": time.time() + 60}]})
        with self.assertRaises(ValueError):
            load_token_registry({"tokens": [_entry(_raw_token(), scopes=("admin:all",))]})
        with self.assertRaises(ValueError):
            load_token_registry({"tokens": [{"token_id": "wt-1", "sha256": sha256_hex("x")}]})

    def test_expiry_formats(self):
        from lab.queue_server import parse_expiry

        self.assertAlmostEqual(parse_expiry(1000), 1000.0)
        self.assertAlmostEqual(parse_expiry(1_700_000_000_000), 1_700_000_000.0)
        self.assertAlmostEqual(parse_expiry("2026-12-16 18:00"), parse_expiry("2026-12-16T18:00:00+09:00"))
        with self.assertRaises(ValueError):
            parse_expiry("")

    def test_only_hashes_are_kept(self):
        raw = _raw_token()
        registry = TokenRegistry.from_data({"tokens": [_entry(raw)]})
        public = json.dumps(registry.public())
        self.assertNotIn(raw, public)
        self.assertIn("wt-test", public)
        self.assertIn("win-pc-01", public)
        self.assertIn("pickle-1", public)


class EnqueueTests(QueueServerTestCase):
    def test_validation(self):
        with self.assertRaises(QueueError) as ctx:
            self.store.enqueue({"task_id": "T-1", "task_type": "safe_compute", "attempt": 0})
        self.assertEqual(ctx.exception.code, "BAD_REQUEST")
        with self.assertRaises(QueueError):
            self.store.enqueue({"task_id": "bad id", "task_type": "safe_compute"})
        with self.assertRaises(QueueError):
            self.store.enqueue({"task_id": "T-2", "task_type": "safe_compute", "payload": [1, 2]})

    def test_derived_dedup_and_idempotent_repeat(self):
        first = self.store.enqueue({"task_id": "T-3", "task_type": "safe_compute", "payload": {"op": "sum", "numbers": [1]}})
        self.assertEqual(first["status"], "QUEUED")
        self.assertTrue(first["task"]["dedup_key"].startswith("task-"))
        again = self.store.enqueue({"task_id": "T-3", "task_type": "safe_compute", "payload": {"op": "sum", "numbers": [1]}})
        self.assertTrue(again.get("duplicate"))

    def test_conflicting_task_id(self):
        self.store.enqueue(_task("T-4"))
        with self.assertRaises(QueueError) as ctx:
            self.store.enqueue(_task("T-4", dedup_key="other-key-123"))
        self.assertEqual(ctx.exception.code, "TASK_ID_EXISTS")


class LeaseTests(QueueServerTestCase):
    def test_poll_returns_lease_and_fencing(self):
        self.store.enqueue(_task())
        status, payload = self.poll()
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["tasks"]), 1)
        task = payload["tasks"][0]
        self.assertTrue(task["lease_id"].startswith("ls_"))
        self.assertEqual(task["fencing_token"], 1)
        self.assertEqual(task["attempt"], 1)
        self.assertEqual(payload["leases"], payload["tasks"])

    def test_lease_is_atomic_across_threads(self):
        self.store.enqueue(_task())
        results: list[int] = []
        lock = threading.Lock()

        def worker(index: int) -> None:
            status, payload = self.poll(worker="win-pc-01")
            with lock:
                results.append(len(payload.get("tasks", [])))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sum(results), 1, results)

    def test_limit_and_order(self):
        for index in range(3):
            self.store.enqueue(_task(f"T-10{index}"))
        status, payload = self.lease(limit=2)
        self.assertEqual([t["task_id"] for t in payload["leases"]], ["T-100", "T-101"])
        status, payload = self.lease(limit=99)
        self.assertEqual([t["task_id"] for t in payload["leases"]], ["T-102"])

    def test_invalid_worker_id(self):
        status, payload = self.call("GET", "/tasks?worker_id=BAD_ID&limit=1", token=self.poll_token)
        self.assertEqual(status, 400)
        self.assertEqual(payload["code"], "BAD_REQUEST")

    def test_agent_filter(self):
        self.store.enqueue(_task("T-200", agent_id="pickle-1"))
        self.store.enqueue(_task("T-201", agent_id="pickle-2"))
        status, payload = self.call(
            "POST", "/lease", {"worker_id": "win-pc-02", "agent_id": "pickle-2"}, token=self.pc2_pickle2_token
        )
        self.assertEqual([t["task_id"] for t in payload["leases"]], ["T-201"])
        # 토큰에 묶인 agent_id 와 다른 요청은 403 WORKER_AGENT_MISMATCH (v0.6.4)
        status, bad = self.call(
            "POST", "/lease", {"worker_id": "win-pc-02", "agent_id": "pickle-2"}, token=self.pc2_token
        )
        self.assertEqual(status, 403)
        self.assertEqual(bad["code"], "WORKER_AGENT_MISMATCH")
        # agent_id 생략 시 토큰 바인딩(pickle-1) 값이 사용된다
        self.store.enqueue(_task("T-202", agent_id="pickle-1"))
        status, implicit = self.call("POST", "/lease", {"worker_id": "win-pc-02", "limit": 5}, token=self.pc2_token)
        self.assertEqual(sorted(t["task_id"] for t in implicit["leases"]), ["T-200", "T-202"])

    def test_fencing_token_increases(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        first = payload["tasks"][0]
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=first["lease_id"],
                                     fencing_token=first["fencing_token"])
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")
        self.store.enqueue(_task("T-901"))
        _, payload = self.poll()
        self.assertEqual(payload["tasks"][0]["fencing_token"], 2)


class HeartbeatCheckpointTests(QueueServerTestCase):
    def test_heartbeat_extends_lease(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        self.clock.advance(500)
        status, beat = self.call("POST", "/heartbeat", {
            "worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": task["fencing_token"]
        }, token=self.poll_token)
        self.assertEqual(status, 200)
        self.assertFalse(beat["stop"])
        self.clock.advance(400)  # 900s after the lease but only 400s after the heartbeat
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=lease_id,
                                     fencing_token=task["fencing_token"])
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")

    def test_heartbeat_requires_lease_and_fencing(self):
        # v0.6.4: lease 없는 생존 신고는 409 LEASE_REQUIRED
        status, payload = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "status": "IDLE"}, token=self.poll_token)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "LEASE_REQUIRED")
        # lease 는 있어도 fencing_token 이 없으면 409 FENCING_MISMATCH
        self.store.enqueue(_task())
        _, polled = self.poll()
        lease_id = polled["tasks"][0]["lease_id"]
        status, payload = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.poll_token)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")

    def test_heartbeat_unknown_lease(self):
        status, payload = self.call("POST", "/heartbeat", {
            "worker_id": "win-pc-01", "lease_id": "ls_missing", "fencing_token": 1
        }, token=self.poll_token)
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "LEASE_NOT_FOUND")

    def test_checkpoint_seq_and_extend(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        fence = task["fencing_token"]
        status, first = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": fence,
             "checkpoint": {"progress": 40, "remaining": ["b"]}},
            token=self.poll_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(first["checkpoint_seq"], 1)
        status, second = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": fence,
             "checkpoint": {"progress": 70}},
            token=self.poll_token,
        )
        self.assertEqual(second["checkpoint_seq"], 2)
        view = self.store.task("T-900")["task"]
        self.assertEqual(view["checkpoint"]["data"]["progress"], 70)

    def test_checkpoint_rejects_oversized_payload(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        status, body = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": task["lease_id"], "fencing_token": task["fencing_token"],
             "checkpoint": {"blob": "x" * 20000}},
            token=self.poll_token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "BAD_REQUEST")


class ExpiryTests(QueueServerTestCase):
    def test_expired_lease_requeues_with_next_attempt(self):
        self.store.enqueue(_task())
        self.poll()
        self.clock.advance(601)
        status, payload = self.poll()
        self.assertEqual(payload["tasks"][0]["attempt"], 2)
        self.assertEqual(payload["tasks"][0]["fencing_token"], 2)

    def test_second_expiry_fails_terminally(self):
        self.store.enqueue(_task())
        self.poll()
        self.clock.advance(601)
        self.poll()
        self.clock.advance(601)
        status, payload = self.poll()
        self.assertEqual(payload["tasks"], [])
        self.assertEqual(self.store.task("T-900")["task"]["status"], "failed")

    def test_stale_holder_cannot_complete_after_expiry(self):
        self.store.enqueue(_task())
        _, first = self.poll()
        first_task = first["tasks"][0]
        self.clock.advance(601)
        _, second = self.poll(worker="win-pc-96", token=self.pc96_token)
        new_fencing = second["tasks"][0]["fencing_token"]
        self.assertGreater(new_fencing, first_task["fencing_token"])
        status, payload = self.complete(
            task_id="T-900", attempt=1, lease_id=first_task["lease_id"],
            fencing_token=first_task["fencing_token"],
        )
        self.assertIn(status, (404, 403, 409))
        self.assertIn(payload["code"], ("FENCING_MISMATCH", "LEASE_NOT_HELD", "LEASE_NOT_FOUND", "ATTEMPT_MISMATCH"))


class CompletionTests(QueueServerTestCase):
    def test_success_is_done_and_idempotent(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, first = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                     fencing_token=task["fencing_token"], result={"sha256": "00"})
        self.assertEqual(status, 200)
        self.assertEqual(first["status"], "DONE")
        # 같은 lease_id·fencing_token 재전송은 멱등 DUPLICATE (기존 결과 유지, 덮어쓰기 0)
        status, second = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                      fencing_token=task["fencing_token"], result={"sha256": "11"})
        self.assertEqual(status, 200)
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertEqual(second["previous"], {"sha256": "00"})
        self.assertEqual(self.store.task("T-900")["task"]["status"], "done")
        state = json.loads((self.state_dir / "queue_state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(state["completed"]), 1)
        self.assertEqual(state["tasks"]["T-900"]["last_result"]["result"], {"sha256": "00"})

    def test_other_worker_cannot_complete(self):
        self.store.enqueue(_task())
        _, polled = self.poll(worker="win-pc-01")
        task = polled["tasks"][0]
        status, payload = self.complete(
            worker_id="win-pc-02", task_id="T-900", attempt=1,
            lease_id=task["lease_id"], fencing_token=task["fencing_token"], _token=self.pc2_token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], "LEASE_NOT_HELD")

    def test_attempt_mismatch(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, payload = self.complete(task_id="T-900", attempt=4, lease_id=task["lease_id"],
                                        fencing_token=task["fencing_token"])
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "ATTEMPT_MISMATCH")

    def test_unknown_task(self):
        status, payload = self.complete(task_id="T-missing", attempt=1, lease_id="ls_missing", fencing_token=1)
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "TASK_NOT_FOUND")

    def test_progress_phase_keeps_lease(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        status, progress = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                         fencing_token=task["fencing_token"], status="RUNNING", phase="progress")
        self.assertEqual(status, 200)
        self.assertEqual(progress["status"], "PROGRESS")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")

    def test_seq_must_increase(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        status, _ = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                  fencing_token=task["fencing_token"], phase="progress", seq=5)
        self.assertEqual(status, 200)
        status, body = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                     fencing_token=task["fencing_token"], phase="progress", seq=3)
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "SEQ_OUT_OF_ORDER")

    def test_failure_retries_then_fails(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        first_task = polled["tasks"][0]
        status, first = self.complete(task_id="T-900", attempt=1, lease_id=first_task["lease_id"],
                                      fencing_token=first_task["fencing_token"], status="ERROR", error="boom", defer_seconds=30)
        self.assertEqual(status, 200)
        self.assertEqual(first["status"], "RETRY_QUEUED")
        self.assertEqual(first["attempt"], 2)
        status, payload = self.poll()
        self.assertEqual(payload["tasks"], [])  # deferred
        self.clock.advance(31)
        status, payload = self.poll()
        second_task = payload["tasks"][0]
        self.assertEqual(second_task["attempt"], 2)
        status, second = self.complete(task_id="T-900", attempt=2, lease_id=second_task["lease_id"],
                                       fencing_token=second_task["fencing_token"], status="DENIED")
        self.assertEqual(second["status"], "FAILED")
        self.assertEqual(second["task_status"], "failed")

    def test_release_flag_requeues_immediately(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, body = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                     fencing_token=task["fencing_token"], status="STOPPED", release=True, defer_seconds=120)
        self.assertEqual(status, 200)
        self.assertEqual(body["task_status"], "queued")
        status, payload = self.poll()
        self.assertEqual(len(payload["tasks"]), 1)

    def test_result_requires_lease_and_fencing(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, payload = self.complete(task_id="T-900", attempt=1, fencing_token=task["fencing_token"])
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "LEASE_REQUIRED")
        status, payload = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"])
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")
        status, payload = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=999)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")


class RequireFencingTests(QueueServerTestCase):
    require_fencing = True

    def test_result_without_fencing_rejected(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, payload = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"])
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")

    def test_result_with_fencing_accepted(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                     fencing_token=task["fencing_token"])
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")


class StopFlagTests(QueueServerTestCase):
    def test_stop_blocks_poll_but_allows_finishing(self):
        self.store.enqueue(_task())
        self.store.enqueue(_task("T-901"))
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        fence = task["fencing_token"]
        status, heartbeat = self.call("POST", "/heartbeat", {
            "worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": fence
        }, token=self.poll_token)
        self.assertFalse(heartbeat["stop"])
        self.store.set_stop(True, "test")
        status, blocked = self.poll()
        self.assertTrue(blocked["stop"])
        self.assertEqual(blocked["tasks"], [])
        status, heartbeat = self.call("POST", "/heartbeat", {
            "worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": fence
        }, token=self.poll_token)
        self.assertTrue(heartbeat["stop"])
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=lease_id, fencing_token=fence)
        self.assertEqual(done["status"], "DONE")
        self.store.set_stop(False)
        status, resumed = self.poll()
        self.assertEqual([t["task_id"] for t in resumed["tasks"]], ["T-901"])

    def test_stop_survives_restart(self):
        self.store.set_stop(True, "restart-test")
        reloaded = QueueStore(self.state_dir, clock=self.clock)
        self.assertTrue(reloaded.stop_requested())


class HandoffTests(QueueServerTestCase):
    def test_handoff_accept_transfers_fencing(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        status, handoff = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": task["fencing_token"],
             "to_worker_id": "win-pc-02",
             "reason": "pickle-1 quota", "checkpoint": {"progress": 55, "remaining": ["report"]}},
            token=self.report_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(handoff["task_status"], "handoff_pending")
        handoff_id = handoff["handoff_id"]
        # 같은 lease 로 인계 재전송은 멱등 DUPLICATE
        status, handoff_dup = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": task["fencing_token"],
             "to_worker_id": "win-pc-02"},
            token=self.report_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(handoff_dup["status"], "DUPLICATE")
        self.assertEqual(handoff_dup["handoff_id"], handoff_id)
        status, accepted = self.call(
            "POST", "/handoff/accept", {"worker_id": "win-pc-02", "handoff_id": handoff_id}, token=self.pc2_token
        )
        self.assertEqual(status, 200)
        self.assertEqual(accepted["status"], "ACCEPTED")
        self.assertGreater(accepted["fencing_token"], task["fencing_token"])
        status, done = self.complete(worker_id="win-pc-02", task_id="T-900", attempt=1,
                                     lease_id=accepted["lease_id"], fencing_token=accepted["fencing_token"],
                                     _token=self.pc2_token)
        self.assertEqual(done["status"], "DONE")

    def test_handoff_requires_lease_and_fencing(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, payload = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "task_id": "T-900", "fencing_token": task["fencing_token"]},
            token=self.report_token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "LEASE_REQUIRED")
        status, payload = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": task["lease_id"]},
            token=self.report_token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")
        status, payload = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": task["lease_id"], "fencing_token": 999},
            token=self.report_token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")

    def test_cancel_requeues_task(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        _, handoff = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": task["fencing_token"]},
            token=self.report_token
        )
        status, cancelled = self.call(
            "POST", "/handoff/cancel", {"worker_id": "win-pc-01", "handoff_id": handoff["handoff_id"]},
            token=self.report_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(cancelled["task_status"], "queued")
        status, payload = self.poll()
        self.assertEqual(len(payload["tasks"]), 1)

    def test_cancel_twice_conflicts(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        task = payload["tasks"][0]
        lease_id = task["lease_id"]
        _, handoff = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "fencing_token": task["fencing_token"]},
            token=self.report_token
        )
        self.call("POST", "/handoff/cancel", {"worker_id": "win-pc-01", "handoff_id": handoff["handoff_id"]},
                  token=self.report_token)
        status, payload = self.call(
            "POST", "/handoff/cancel", {"worker_id": "win-pc-01", "handoff_id": handoff["handoff_id"]},
            token=self.report_token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "HANDOFF_NOT_PENDING")

    def test_accept_unknown_handoff(self):
        status, payload = self.call(
            "POST", "/handoff/accept", {"worker_id": "win-pc-02", "handoff_id": "ho_missing"}, token=self.pc2_token
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "HANDOFF_NOT_FOUND")


class ClientIntegrationTests(unittest.TestCase):
    """The existing worker client (worker/local_worker.py) against this server."""

    def test_worker_client_polls_processes_and_reports(self):
        from worker.guard import ResourceSnapshot
        from worker.local_worker import LocalWorker, WorkerConfig
        from worker.queue import HttpQueueTransport

        class _Probe:
            def snapshot(self):
                return ResourceSnapshot(disk_free_gb=200.0, disk_total_gb=900.0,
                                        ram_used_percent=40.0, captured_at=time.time())

            def disk_usage(self):
                return (200.0, 900.0)

            def gpu_info(self):
                return (False, "")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        token = _raw_token()
        registry = TokenRegistry.from_data({
            "tokens": [_entry(token, worker_id="win-pc-01", agent_id="pickle-1")]
        })
        store = QueueStore(root / "queue", lease_seconds=600)
        server = create_server(store, registry, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            store.enqueue({"task_id": "T-E2E", "task_type": "status_check", "payload": {}})
            store.enqueue({"task_id": "T-CALC", "task_type": "safe_compute",
                           "payload": {"op": "mean", "numbers": [1, 2, 3, 4]}})
            config = WorkerConfig(
                worker_id="win-pc-01", agent_id="pickle-1", work_dir=str(root / "worker"),
                queue_url=f"http://127.0.0.1:{port}", poll_interval_seconds=1.0,
            )
            worker = LocalWorker(config, HttpQueueTransport(config.queue_url, token, timeout=5.0), probe=_Probe())
            first = worker.poll_once()
            self.assertTrue(first["ok"], first)
            self.assertEqual(store.task("T-E2E")["task"]["status"], "done")
            second = worker.poll_once()
            self.assertTrue(second["ok"], second)
            self.assertEqual(store.task("T-CALC")["task"]["status"], "done")
            self.assertEqual(store.status()["counts"].get("done"), 2)
            # 같은 작업을 다시 배포해도 중복 완료로 끝나고 상태는 그대로다
            self.assertEqual(store.status()["leases"], 0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class BodyAuthClientTests(QueueServerTestCase):
    def test_worker_client_with_body_auth(self):
        from worker.guard import ResourceSnapshot
        from worker.local_worker import LocalWorker, WorkerConfig
        from worker.queue import HttpQueueTransport

        class _Probe:
            def snapshot(self):
                return ResourceSnapshot(disk_free_gb=200.0, disk_total_gb=900.0, ram_used_percent=40.0, captured_at=time.time())

            def disk_usage(self):
                return (200.0, 900.0)

            def gpu_info(self):
                return (False, "")

        self.store.enqueue(_task())
        work = Path(self.tmp.name) / "worker-body"
        config = WorkerConfig(
            worker_id="win-pc-01", agent_id="pickle-1", work_dir=str(work),
            queue_url=f"http://127.0.0.1:{self.port}", poll_interval_seconds=1.0, auth_mode="body",
        )
        worker = LocalWorker(
            config,
            HttpQueueTransport(config.queue_url, self.report_token, timeout=5.0, auth_mode="body"),
            probe=_Probe(),
        )
        outcome = worker.poll_once()
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(self.store.task("T-900")["task"]["status"], "done")


class BodyAuthScopeBindingTests(unittest.TestCase):
    """v1.3 (GPT-DEV-034): 모든 작업자 경로에서 POST body 토큰 + scope + 만료 + worker_id 바인딩 검증."""

    ROUTES = {
        "/tasks": SCOPE_POLL,
        "/lease": SCOPE_POLL,
        "/heartbeat": SCOPE_POLL,
        "/checkpoint": SCOPE_POLL,
        "/results": SCOPE_REPORT,
        "/handoff": SCOPE_REPORT,
        "/handoff/accept": SCOPE_POLL,
        "/handoff/cancel": SCOPE_REPORT,
    }

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.clock = FakeClock()
        self.store = QueueStore(self.state_dir, clock=self.clock)
        self.poll_only = _raw_token()
        self.report_only = _raw_token()
        self.bound = _raw_token()
        self.expired = _raw_token()
        registry = TokenRegistry.from_data({"tokens": [
            _entry(self.poll_only, scopes=(SCOPE_POLL,), token_id="wt-poll-only"),
            _entry(self.report_only, scopes=(SCOPE_REPORT,), token_id="wt-report-only"),
            _entry(self.bound, scopes=(SCOPE_POLL, SCOPE_REPORT), worker_id="win-pc-01", token_id="wt-bound"),
            _entry(self.expired, scopes=(SCOPE_POLL, SCOPE_REPORT), ttl=-5, token_id="wt-expired"),
        ]})
        self.server = create_server(self.store, registry, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def post(self, path: str, body: dict, *, token: str | None = None, query: str = ""):
        url = f"http://127.0.0.1:{self.port}{path}{query}"
        request = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"},
        )
        if token is not None:
            request.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                raw = response.read().decode("utf-8")
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            return exc.code, (json.loads(raw) if raw else {})

    def _payload(self, token: str, **extra):
        body = {"worker_token": token, "worker_id": "win-pc-01", "task_id": "T-900",
                "lease_id": "ls_missing", "handoff_id": "ho_missing"}
        body.update(extra)
        return body

    def test_every_route_enforces_scope_on_body_token(self):
        for path, scope in self.ROUTES.items():
            wrong = self.report_only if scope == SCOPE_POLL else self.poll_only
            status, payload = self.post(path, self._payload(wrong))
            self.assertEqual(status, 403, (path, payload))
            self.assertEqual(payload["code"], "SCOPE_DENIED", (path, payload))
            # 맞는 scope 토큰이면 인증을 통과한다 (이후 검증 오류 또는 성공)
            right = self.poll_only if scope == SCOPE_POLL else self.report_only
            status, payload = self.post(path, self._payload(right))
            self.assertNotIn(payload.get("code"), ("SCOPE_DENIED", "TOKEN_MISSING", "TOKEN_UNKNOWN", "TOKEN_EXPIRED"), (path, payload))

    def test_every_route_enforces_worker_id_binding_and_expiry(self):
        for path in self.ROUTES:
            status, payload = self.post(path, self._payload(self.bound, worker_id="win-pc-99"))
            self.assertEqual(status, 403, (path, payload))
            self.assertEqual(payload["code"], "WORKER_ID_MISMATCH", (path, payload))
            status, payload = self.post(path, self._payload(self.expired))
            self.assertEqual(status, 401, (path, payload))
            self.assertEqual(payload["code"], "TOKEN_EXPIRED", (path, payload))

    def test_post_tasks_body_token_full_cycle(self):
        self.store.enqueue(_task("T-900"))
        status, payload = self.post("/tasks", {"worker_token": self.bound, "worker_id": "win-pc-01", "limit": 1})
        self.assertEqual(status, 200, payload)
        self.assertEqual(len(payload["tasks"]), 1)
        task = payload["tasks"][0]
        self.assertEqual(task["task_id"], "T-900")
        status, done = self.post("/results", {
            "worker_token": self.bound, "worker_id": "win-pc-01", "task_id": task["task_id"],
            "lease_id": task["lease_id"], "fencing_token": task["fencing_token"], "attempt": 1, "status": "OK",
            "result": {"mean": 2.0},
        })
        self.assertEqual(status, 200, done)
        self.assertEqual(done["status"], "DONE")
        self.assertNotIn(self.bound, json.dumps(payload) + json.dumps(done))

    def test_query_token_is_ignored_on_post(self):
        self.store.enqueue(_task())
        status, payload = self.post(
            "/tasks", {"worker_id": "win-pc-01", "limit": 1}, query=f"?worker_token={self.poll_only}"
        )
        self.assertEqual(status, 401, payload)
        self.assertEqual(payload["code"], "TOKEN_MISSING")
        self.assertEqual(self.store.status()["leases"], 0)


class Hardening037Tests(QueueServerTestCase):
    """GPT-DEV-037: agent/worker 필수 바인딩·대상 PC 제한·lease/fencing 필수·재전송 멱등성."""

    POST_ROUTES = (
        ("/tasks", SCOPE_POLL), ("/lease", SCOPE_POLL), ("/heartbeat", SCOPE_POLL),
        ("/checkpoint", SCOPE_POLL), ("/results", SCOPE_REPORT), ("/handoff", SCOPE_REPORT),
        ("/handoff/accept", SCOPE_POLL), ("/handoff/cancel", SCOPE_REPORT),
    )

    def test_registry_rejects_missing_worker_or_agent_binding(self):
        raw = _raw_token()
        base = _unbound_entry(raw)
        only_worker = dict(base, worker_id="win-pc-01")
        only_agent = dict(base, agent_id="pickle-1")
        for entry in (base, only_worker, only_agent):
            with self.assertRaises(ValueError) as ctx:
                load_token_registry({"tokens": [entry]})
            self.assertIn("TOKEN_BINDING_MISSING", str(ctx.exception))

    def test_every_post_route_rejects_agent_and_worker_mismatch(self):
        for path, _scope in self.POST_ROUTES:
            token = self.report_token  # both scopes, bound win-pc-01 / pickle-1
            status, body = self.call("POST", path, {
                "worker_token": token, "worker_id": "win-pc-01", "agent_id": "pickle-2",
                "task_id": "T-900", "lease_id": "ls_x", "fencing_token": 1, "handoff_id": "ho_x",
            })
            self.assertEqual(status, 403, (path, body))
            self.assertEqual(body["code"], "WORKER_AGENT_MISMATCH", (path, body))
            status, body = self.call("POST", path, {
                "worker_token": token, "worker_id": "win-pc-99", "agent_id": "pickle-1",
                "task_id": "T-900", "lease_id": "ls_x", "fencing_token": 1, "handoff_id": "ho_x",
            })
            self.assertEqual(status, 403, (path, body))
            self.assertEqual(body["code"], "WORKER_ID_MISMATCH", (path, body))
        # GET /tasks 도 쿼리 agent_id 가 토큰과 다르면 403
        status, body = self.call("GET", "/tasks?worker_id=win-pc-01&limit=1&agent_id=pickle-2", token=self.poll_token)
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "WORKER_AGENT_MISMATCH")

    def test_omitted_agent_id_uses_token_binding(self):
        self.store.enqueue(_task("T-P1", agent_id="pickle-1"))
        self.store.enqueue(_task("T-P2", agent_id="pickle-2"))
        # pickle-2 토큰은 agent_id 를 생략해도 pickle-2 작업만 받는다
        status, payload = self.call("POST", "/tasks", {"worker_token": self.pc2_pickle2_token,
                                                         "worker_id": "win-pc-02", "limit": 5})
        self.assertEqual(status, 200, payload)
        self.assertEqual([t["task_id"] for t in payload["tasks"]], ["T-P2"])

    def test_target_worker_id_restricts_lease(self):
        self.store.enqueue(_task("T-TARGET", agent_id="pickle-1", target_worker_id="win-pc-02"))
        self.store.enqueue(_task("T-OPEN", agent_id="pickle-1"))
        # 대상이 아닌 win-pc-01 은 T-TARGET 을 보지 못하고 T-OPEN 만 받는다
        status, payload = self.call("POST", "/tasks", {"worker_token": self.report_token,
                                                         "worker_id": "win-pc-01", "limit": 5})
        self.assertEqual([t["task_id"] for t in payload["tasks"]], ["T-OPEN"])
        # 지정된 win-pc-02 만 T-TARGET 을 lease 한다
        status, payload = self.call("POST", "/tasks", {"worker_token": self.pc2_token,
                                                         "worker_id": "win-pc-02", "limit": 5})
        self.assertEqual([t["task_id"] for t in payload["tasks"]], ["T-TARGET"])
        with self.assertRaises(QueueError) as ctx:
            self.store.enqueue(_task("T-BADTARGET", target_worker_id="BAD ID"))
        self.assertEqual(ctx.exception.code, "BAD_REQUEST")

    def test_retransmit_idempotent_and_stale_fencing_rejected(self):
        self.store.enqueue(_task())
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                     fencing_token=task["fencing_token"], result={"mean": 3.0})
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")
        status, dup = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                    fencing_token=task["fencing_token"], result={"mean": 99.0})
        self.assertEqual(status, 200)
        self.assertEqual(dup["status"], "DUPLICATE")
        self.assertEqual(dup["previous"], {"mean": 3.0})
        # 완료된 lease 에 다른 fencing_token 은 오래된 값으로 거부
        status, stale = self.complete(task_id="T-900", attempt=1, lease_id=task["lease_id"],
                                      fencing_token=task["fencing_token"] + 1, result={"mean": 99.0})
        self.assertEqual(status, 409)
        self.assertEqual(stale["code"], "FENCING_MISMATCH")
        state = json.loads((self.state_dir / "queue_state.json").read_text(encoding="utf-8"))
        self.assertEqual(len(state["completed"]), 1)
        self.assertEqual(state["tasks"]["T-900"]["last_result"]["result"], {"mean": 3.0})

    def test_handoff_accept_respects_target_worker_id(self):
        self.store.enqueue(_task("T-HOT", agent_id="pickle-1", target_worker_id="win-pc-01"))
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, handoff = self.call("POST", "/handoff", {
            "worker_id": "win-pc-01", "lease_id": task["lease_id"],
            "fencing_token": task["fencing_token"], "reason": "try",
        }, token=self.report_token)
        self.assertEqual(status, 200, handoff)
        status, denied = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 403)
        self.assertEqual(denied["code"], "WORKER_TARGET_MISMATCH")
        status, accepted = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-01", "handoff_id": handoff["handoff_id"]
        }, token=self.poll_token)
        self.assertEqual(status, 200, accepted)
        self.assertEqual(accepted["status"], "ACCEPTED")


class Hardening038Tests(QueueServerTestCase):
    """GPT-DEV-038 / MUSE1-RP-001 P0 #3~#4: handoff accept/cancel 보안, 완료 무결성."""

    def _lease_one(self, task_id="T-900", worker="win-pc-01", token=None):
        self.store.enqueue(_task(task_id))
        status, payload = self.poll(worker=worker, limit=1, token=token)
        self.assertEqual(status, 200, payload)
        self.assertEqual(len(payload["tasks"]), 1, payload)
        return payload["tasks"][0]

    def _handoff(self, *, to_worker="", task_id="T-900"):
        task = self._lease_one(task_id)
        body = {"worker_id": "win-pc-01", "lease_id": task["lease_id"], "fencing_token": task["fencing_token"]}
        if to_worker:
            body["to_worker_id"] = to_worker
        status, handoff = self.call("POST", "/handoff", body, token=self.report_token)
        self.assertEqual(status, 200, handoff)
        return task, handoff

    # ---- P0 #4 completion integrity ----------------------------------
    def test_complete_requires_status_and_rejects_unknown(self):
        task = self._lease_one()
        base = {"worker_id": "win-pc-01", "task_id": "T-900", "attempt": 1,
                "lease_id": task["lease_id"], "fencing_token": task["fencing_token"], "result": {"ok": 1}}
        status, payload = self.call("POST", "/results", base, token=self.report_token)
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["code"], "STATUS_REQUIRED")
        status, payload = self.call("POST", "/results", {**base, "status": "NOPE"}, token=self.report_token)
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["code"], "INVALID_STATUS")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")
        status, done = self.call("POST", "/results", {**base, "status": "OK"}, token=self.report_token)
        self.assertEqual(status, 200, done)
        self.assertEqual(done["status"], "DONE")

    def test_lease_task_mismatch_rejected(self):
        self.store.enqueue(_task("T-900"))
        self.store.enqueue(_task("T-901"))
        status, polled = self.poll(limit=2)
        self.assertEqual(len(polled["tasks"]), 2, polled)
        by_id = {t["task_id"]: t for t in polled["tasks"]}
        lease = by_id["T-900"]
        status, payload = self.call("POST", "/results", {
            "worker_id": "win-pc-01", "task_id": "T-901", "attempt": 1, "status": "OK",
            "lease_id": lease["lease_id"], "fencing_token": lease["fencing_token"],
        }, token=self.report_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "LEASE_TASK_MISMATCH")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")

    def test_dedup_key_mismatch_rejected(self):
        task = self._lease_one()
        status, payload = self.complete(
            task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=task["fencing_token"],
            dedup_key="task-someone-else", result={"x": 1},
        )
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "DEDUP_KEY_MISMATCH")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")
        status, done = self.complete(
            task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=task["fencing_token"],
            dedup_key="task-t-900", result={"x": 1},
        )
        self.assertEqual(status, 200, done)
        self.assertEqual(done["status"], "DONE")

    def test_delta_envelope_requires_status_lease_and_fencing(self):
        task = self._lease_one()
        base = {"worker_id": "win-pc-01", "task_id": "T-900", "attempt": 1,
                "lease_id": task["lease_id"], "fencing_token": task["fencing_token"],
                "delta": {"result": {"op": "sum", "result": 6}}}
        status, payload = self.call("POST", "/results", base, token=self.report_token)
        self.assertEqual(status, 400, payload)
        self.assertEqual(payload["code"], "STATUS_REQUIRED")
        no_lease = {k: v for k, v in base.items() if k not in ("lease_id",)}
        no_lease["status"] = "OK"
        status, payload = self.call("POST", "/results", no_lease, token=self.report_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "LEASE_REQUIRED")
        no_fence = {k: v for k, v in base.items() if k not in ("fencing_token",)}
        no_fence["status"] = "OK"
        status, payload = self.call("POST", "/results", no_fence, token=self.report_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")
        status, done = self.call("POST", "/results", {**base, "status": "OK"}, token=self.report_token)
        self.assertEqual(status, 200, done)
        self.assertEqual(done["status"], "DONE")

    def test_duplicate_only_for_same_terminal_task(self):
        task = self._lease_one()
        status, done = self.complete(
            task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=task["fencing_token"],
            result={"mean": 3.0},
        )
        self.assertEqual(done["status"], "DONE")
        status, dup = self.complete(
            task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=task["fencing_token"],
            result={"mean": 1.0},
        )
        self.assertEqual(status, 200, dup)
        self.assertEqual(dup["status"], "DUPLICATE")
        # another task with the completed lease must not get DUPLICATE
        self.store.enqueue(_task("T-901"))
        status, other = self.call("POST", "/results", {
            "worker_id": "win-pc-01", "task_id": "T-901", "attempt": 1, "status": "OK",
            "lease_id": task["lease_id"], "fencing_token": task["fencing_token"],
        }, token=self.report_token)
        self.assertNotEqual(other.get("status"), "DUPLICATE", other)
        self.assertEqual(status, 404, other)
        self.assertEqual(other["code"], "LEASE_NOT_FOUND")
        # a completed record whose status is not terminal success is never DUPLICATE
        completed = self.store._state["completed"]["task-t-900"]
        completed["status"] = "ERROR"
        status, body = self.complete(
            task_id="T-900", attempt=1, lease_id=task["lease_id"], fencing_token=task["fencing_token"],
        )
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "DUPLICATE_NOT_TERMINAL")

    # ---- P0 #3 handoff accept / cancel -------------------------------
    def test_handoff_accept_rejected_when_stopped(self):
        _task_body, handoff = self._handoff()
        self.store.set_stop(True, "test")
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "WORKER_STOPPED")
        self.store.set_stop(False, "test")
        status, accepted = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 200, accepted)
        self.assertEqual(accepted["status"], "ACCEPTED")

    def test_handoff_accept_rejects_expired_handoff(self):
        from lab.queue_server import HANDOFF_TTL_SECONDS
        _task_body, handoff = self._handoff()
        self.clock.advance(HANDOFF_TTL_SECONDS + 1)
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "WORKER_HANDOFF_EXPIRED")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "handoff_pending")

    def test_handoff_accept_rejects_to_worker_mismatch(self):
        _task_body, handoff = self._handoff(to_worker="win-pc-01")
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 403, payload)
        self.assertEqual(payload["code"], "WORKER_TARGET_MISMATCH")

    def test_handoff_accept_rejects_terminal_task(self):
        _task_body, handoff = self._handoff()
        self.store._state["tasks"]["T-900"]["status"] = "done"
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "WORKER_TASK_TERMINAL")

    def test_handoff_accept_rejects_active_lease_or_non_pending_task(self):
        _task_body, handoff = self._handoff()
        task = self.store._state["tasks"]["T-900"]
        self.store._new_lease(task, "win-pc-01", self.clock(), agent_id="pickle-1")
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "WORKER_ACTIVE_LEASE_EXISTS")

    def test_handoff_accept_rejects_attempt_over_limit(self):
        _task_body, handoff = self._handoff()
        self.store._state["handoffs"][handoff["handoff_id"]]["attempt"] = self.max_attempts + 1
        status, payload = self.call("POST", "/handoff/accept", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["code"], "WORKER_ATTEMPT_EXCEEDED")

    def test_handoff_cancel_only_sender_recipient_or_agent(self):
        _task_body, handoff = self._handoff(to_worker="win-pc-03")
        # win-pc-02 / pickle-2 is neither sender, recipient nor the sender agent
        status, payload = self.call("POST", "/handoff/cancel", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_pickle2_token)
        self.assertEqual(status, 403, payload)
        self.assertEqual(payload["code"], "WORKER_HANDOFF_FORBIDDEN")
        self.assertEqual(self.store._state["handoffs"][handoff["handoff_id"]]["status"], "pending")
        # sender worker may cancel
        status, cancelled = self.call("POST", "/handoff/cancel", {
            "worker_id": "win-pc-01", "handoff_id": handoff["handoff_id"]
        }, token=self.report_token)
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled["status"], "CANCELLED")

    def test_handoff_cancel_allowed_for_to_worker_and_from_agent(self):
        _task_body, handoff = self._handoff(to_worker="win-pc-02")
        # recipient worker (win-pc-02 / pickle-1)
        status, cancelled = self.call("POST", "/handoff/cancel", {
            "worker_id": "win-pc-02", "handoff_id": handoff["handoff_id"]
        }, token=self.pc2_token)
        self.assertEqual(status, 200, cancelled)
        self.assertEqual(cancelled["status"], "CANCELLED")

        # another worker bound to the same sender agent (pickle-1) may cancel too
        self.store.enqueue(_task("T-902"))
        _, polled = self.poll()
        task = polled["tasks"][0]
        status, handoff2 = self.call("POST", "/handoff", {
            "worker_id": "win-pc-01", "lease_id": task["lease_id"],
            "fencing_token": task["fencing_token"],
        }, token=self.report_token)
        self.assertEqual(status, 200, handoff2)
        status, cancelled2 = self.call("POST", "/handoff/cancel", {
            "worker_id": "win-pc-96", "handoff_id": handoff2["handoff_id"]
        }, token=self.pc96_token)
        self.assertEqual(status, 200, cancelled2)
        self.assertEqual(cancelled2["status"], "CANCELLED")


class BindingAndBindingTests(unittest.TestCase):
    def test_public_bind_is_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = QueueStore(Path(tmp.name))
        registry = TokenRegistry.from_data({"tokens": [_entry(_raw_token())]})
        with self.assertRaises(ValueError):
            create_server(store, registry, host="0.0.0.0")

    def test_state_persists_across_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = FakeClock()
        store = QueueStore(Path(tmp.name), clock=clock)
        store.enqueue(_task())
        store.lease_tasks("win-pc-01", limit=1)
        reloaded = QueueStore(Path(tmp.name), clock=clock)
        self.assertEqual(reloaded.status()["counts"].get("leased"), 1)
        self.assertEqual(reloaded.task("T-900")["task"]["fencing_token"], 1)

    def test_max_lease_seconds_constant(self):
        self.assertGreaterEqual(MAX_LEASE_SECONDS, 600)
