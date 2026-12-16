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
           worker_id: str = "", agent_id: str = "", revoked: bool = False, token_id: str = "wt-test") -> dict:
    entry = {
        "token_id": token_id,
        "sha256": sha256_hex(raw),
        "expires_at": time.time() + ttl,
        "scopes": list(scopes),
    }
    if worker_id:
        entry["worker_id"] = worker_id
    if agent_id:
        entry["agent_id"] = agent_id
    if revoked:
        entry["revoked"] = True
    return entry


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
        self.assertEqual(payload["code"], "LEASE_NOT_FOUND")  # 인증은 통과, lease 만 없음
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
            status, payload = self.poll(worker=f"pc-{index:02d}")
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
        status, payload = self.call("POST", "/lease", {"worker_id": "win-pc-01", "agent_id": "pickle-2"}, token=self.poll_token)
        self.assertEqual([t["task_id"] for t in payload["leases"]], ["T-201"])

    def test_fencing_token_increases(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        first = payload["tasks"][0]
        self.complete(task_id="T-900", attempt=1, fencing_token=first["fencing_token"])
        self.store.enqueue(_task("T-901"))
        _, payload = self.poll()
        self.assertEqual(payload["tasks"][0]["fencing_token"], 2)


class HeartbeatCheckpointTests(QueueServerTestCase):
    def test_heartbeat_extends_lease(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        self.clock.advance(500)
        status, beat = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.poll_token)
        self.assertEqual(status, 200)
        self.assertFalse(beat["stop"])
        self.clock.advance(400)  # 900s after the lease but only 400s after the heartbeat
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=lease_id)
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")

    def test_heartbeat_without_lease(self):
        # 기존 worker 클라이언트는 lease 없이 생존 신고만 보낸다 — 수용하되 연장은 없음
        status, payload = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "status": "IDLE"}, token=self.poll_token)
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["lease_extended"])

    def test_heartbeat_unknown_lease(self):
        status, payload = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "lease_id": "ls_missing"}, token=self.poll_token)
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "LEASE_NOT_FOUND")

    def test_checkpoint_seq_and_extend(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        status, first = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "checkpoint": {"progress": 40, "remaining": ["b"]}},
            token=self.poll_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(first["checkpoint_seq"], 1)
        status, second = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "checkpoint": {"progress": 70}},
            token=self.poll_token,
        )
        self.assertEqual(second["checkpoint_seq"], 2)
        view = self.store.task("T-900")["task"]
        self.assertEqual(view["checkpoint"]["data"]["progress"], 70)

    def test_checkpoint_rejects_oversized_payload(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        status, body = self.call(
            "POST", "/checkpoint",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "checkpoint": {"blob": "x" * 20000}},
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
        self.clock.advance(601)
        _, second = self.poll(worker="win-pc-96")
        new_fencing = second["tasks"][0]["fencing_token"]
        self.assertGreater(new_fencing, first["tasks"][0]["fencing_token"])
        status, payload = self.complete(
            task_id="T-900", attempt=1, fencing_token=first["tasks"][0]["fencing_token"]
        )
        self.assertIn(status, (404, 403, 409))
        self.assertIn(payload["code"], ("FENCING_MISMATCH", "LEASE_NOT_HELD", "LEASE_NOT_FOUND", "ATTEMPT_MISMATCH"))


class CompletionTests(QueueServerTestCase):
    def test_success_is_done_and_idempotent(self):
        self.store.enqueue(_task())
        self.poll()
        status, first = self.complete(task_id="T-900", attempt=1, result={"sha256": "00"})
        self.assertEqual(status, 200)
        self.assertEqual(first["status"], "DONE")
        status, second = self.complete(task_id="T-900", attempt=1, result={"sha256": "11"})
        self.assertEqual(status, 200)
        self.assertEqual(second["status"], "DUPLICATE")
        self.assertEqual(second["previous"], {"sha256": "00"})
        self.assertEqual(self.store.task("T-900")["task"]["status"], "done")

    def test_other_worker_cannot_complete(self):
        self.store.enqueue(_task())
        self.poll(worker="win-pc-01")
        status, payload = self.complete(worker_id="win-pc-02", task_id="T-900", attempt=1)
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], "LEASE_NOT_HELD")

    def test_attempt_mismatch(self):
        self.store.enqueue(_task())
        self.poll()
        status, payload = self.complete(task_id="T-900", attempt=4)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "ATTEMPT_MISMATCH")

    def test_unknown_task(self):
        status, payload = self.complete(task_id="T-missing", attempt=1)
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "TASK_NOT_FOUND")

    def test_progress_phase_keeps_lease(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        status, progress = self.complete(task_id="T-900", attempt=1, lease_id=lease_id, status="RUNNING", phase="progress")
        self.assertEqual(status, 200)
        self.assertEqual(progress["status"], "PROGRESS")
        self.assertEqual(self.store.task("T-900")["task"]["status"], "leased")

    def test_seq_must_increase(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        status, _ = self.complete(task_id="T-900", attempt=1, lease_id=lease_id, phase="progress", seq=5)
        self.assertEqual(status, 200)
        status, body = self.complete(task_id="T-900", attempt=1, lease_id=lease_id, phase="progress", seq=3)
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "SEQ_OUT_OF_ORDER")

    def test_failure_retries_then_fails(self):
        self.store.enqueue(_task())
        self.poll()
        status, first = self.complete(task_id="T-900", attempt=1, status="ERROR", error="boom", defer_seconds=30)
        self.assertEqual(status, 200)
        self.assertEqual(first["status"], "RETRY_QUEUED")
        self.assertEqual(first["attempt"], 2)
        status, payload = self.poll()
        self.assertEqual(payload["tasks"], [])  # deferred
        self.clock.advance(31)
        status, payload = self.poll()
        self.assertEqual(payload["tasks"][0]["attempt"], 2)
        status, second = self.complete(task_id="T-900", attempt=2, status="DENIED")
        self.assertEqual(second["status"], "FAILED")
        self.assertEqual(second["task_status"], "failed")

    def test_release_flag_requeues_immediately(self):
        self.store.enqueue(_task())
        self.poll()
        status, body = self.complete(task_id="T-900", attempt=1, status="STOPPED", release=True, defer_seconds=120)
        self.assertEqual(status, 200)
        self.assertEqual(body["task_status"], "queued")
        status, payload = self.poll()
        self.assertEqual(len(payload["tasks"]), 1)


class RequireFencingTests(QueueServerTestCase):
    require_fencing = True

    def test_result_without_fencing_rejected(self):
        self.store.enqueue(_task())
        self.poll()
        status, payload = self.complete(task_id="T-900", attempt=1)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "FENCING_MISMATCH")

    def test_result_with_fencing_accepted(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        status, done = self.complete(task_id="T-900", attempt=1, fencing_token=payload["tasks"][0]["fencing_token"])
        self.assertEqual(status, 200)
        self.assertEqual(done["status"], "DONE")


class StopFlagTests(QueueServerTestCase):
    def test_stop_blocks_poll_but_allows_finishing(self):
        self.store.enqueue(_task())
        self.store.enqueue(_task("T-901"))
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        status, heartbeat = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.poll_token)
        self.assertFalse(heartbeat["stop"])
        self.store.set_stop(True, "test")
        status, blocked = self.poll()
        self.assertTrue(blocked["stop"])
        self.assertEqual(blocked["tasks"], [])
        status, heartbeat = self.call("POST", "/heartbeat", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.poll_token)
        self.assertTrue(heartbeat["stop"])
        status, done = self.complete(task_id="T-900", attempt=1, lease_id=lease_id)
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
        lease_id = payload["tasks"][0]["lease_id"]
        status, handoff = self.call(
            "POST", "/handoff",
            {"worker_id": "win-pc-01", "lease_id": lease_id, "to_worker_id": "win-pc-02",
             "reason": "pickle-1 quota", "checkpoint": {"progress": 55, "remaining": ["report"]}},
            token=self.report_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(handoff["task_status"], "handoff_pending")
        handoff_id = handoff["handoff_id"]
        status, accepted = self.call(
            "POST", "/handoff/accept", {"worker_id": "win-pc-02", "handoff_id": handoff_id}, token=self.poll_token
        )
        self.assertEqual(status, 200)
        self.assertEqual(accepted["status"], "ACCEPTED")
        self.assertGreater(accepted["fencing_token"], payload["tasks"][0]["fencing_token"])
        status, done = self.complete(worker_id="win-pc-02", task_id="T-900", attempt=1,
                                     fencing_token=accepted["fencing_token"])
        self.assertEqual(done["status"], "DONE")

    def test_cancel_requeues_task(self):
        self.store.enqueue(_task())
        _, payload = self.poll()
        lease_id = payload["tasks"][0]["lease_id"]
        _, handoff = self.call(
            "POST", "/handoff", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.report_token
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
        lease_id = payload["tasks"][0]["lease_id"]
        _, handoff = self.call(
            "POST", "/handoff", {"worker_id": "win-pc-01", "lease_id": lease_id}, token=self.report_token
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
            "POST", "/handoff/accept", {"worker_id": "win-pc-02", "handoff_id": "ho_missing"}, token=self.poll_token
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
