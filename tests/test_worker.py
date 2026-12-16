import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse

from worker.guard import FileLock, ResourceGuard, ResourceSnapshot
from worker.local_worker import (
    ALLOWED_TASKS,
    LocalWorker,
    WorkerConfig,
    load_config,
)
from worker.queue import (
    HttpQueueTransport,
    InMemoryQueueTransport,
    QueueAuthError,
    QueueError,
    normalize_attempt,
    resolve_token,
)


class StubProbe:
    def __init__(self, free_gb=125.0, total_gb=932.0, ram=70.0, gpu=True, gpu_name="RTX 3050"):
        self.free_gb = free_gb
        self.total_gb = total_gb
        self.ram = ram
        self.gpu = gpu
        self.gpu_name = gpu_name

    def snapshot(self) -> ResourceSnapshot:
        return ResourceSnapshot(
            disk_free_gb=self.free_gb,
            disk_total_gb=self.total_gb,
            ram_used_percent=self.ram,
            gpu_available=self.gpu,
            gpu_name=self.gpu_name,
            captured_at=0.0,
        )


class WorkerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.work_dir = self.tmp / "AiLabWorker"
        self.clock = [1000.0]
        self.config = WorkerConfig(
            worker_id="win-pc-01",
            agent_id="pickle-1",
            work_dir=str(self.work_dir),
            poll_interval_seconds=30.0,
            heartbeat_interval_seconds=60.0,
            daily_call_budget=5,
            reserve_for_user=2,
            cache_ttl_seconds=300.0,
        )
        self.probe = StubProbe()
        self.transport = InMemoryQueueTransport()
        self.worker = self.make_worker()

    def make_worker(self, **config_overrides):
        config = self.config
        if config_overrides:
            data = dict(config.__dict__)
            data.update(config_overrides)
            config = WorkerConfig(**data)
        return LocalWorker(
            config,
            self.transport if not config_overrides.get("transport") else config_overrides["transport"],
            probe=self.probe,
            clock=lambda: self.clock[0],
            sleep=lambda _seconds: None,
        )


