"""GPT-DEV-038: Windows autostart task XML + safe restart supervisor (worker/autostart.py)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from worker import autostart

REPO_ROOT = Path(__file__).resolve().parents[1]


class TaskXmlTests(unittest.TestCase):
    def test_generated_xml_is_valid_non_admin_per_user_watchdog(self):
        xml = autostart.build_task_xml(
            task_name="AiLabWorker", python_exe="pythonw.exe",
            config_path=r"C:\Users\me\AppData\Local\AiLabWorker\config.json",
            work_dir=r"C:\Users\me\AppData\Local\AiLabWorker", interval_minutes=5,
        )
        result = autostart.validate_task_xml(xml)
        self.assertTrue(result["ok"])
        self.assertEqual(result["run_level"], "LeastPrivilege")
        self.assertEqual(result["logon_type"], "InteractiveToken")
        self.assertEqual(result["interval"], "PT5M")
        self.assertEqual(result["multiple_instances"], "IgnoreNew")
        self.assertIn("worker.autostart --run", xml)
        self.assertIn("<LogonTrigger>", xml)
        self.assertIn("<Repetition>", xml)
        self.assertNotIn("HighestAvailable", xml)
        self.assertNotIn("RunAsAdministrator", xml)

    def test_validate_rejects_admin_elevation_and_missing_settings(self):
        xml = autostart.build_task_xml(
            config_path="/tmp/config.json", work_dir="/tmp/AiLabWorker", interval_minutes=5,
        )
        bad = xml.replace("LeastPrivilege", "HighestAvailable")
        with self.assertRaises(autostart.AutostartError):
            autostart.validate_task_xml(bad)
        bad2 = xml.replace("IgnoreNew", "Parallel")
        with self.assertRaises(autostart.AutostartError):
            autostart.validate_task_xml(bad2)
        bad3 = xml.replace("PT5M", "PT9999X")
        with self.assertRaises(autostart.AutostartError):
            autostart.validate_task_xml(bad3)
        with self.assertRaises(autostart.AutostartError):
            autostart.validate_task_xml("<not-a-task/>")

    def test_build_rejects_unsafe_inputs(self):
        with self.assertRaises(autostart.AutostartError):
            autostart.build_task_xml(task_name="bad name; rm", config_path="/c", work_dir="/w")
        with self.assertRaises(autostart.AutostartError):
            autostart.build_task_xml(config_path="/c", work_dir="/w", interval_minutes=0)
        with self.assertRaises(autostart.AutostartError):
            autostart.build_task_xml(config_path="", work_dir="/w")

    def test_plan_dry_run_does_not_touch_disk(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name) / "AiLabWorker"
        plan = autostart.plan_dry_run(work_dir=str(work), config_path=str(work / "config.json"))
        self.assertTrue(plan["ok"] and plan["dry_run"] and plan["xml_valid"])
        self.assertFalse(work.exists(), "dry-run must not create folders/locks")

    def test_cli_task_xml_and_dry_run(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        xml_path = Path(tmp.name) / "task.xml"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = autostart.main([
                "--task-xml", "--xml-out", str(xml_path),
                "--work-dir", str(Path(tmp.name) / "work"), "--config", str(Path(tmp.name) / "work/config.json"),
            ])
        self.assertEqual(code, 0)
        self.assertTrue(xml_path.is_file())
        self.assertTrue(json.loads(buf.getvalue())["validation"]["ok"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = autostart.main(["--dry-run", "--work-dir", str(Path(tmp.name) / "work2")])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(buf.getvalue())["dry_run"])


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name) / "AiLabWorker"
        self.work.mkdir()
        self.config = self.work / "config.json"
        self.config.write_text("{}", encoding="utf-8")
        self.clock = [1000.0]
        self.sleeps = []

    def _supervisor(self, exits, **kw):
        self.remaining = list(exits)

        def spawn():
            value = self.remaining.pop(0) if self.remaining else 0
            return value

        return autostart.Supervisor(
            self.work, self.config, spawn=spawn,
            sleep=lambda s: self.sleeps.append(s),
            clock=lambda: self.clock[0],
            **kw,
        )

    def test_normal_exit_returns_ok_and_releases_lock(self):
        sup = self._supervisor([0])
        result = sup.run()
        self.assertEqual(result["action"], "exited")
        self.assertEqual(result["starts"], 1)
        self.assertEqual(result["restarts"], 0)
        self.assertFalse((self.work / autostart.LOCK_FILENAME).exists())

    def test_abnormal_exit_restarts_bounded_with_backoff_then_succeeds(self):
        sup = self._supervisor([1, 2, 0], backoff_seconds=(5, 15, 45))
        result = sup.run()
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "exited")
        self.assertEqual(result["starts"], 3)
        self.assertEqual(result["restarts"], 2)
        self.assertEqual(self.sleeps, [5, 15])

    def test_restart_limit_opens_circuit_and_writes_stop(self):
        sup = self._supervisor([1, 1, 1, 1], max_restarts=2, backoff_seconds=(1, 2, 4))
        result = sup.run()
        self.assertFalse(result["ok"])
        self.assertEqual(result["action"], "circuit_open")
        self.assertEqual(result["starts"], 3)
        self.assertEqual(result["restarts"], 2)
        self.assertEqual(self.sleeps, [1, 2])
        self.assertTrue((self.work / autostart.STOP_FILENAME).is_file())
        self.assertFalse((self.work / autostart.LOCK_FILENAME).exists())

    def test_stop_file_prevents_any_start(self):
        (self.work / autostart.STOP_FILENAME).write_text("stop", encoding="utf-8")
        called = []
        sup = autostart.Supervisor(self.work, self.config, spawn=lambda: called.append(1) or 0, sleep=lambda s: None)
        result = sup.run()
        self.assertEqual(result["action"], "stopped")
        self.assertEqual(called, [])

    def test_active_lock_is_respected_and_stale_lock_reclaimed(self):
        lock_path = self.work / autostart.LOCK_FILENAME
        lock_path.write_text(json.dumps({"pid": __import__("os").getpid(), "at": 1000.0}), encoding="utf-8")
        called = []
        sup = autostart.Supervisor(
            self.work, self.config, spawn=lambda: called.append(1) or 0, sleep=lambda s: None,
            clock=lambda: 1000.0,
        )
        result = sup.run()
        self.assertEqual(result["action"], "already_running")
        self.assertEqual(called, [])

        # stale lock (old timestamp) is reclaimed
        lock_path.write_text(json.dumps({"pid": 999999, "at": 10.0}), encoding="utf-8")
        result = autostart.acquire_lock(self.work, now=5000.0, stale_seconds=900.0, pid_alive=lambda pid: False)
        self.assertTrue(result["acquired"])
        self.assertTrue(result["stale_reclaimed"])
        autostart.release_lock(self.work)


class SingleInstanceLockTests(unittest.TestCase):
    """GPT-DEV-039: a live owner must never lose the lock (no duplicate worker)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name) / "AiLabWorker"
        self.work.mkdir()
        self.lock_path = self.work / autostart.LOCK_FILENAME

    def test_live_owner_keeps_lock_even_after_stale_window(self):
        # a 24h worker runs for hours: age far beyond stale_seconds, PID alive
        self.lock_path.write_text(json.dumps({"pid": 4242, "at": 1.0}), encoding="utf-8")
        result = autostart.acquire_lock(
            self.work, now=100000.0, stale_seconds=900.0, pid_alive=lambda pid: pid == 4242
        )
        self.assertFalse(result["acquired"])
        self.assertEqual(result["reason"], "already_running")
        self.assertEqual(result["pid"], 4242)
        self.assertGreater(result["age_seconds"], 900)
        # the lock still belongs to the live owner and was not rewritten
        self.assertEqual(json.loads(self.lock_path.read_text(encoding="utf-8"))["pid"], 4242)

    def test_dead_pid_lock_is_reclaimed_immediately(self):
        self.lock_path.write_text(json.dumps({"pid": 999999, "at": 1000.0}), encoding="utf-8")
        result = autostart.acquire_lock(
            self.work, now=1001.0, stale_seconds=900.0, pid_alive=lambda pid: False
        )
        self.assertTrue(result["acquired"])
        self.assertTrue(result["stale_reclaimed"])
        self.assertEqual(json.loads(self.lock_path.read_text(encoding="utf-8"))["pid"], __import__("os").getpid())

    def test_unreadable_lock_is_respected_inside_window_and_reclaimed_after(self):
        self.lock_path.write_text("not json", encoding="utf-8")
        fresh = autostart.acquire_lock(self.work, now=time.time(), stale_seconds=900.0, pid_alive=lambda pid: False)
        self.assertFalse(fresh["acquired"])
        self.assertEqual(fresh["reason"], "lock_unreadable")
        self.assertTrue(self.lock_path.exists())
        old = autostart.acquire_lock(self.work, now=time.time() + 5000, stale_seconds=900.0, pid_alive=lambda pid: False)
        self.assertTrue(old["acquired"])
        self.assertTrue(old["stale_reclaimed"])
        autostart.release_lock(self.work)

    def test_watchdog_tick_during_long_run_does_not_start_second_worker(self):
        started = []
        inner_results = []

        def spawn():
            started.append(1)
            # the 5-minute watchdog fires while the first worker is still running
            tick = autostart.Supervisor(
                self.work, self.work / "config.json",
                spawn=lambda: started.append("duplicate") or 0, sleep=lambda s: None,
                clock=lambda: 100000.0,
            )
            inner_results.append(tick.run())
            return 0

        sup = autostart.Supervisor(
            self.work, self.work / "config.json", spawn=spawn, sleep=lambda s: None, clock=lambda: 100000.0
        )
        result = sup.run()
        self.assertEqual(result["action"], "exited")
        self.assertEqual(started, [1], "the watchdog tick must not spawn a duplicate worker")
        self.assertEqual(inner_results[0]["action"], "already_running")

    def test_stop_written_during_backoff_prevents_further_spawn(self):
        calls = []
        sleep_calls = []

        def spawn():
            calls.append(1)
            if len(calls) == 2:
                (self.work / autostart.STOP_FILENAME).write_text("stop", encoding="utf-8")
            return 1

        sup = autostart.Supervisor(
            self.work, self.work / "config.json", spawn=spawn,
            sleep=lambda s: sleep_calls.append(s), clock=lambda: 1000.0,
        )
        result = sup.run()
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "exited")
        self.assertEqual(len(calls), 2, "after STOP appears the supervisor must not spawn again")
        self.assertFalse((self.work / autostart.LOCK_FILENAME).exists())

    def test_circuit_history_survives_across_runs(self):
        # restart history is persisted, so a fresh run after a crash still opens the circuit
        for i in range(3):
            autostart.record_restart(self.work, now=1000.0 + i, reason="exit_code=1", window_seconds=3600)
        sup = autostart.Supervisor(
            self.work, self.work / "config.json", spawn=lambda: 1, sleep=lambda s: None,
            clock=lambda: 1010.0, max_restarts=3, window_seconds=3600,
        )
        result = sup.run()
        self.assertEqual(result["action"], "circuit_open")
        self.assertTrue((self.work / autostart.STOP_FILENAME).is_file())
        # the history ages out of the window -> a later run may start again
        later = autostart.Supervisor(
            self.work, self.work / "config.json", spawn=lambda: 0, sleep=lambda s: None,
            clock=lambda: 20000.0, max_restarts=3, window_seconds=3600,
        )
        (self.work / autostart.STOP_FILENAME).unlink()
        self.assertEqual(later.run()["action"], "exited")


