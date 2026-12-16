"""GPT-DEV-038: Windows autostart task XML + safe restart supervisor (worker/autostart.py)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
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


if __name__ == "__main__":
    unittest.main()