class ConfigTests(WorkerTestBase):
    def test_config_validation_hard_limits(self):
        with self.assertRaises(ValueError):
            WorkerConfig(min_free_disk_gb=39.0)
        with self.assertRaises(ValueError):
            WorkerConfig(max_concurrent_jobs=2)
        with self.assertRaises(ValueError):
            WorkerConfig(max_concurrent_gpu_jobs=2)
        with self.assertRaises(ValueError):
            WorkerConfig(allowed_tasks=("shell_exec",))
        with self.assertRaises(ValueError):
            WorkerConfig(daily_call_budget=10, reserve_for_user=10)
        with self.assertRaises(ValueError):
            WorkerConfig(stop_file="../STOP")

    def test_example_config_loads_and_is_safe(self):
        repo_root = Path(__file__).resolve().parents[1]
        example = repo_root / "worker" / "config.example.json"
        config = load_config(example, environ={})
        self.assertEqual(config.min_free_disk_gb, 40.0)
        self.assertEqual(config.max_concurrent_jobs, 1)
        self.assertEqual(config.max_concurrent_gpu_jobs, 1)
        self.assertEqual(tuple(config.allowed_tasks), ALLOWED_TASKS)
        raw = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual(raw["token_env"], "AI_LAB_WORKER_TOKEN")
        self.assertNotIn("token", json.dumps({k: v for k, v in raw.items() if k != "token_env"}))
        overridden = load_config(example, environ={
            "AI_LAB_WORKER_ID": "win-pc-02",
            "AI_LAB_WORKER_QUEUE_URL": "https://queue.example/api/worker",
        })
        self.assertEqual(overridden.worker_id, "win-pc-02")
        self.assertEqual(overridden.queue_url, "https://queue.example/api/worker")

    def test_unknown_or_invalid_config_keys(self):
        bad = self.tmp / "bad.json"
        bad.write_text(json.dumps({"unknown_key": 1}), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(bad, environ={})
        bad.write_text(json.dumps({"min_free_disk_gb": 5}), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(bad, environ={})


class WhitelistAndHandlersTests(WorkerTestBase):
    def test_task_attempt_default_and_override(self):
        default = self.worker.process_task({"task_id": "T-att-0", "task_type": "status_check"})
        self.assertEqual(default["attempt"], 1)
        retried = self.worker.process_task({"task_id": "T-att-2", "task_type": "status_check", "attempt": 3})
        self.assertEqual(retried["attempt"], 3)
        invalid = self.worker.process_task({"task_id": "T-att-bad", "task_type": "status_check", "attempt": -1})
        self.assertEqual(invalid["attempt"], 1)
        pushed = InMemoryQueueTransport()
        pushed.push({"task_id": "T-q1", "task_type": "status_check"})
        pushed.push({"task_id": "T-q2", "task_type": "status_check", "attempt": 2})
        tasks = pushed.poll("win-pc-01", limit=2)
        self.assertEqual(tasks[0]["attempt"], 1)
        self.assertEqual(tasks[1]["attempt"], 2)

    def test_unknown_task_type_is_rejected(self):
        result = self.worker.process_task({
            "task_id": "T-bad", "task_type": "shell_exec", "payload": {"cmd": "whoami"},
        })
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn("허용되지 않은 작업 유형", result["error"])
        self.assertEqual(self.worker.metrics["rejected"], 1)
        # even a whitelisted type is rejected if the config narrowed the whitelist
        narrowed = self.make_worker(allowed_tasks=("status_check",))
        result = narrowed.process_task({
            "task_id": "T-compute", "task_type": "safe_compute", "payload": {"op": "sum", "numbers": [1]},
        })
        self.assertEqual(result["status"], "REJECTED")

    def test_status_check(self):
        result = self.worker.process_task({"task_id": "T-status", "task_type": "status_check"})
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["result"]["worker_id"], "win-pc-01")
        self.assertEqual(result["result"]["allowed_tasks"], list(ALLOWED_TASKS))
        self.assertEqual(result["result"]["resources"]["disk_free_gb"], 125.0)
        self.assertFalse(result["result"]["stopped"])

    def test_sandbox_test_file_stays_inside_sandbox_and_is_kept(self):
        result = self.worker.process_task({
            "task_id": "T-file", "task_type": "sandbox_test_file",
            "payload": {"name": "probe.txt", "content": "안녕 sandbox"},
        })
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["result"]["relative_path"], "sandbox/probe.txt")
        self.assertTrue(result["result"]["kept"])
        target = self.work_dir / "sandbox" / "probe.txt"
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "안녕 sandbox")
        self.assertEqual(len(result["result"]["sha256"]), 64)

    def test_sandbox_rejects_traversal_and_absolute_names(self):
        for name in ("../escape.txt", "sub/file.txt", "/etc/passwd", "..", ".hidden", "a\\b.txt", ""):
            result = self.worker.process_task({
                "task_id": f"T-bad-{abs(hash(name))}", "task_type": "sandbox_test_file",
                "payload": {"name": name, "content": "x"},
            })
            self.assertEqual(result["status"], "REJECTED", name)
        self.assertFalse((self.tmp / "escape.txt").exists())
        self.assertFalse((self.work_dir / "escape.txt").exists())

    def test_sandbox_rejects_symlink_escape(self):
        sandbox = self.work_dir / "sandbox"
        sandbox.mkdir(parents=True, exist_ok=True)
        outside = self.tmp / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        link = sandbox / "link.txt"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks unavailable on this platform")
        result = self.worker.process_task({
            "task_id": "T-link", "task_type": "sandbox_test_file",
            "payload": {"name": "link.txt", "content": "overwrite"},
        })
        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(outside.read_text(encoding="utf-8"), "private")

    def test_safe_compute_whitelisted_operations(self):
        def run(payload, task_id="T-c"):
            return self.worker.process_task({"task_id": task_id, "task_type": "safe_compute", "payload": payload})

        self.assertEqual(run({"op": "sum", "numbers": [1, 2, 3]})["result"]["result"], 6.0)
        self.assertEqual(run({"op": "mean", "numbers": [2, 4]}, "T-c2")["result"]["result"], 3.0)
        self.assertEqual(run({"op": "median", "numbers": [1, 5, 3]}, "T-c3")["result"]["result"], 3.0)
        self.assertEqual(run({"op": "clamp", "value": 15, "lo": 0, "hi": 10}, "T-c4")["result"]["result"], 10)
        self.assertEqual(len(run({"op": "sha256", "text": "abc"}, "T-c5")["result"]["sha256"]), 64)

        bad = run({"op": "eval", "expression": "__import__('os').system('dir')"}, "T-c6")
        self.assertEqual(bad["status"], "REJECTED")
        bad_num = run({"op": "sum", "numbers": [1, "2"]}, "T-c7")
        self.assertEqual(bad_num["status"], "REJECTED")
        too_many = run({"op": "sum", "numbers": [1] * 10001}, "T-c8")
        self.assertEqual(too_many["status"], "REJECTED")


