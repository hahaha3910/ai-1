"""Tests for the PC screen-observation collector CLI and COMMAND_CENTER formatter.

Fully offline and synthetic: subprocess runs only the local CLI module, no network,
no real desktop, no OS capture API. Synthetic personal data is assembled from pieces
so the repository secret scan never sees a literal phone number or e-mail address.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab.pc_assist import collector as collector_module
from lab.pc_assist import collector_cli
from lab.pc_assist import command_center_bridge as bridge_module
from lab.pc_assist import observer_poc as observer_poc_module
from lab.pc_assist.collector import CollectorPolicy, DiscardingLocalSink, ScreenObservationCollector
from lab.pc_assist.collector_adapters import WindowsUiaOcrAdapter
from lab.pc_assist.command_center_bridge import (
    ALLOWED_EVENT_KEYS,
    CC_KIND,
    CC_SCHEMA,
    CC_SOURCE,
    CommandCenterGuardError,
    build_command_center_event,
    contains_sensitive_pattern,
    mask_window_label,
    serialize_command_center_event,
    serialize_command_center_ndjson,
    validate_command_center_event,
)
from lab.pc_assist.observer_poc import ObservationSession, SyntheticUIElement
from lab.pc_assist.synthetic_adapter import ScriptedDesktopAdapter, SyntheticWindowEvent

REPO_ROOT = Path(__file__).resolve().parents[1]

SAMPLE_PHONE = "010-" + "1234-" + "5678"
SAMPLE_EMAIL = "tester@" + "example.com"
SAMPLE_PASSWORD = "synth-" + "pw-" + "7788"
SAMPLE_TITLE = "업무 메모 - 메모장"
SENSITIVE_TITLE = "비밀번호관리자"
HEX64_SAMPLE = hashlib.sha256(b"cc-test-seed").hexdigest()
EVENT_ID_RE = re.compile(r"pcevt-[0-9a-f]{8,32}\Z")
WINDOW_LABEL_RE = re.compile(r"\[WINDOW:[0-9a-f]{16}\]\Z")

RAW_STRINGS = (
    SAMPLE_TITLE,
    SENSITIVE_TITLE,
    SAMPLE_PHONE,
    SAMPLE_EMAIL,
    SAMPLE_PASSWORD,
    "초기 메모",
    "변경 메모",
    "회의 안내",
)


class CliTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_env = dict(os.environ)
        os.environ.pop("PC_ASSIST_STOP", None)
        os.environ.pop("STOP", None)
        self._tmp = tempfile.mkdtemp(prefix="d-collector-cli-")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.work_dir = Path(self._tmp)

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved_env)

    def _env(self, **overrides: str) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("PC_ASSIST_STOP", None)
        env.pop("STOP", None)
        env["AI_LAB_WORK_DIR"] = str(self.work_dir)
        env["LOCALAPPDATA"] = str(self.work_dir / "localappdata")
        env.update(overrides)
        return env

    def _run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "lab.pc_assist.collector_cli", *args],
            cwd=str(REPO_ROOT),
            env=env if env is not None else self._env(),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def _event(self, **overrides):
        params = dict(
            window_id="win-cli-1",
            window_title=SAMPLE_TITLE,
            app_name="메모장",
            process_name="notepad.exe",
            elements=(SyntheticUIElement("e1", "내용", "Edit", "초기 메모"),),
            ocr_lines=("초기 화면",),
            pixel_hash="pixel-0",
        )
        params.update(overrides)
        return SyntheticWindowEvent(**params)

    def _delivered_result(self):
        frames = [
            self._event(),
            self._event(
                elements=(
                    SyntheticUIElement("e1", "내용", "Edit", "연락처 " + SAMPLE_PHONE),
                    SyntheticUIElement("e2", "비밀번호", "Edit", SAMPLE_PASSWORD, is_password=True),
                    SyntheticUIElement("e3", "메일", "Edit", SAMPLE_EMAIL),
                ),
                ocr_lines=("회의 안내 " + SAMPLE_PHONE,),
                pixel_hash="pixel-1",
            ),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        session = ObservationSession(
            session_id="sess-cli-deliver",
            selected_window_id="win-cli-1",
            selected_window_title=SAMPLE_TITLE,
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            stop_active=False,
            work_dir=str(self.work_dir),
            lock_checker=lambda: False,
        )
        sink = DiscardingLocalSink()
        collector = ScreenObservationCollector(
            session,
            adapter,
            policy=CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=2.0),
            sink=sink,
            lock_checker=lambda: False,
        )
        first = collector.collect_once(now_ts=1000.0)
        adapter.advance()
        second = collector.collect_once(now_ts=1001.0)
        return first, second, session


class CollectorCliStatusTests(CliTestBase):
    def test_status_json_is_fail_closed_and_read_only(self):
        completed = self._run_cli("--status", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["schema"], collector_cli.CLI_STATUS_SCHEMA)
        self.assertEqual(payload["mode"], "status")
        self.assertIs(payload["prep_phase"], True)

        stop = payload["stop"]
        self.assertIs(stop["stop_active"], True)
        self.assertIs(stop["default_locked"], True)
        self.assertIs(stop["release_supported"], False)
        self.assertEqual(stop["policy"], "STOP_DEFAULT_LOCKED_NO_RELEASE_PATH")
        self.assertIsInstance(stop["stop_file_present"], bool)
        self.assertIsInstance(stop["host_stop_signal_active"], bool)
        self.assertIs(stop["env_stop_set"], False)
        self.assertIs(stop["env_stop_signal_active"], False)

        adapter = payload["adapter"]
        self.assertEqual(adapter["name"], "windows-uia-ocr-stub")
        self.assertIs(adapter["is_live"], False)
        self.assertEqual(adapter["availability"], {"status": "STOP_ACTIVE", "reason": "STOP_ACTIVE"})
        self.assertIs(adapter["live_capture_enabled"], False)
        self.assertEqual(adapter["os_capture_calls"], 0)
        self.assertIn(adapter["probe_if_stop_released"]["status"], ("UNAVAILABLE_OFFLINE", "STOP_ACTIVE"))

        environment = payload["environment"]
        self.assertEqual(set(environment["dependencies"]), {"pywinauto", "uiautomation", "winocr"})
        for value in environment["dependencies"].values():
            self.assertIsInstance(value, bool)
        self.assertIsInstance(environment["is_windows"], bool)
        self.assertIsInstance(environment["platform"], str)

        policy = payload["policy"]
        self.assertIs(policy["raw_text_retained"], False)
        self.assertEqual(policy["raw_text_policy"], "NO_RAW_TEXT_RETENTION")
        self.assertEqual(policy["image_bytes_policy"], "ZERO_BYTE_NO_IMAGE")
        self.assertEqual(policy["cost_krw"], 0)
        self.assertEqual(policy["max_deliveries_per_session"], 1)
        self.assertIs(policy["allow_live_adapter"], False)
        self.assertIs(policy["require_live_lock_checker"], True)
        self.assertEqual(policy["allowed_processes"], [])
        self.assertIs(policy["allowed_processes_empty_fail_closed"], True)

        self.assertEqual(
            payload["guards"],
            {
                "live_capture_paths": 0,
                "os_capture_calls": 0,
                "network_calls": 0,
                "external_sends": 0,
                "file_writes": 0,
            },
        )

    def test_status_detects_stop_file_and_env_without_releasing_lock(self):
        (self.work_dir / "STOP").write_text("halt", encoding="utf-8")
        payload = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload["stop"]["stop_file_present"], True)
        self.assertIs(payload["stop"]["host_stop_signal_active"], True)
        self.assertIs(payload["stop"]["stop_active"], True)

        os.environ["PC_ASSIST_STOP"] = "1"
        empty_dir = tempfile.mkdtemp(prefix="cli-empty-")
        self.addCleanup(shutil.rmtree, empty_dir, True)
        payload_env = collector_cli.build_status(work_dir=empty_dir)
        self.assertIs(payload_env["stop"]["env_pc_assist_stop_set"], True)
        self.assertIs(payload_env["stop"]["env_pc_assist_stop_signal_active"], True)
        self.assertIs(payload_env["stop"]["host_stop_signal_active"], True)
        self.assertIs(payload_env["stop"]["stop_active"], True)

        # Even an explicit release value never changes the default STOP=TRUE lock.
        os.environ["PC_ASSIST_STOP"] = "0"
        payload_release_env = collector_cli.build_status(work_dir=empty_dir)
        self.assertIs(payload_release_env["stop"]["env_pc_assist_stop_set"], True)
        self.assertIs(payload_release_env["stop"]["env_pc_assist_stop_signal_active"], False)
        self.assertIs(payload_release_env["stop"]["stop_active"], True)
        self.assertEqual(payload_release_env["adapter"]["availability"]["status"], "STOP_ACTIVE")

    def test_status_never_calls_list_or_capture_on_windows_stub(self):
        with mock.patch.object(
            WindowsUiaOcrAdapter, "list_windows", side_effect=AssertionError("list_windows called")
        ), mock.patch.object(
            WindowsUiaOcrAdapter, "capture_window", side_effect=AssertionError("capture_window called")
        ):
            payload = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["adapter"]["os_capture_calls"], 0)

    def test_status_with_installed_dependency_probe_does_not_import(self):
        # A fake finder that reports every dependency present must not import anything.
        with mock.patch("importlib.util.find_spec", return_value=object()) as finder:
            presence = collector_cli._dependency_presence()
        self.assertEqual(presence, {"pywinauto": True, "uiautomation": True, "winocr": True})
        self.assertEqual(finder.call_count, 3)
        self.assertNotIn("pywinauto", sys.modules)
        self.assertNotIn("uiautomation", sys.modules)
        self.assertNotIn("winocr", sys.modules)


class CollectorCliDryRunTests(CliTestBase):
    def _dry_run_payload(self, **env_overrides: str) -> tuple[subprocess.CompletedProcess, dict]:
        completed = self._run_cli("--dry-run-synthetic", "--json", env=self._env(**env_overrides))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed, json.loads(completed.stdout)

    def test_dry_run_summary_stats(self):
        completed, payload = self._dry_run_payload()
        self.assertIs(payload["ok"], True)
        self.assertEqual(payload["schema"], collector_cli.CLI_DRYRUN_SCHEMA)
        self.assertEqual(payload["mode"], "dry_run_synthetic")
        self.assertEqual(payload["delivered"], 2)
        self.assertEqual(payload["blocked"], 3)
        self.assertEqual(payload["debounced"], 1)
        self.assertEqual(payload["revoked"], 3)
        self.assertEqual(payload["baseline"], 2)
        self.assertEqual(payload["cost_krw"], 0)
        self.assertIs(payload["raw_text_retained"], False)
        self.assertIs(payload["external_send"], False)
        self.assertIs(payload["live_capture"], False)
        self.assertIs(payload["all_steps_passed"], True)
        self.assertIs(payload["host_stop_signal_active"], False)
        self.assertEqual(payload["adapter"]["name"], "scripted-synthetic")
        self.assertIs(payload["adapter"]["is_live"], False)
        self.assertEqual(payload["adapter"]["os_capture_calls"], 0)
        self.assertEqual(payload["stop_active_default"], True)

    def test_dry_run_scenario_steps_in_order(self):
        _, payload = self._dry_run_payload()
        steps = payload["steps"]
        self.assertEqual(
            [step["step"] for step in steps],
            ["normal_capture", "sensitive_window_blocked", "debounce", "stop_blocked", "restart_fail_closed"],
        )
        self.assertTrue(all(step["pass"] is True for step in steps))

        normal, sensitive, debounce, stop_step, restart = steps
        self.assertEqual(normal["actual_statuses"], ["BASELINE", "DELIVERED"])
        self.assertEqual(normal["sink_delivered_count"], 1)
        self.assertIs(normal["sink_retained_raw"], False)
        self.assertRegex(normal["results"][1]["payload_sha256"], r"[0-9a-f]{64}\Z")

        self.assertEqual(sensitive["actual_statuses"], ["BLOCKED"])
        self.assertEqual(sensitive["actual_reason"], "SENSITIVE_WINDOW_BLOCKED")
        self.assertIs(sensitive["session_revoked"], True)
        self.assertEqual(sensitive["adapter_capture_calls"], 0)

        self.assertEqual(debounce["actual_statuses"], ["BASELINE", "DELIVERED", "DEBOUNCED"])
        self.assertEqual(debounce["actual_reason"], "DUPLICATE_EVENT")

        self.assertEqual(stop_step["actual_statuses"], ["BLOCKED"])
        self.assertEqual(stop_step["actual_reason"], "STOP_ACTIVE")
        self.assertEqual(stop_step["adapter_list_calls"], 0)
        self.assertEqual(stop_step["adapter_capture_calls"], 0)
        self.assertIs(stop_step["session_revoked"], True)

        self.assertEqual(restart["actual_statuses"], ["BLOCKED"])
        self.assertEqual(restart["actual_reason"], "STOP_ACTIVE")
        self.assertIs(restart["restart_stop_active"], True)
        self.assertIs(restart["restart_consent_granted"], False)
        self.assertIs(restart["restart_indicator_visible"], False)
        self.assertEqual(restart["adapter_list_calls"], 0)
        self.assertEqual(restart["adapter_capture_calls"], 0)

        self.assertEqual(payload["stop_stage_list_calls"], 0)
        self.assertEqual(payload["stop_stage_capture_calls"], 0)

    def test_dry_run_output_contains_no_raw_text_or_pii(self):
        completed, payload = self._dry_run_payload()
        stdout = completed.stdout
        for raw in RAW_STRINGS:
            self.assertNotIn(raw, stdout, f"raw text leaked: {raw!r}")
        self.assertNotIn("@", stdout)
        self.assertNotIn("010-1234", stdout)
        self.assertTrue(stdout.isascii())
        self.assertIs(payload["raw_text_retained"], False)
        self.assertEqual(payload["command_center"]["guard"], {"raw_text_leaks": 0, "secret_pattern_leaks": 0, "pii_leaks": 0})

    def test_dry_run_command_center_events_and_ndjson_are_validated(self):
        _, payload = self._dry_run_payload()
        cc = payload["command_center"]
        self.assertEqual(cc["schema"], CC_SCHEMA)
        self.assertEqual(cc["event_count"], 5)
        events = cc["events"]
        self.assertEqual(len(events), 5)
        for event in events:
            self.assertEqual(set(event), ALLOWED_EVENT_KEYS)
            validate_command_center_event(event)
            self.assertEqual(event["schema"], CC_SCHEMA)
            self.assertEqual(event["kind"], CC_KIND)
            self.assertEqual(event["source"], CC_SOURCE)
            self.assertEqual(event["cost_krw"], 0)
            self.assertIs(event["raw_text_retained"], False)
            self.assertRegex(event["event_id"], EVENT_ID_RE)
            self.assertRegex(event["window_label_masked"], WINDOW_LABEL_RE)
            if event["status"] == "DELIVERED":
                self.assertRegex(event["masked_sha256"], r"[0-9a-f]{64}\Z")
                self.assertGreater(event["byte_count"], 0)
        self.assertEqual(len({event["event_id"] for event in events}), 5)
        self.assertEqual([e["status"] for e in events], ["DELIVERED", "BLOCKED", "DEBOUNCED", "BLOCKED", "BLOCKED"])

        ndjson = cc["ndjson"]
        self.assertTrue(ndjson.endswith("\n"))
        self.assertTrue(ndjson.isascii())
        lines = ndjson.splitlines()
        self.assertEqual(len(lines), 5)
        for line, event in zip(lines, events):
            self.assertEqual(json.loads(line), event)

    def test_dry_run_in_process_same_summary(self):
        payload = collector_cli.run_synthetic_dry_run(work_dir=str(self.work_dir))
        self.assertIs(payload["all_steps_passed"], True)
        self.assertEqual(payload["delivered"], 2)
        self.assertEqual(payload["blocked"], 3)
        self.assertEqual(payload["debounced"], 1)
        self.assertEqual(payload["revoked"], 3)
        self.assertEqual(payload["cost_krw"], 0)
        self.assertIs(payload["raw_text_retained"], False)

    def test_dry_run_host_stop_env_forces_stop_active_and_zero_capture(self):
        completed, payload = self._dry_run_payload(PC_ASSIST_STOP="1")
        self.assertIs(payload["host_stop_signal_active"], True)
        self.assertEqual(payload["delivered"], 0)
        self.assertEqual(payload["debounced"], 0)
        self.assertIs(payload["all_steps_passed"], False)
        for step in payload["steps"]:
            self.assertEqual(step["adapter_capture_calls"], 0, step["step"])
            self.assertEqual(step["adapter_list_calls"], 0, step["step"])
        # The STOP-block step and restart step still block with STOP_ACTIVE.
        by_name = {step["step"]: step for step in payload["steps"]}
        self.assertEqual(by_name["stop_blocked"]["actual_reason"], "STOP_ACTIVE")
        self.assertEqual(by_name["restart_fail_closed"]["actual_reason"], "STOP_ACTIVE")
        self.assertNotIn("010-1234", completed.stdout)
        self.assertEqual(payload["cost_krw"], 0)
        self.assertIs(payload["raw_text_retained"], False)

    def test_dry_run_stop_file_in_work_dir_blocks_before_capture(self):
        (self.work_dir / "STOP").write_text("halt", encoding="utf-8")
        payload = collector_cli.run_synthetic_dry_run(work_dir=str(self.work_dir))
        self.assertIs(payload["host_stop_signal_active"], True)
        self.assertEqual(payload["delivered"], 0)
        self.assertEqual(payload["debounced"], 0)
        for step in payload["steps"]:
            self.assertEqual(step["adapter_capture_calls"], 0, step["step"])
            self.assertEqual(step["adapter_list_calls"], 0, step["step"])

    def test_cli_dry_run_work_dir_stop_file_blocks_before_capture(self):
        # PKL3-RP-058 F-11: --dry-run-synthetic --work-dir must honor that directory's STOP.
        (self.work_dir / "STOP").write_text("halt", encoding="utf-8")
        completed = self._run_cli("--dry-run-synthetic", "--json", "--work-dir", str(self.work_dir))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["mode"], "dry_run_synthetic")
        self.assertIs(payload["host_stop_signal_active"], True)
        self.assertEqual(payload["delivered"], 0)
        self.assertEqual(payload["debounced"], 0)
        self.assertIs(payload["all_steps_passed"], False)
        self.assertEqual(payload["stop_stage_list_calls"], 0)
        self.assertEqual(payload["stop_stage_capture_calls"], 0)
        for step in payload["steps"]:
            self.assertEqual(step["adapter_list_calls"], 0, step["step"])
            self.assertEqual(step["adapter_capture_calls"], 0, step["step"])
            self.assertTrue(
                all(status in ("BLOCKED", "CONSENT_REVOKED") for status in step["actual_statuses"]),
                (step["step"], step["actual_statuses"]),
            )
        self.assertEqual(payload["cost_krw"], 0)
        self.assertIs(payload["raw_text_retained"], False)

    def test_cli_dry_run_work_dir_without_stop_is_normal_and_untouched(self):
        (self.work_dir / "sentinel.txt").write_text("keep", encoding="utf-8")
        completed = self._run_cli("--dry-run-synthetic", "--json", "--work-dir", str(self.work_dir))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertIs(payload["host_stop_signal_active"], False)
        self.assertEqual(payload["delivered"], 2)
        self.assertIs(payload["all_steps_passed"], True)
        self.assertEqual(sorted(path.name for path in self.work_dir.iterdir()), ["sentinel.txt"])
        in_process = collector_cli.run_synthetic_dry_run(work_dir=str(self.work_dir))
        for key in ("delivered", "blocked", "debounced", "revoked", "baseline", "all_steps_passed"):
            self.assertEqual(payload[key], in_process[key], key)
        self.assertEqual(
            [step["actual_statuses"] for step in payload["steps"]],
            [step["actual_statuses"] for step in in_process["steps"]],
        )

    def test_cli_status_and_dry_run_detect_generic_stop_env(self):
        # PKL3-RP-058 F-03: STOP=TRUE env is a fail-closed STOP source like PC_ASSIST_STOP.
        for value in ("TRUE", "true", "1", "yes", "on"):
            env = self._env(STOP=value)
            status = self._run_cli("--status", "--json", env=env)
            self.assertEqual(status.returncode, 0, status.stderr)
            stop = json.loads(status.stdout)["stop"]
            self.assertIs(stop["env_stop_set"], True, value)
            self.assertIs(stop["env_stop_signal_active"], True, value)
            self.assertIs(stop["host_stop_signal_active"], True, value)
            self.assertIs(stop["stop_active"], True, value)
        env = self._env(STOP="TRUE")
        dry = self._run_cli("--dry-run-synthetic", "--json", env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        payload = json.loads(dry.stdout)
        self.assertIs(payload["host_stop_signal_active"], True)
        self.assertEqual(payload["delivered"], 0)
        self.assertEqual(payload["debounced"], 0)
        self.assertIs(payload["all_steps_passed"], False)
        for step in payload["steps"]:
            self.assertEqual(step["adapter_capture_calls"], 0, step["step"])
            self.assertEqual(step["adapter_list_calls"], 0, step["step"])
        # Explicit release value does not activate the signal (lock itself stays active).
        status_release = self._run_cli("--status", "--json", env=self._env(STOP="0"))
        stop_release = json.loads(status_release.stdout)["stop"]
        self.assertIs(stop_release["env_stop_set"], True)
        self.assertIs(stop_release["env_stop_signal_active"], False)
        self.assertIs(stop_release["host_stop_signal_active"], False)
        self.assertIs(stop_release["stop_active"], True)
        dry_release = self._run_cli("--dry-run-synthetic", "--json", env=self._env(STOP="0"))
        payload_release = json.loads(dry_release.stdout)
        self.assertEqual(payload_release["delivered"], 2)
        self.assertIs(payload_release["all_steps_passed"], True)

    def test_status_in_process_detects_generic_stop_env(self):
        os.environ["STOP"] = "TRUE"
        try:
            payload = collector_cli.build_status(work_dir=str(self.work_dir))
        finally:
            os.environ.pop("STOP", None)
        self.assertIs(payload["stop"]["env_stop_set"], True)
        self.assertIs(payload["stop"]["env_stop_signal_active"], True)
        self.assertIs(payload["stop"]["host_stop_signal_active"], True)
        self.assertIs(payload["stop"]["stop_active"], True)


class CollectorCliStopEnforcementTests(CliTestBase):
    def test_live_capture_arguments_are_refused_with_stop_active(self):
        combos = [
            ("--status", "--live"),
            ("--status", "--live-capture", "--json"),
            ("--status", "--capture", "--json"),
            ("--status", "--release-stop", "--json"),
            ("--status", "--no-stop", "--json"),
            ("--status", "--stop=false", "--json"),
            ("--status", "--unsafe", "--json"),
            ("--dry-run-synthetic", "--live", "--json"),
            ("--dry-run-synthetic", "--live-capture", "--json"),
            ("--dry-run-synthetic", "--real-capture", "--json"),
            ("--dry-run-synthetic", "--allow-live", "--json"),
            ("--dry-run-synthetic", "--enable-live", "--json"),
            ("--dry-run-synthetic", "--force-live", "--json"),
            ("--dry-run-synthetic", "--observe-live", "--json"),
            ("--dry-run-synthetic", "--release-stop", "--allow-live", "--capture", "--json"),
        ]
        for args in combos:
            with self.subTest(args=args):
                completed = self._run_cli(*args)
                self.assertEqual(completed.returncode, collector_cli.EXIT_STOP_ACTIVE, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertIs(payload["ok"], False)
                self.assertEqual(payload["schema"], collector_cli.CLI_REFUSAL_SCHEMA)
                self.assertEqual(payload["status"], "STOP_ACTIVE")
                self.assertEqual(payload["reason"], "STOP_ACTIVE")
                self.assertIs(payload["live_capture_requested"], True)
                self.assertIs(payload["live_capture"], False)
                self.assertIs(payload["stop_active"], True)
                self.assertEqual(payload["os_capture_calls"], 0)
                self.assertEqual(payload["cost_krw"], 0)
                self.assertIs(payload["raw_text_retained"], False)

    def test_live_request_refused_even_with_release_env_value(self):
        completed = self._run_cli("--dry-run-synthetic", "--live", "--json", env=self._env(PC_ASSIST_STOP="0"))
        self.assertEqual(completed.returncode, collector_cli.EXIT_STOP_ACTIVE)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "STOP_ACTIVE")
        self.assertIs(payload["stop_active"], True)
        self.assertIs(payload["live_capture"], False)

    def test_invalid_argument_combinations_fail_closed(self):
        cases = [
            (),
            ("--json",),
            ("--status", "--dry-run-synthetic", "--json"),
            ("--status", "--bogus-flag", "--json"),
            ("--status", "--work-dir", "--json"),
            ("--status", "--work-dir=", "--json"),
        ]
        for args in cases:
            with self.subTest(args=args):
                completed = self._run_cli(*args)
                self.assertEqual(completed.returncode, collector_cli.EXIT_INVALID_ARGS, completed.stderr)
                payload = json.loads(completed.stdout)
                self.assertIs(payload["ok"], False)
                self.assertEqual(payload["status"], "INVALID_ARGS")
                self.assertIs(payload["stop_active"], True)
                self.assertIs(payload["live_capture"], False)
                self.assertEqual(payload["os_capture_calls"], 0)

    def test_help_exits_zero_without_running_anything(self):
        completed = self._run_cli("--help")
        self.assertEqual(completed.returncode, 0)
        self.assertIn("STOP=TRUE", completed.stdout)
        self.assertIn("usage:", completed.stdout)

    def test_blocked_session_cannot_resume_with_new_collector(self):
        # Same-collector/session fail-closed after a STOP block (regression guard).
        adapter = ScriptedDesktopAdapter([self._event()])
        session = ObservationSession(
            session_id="sess-stop-1",
            selected_window_id="win-cli-1",
            selected_window_title=SAMPLE_TITLE,
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            stop_active=True,
            work_dir=str(self.work_dir),
            lock_checker=lambda: False,
        )
        collector = ScreenObservationCollector(session, adapter, lock_checker=lambda: False)
        first = collector.collect_once(now_ts=1000.0)
        second = collector.collect_once(now_ts=1001.0)
        self.assertEqual(first["status"], "BLOCKED")
        self.assertEqual(first["reason"], "STOP_ACTIVE")
        self.assertEqual(second["status"], "BLOCKED")
        self.assertIs(second.get("halted"), True)
        self.assertIs(session.revoked, True)
        self.assertEqual(adapter.list_calls, 0)
        self.assertEqual(adapter.capture_calls, 0)


class CommandCenterBridgeTests(CliTestBase):
    def test_mask_window_label_is_opaque_and_deterministic(self):
        label = mask_window_label(SAMPLE_TITLE)
        self.assertRegex(label, WINDOW_LABEL_RE)
        self.assertEqual(label, mask_window_label(SAMPLE_TITLE))
        self.assertNotEqual(label, mask_window_label(SENSITIVE_TITLE))
        self.assertNotIn("메모", label)
        self.assertNotIn("업무", label)
        # Non-string / blank titles still produce a valid opaque label.
        self.assertRegex(mask_window_label(""), WINDOW_LABEL_RE)
        self.assertRegex(mask_window_label(None), WINDOW_LABEL_RE)
        self.assertRegex(mask_window_label("   "), WINDOW_LABEL_RE)
        self.assertEqual(mask_window_label(None), mask_window_label(""))

    def test_build_event_from_delivered_result(self):
        _, delivered, _ = self._delivered_result()
        self.assertEqual(delivered["status"], "DELIVERED")
        self.assertEqual(delivered["cost_krw"], 0)
        event = build_command_center_event(delivered, window_title=SAMPLE_TITLE)
        self.assertEqual(set(event), ALLOWED_EVENT_KEYS)
        self.assertEqual(event["schema"], CC_SCHEMA)
        self.assertEqual(event["kind"], CC_KIND)
        self.assertEqual(event["source"], CC_SOURCE)
        self.assertEqual(event["status"], "DELIVERED")
        self.assertEqual(event["masked_sha256"], delivered["payload_sha256"])
        self.assertEqual(event["byte_count"], delivered["delivered_bytes"])
        self.assertEqual(event["window_label_masked"], mask_window_label(SAMPLE_TITLE))
        self.assertEqual(event["cost_krw"], 0)
        self.assertIs(event["raw_text_retained"], False)
        self.assertRegex(event["event_id"], EVENT_ID_RE)
        self.assertEqual(validate_command_center_event(event), event)

        explicit = build_command_center_event(
            delivered, window_title=SAMPLE_TITLE, masked_sha256=HEX64_SAMPLE, byte_count=12, event_id="pcevt-0123456789abcdef"
        )
        self.assertEqual(explicit["masked_sha256"], HEX64_SAMPLE)
        self.assertEqual(explicit["byte_count"], 12)
        self.assertEqual(explicit["event_id"], "pcevt-0123456789abcdef")

    def test_build_event_from_blocked_and_debounced_results(self):
        blocked = {
            "status": "BLOCKED",
            "reason": "SENSITIVE_WINDOW_BLOCKED",
            "blocked_count": 1,
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
        }
        event = build_command_center_event(blocked, window_title=SENSITIVE_TITLE, event_hint="sensitive_window_blocked")
        self.assertEqual(event["status"], "BLOCKED")
        self.assertIsNone(event["masked_sha256"])
        self.assertEqual(event["byte_count"], 0)
        self.assertEqual(event["window_label_masked"], mask_window_label(SENSITIVE_TITLE))
        self.assertEqual(event["cost_krw"], 0)
        self.assertRegex(event["event_id"], EVENT_ID_RE)

        debounced = {
            "status": "DEBOUNCED",
            "reason": "DUPLICATE_EVENT",
            "debounced_count": 1,
            "delivered_count": 1,
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
        }
        deb = build_command_center_event(debounced, window_title=SAMPLE_TITLE)
        self.assertEqual(deb["status"], "DEBOUNCED")
        self.assertIsNone(deb["masked_sha256"])
        self.assertEqual(deb["byte_count"], 0)

        baseline = dict(blocked, status="BASELINE", reason="OK")
        base_event = build_command_center_event(baseline, window_title=SAMPLE_TITLE)
        self.assertEqual(base_event["status"], "BASELINE")

    def test_event_ids_stay_distinct_with_event_hint(self):
        blocked = {
            "status": "BLOCKED",
            "reason": "STOP_ACTIVE",
            "external_image_sent": False,
            "cost_krw": 0,
        }
        first = build_command_center_event(blocked, window_title=SAMPLE_TITLE, event_hint="stop_blocked")
        second = build_command_center_event(blocked, window_title=SAMPLE_TITLE, event_hint="restart_fail_closed")
        repeat = build_command_center_event(blocked, window_title=SAMPLE_TITLE, event_hint="stop_blocked")
        self.assertNotEqual(first["event_id"], second["event_id"])
        self.assertEqual(first["event_id"], repeat["event_id"])

    def test_build_event_rejects_bad_inputs(self):
        base = {
            "status": "DELIVERED",
            "payload_sha256": HEX64_SAMPLE,
            "delivered_bytes": 10,
            "external_image_sent": False,
            "cost_krw": 0,
        }
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event("not-a-mapping", window_title=SAMPLE_TITLE)  # type: ignore[arg-type]
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(dict(base, status="WEIRD"), window_title=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event({"status": "DELIVERED", "delivered_bytes": 10}, window_title=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(dict(base, cost_krw=100), window_title=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(dict(base, external_image_sent=True), window_title=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(dict(base, payload_sha256="raw-window-title"), window_title=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(base, window_title=SAMPLE_TITLE, event_id="bad id with spaces")
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(base, window_title=SAMPLE_TITLE, event_hint="RAW Window text")
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(base, window_title=SAMPLE_TITLE, byte_count=-1)
        with self.assertRaises(CommandCenterGuardError):
            build_command_center_event(base, window_title=SAMPLE_TITLE, byte_count=True)

    def test_validate_event_rejects_tampering(self):
        _, delivered, _ = self._delivered_result()
        good = build_command_center_event(delivered, window_title=SAMPLE_TITLE)

        def assert_bad(mutator):
            bad = dict(good)
            mutator(bad)
            with self.assertRaises(CommandCenterGuardError):
                validate_command_center_event(bad)

        assert_bad(lambda e: e.update(extra="x"))
        assert_bad(lambda e: e.pop("event_id"))
        assert_bad(lambda e: e.update(schema="other.schema"))
        assert_bad(lambda e: e.update(kind="other"))
        assert_bad(lambda e: e.update(source="other"))
        assert_bad(lambda e: e.update(status="WEIRD"))
        assert_bad(lambda e: e.update(masked_sha256="not-hex"))
        assert_bad(lambda e: e.update(masked_sha256=None))  # DELIVERED requires sha
        assert_bad(lambda e: e.update(window_label_masked=SAMPLE_TITLE))
        assert_bad(lambda e: e.update(window_label_masked="[WINDOW:XYZ]"))
        assert_bad(lambda e: e.update(event_id="evt-1"))
        assert_bad(lambda e: e.update(byte_count=-5))
        assert_bad(lambda e: e.update(byte_count="10"))
        assert_bad(lambda e: e.update(cost_krw=1))
        assert_bad(lambda e: e.update(cost_krw=False))
        assert_bad(lambda e: e.update(raw_text_retained=True))
        assert_bad(lambda e: e.update(raw_text_retained="false"))
        assert_bad(lambda e: e.update(status="BLOCKED", masked_sha256=HEX64_SAMPLE, window_label_masked="[WINDOW:0123456789abcdef]") or e.update(raw_text_retained=None))
        with self.assertRaises(CommandCenterGuardError):
            validate_command_center_event("not-a-mapping")  # type: ignore[arg-type]
        with self.assertRaises(CommandCenterGuardError):
            validate_command_center_event([])  # type: ignore[arg-type]

    def test_serialize_event_is_single_line_ascii_and_guarded(self):
        _, delivered, _ = self._delivered_result()
        event = build_command_center_event(delivered, window_title=SAMPLE_TITLE)
        serialized = serialize_command_center_event(event)
        self.assertNotIn("\n", serialized)
        self.assertNotIn("\r", serialized)
        self.assertTrue(serialized.isascii())
        self.assertEqual(json.loads(serialized), event)
        # Forbidden raw tokens that are absent pass; a token present in output raises.
        self.assertEqual(
            serialize_command_center_event(event, forbidden_tokens=[SAMPLE_TITLE, SAMPLE_PHONE, SAMPLE_PASSWORD]),
            serialized,
        )
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_event(event, forbidden_tokens=["DELIVERED"])
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_event(event, forbidden_tokens="not-a-list")  # type: ignore[arg-type]
        tampered = dict(event, window_label_masked=SAMPLE_TITLE)
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_event(tampered)

    def test_ndjson_serialization_guards(self):
        blocked = {"status": "BLOCKED", "reason": "STOP_ACTIVE", "external_image_sent": False, "cost_krw": 0}
        e1 = build_command_center_event(blocked, window_title=SAMPLE_TITLE, event_hint="stop_blocked")
        e2 = build_command_center_event(blocked, window_title=SAMPLE_TITLE, event_hint="restart_fail_closed")
        text = serialize_command_center_ndjson([e1, e2])
        self.assertTrue(text.endswith("\n"))
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(line) for line in lines], [e1, e2])
        self.assertEqual(serialize_command_center_ndjson([]), "")
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_ndjson("not-events")  # type: ignore[arg-type]
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_ndjson({"a": 1})  # type: ignore[arg-type]
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_ndjson([e1, dict(e2, window_label_masked=SAMPLE_TITLE)])
        with self.assertRaises(CommandCenterGuardError):
            serialize_command_center_ndjson([e1], forbidden_tokens=["BLOCKED"])

    def test_dynamic_guard_blocks_real_collector_raw_values(self):
        first, delivered, _ = self._delivered_result()
        self.assertEqual(first["status"], "BASELINE")
        self.assertEqual(delivered["status"], "DELIVERED")
        event = build_command_center_event(delivered, window_title=SAMPLE_TITLE)
        serialized = serialize_command_center_event(
            event,
            forbidden_tokens=(
                SAMPLE_TITLE,
                SAMPLE_PHONE,
                SAMPLE_EMAIL,
                SAMPLE_PASSWORD,
                "초기 메모",
                "회의 안내",
                "회의 안내 " + SAMPLE_PHONE,
                "연락처 " + SAMPLE_PHONE,
                "초기 화면",
            ),
        )
        self.assertTrue(serialized.isascii())
        self.assertNotIn("@", serialized)
        self.assertNotIn(SAMPLE_PASSWORD, serialized)
        self.assertNotIn("010", serialized)
        self.assertNotIn("연락처", serialized)
        self.assertNotIn("메모", serialized)
        self.assertEqual(json.loads(serialized), event)

    def test_contains_sensitive_pattern_flags_pii_and_non_ascii(self):
        self.assertTrue(contains_sensitive_pattern(SAMPLE_PHONE))
        self.assertTrue(contains_sensitive_pattern(SAMPLE_EMAIL))
        self.assertTrue(contains_sensitive_pattern("900101-" + "1234567"))
        self.assertTrue(contains_sensitive_pattern(SAMPLE_TITLE))
        self.assertTrue(contains_sensitive_pattern(""))
        self.assertFalse(contains_sensitive_pattern("DELIVERED"))
        self.assertFalse(contains_sensitive_pattern("pc_assist.collector"))
        self.assertFalse(contains_sensitive_pattern("[WINDOW:0123456789abcdef]"))

    def test_random_hex_hashes_never_self_reject(self):
        # HARDEN-01 regression: a random 64-hex digest must not trip the PII scan.
        for index in range(300):
            digest = hashlib.sha256(("cc-seed-" + str(index)).encode("ascii")).hexdigest()
            event = build_command_center_event(
                {"status": "BLOCKED", "reason": "STOP_ACTIVE", "external_image_sent": False, "cost_krw": 0},
                window_title=SAMPLE_TITLE,
                masked_sha256=digest,
                byte_count=index,
                event_hint="stop_blocked",
            )
            validate_command_center_event(event)
            serialized = serialize_command_center_event(event)
            self.assertEqual(json.loads(serialized)["masked_sha256"], digest)

    # --- PKL3-RP-058 P3 regressions: F-09 bridge standalone percent-safe, F-10 reload ---
    @staticmethod
    def _pct_all(text: str) -> str:
        return "".join("%%%02X" % byte for byte in text.encode("utf-8"))

    def _pct_times(self, text: str, layers: int) -> str:
        encoded = text
        for _ in range(layers):
            encoded = self._pct_all(encoded)
        return encoded

    def test_bridge_percent_safe_detection_and_masking_1_to_5_layers(self):
        for secret, token, marker in (
            (SAMPLE_EMAIL, "tester", "[REDACTED:EMAIL]"),
            (SAMPLE_PHONE, "010-1234", "[REDACTED:PHONE]"),
        ):
            for layers in (1, 2, 3, 4, 5, 6):
                encoded = self._pct_times(secret, layers)
                probe_text = "x " + encoded + " y"
                self.assertIs(contains_sensitive_pattern(probe_text), True, (token, layers))
                masked = bridge_module.mask_sensitive_text(probe_text)
                self.assertNotIn(token, masked, layers)
                self.assertNotIn("%", masked.replace("[REDACTED:ENCODED]", ""), layers)
                if layers <= 4:
                    self.assertIn(marker, masked, layers)
                else:
                    self.assertIn("[REDACTED:ENCODED]", masked, layers)
        # Benign percent text is preserved and not flagged as PII.
        for benign in ("https://example.com/a%20b", "100%25 done", "DELIVERED", CC_SOURCE):
            self.assertIs(contains_sensitive_pattern(benign), False, benign)
            self.assertEqual(bridge_module.mask_sensitive_text(benign), benign)

    def test_bridge_percent_safe_masking_survives_observer_rebind_loss(self):
        encoded = self._pct_times(SAMPLE_EMAIL, 4)
        op_dict = observer_poc_module.__dict__
        saved = op_dict.get("mask_sensitive_text")
        try:
            op_dict["mask_sensitive_text"] = bridge_module._RAW_MASK_SENSITIVE_TEXT
            self.assertIs(contains_sensitive_pattern("x " + encoded + " y"), True)
            masked = bridge_module.mask_sensitive_text("x " + encoded + " y")
            self.assertNotIn("tester", masked)
            self.assertIn("[REDACTED:EMAIL]", masked)
            event = build_command_center_event(
                {"status": "BLOCKED", "reason": "STOP_ACTIVE"}, window_title=SAMPLE_TITLE
            )
            validate_command_center_event(event)
        finally:
            collector_module.ensure_percent_safe_mask_binding()
            if saved is not None:
                op_dict["mask_sensitive_text"] = saved

    def test_bridge_standalone_import_detects_percent_pii_subprocess(self):
        # Fresh process imports ONLY command_center_bridge: no collector import-order help.
        email = "hong." + "gildong" + "@" + "example.com"
        phone = "010-" + "1234" + "-" + "5678"
        script = "\n".join(
            [
                "import json",
                "from lab.pc_assist import command_center_bridge as b",
                f"email = {email!r}",
                f"phone = {phone!r}",
                "def enc(s, n):",
                "    for _ in range(n):",
                "        s = ''.join('%%%02X' % x for x in s.encode())",
                "    return s",
                "out = {}",
                "for name, secret in (('email', email), ('phone', phone)):",
                "    for n in (1, 2, 3, 4, 5, 6):",
                "        out[name + '_' + str(n)] = b.contains_sensitive_pattern('x ' + enc(secret, n) + ' y')",
                "out['plain_email'] = b.contains_sensitive_pattern(email)",
                "out['plain_phone'] = b.contains_sensitive_pattern(phone)",
                "out['clean'] = b.contains_sensitive_pattern('DELIVERED')",
                "masked4 = b.mask_sensitive_text('x ' + enc(email, 4) + ' y')",
                "masked6 = b.mask_sensitive_text('x ' + enc(email, 6) + ' y')",
                "out['masked4'] = masked4",
                "out['masked6'] = masked6",
                "out['mask_fn_is_bridge'] = getattr(b.mask_sensitive_text, '__module__', '') == 'lab.pc_assist.command_center_bridge'",
                "bad = {'schema': enc(email, 1), 'kind': b.CC_KIND, 'source': b.CC_SOURCE,",
                "       'event_id': 'pcevt-0123456789abcdef01234567', 'masked_sha256': None,",
                "       'byte_count': 0, 'window_label_masked': '[WINDOW:0123456789abcdef]',",
                "       'status': 'BLOCKED', 'cost_krw': 0, 'raw_text_retained': False}",
                "try:",
                "    b.validate_command_center_event(bad)",
                "    out['rejects'] = False",
                "except Exception:",
                "    out['rejects'] = True",
                "print(json.dumps(out, ensure_ascii=False))",
            ]
        )
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("PC_ASSIST_STOP", None)
        env.pop("STOP", None)
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        data = json.loads(completed.stdout.strip().splitlines()[-1])
        for name in ("email", "phone"):
            for n in (1, 2, 3, 4, 5, 6):
                self.assertIs(data[f"{name}_{n}"], True, (name, n))
        self.assertIs(data["plain_email"], True)
        self.assertIs(data["plain_phone"], True)
        self.assertIs(data["clean"], False)
        self.assertIs(data["mask_fn_is_bridge"], True)
        self.assertIs(data["rejects"], True)
        self.assertNotIn("hong.gildong", data["masked4"])
        self.assertIn("[REDACTED:EMAIL]", data["masked4"])
        self.assertNotIn("%", data["masked6"].replace("[REDACTED:ENCODED]", ""))
        self.assertIn("[REDACTED:ENCODED]", data["masked6"])


class CollectorCliStaticGuardTests(unittest.TestCase):
    def test_command_center_bridge_is_pure_no_io_or_network(self):
        source = (REPO_ROOT / "lab" / "pc_assist" / "command_center_bridge.py").read_text(encoding="utf-8")
        forbidden_import = re.compile(
            r"^\s*(?:import|from)\s+(?:os|sys|subprocess|socket|urllib|http|requests|tempfile|time|random|pathlib|"
            r"shutil|ctypes|win32gui|win32api|pywinauto|uiautomation|winocr)\b",
            re.MULTILINE,
        )
        self.assertIsNone(forbidden_import.search(source))
        for token in ("open(", "write_text(", "write_bytes(", "json.dump(", "os.system", "Popen", "os.environ"):
            self.assertNotIn(token, source, token)

    def test_collector_cli_source_has_no_live_capture_api(self):
        source = (REPO_ROOT / "lab" / "pc_assist" / "collector_cli.py").read_text(encoding="utf-8")
        forbidden_import = re.compile(
            r"^\s*(?:import|from)\s+(?:pywinauto|uiautomation|winocr|subprocess|socket|urllib|http|requests|ctypes|"
            r"win32gui|win32api|win32con|PIL|pytesseract|mss|smtplib)\b",
            re.MULTILINE,
        )
        self.assertIsNone(forbidden_import.search(source))
        for token in ("capture_window(", "list_windows(", "ImageGrab", "SendInput", "PostMessage", "os.system", "Popen"):
            self.assertNotIn(token, source, token)

    def test_collector_cli_exports_expected_entry_points(self):
        self.assertEqual(collector_cli.EXIT_OK, 0)
        self.assertEqual(collector_cli.EXIT_INVALID_ARGS, 2)
        self.assertEqual(collector_cli.EXIT_STOP_ACTIVE, 3)
        for name in ("--status", "--dry-run-synthetic", "--json"):
            self.assertIn(name, collector_cli.USAGE)
        self.assertIn("--live", collector_cli.LIVE_REQUEST_FLAGS)
        self.assertIn("--release-stop", collector_cli.LIVE_REQUEST_FLAGS)
        parsed = collector_cli.parse_args(["--status", "--json", "--work-dir", "x"])
        self.assertIs(parsed["status"], True)
        self.assertIs(parsed["json"], True)
        self.assertEqual(parsed["work_dir"], "x")
        self.assertIs(parsed["live_request"], False)


class CollectorCliHardeningTests(CliTestBase):
    """PKL3-RP-059 F-04..F-08 CLI status/dry-run metadata and custom STOP markers."""

    def test_status_reports_hardening_metadata(self):
        payload = collector_cli.build_status(work_dir=str(self.work_dir))
        stop = payload["stop"]
        self.assertIs(stop["custom_stop_file_present"], False)
        self.assertIs(stop["stop_file_config_present"], False)
        self.assertIs(stop["stop_file_config_valid"], True)
        self.assertIsNone(stop["stop_file_config_error"])
        self.assertEqual(stop["configured_stop_file"], "STOP")

        policy = payload["policy"]
        self.assertEqual(policy["max_per_hour"], collector_module.DEFAULT_MAX_PER_HOUR)
        self.assertEqual(policy["max_per_day"], collector_module.DEFAULT_MAX_PER_DAY)
        self.assertIs(policy["require_window_binding"], False)
        self.assertIs(policy["require_console_session"], False)
        self.assertEqual(policy["custom_stop_config_file"], "config.json")
        self.assertEqual(policy["secondary_stop_markers"], ["HALT"])

        hardening = payload["hardening"]
        self.assertIs(hardening["f04_custom_stop_file"]["offline_supported"], True)
        self.assertIs(hardening["f05_rate_caps"]["offline_supported"], True)
        for key in ("f06_window_binding", "f07_z_order_occlusion", "f08_remote_session"):
            self.assertIs(hardening[key]["contract_supported"], True)
            self.assertIs(hardening[key]["os_acquisition"], False)
            self.assertEqual(hardening[key]["reason"], "REAL_WINDOWS_ADAPTER_REQUIRED")

        caps = payload["adapter"]["hardening_capabilities"]
        self.assertIs(caps["window_binding_os_acquisition"], False)
        self.assertIs(caps["z_order_occlusion_os_acquisition"], False)
        self.assertIs(caps["remote_session_os_acquisition"], False)
        self.assertEqual(caps["os_capture_calls"], 0)

    def test_halt_and_config_stop_file_flow_through_status_and_dry_run(self):
        halt = self.work_dir / "HALT"
        halt.write_text("{}", encoding="utf-8")
        payload = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload["stop"]["custom_stop_file_present"], True)
        self.assertIs(payload["stop"]["host_stop_signal_active"], True)
        dry = collector_cli.run_synthetic_dry_run(work_dir=str(self.work_dir))
        self.assertEqual(dry["delivered"], 0)
        self.assertEqual(dry["debounced"], 0)
        self.assertIs(dry["all_steps_passed"], False)
        self.assertIs(dry["host_stop_signal_active"], True)
        for step in dry["steps"]:
            self.assertEqual(step["adapter_list_calls"], 0, step["step"])
            self.assertEqual(step["adapter_capture_calls"], 0, step["step"])
            self.assertTrue(all(status in ("BLOCKED", "CONSENT_REVOKED") for status in step["actual_statuses"]))
        halt.unlink()

        (self.work_dir / "config.json").write_text(json.dumps({"stop_file": "CUSTOM_HALT"}), encoding="utf-8")
        payload2 = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload2["stop"]["custom_stop_file_present"], False)
        self.assertIs(payload2["stop"]["stop_file_config_present"], True)
        self.assertEqual(payload2["stop"]["configured_stop_file"], "CUSTOM_HALT")
        (self.work_dir / "CUSTOM_HALT").write_text("stop", encoding="utf-8")
        payload3 = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload3["stop"]["custom_stop_file_present"], True)
        self.assertIs(payload3["stop"]["host_stop_signal_active"], True)

        (self.work_dir / "CUSTOM_HALT").unlink()
        (self.work_dir / "config.json").write_text("{broken", encoding="utf-8")
        payload4 = collector_cli.build_status(work_dir=str(self.work_dir))
        self.assertIs(payload4["stop"]["stop_file_config_valid"], False)
        self.assertEqual(payload4["stop"]["stop_file_config_error"], "CONFIG_CORRUPT")
        self.assertIs(payload4["stop"]["custom_stop_file_present"], True)
        self.assertIs(payload4["stop"]["host_stop_signal_active"], True)

        (self.work_dir / "config.json").unlink()
        (self.work_dir / "HALT").write_text("{}", encoding="utf-8")
        completed = self._run_cli("--status", "--json", "--work-dir", str(self.work_dir))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        data = json.loads(completed.stdout)
        self.assertIs(data["stop"]["custom_stop_file_present"], True)
        self.assertIs(data["stop"]["host_stop_signal_active"], True)
        self.assertEqual(data["adapter"]["os_capture_calls"], 0)
        self.assertEqual(data["guards"]["file_writes"], 0)
        self.assertEqual(sorted(path.name for path in self.work_dir.iterdir()), ["HALT"])

        completed_dry = self._run_cli("--dry-run-synthetic", "--json", "--work-dir", str(self.work_dir))
        self.assertEqual(completed_dry.returncode, 0, completed_dry.stderr)
        dry_payload = json.loads(completed_dry.stdout)
        self.assertEqual(dry_payload["delivered"], 0)
        self.assertIs(dry_payload["all_steps_passed"], False)
        self.assertIs(dry_payload["host_stop_signal_active"], True)
        self.assertEqual(sorted(path.name for path in self.work_dir.iterdir()), ["HALT"])


if __name__ == "__main__":
    unittest.main()