class ExecutionLimitTests(unittest.TestCase):
    def test_task_xml_has_no_execution_time_limit(self):
        xml = autostart.build_task_xml(config_path="/tmp/config.json", work_dir="/tmp/AiLabWorker")
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
        self.assertEqual(autostart.validate_task_xml(xml)["execution_time_limit"], "PT0S")
        self.assertNotIn("RestartOnFailure", xml, "bounded restarts belong to our own Supervisor")

    def test_finite_execution_limit_is_rejected(self):
        xml = autostart.build_task_xml(config_path="/tmp/config.json", work_dir="/tmp/AiLabWorker")
        bad = xml.replace("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", "<ExecutionTimeLimit>PT10M</ExecutionTimeLimit>")
        with self.assertRaises(autostart.AutostartError) as ctx:
            autostart.validate_task_xml(bad)
        self.assertIn("ExecutionTimeLimit", str(ctx.exception))
        missing = xml.replace("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", "")
        with self.assertRaises(autostart.AutostartError):
            autostart.validate_task_xml(missing)


class LogAndStatusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name) / "AiLabWorker"
        self.work.mkdir()
        self.config = self.work / "config.json"
        self.config.write_text("{}", encoding="utf-8")

    def test_log_never_contains_tokens_or_secrets(self):
        secret_token = "tok_live_9f2a4c6e8b0d1f3a5c7e9b2d4f6a8c0e"
        path = autostart.append_log(
            self.work, "worker_exit",
            worker_token=secret_token,
            Authorization="Bearer " + secret_token,
            note=f"poll failed with worker_token={secret_token} and {secret_token}",
            exit_code=1,
        )
        text = path.read_text(encoding="utf-8")
        self.assertNotIn(secret_token, text)
        self.assertNotIn("tok_live", text)
        self.assertIn(autostart.REDACTED, text)
        entry = json.loads(text.strip())
        self.assertEqual(entry["event"], "worker_exit")
        self.assertEqual(entry["component"], "worker.autostart")
        self.assertEqual(entry["exit_code"], 1)
        self.assertEqual(entry["worker_token"], autostart.REDACTED)

    def test_supervisor_writes_event_chain(self):
        sup = autostart.Supervisor(
            self.work, self.config, spawn=lambda: 0, sleep=lambda s: None, clock=lambda: 1000.0
        )
        sup.run()
        events = [item["event"] for item in autostart.tail_log(self.work, limit=50)]
        self.assertEqual(events, ["supervisor_started", "worker_spawn", "worker_exit", "supervisor_exited"])

    def test_status_reports_clean_stop_and_live_lock(self):
        clean = autostart.status_report(self.work, now=1000.0)
        self.assertFalse(clean["stop_present"])
        self.assertFalse(clean["circuit_open"])
        self.assertEqual(clean["restart_limit"], autostart.DEFAULT_MAX_RESTARTS)

        (self.work / autostart.STOP_FILENAME).write_text(
            json.dumps({"at": "2026-12-16T10:00:00+00:00", "reason": "autostart circuit open"}), encoding="utf-8"
        )
        stopped = autostart.status_report(self.work, now=1000.0)
        self.assertTrue(stopped["stop_present"])
        self.assertIn("circuit open", stopped["stop_reason"])

        (self.work / autostart.STOP_FILENAME).unlink()
        (self.work / autostart.LOCK_FILENAME).write_text(
            json.dumps({"pid": __import__("os").getpid(), "at": 990.0}), encoding="utf-8"
        )
        locked = autostart.status_report(self.work, now=1000.0)
        self.assertTrue(locked["lock"]["present"] and locked["lock"]["alive"])
        self.assertEqual(locked["lock"]["age_seconds"], 10.0)

    def test_status_cli_exit_codes(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(autostart.main(["--status", "--work-dir", str(self.work)]), 0)
        self.assertFalse(json.loads(buf.getvalue())["stop_present"])

        (self.work / autostart.STOP_FILENAME).write_text("stop", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(autostart.main(["--status", "--work-dir", str(self.work)]), 3)

        (self.work / autostart.STOP_FILENAME).unlink()
        (self.work / autostart.LOCK_FILENAME).write_text(
            json.dumps({"pid": __import__("os").getpid(), "at": 0.0}), encoding="utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(autostart.main(["--status", "--work-dir", str(self.work)]), 4)


class WindowsScriptStaticTests(unittest.TestCase):
    def test_register_autostart_ps1_is_non_admin_and_dry_run_capable(self):
        text = (REPO_ROOT / "scripts" / "register_autostart.ps1").read_text(encoding="utf-8")
        self.assertIn("DryRun", text)
        self.assertIn("schtasks.exe", text)
        self.assertIn("worker.autostart", text)
        self.assertIn("LeastPrivilege", text)
        self.assertIn("InteractiveToken", text)
        self.assertIn("IgnoreNew", text)
        self.assertNotIn("#Requires -RunAsAdministrator", text)
        self.assertIn("HighestAvailable", text, "the script must explicitly reject HighestAvailable")
        self.assertIn("admin elevation is forbidden", text)
        for forbidden in ("Invoke-WebRequest", "Invoke-RestMethod", "Start-BitsTransfer", "curl ", "wget "):
            self.assertNotIn(forbidden, text, forbidden)
        # removal/rollback: -Remove is available and -Remove -DryRun must not call schtasks
        self.assertIn("-Remove", text)
        remove_block = text.split("if ($Remove) {", 1)[1].split("$xmlParent", 1)[0]
        self.assertIn("[DRY RUN]", remove_block)
        self.assertLess(remove_block.index("if ($DryRun)"), remove_block.index("& schtasks.exe @removeArgs"))
        self.assertIn("/Delete", remove_block)


if __name__ == "__main__":
    unittest.main()