class ResourceGuardTests(WorkerTestBase):
    def test_disk_floor_40gb_and_download_preflight(self):
        self.probe.free_gb = 35.0
        result = self.worker.process_task({"task_id": "T-low-disk", "task_type": "status_check"})
        self.assertEqual(result["status"], "DENIED")
        self.assertTrue(any("disk_low" in reason for reason in result["error"].split("; ")))
        self.assertEqual(self.worker.metrics["denied"], 1)

        self.probe.free_gb = 50.0
        denied = self.worker.process_task({
            "task_id": "T-dl", "task_type": "status_check",
            "payload": {"download_bytes": 20 * (1024 ** 3)},
        })
        self.assertEqual(denied["status"], "DENIED")
        self.assertIn("download_headroom", denied["error"])

        self.probe.free_gb = 60.0
        allowed = self.worker.process_task({
            "task_id": "T-dl2", "task_type": "status_check",
            "payload": {"download_bytes": 10 * (1024 ** 3)},
        })
        self.assertEqual(allowed["status"], "OK")

    def test_ram_ceiling(self):
        self.probe.ram = 90.0
        result = self.worker.process_task({"task_id": "T-ram", "task_type": "status_check"})
        self.assertEqual(result["status"], "DENIED")
        self.assertIn("ram_high", result["error"])

    def test_gpu_unavailable(self):
        self.probe.gpu = False
        result = self.worker.process_task({
            "task_id": "T-gpu", "task_type": "status_check", "payload": {"needs_gpu": True},
        })
        self.assertEqual(result["status"], "DENIED")
        self.assertIn("gpu_unavailable", result["error"])

    def test_single_job_and_gpu_slot_locks(self):
        guard = ResourceGuard(self.work_dir, probe=self.probe, clock=lambda: self.clock[0])
        decision = guard.acquire("worker-a", needs_gpu=True)
        self.assertTrue(decision.allowed)
        other = guard.check(needs_gpu=False, owner="worker-b")
        self.assertFalse(other.allowed)
        self.assertTrue(any("cpu_concurrency_limit" in reason for reason in other.reasons))
        other_gpu = guard.check(needs_gpu=True, owner="worker-b")
        self.assertTrue(any("gpu_concurrency_limit" in reason for reason in other_gpu.reasons))
        guard.release("worker-a", needs_gpu=True)
        self.assertTrue(guard.check(needs_gpu=True, owner="worker-b").allowed)

    def test_file_lock_expiry_reclaim(self):
        lock_path = self.tmp / "lock.json"
        lock = FileLock(lock_path, ttl_seconds=10.0, clock=lambda: self.clock[0])
        self.assertTrue(lock.acquire("a"))
        self.assertFalse(lock.acquire("b"))
        self.clock[0] += 11.0
        self.assertIsNone(lock.holder())
        self.assertTrue(lock.acquire("b"))
        self.assertEqual(lock.holder(), "b")
        self.assertFalse(lock.release("a"))
        self.assertTrue(lock.release("b"))

    def test_worker_never_deletes_personal_file(self):
        personal = self.tmp / "personal-notes.txt"
        personal.write_text("do not delete", encoding="utf-8")
        self.worker.process_task({
            "task_id": "T-p", "task_type": "sandbox_test_file",
            "payload": {"name": "check.txt", "content": "ok"},
        })
        self.assertTrue(personal.exists())
        self.assertEqual(personal.read_text(encoding="utf-8"), "do not delete")


class StopBudgetCacheTests(WorkerTestBase):
    def test_stop_file_and_flag(self):
        self.transport.push({"task_id": "T-1", "task_type": "status_check"})
        stop_path = self.worker.request_stop("user emergency stop")
        self.assertTrue(Path(stop_path).exists())
        outcome = self.worker.poll_once()
        self.assertTrue(outcome["stopped"])
        self.assertEqual(len(self.transport.pending), 1)  # not polled while stopped
        # v0.6.4: lease 없는 heartbeat 는 보내지 않는다 (서버가 LEASE_REQUIRED 로 거부)
        self.assertEqual(len(self.transport.heartbeats), 0)

        self.assertTrue(self.worker.resume())
        self.assertFalse(self.worker.is_stopped())
        outcome = self.worker.poll_once()
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["results"][0]["result"]["status"], "OK")

        # removing the STOP file externally also resumes
        self.worker.stop_flag_path().write_text("{}", encoding="utf-8")
        self.assertTrue(self.worker.is_stopped())
        self.worker.stop_flag_path().unlink()
        self.assertFalse(self.worker.is_stopped())

    def test_daily_budget_blocks_ai_calls_and_keeps_local_tasks(self):
        for index in range(3):
            result = self.worker.process_task({
                "task_id": f"T-ai-{index}", "task_type": "safe_compute",
                "payload": {"op": "sum", "numbers": [1, 2], "ai_calls": 1},
            })
            self.assertEqual(result["status"], "OK", result)
        blocked = self.worker.process_task({
            "task_id": "T-ai-blocked", "task_type": "safe_compute",
            "payload": {"op": "sum", "numbers": [1, 2], "ai_calls": 1},
        })
        self.assertEqual(blocked["status"], "WAITING_BUDGET")
        self.assertEqual(self.worker.budget.remaining(), 2)  # reserve for the user untouched
        self.worker._set_active_lease({"lease_id": "ls_budget", "fencing_token": 1, "task_id": "T-ai-0", "attempt": 1})
        heartbeat = self.worker.heartbeat(force=True)
        self.assertTrue(heartbeat["ok"])
        self.assertEqual(self.transport.heartbeats[-1]["status"], "BUDGET_NEAR_LIMIT")
        self.assertEqual(self.transport.heartbeats[-1]["lease_id"], "ls_budget")
        self.assertEqual(self.transport.heartbeats[-1]["fencing_token"], 1)
        self.worker._set_active_lease(None)
        # local deterministic task (ai_calls=0) is still allowed at zero AI cost
        local = self.worker.process_task({
            "task_id": "T-local", "task_type": "safe_compute",
            "payload": {"op": "sum", "numbers": [5, 6]},
        })
        self.assertEqual(local["status"], "OK")

    def test_ttl_cache_and_dedup_avoid_recompute(self):
        task = {"task_id": "T-cache", "task_type": "safe_compute", "dedup_key": "cache-k",
                "payload": {"op": "sum", "numbers": [1, 2, 3]}}
        first = self.worker.process_task(task)
        second = self.worker.process_task(task)
        self.assertEqual(first["status"], "OK")
        self.assertEqual(second["status"], "CACHED")
        self.assertTrue(second["cached"])
        self.assertEqual(self.worker.metrics["tasks_processed"], 1)
        self.assertEqual(self.worker.metrics["cache_hits"], 1)

    def test_delta_delivery_sends_only_changed_fields(self):
        task = {"task_id": "T-delta", "task_type": "safe_compute", "dedup_key": "delta-k",
                "payload": {"op": "sum", "numbers": [4, 5]}}
        first_result = self.worker.process_task(task)
        first_submit = self.worker.submit_result(first_result, "delta-k")
        self.assertTrue(first_submit["ok"])
        second_result = self.worker.process_task(task)
        self.assertEqual(second_result["status"], "CACHED")
        second_submit = self.worker.submit_result(second_result, "delta-k")
        envelope = self.transport.results[-1]
        self.assertTrue(envelope["partial"])
        self.assertIn("status", envelope["changed_fields"])
        self.assertLessEqual(set(envelope["delta"].keys()), {"status", "cached"})
        self.assertLess(second_submit["sent_bytes"], second_submit["full_bytes"])
        self.assertLess(self.worker.metrics["delta_bytes_sent"], self.worker.metrics["full_bytes_would_be"])

    def test_poll_once_heartbeat_and_logs_have_no_secret(self):
        self.transport.push({"task_id": "T-heart", "task_type": "status_check",
                             "lease_id": "ls_heart", "fencing_token": 4})
        outcome = self.worker.poll_once()
        self.assertTrue(outcome["ok"])
        self.assertEqual(len(self.transport.heartbeats), 1)
        heartbeat = self.transport.heartbeats[0]
        self.assertEqual(heartbeat["status"], "BUSY")
        self.assertEqual(heartbeat["listening_ports"], 0)
        self.assertEqual(heartbeat["worker_id"], "win-pc-01")
        self.assertEqual(heartbeat["agent_id"], "pickle-1")
        # v0.6.4: heartbeat 에 신원·lease·fencing 을 함께 보낸다
        self.assertEqual(heartbeat["lease_id"], "ls_heart")
        self.assertEqual(heartbeat["fencing_token"], 4)
        self.assertEqual(heartbeat["task_id"], "T-heart")
        self.assertEqual(len(self.transport.results), 1)
        sent = self.transport.results[0]
        self.assertEqual(sent["agent_id"], "pickle-1")
        self.assertEqual(sent["lease_id"], "ls_heart")
        self.assertEqual(sent["fencing_token"], 4)
        log_path = self.work_dir / "logs" / "worker.jsonl"
        self.assertTrue(log_path.exists())
        for line in log_path.read_text(encoding="utf-8").splitlines():
            json.loads(line)

    def test_poll_failure_uses_bounded_backoff(self):
        self.transport.fail_next_poll = 1
        first = self.worker.poll_once()
        self.assertFalse(first["ok"])
        self.assertEqual(first["backoff_seconds"], 30.0)
        second = self.worker.poll_once()
        self.assertTrue(second["ok"])

    def test_run_forever_iterations_and_sleep(self):
        waits = []
        self.transport.push({"task_id": "T-loop-1", "task_type": "status_check"})
        self.transport.push({"task_id": "T-loop-2", "task_type": "status_check"})
        worker = LocalWorker(self.config, self.transport, probe=self.probe,
                             clock=lambda: self.clock[0], sleep=waits.append)
        metrics = worker.run_forever(max_iterations=2)
        self.assertEqual(metrics["tasks_processed"], 2)
        self.assertEqual(waits, [30.0])


class QueueTransportTests(WorkerTestBase):
    def test_normalize_attempt_validation(self):
        self.assertEqual(normalize_attempt(None), 1)
        self.assertEqual(normalize_attempt(""), 1)
        self.assertEqual(normalize_attempt(4), 4)
        self.assertEqual(normalize_attempt("2"), 2)
        for bad in (0, -3, "abc", True, 1.5):
            with self.assertRaises(QueueError):
                normalize_attempt(bad)

    def test_resolve_token_and_repr_hides_token(self):
        with self.assertRaises(QueueAuthError):
            resolve_token("AI_LAB_WORKER_TOKEN", environ={})
        token = "secret-token-value"
        self.assertEqual(resolve_token("AI_LAB_WORKER_TOKEN", environ={"AI_LAB_WORKER_TOKEN": token}), token)
        transport = HttpQueueTransport("https://queue.example/api", token)
        self.assertNotIn(token, repr(transport))

    def test_plain_http_allowed_only_for_loopback(self):
        with self.assertRaises(ValueError):
            HttpQueueTransport("http://queue.example/api", "t")
        HttpQueueTransport("http://127.0.0.1:8787/api", "t")
        HttpQueueTransport("https://queue.example/api", "t")

    def test_transport_sends_bearer_header_and_parses_tasks(self):
        captured = []

        class FakeResponse:
            def __init__(self, body):
                self.body = json.dumps(body).encode("utf-8")

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(request, timeout=None):
            captured.append({
                "url": request.full_url,
                "auth": request.get_header("Authorization"),
                "method": request.get_method(),
            })
            if request.get_method() == "GET":
                return FakeResponse({"tasks": [
                    {"task_id": "T-1", "task_type": "status_check"},
                    {"task_id": "T-2", "task_type": "status_check", "attempt": 3},
                ]})
            return FakeResponse({"ok": True})

        transport = HttpQueueTransport("https://queue.example/api", "tok-123", opener=opener)
        tasks = transport.poll("win-pc-01", limit=2)
        self.assertEqual(tasks[0]["task_id"], "T-1")
        self.assertEqual(tasks[0]["attempt"], 1)
        self.assertEqual(tasks[1]["attempt"], 3)
        self.assertEqual(captured[0]["auth"], "Bearer tok-123")
        parsed = urlparse(captured[0]["url"])
        self.assertEqual(parsed.path, "/api/tasks")
        transport.heartbeat("win-pc-01", {"status": "IDLE"})
        transport.submit("win-pc-01", {"task_id": "T-2", "attempt": 3})
        self.assertEqual([item["method"] for item in captured], ["GET", "POST", "POST"])

    def test_submit_always_carries_attempt(self):
        sent = []

        class FakeResponse:
            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(request, timeout=None):
            sent.append(json.loads(request.data.decode("utf-8")))
            return FakeResponse()

        transport = HttpQueueTransport("https://queue.example/api", "tok", opener=opener)
        transport.submit("win-pc-01", {"task_id": "T-1"})
        transport.submit("win-pc-01", {"task_id": "T-2", "attempt": 2})
        self.assertEqual(sent[0]["attempt"], 1)
        self.assertEqual(sent[1]["attempt"], 2)

    def test_body_auth_mode_for_apps_script(self):
        """Apps Script 웹앱은 헤더를 읽을 수 없으므로 auth_mode=body 는 토큰을 POST JSON 본문에만 보낸다."""
        captured = []

        class FakeResponse:
            def read(self):
                return b'{"ok": true, "tasks": []}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(request, timeout=None):
            captured.append({
                "url": request.full_url,
                "auth": request.get_header("Authorization"),
                "body": json.loads(request.data.decode("utf-8")) if request.data else None,
                "method": request.get_method(),
            })
            return FakeResponse()

        with self.assertRaises(ValueError):
            HttpQueueTransport("https://queue.example/api", "tok", auth_mode="cookie")

        transport = HttpQueueTransport("https://queue.example/api", "tok-body", opener=opener, auth_mode="body")
        transport.poll("win-pc-01", limit=1)
        transport.heartbeat("win-pc-01", {"status": "IDLE"})
        transport.submit("win-pc-01", {"task_id": "T-1", "attempt": 2})
        # poll 은 POST /tasks 이고, 토큰은 URL 쿼리가 아니라 본문에만 있다
        self.assertEqual(captured[0]["method"], "POST")
        self.assertTrue(captured[0]["url"].endswith("/tasks"), captured[0]["url"])
        self.assertNotIn("tok-body", captured[0]["url"])
        self.assertNotIn("worker_token", captured[0]["url"])
        self.assertEqual(captured[0]["body"]["worker_token"], "tok-body")
        self.assertEqual(captured[0]["body"]["worker_id"], "win-pc-01")
        self.assertEqual(captured[0]["body"]["limit"], 1)
        for item in captured:
            self.assertIsNone(item["auth"], "body 모드에서는 Authorization 헤더를 보내지 않는다")
            self.assertNotIn("tok-body", item["url"])
        self.assertEqual(captured[1]["method"], "POST")
        self.assertEqual(captured[1]["body"]["worker_token"], "tok-body")
        self.assertEqual(captured[2]["body"]["worker_token"], "tok-body")
        self.assertEqual(captured[2]["body"]["attempt"], 2)
        self.assertNotIn("tok-body", repr(transport))

        # header 모드는 기존대로 GET /tasks + Authorization: Bearer (쿼리 토큰 없음)
        captured.clear()
        header_transport = HttpQueueTransport("https://queue.example/api", "tok-header", opener=opener)
        header_transport.poll("win-pc-01", limit=2)
        self.assertEqual(captured[0]["method"], "GET")
        self.assertIn("worker_id=win-pc-01", captured[0]["url"])
        self.assertIn("limit=2", captured[0]["url"])
        self.assertNotIn("worker_token", captured[0]["url"])
        self.assertNotIn("tok-header", captured[0]["url"])
        self.assertEqual(captured[0]["auth"], "Bearer tok-header")
        self.assertIsNone(captured[0]["body"])

    def test_auth_mode_config_validation(self):
        config = WorkerConfig(work_dir=str(self.work_dir), auth_mode="body")
        self.assertEqual(config.auth_mode, "body")
        with self.assertRaises(ValueError):
            WorkerConfig(work_dir=str(self.work_dir), auth_mode="query")

    def test_worker_source_never_listens_on_socket(self):
        source = (Path(__file__).resolve().parents[1] / "worker").rglob("*.py")
        for path in source:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("socket.bind", text, path.name)
            self.assertNotIn("HTTPServer", text, path.name)
            self.assertNotIn(".listen(", text, path.name)


class Hardening037WorkerTests(WorkerTestBase):
    """GPT-DEV-037: 워커가 모든 결과·하트비트에 agent_id/worker_id/lease_id/fencing_token 을 일관되게 보낸다."""

    def _leased_task(self, **overrides):
        task = {
            "task_id": "T-037", "task_type": "safe_compute",
            "payload": {"op": "mean", "numbers": [1, 2, 6]},
            "dedup_key": "task-037-dedup", "attempt": 1,
            "lease_id": "wl_lease_1", "fencing_token": 11,
        }
        task.update(overrides)
        return task

    def test_heartbeat_requires_active_lease(self):
        self.assertIsNone(self.worker.heartbeat(force=True))
        self.assertEqual(self.transport.heartbeats, [])
        self.worker._set_active_lease(self._leased_task())
        response = self.worker.heartbeat(force=True)
        self.assertTrue(response["ok"])
        hb = self.transport.heartbeats[-1]
        self.assertEqual(hb["worker_id"], "win-pc-01")
        self.assertEqual(hb["agent_id"], "pickle-1")
        self.assertEqual(hb["lease_id"], "wl_lease_1")
        self.assertEqual(hb["fencing_token"], 11)
        self.assertEqual(hb["task_id"], "T-037")

    def test_result_carries_identity_lease_fencing_and_dedup(self):
        result = self.worker.process_task(self._leased_task())
        self.assertEqual(result["worker_id"], "win-pc-01")
        self.assertEqual(result["agent_id"], "pickle-1")
        self.assertEqual(result["lease_id"], "wl_lease_1")
        self.assertEqual(result["fencing_token"], 11)
        self.assertEqual(result["dedup_key"], "task-037-dedup")
        submit = self.worker.submit_result(result, "task-037-dedup")
        self.assertTrue(submit["ok"])
        sent = self.transport.results[-1]
        self.assertEqual(sent["lease_id"], "wl_lease_1")
        self.assertEqual(sent["fencing_token"], 11)
        self.assertEqual(sent["agent_id"], "pickle-1")
        self.assertEqual(sent["worker_id"], "win-pc-01")
        self.assertEqual(sent["dedup_key"], "task-037-dedup")

    def test_delta_resend_keeps_lease_fields(self):
        task = self._leased_task()
        first = self.worker.process_task(task)
        self.worker.submit_result(first, "task-037-dedup")
        second = self.worker.process_task(task)
        self.assertEqual(second["status"], "CACHED")
        self.worker.submit_result(second, "task-037-dedup")
        envelope = self.transport.results[-1]
        self.assertTrue(envelope["partial"])
        self.assertEqual(envelope["lease_id"], "wl_lease_1")
        self.assertEqual(envelope["fencing_token"], 11)
        self.assertEqual(envelope["agent_id"], "pickle-1")
        self.assertEqual(envelope["worker_id"], "win-pc-01")
        self.assertEqual(envelope["dedup_key"], "task-037-dedup")
        self.assertLessEqual(set(envelope["delta"].keys()), {"status", "cached"})

    def test_cached_result_is_restamped_with_current_lease_on_retry(self):
        first_task = self._leased_task()
        first = self.worker.process_task(first_task)
        self.worker.submit_result(first, "task-037-dedup")
        retry = self._leased_task(attempt=2, lease_id="wl_lease_2", fencing_token=12)
        second = self.worker.process_task(retry)
        self.assertEqual(second["status"], "CACHED")
        self.assertEqual(second["lease_id"], "wl_lease_2")
        self.assertEqual(second["fencing_token"], 12)
        self.assertEqual(second["attempt"], 2)
        self.worker.submit_result(second, "task-037-dedup")
        sent = self.transport.results[-1]
        self.assertEqual(sent["lease_id"], "wl_lease_2")
        self.assertEqual(sent["fencing_token"], 12)
        self.assertNotIn("wl_lease_1", json.dumps(sent))


class Hardening038WorkerTests(WorkerTestBase):
    """GPT-DEV-038: delta 봉투에도 status·lease_id·fencing_token 을 최상위로 유지한다."""

    def _leased_task(self, **overrides):
        task = {
            "task_id": "T-038", "task_type": "safe_compute",
            "payload": {"op": "sum", "numbers": [4, 5]},
            "dedup_key": "task-038-dedup", "attempt": 1,
            "lease_id": "wl_lease_038", "fencing_token": 21,
        }
        task.update(overrides)
        return task

    def test_full_result_always_has_status(self):
        result = self.worker.process_task(self._leased_task())
        self.assertEqual(result["status"], "OK")
        self.worker.submit_result(result, "task-038-dedup")
        sent = self.transport.results[-1]
        self.assertEqual(sent["status"], "OK")
        self.assertEqual(sent["lease_id"], "wl_lease_038")
        self.assertEqual(sent["fencing_token"], 21)

    def test_delta_envelope_carries_top_level_status_lease_and_fencing(self):
        task = self._leased_task()
        first = self.worker.process_task(task)
        self.worker.submit_result(first, "task-038-dedup")
        second = self.worker.process_task(task)
        self.assertEqual(second["status"], "CACHED")
        self.worker.submit_result(second, "task-038-dedup")
        envelope = self.transport.results[-1]
        self.assertTrue(envelope["partial"])
        # 서버는 status 를 필수로 검증한다 — delta 봉투에도 최상위 status 가 있어야 한다
        self.assertEqual(envelope["status"], "CACHED")
        self.assertEqual(envelope["lease_id"], "wl_lease_038")
        self.assertEqual(envelope["fencing_token"], 21)
        self.assertEqual(envelope["dedup_key"], "task-038-dedup")
        self.assertEqual(envelope["worker_id"], "win-pc-01")
        self.assertEqual(envelope["agent_id"], "pickle-1")

    def test_cached_result_delta_keeps_status_after_lease_change(self):
        first = self.worker.process_task(self._leased_task())
        self.worker.submit_result(first, "task-038-dedup")
        retry = self.worker.process_task(self._leased_task(attempt=2, lease_id="wl_lease_039", fencing_token=22))
        self.assertEqual(retry["status"], "CACHED")
        self.worker.submit_result(retry, "task-038-dedup")
        envelope = self.transport.results[-1]
        self.assertEqual(envelope["status"], "CACHED")
        self.assertEqual(envelope["lease_id"], "wl_lease_039")
        self.assertEqual(envelope["fencing_token"], 22)


class RemoteTrial036Tests(WorkerTestBase):
    """GPT-DEV-036: single safe_compute trial (mean [1,2,6] = 3.0) with the bridge task shape."""

    def _trial_task(self, **overrides):
        task = {
            "task_id": "T-036-TRIAL-01",
            "task_type": "safe_compute",
            "payload": {"op": "mean", "numbers": [1, 2, 6]},
            "dedup_key": "task-0000000000000360",
            "attempt": 1,
            "lease_id": "wl_trial00000000000001",
            "fencing_token": 7,
            "lease_expires_at": "2026-12-16 19:30",
        }
        task.update(overrides)
        return task

    def test_bridge_safe_compute_mean_1_2_6_returns_3_0_with_lease_and_fencing(self):
        self.transport.push(self._trial_task())
        outcome = self.worker.poll_once()
        self.assertTrue(outcome["ok"])
        self.assertFalse(outcome["stopped"])
        self.assertEqual(len(outcome["results"]), 1)
        item = outcome["results"][0]
        self.assertEqual(item["result"]["status"], "OK")
        self.assertEqual(item["result"]["result"], {"op": "mean", "result": 3.0, "count": 3})
        self.assertEqual(item["result"]["attempt"], 1)
        self.assertTrue(item["submit"]["ok"])
        sent = self.transport.results[-1]
        self.assertEqual(sent["task_id"], "T-036-TRIAL-01")
        self.assertEqual(sent["worker_id"], "win-pc-01")
        self.assertEqual(sent["lease_id"], "wl_trial00000000000001")
        self.assertEqual(sent["fencing_token"], 7)
        self.assertEqual(sent["attempt"], 1)
        self.assertEqual(sent["status"], "OK")
        self.assertEqual(sent["result"]["result"], 3.0)

    def test_same_dedup_key_is_served_from_cache_without_recompute(self):
        self.transport.push(self._trial_task())
        first = self.worker.poll_once()
        self.assertEqual(first["results"][0]["result"]["status"], "OK")
        self.transport.push(self._trial_task())
        second = self.worker.poll_once()
        cached = second["results"][0]["result"]
        self.assertEqual(cached["status"], "CACHED")
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["result"]["result"], 3.0)
        self.assertEqual(self.worker.metrics["tasks_processed"], 1)
        self.assertEqual(self.worker.metrics["cache_hits"], 1)

    def test_safe_compute_requires_numbers_key_not_values(self):
        # brief 의 {"values": [...]} 표기는 실제 핸들러 키가 아니다: 반드시 numbers 를 쓴다.
        self.transport.push(self._trial_task(task_id="T-036-WRONG",
                                           payload={"op": "mean", "values": [1, 2, 6]}))
        outcome = self.worker.poll_once()
        result = outcome["results"][0]["result"]
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn("numbers", result["error"])
        self.assertEqual(result["result"], {})

    def test_server_stop_blocks_trial_execution_and_creates_stop_file(self):
        self.transport.push(self._trial_task())
        self.transport.server_stop = True
        outcome = self.worker.poll_once()
        self.assertEqual(outcome, {"ok": True, "stopped": True, "server_stop": True, "results": []})
        self.assertTrue((self.work_dir / "STOP").exists())
        self.assertEqual(self.transport.results, [])
        self.assertEqual(self.worker.metrics["tasks_processed"], 0)
        # 로컬 STOP 파일이 생기면 서버 stop 이 풀려도 다시 폴링하지 않는다
        self.transport.server_stop = False
        again = self.worker.poll_once()
        self.assertEqual(again, {"ok": True, "stopped": True, "results": []})

    def test_poll_sends_worker_id_and_agent_id_target(self):
        seen = {}

        class RecordingTransport(InMemoryQueueTransport):
            def poll(self, worker_id, *, limit=1, agent_id=""):
                seen.update(worker_id=worker_id, agent_id=agent_id, limit=limit)
                return []

        worker = LocalWorker(self.config, RecordingTransport(), probe=self.probe,
                             clock=lambda: self.clock[0], sleep=lambda _seconds: None)
        outcome = worker.poll_once()
        self.assertTrue(outcome["ok"])
        self.assertEqual(seen, {"worker_id": "win-pc-01", "agent_id": "pickle-1", "limit": 1})


if __name__ == "__main__":
    unittest.main()
