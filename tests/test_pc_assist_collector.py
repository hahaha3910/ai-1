"""Unit and integration tests for the PC screen-observation collector prep phase.

All tests are fully offline and synthetic: no real desktop, no OS capture API,
no network, no external send. Synthetic personal data is assembled from pieces so
the repository secret scan never sees a literal phone number or e-mail address.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import MappingProxyType

from lab.pc_assist import collector as collector_module
from lab.pc_assist import observer_poc as observer_poc_module
from lab.pc_assist.collector import (
    CollectionRateLimiter,
    CollectorPolicy,
    CollectorRunConfig,
    DiscardingLocalSink,
    ScreenObservationCollector,
    ensure_percent_safe_mask_binding,
    env_stop_signal_active,
    env_stop_state,
    is_sensitive_descriptor,
    masked_event_fingerprint,
    sanitize_observation_text,
)
from lab.pc_assist.collector_adapters import (
    AdapterCapture,
    AdapterStatus,
    DesktopAdapter,
    WindowDescriptor,
    WindowsUiaOcrAdapter,
)
from lab.pc_assist.observer_poc import (
    EgressGate,
    ObservationSession,
    SyntheticUIElement,
    SyntheticWindowSnapshot,
    mask_sensitive_text,
)
from lab.pc_assist.synthetic_adapter import ScriptedDesktopAdapter, SyntheticWindowEvent

REPO_ROOT = Path(__file__).resolve().parents[1]

SAMPLE_PHONE = "010-" + "1234-" + "5678"
SAMPLE_PHONE_2 = "010-" + "1111-" + "2222"
SAMPLE_PHONE_3 = "010-" + "3333-" + "4444"
SAMPLE_EMAIL = "tester@" + "example.com"
SAMPLE_RRN = "900101-" + "1234567"
SAMPLE_CARD = "4111-" + "1111-" + "1111-" + "1111"
SAMPLE_OTP = "530" + "105"
SAMPLE_PASSWORD = "pw-secret-" + "999"
ZWSP = "\u200b"


class CaptureSink:
    """Test-only in-memory sink that records delivered bytes (never used in real runs)."""

    def __init__(self) -> None:
        self.calls = 0
        self.payloads: list[bytes] = []

    def __call__(self, raw: bytes) -> None:
        self.calls += 1
        self.payloads.append(bytes(raw))


class StaticAdapter:
    """Minimal DesktopAdapter implementation returning pre-built captures."""

    def __init__(
        self,
        *,
        listing: AdapterCapture | None = None,
        capture: AdapterCapture | None = None,
        live: object = False,
        availability: object | None = None,
    ) -> None:
        self._listing = listing if listing is not None else AdapterCapture("OK", "OK", windows=())
        self._capture = capture if capture is not None else AdapterCapture("OK", "OK")
        self._live = live
        self._availability = availability if availability is not None else AdapterStatus("OK", "OK")
        self.list_calls = 0
        self.capture_calls = 0

    def adapter_name(self) -> str:
        return "static-test-adapter"

    def is_live(self) -> object:
        return self._live

    def availability(self) -> object:
        return self._availability

    def list_windows(self) -> object:
        self.list_calls += 1
        return self._listing

    def capture_window(self, window_id: str) -> object:
        self.capture_calls += 1
        return self._capture


class RaisingAdapter:
    """Adapter that raises at one selected entry point (fail-closed checks)."""

    def __init__(self, where: str) -> None:
        self._where = where
        self.capture_calls = 0

    def adapter_name(self) -> str:
        return "raising-test-adapter"

    def is_live(self) -> bool:
        if self._where == "is_live":
            raise RuntimeError("boom")
        return False

    def availability(self) -> AdapterStatus:
        if self._where == "availability":
            raise RuntimeError("boom")
        return AdapterStatus("OK", "OK")

    def list_windows(self) -> AdapterCapture:
        if self._where == "list":
            raise RuntimeError("boom")
        descriptor = WindowDescriptor(
            window_id="win-note-1",
            window_title="업무 메모 - 메모장",
            app_name="메모장",
            process_name="notepad.exe",
        )
        return AdapterCapture("OK", "OK", windows=(descriptor,))

    def capture_window(self, window_id: str) -> AdapterCapture:
        self.capture_calls += 1
        if self._where == "capture":
            raise RuntimeError("boom")
        return AdapterCapture("OK", "OK")


class LiveScriptedAdapter(ScriptedDesktopAdapter):
    """Scripted adapter that falsely claims to be live: must be blocked in prep."""

    def is_live(self) -> bool:
        return True


class CallbackScriptedAdapter(ScriptedDesktopAdapter):
    """Scripted adapter that runs a callback right after each capture."""

    def __init__(self, frames, callback) -> None:
        super().__init__(frames)
        self._callback = callback

    def capture_window(self, window_id: str) -> AdapterCapture:
        capture = super().capture_window(window_id)
        self._callback()
        return capture


class CollectorTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_env = dict(os.environ)
        os.environ.pop("PC_ASSIST_STOP", None)
        os.environ.pop("STOP", None)
        self._tmpdir = tempfile.mkdtemp(prefix="d-collector-")
        self.addCleanup(shutil.rmtree, self._tmpdir, True)
        self.tmp_path = Path(self._tmpdir)

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved_env)

    def _session(self, **overrides) -> ObservationSession:
        params = dict(
            session_id="sess-d-001",
            selected_window_id="win-note-1",
            selected_window_title="업무 메모 - 메모장",
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            stop_active=False,
            work_dir=str(self.tmp_path),
            lock_checker=lambda: False,
        )
        params.update(overrides)
        return ObservationSession(**params)

    def _event(self, **overrides) -> SyntheticWindowEvent:
        params = dict(
            window_id="win-note-1",
            window_title="업무 메모 - 메모장",
            app_name="메모장",
            process_name="notepad.exe",
            elements=(SyntheticUIElement("e1", "내용", "Edit", "초기 메모"),),
            ocr_lines=("초기 화면",),
            pixel_hash="pixel-0",
        )
        params.update(overrides)
        return SyntheticWindowEvent(**params)

    def _collector(self, adapter, *, session=None, policy=None, sink=None, gate=None, lock_checker=None):
        if session is None:
            session = self._session()
        if policy is None:
            # Explicit allowlist: an empty allowlist is fail-closed (PROCESS_NOT_ALLOWED).
            policy = CollectorPolicy(allowed_processes=("notepad.exe",))
        return ScreenObservationCollector(
            session,
            adapter,
            policy=policy,
            sink=sink,
            gate=gate,
            lock_checker=lock_checker,
        )

    def _run(self, collector, adapter, times):
        results = []
        for index, now in enumerate(times):
            if index > 0:
                adapter.advance()
            results.append(collector.collect_once(now_ts=now))
        return results


class AdapterBoundaryTests(CollectorTestBase):
    def test_windows_stub_default_is_stop_active(self):
        stub = WindowsUiaOcrAdapter()
        self.assertEqual(stub.adapter_name(), "windows-uia-ocr-stub")
        self.assertIs(stub.is_live(), False)
        status = stub.availability()
        self.assertEqual(status.status, "STOP_ACTIVE")
        self.assertFalse(status.ok)
        self.assertEqual(stub.list_windows().status, "STOP_ACTIVE")
        self.assertEqual(stub.capture_window("win-note-1").status, "STOP_ACTIVE")

    def test_windows_stub_stop_signal_sources(self):
        stop_file = self.tmp_path / "STOP"
        stop_file.write_text("STOP", encoding="utf-8")
        stub = WindowsUiaOcrAdapter(stop_active=False, work_dir=str(self.tmp_path))
        self.assertEqual(stub.availability().status, "STOP_ACTIVE")
        stop_file.unlink()

        empty_dir = self.tmp_path / "empty"
        empty_dir.mkdir()
        os.environ["PC_ASSIST_STOP"] = "1"
        try:
            stub_env = WindowsUiaOcrAdapter(stop_active=False, work_dir=str(empty_dir))
            self.assertEqual(stub_env.availability().status, "STOP_ACTIVE")
        finally:
            os.environ.pop("PC_ASSIST_STOP", None)

        stub_checker_true = WindowsUiaOcrAdapter(
            stop_active=False, work_dir=str(empty_dir), stop_checker=lambda: True
        )
        self.assertEqual(stub_checker_true.availability().status, "STOP_ACTIVE")

        def raising_checker():
            raise RuntimeError("boom")

        stub_checker_raise = WindowsUiaOcrAdapter(
            stop_active=False, work_dir=str(empty_dir), stop_checker=raising_checker
        )
        self.assertEqual(stub_checker_raise.availability().status, "STOP_ACTIVE")

        for bad_stop in (1, 0, None, "false"):
            stub_bad = WindowsUiaOcrAdapter(stop_active=bad_stop, work_dir=str(empty_dir))
            self.assertEqual(stub_bad.availability().status, "STOP_ACTIVE")

    def test_windows_stub_non_windows_is_unavailable_offline(self):
        stub = WindowsUiaOcrAdapter(
            stop_active=False, work_dir=str(self.tmp_path), platform_name="linux"
        )
        status = stub.availability()
        self.assertEqual((status.status, status.reason), ("UNAVAILABLE_OFFLINE", "NOT_WINDOWS"))
        self.assertEqual(stub.list_windows().status, "UNAVAILABLE_OFFLINE")
        self.assertEqual(stub.capture_window("win-note-1").status, "UNAVAILABLE_OFFLINE")

    def test_windows_stub_windows_missing_dependency(self):
        stub = WindowsUiaOcrAdapter(
            stop_active=False,
            work_dir=str(self.tmp_path),
            platform_name="win32",
            dependency_finder=lambda name: None if name == "pywinauto" else object(),
        )
        status = stub.availability()
        self.assertEqual(status.status, "UNAVAILABLE_OFFLINE")
        self.assertEqual(status.reason, "MISSING_DEPENDENCY:pywinauto")

        stub2 = WindowsUiaOcrAdapter(
            stop_active=False,
            work_dir=str(self.tmp_path),
            platform_name="win32",
            dependency_finder=lambda name: object() if name == "pywinauto" else None,
        )
        self.assertEqual(stub2.availability().reason, "MISSING_DEPENDENCY:uiautomation")

    def test_windows_stub_windows_all_deps_still_unavailable(self):
        stub = WindowsUiaOcrAdapter(
            stop_active=False,
            work_dir=str(self.tmp_path),
            platform_name="win32",
            dependency_finder=lambda name: object(),
        )
        status = stub.availability()
        self.assertEqual(status.status, "UNAVAILABLE_OFFLINE")
        self.assertEqual(status.reason, "LIVE_CAPTURE_NOT_IMPLEMENTED")
        self.assertEqual(stub.list_windows().reason, "LIVE_CAPTURE_NOT_IMPLEMENTED")

    def test_windows_stub_probe_exception_fails_closed(self):
        def raising_finder(name):
            raise RuntimeError("boom")

        stub = WindowsUiaOcrAdapter(
            stop_active=False,
            work_dir=str(self.tmp_path),
            platform_name="win32",
            dependency_finder=raising_finder,
        )
        status = stub.availability()
        self.assertEqual(status.status, "UNAVAILABLE_OFFLINE")
        self.assertEqual(status.reason, "DEPENDENCY_PROBE_FAILED")

    def test_windows_stub_never_imports_optional_modules(self):
        for name in ("pywinauto", "uiautomation", "winocr"):
            self.assertNotIn(name, sys.modules)

    def test_protocol_runtime_checkable(self):
        adapter = ScriptedDesktopAdapter([self._event()])
        self.assertIsInstance(adapter, DesktopAdapter)
        self.assertIsInstance(WindowsUiaOcrAdapter(), DesktopAdapter)
        self.assertNotIsInstance(object(), DesktopAdapter)

    def test_scripted_adapter_navigation_and_fail_closed(self):
        first = self._event()
        second = self._event(pixel_hash="pixel-1")
        closed = self._event(exists=False)
        adapter = ScriptedDesktopAdapter([first, second, closed])
        self.assertEqual(adapter.adapter_name(), "scripted-synthetic")
        self.assertIs(adapter.is_live(), False)
        self.assertEqual(adapter.frame_count, 3)
        self.assertEqual(adapter.cursor, 0)
        self.assertFalse(adapter.at_end())

        listing = adapter.list_windows()
        self.assertTrue(listing.ok)
        self.assertEqual(len(listing.windows), 1)
        self.assertEqual(listing.windows[0].window_id, "win-note-1")
        self.assertIsInstance(listing.windows[0], WindowDescriptor)

        capture = adapter.capture_window("win-note-1")
        self.assertTrue(capture.ok)
        self.assertIsInstance(capture.snapshot, SyntheticWindowSnapshot)
        self.assertEqual(capture.snapshot.pixel_hash, "pixel-0")

        self.assertEqual(adapter.capture_window("win-other").status, "WINDOW_NOT_FOUND")
        self.assertEqual(adapter.capture_window(" ").status, "INVALID_INPUT")

        self.assertEqual(adapter.advance(), 1)
        self.assertFalse(adapter.at_end())
        self.assertEqual(adapter.capture_window("win-note-1").snapshot.pixel_hash, "pixel-1")
        self.assertEqual(adapter.advance(), 2)
        self.assertTrue(adapter.at_end())
        closed_capture = adapter.capture_window("win-note-1")
        self.assertEqual((closed_capture.status, closed_capture.reason), ("WINDOW_NOT_FOUND", "WINDOW_CLOSED"))
        self.assertIs(adapter.list_windows().windows[0].exists, False)

        adapter.set_frame(0)
        self.assertEqual(adapter.cursor, 0)
        adapter.advance()
        adapter.reset()
        self.assertEqual(adapter.cursor, 0)
        with self.assertRaises(TypeError):
            adapter.set_frame(True)  # type: ignore[arg-type]
        with self.assertRaises(IndexError):
            adapter.set_frame(5)

        with self.assertRaises(ValueError):
            ScriptedDesktopAdapter([])
        with self.assertRaises(ValueError):
            ScriptedDesktopAdapter([("not-an-event",)])

    def test_synthetic_event_descriptor_and_snapshot_mapping(self):
        event = self._event(is_focused=False, has_overlay=True, is_locked=True, is_minimized=True, exists=True)
        descriptor = event.to_descriptor()
        self.assertEqual(descriptor.window_id, "win-note-1")
        self.assertIs(descriptor.is_focused, False)
        self.assertIs(descriptor.has_overlay, True)
        self.assertIs(descriptor.is_locked, True)
        self.assertIs(descriptor.is_minimized, True)
        snapshot = event.to_snapshot()
        self.assertIsInstance(snapshot, SyntheticWindowSnapshot)
        self.assertIs(snapshot.is_focused, False)
        self.assertIs(snapshot.has_overlay, True)
        self.assertIs(snapshot.is_locked, True)
        self.assertFalse(hasattr(snapshot, "local_image_bytes"))


class CollectorDeliveryTests(CollectorTestBase):
    def test_baseline_then_delivered_masks_secrets(self):
        base = self._event()
        changed = self._event(
            elements=(
                SyntheticUIElement(
                    "e1",
                    "내용",
                    "Edit",
                    "홍길동 " + SAMPLE_PHONE + " " + SAMPLE_EMAIL + " " + SAMPLE_RRN,
                ),
                SyntheticUIElement("e2", "비밀번호", "Edit", SAMPLE_PASSWORD, is_password=True),
            ),
            ocr_lines=("초기 화면", "접수 완료 · 인증번호: " + SAMPLE_OTP),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, changed])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1005.0])

        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "DELIVERED")
        self.assertEqual(results[1]["reason"], "OK")
        self.assertIs(results[1]["delivered"], True)
        self.assertEqual(results[1]["delivered_count"], 1)
        self.assertEqual(sink.calls, 1)
        self.assertEqual(results[1]["payload_bytes"], len(sink.payloads[0]))
        self.assertEqual(results[1]["delivered_bytes"], len(sink.payloads[0]))
        self.assertEqual(adapter.capture_calls, 2)
        self.assertEqual(adapter.captured_window_ids, ["win-note-1", "win-note-1"])

        raw_text = sink.payloads[0].decode("utf-8")
        for secret in (SAMPLE_PHONE, SAMPLE_EMAIL, SAMPLE_RRN, SAMPLE_PASSWORD, SAMPLE_OTP):
            self.assertNotIn(secret, raw_text)
        self.assertIn("[REDACTED:PHONE]", raw_text)
        self.assertIn("[REDACTED:EMAIL]", raw_text)
        self.assertIn("[REDACTED:RRN]", raw_text)
        self.assertIn("[REDACTED:OTP]", raw_text)
        self.assertIn("[REDACTED:PASSWORD]", raw_text)

        payload = json.loads(raw_text)
        self.assertEqual(payload["status"], "OK")
        self.assertIs(payload["external_image_sent"], False)
        self.assertIsNone(payload["image_bytes"])
        self.assertEqual(payload["cost_krw"], 0)
        self.assertIs(payload["untrusted_ui_text"], True)
        self.assertEqual(payload["session_id"], "sess-d-001")
        self.assertEqual(payload["window_title"], "업무 메모 - 메모장")

    def test_other_window_not_captured_or_delivered(self):
        other = self._event(
            window_id="win-other-bank",
            window_title="국민은행 자동이체",
            app_name="Chrome",
            process_name="chrome.exe",
            elements=(SyntheticUIElement("o1", "계좌", "Edit", "다른 창 비밀 내용"),),
            ocr_lines=("다른 창 OCR",),
            pixel_hash="other-0",
        )
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "바뀐 메모"),),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([(base, other), (changed, other)])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])

        self.assertEqual(results[1]["status"], "DELIVERED")
        self.assertEqual(adapter.captured_window_ids, ["win-note-1", "win-note-1"])
        payload = json.loads(sink.payloads[0].decode("utf-8"))
        delivered_text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("다른 창 비밀 내용", delivered_text)
        self.assertNotIn("다른 창 OCR", delivered_text)
        self.assertNotIn("win-other-bank", delivered_text)

    def test_results_and_stats_have_no_raw_ui_text(self):
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "연락처 " + SAMPLE_PHONE),),
            ocr_lines=(SAMPLE_EMAIL,),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, changed])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        text = json.dumps([dict(item) for item in results], ensure_ascii=False, default=str)
        text += json.dumps(dict(collector.stats()), ensure_ascii=False, default=str)
        for secret in (SAMPLE_PHONE, SAMPLE_EMAIL, SAMPLE_PASSWORD):
            self.assertNotIn(secret, text)
        self.assertNotIn(SAMPLE_PHONE, repr(results[1]))
        self.assertIsInstance(results[1], MappingProxyType)
        with self.assertRaises(TypeError):
            results[1]["status"] = "TAMPERED"  # type: ignore[index]

    def test_session_ttl_boundary_and_clock_skew(self):
        frames = [
            self._event(),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),), pixel_hash="pixel-1"),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 B"),), pixel_hash="pixel-2"),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5)
        collector = self._collector(adapter, session=self._session(ttl_sec=60), policy=policy, sink=sink)
        results = self._run(collector, adapter, [1005.0, 1059.0, 1060.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "DELIVERED")
        self.assertEqual(results[2]["status"], "BLOCKED")
        self.assertEqual(results[2]["reason"], "SESSION_EXPIRED")
        self.assertEqual(sink.calls, 1)

        skew_adapter = ScriptedDesktopAdapter([self._event()])
        skew_collector = self._collector(skew_adapter, session=self._session())
        skew_result = skew_collector.collect_once(now_ts=999.0)
        self.assertEqual(skew_result["status"], "BLOCKED")
        self.assertEqual(skew_result["reason"], "CLOCK_SKEW_BLOCKED")
        self.assertEqual(skew_adapter.capture_calls, 0)

        invalid_ttl_adapter = ScriptedDesktopAdapter([self._event()])
        invalid_ttl_collector = self._collector(invalid_ttl_adapter, session=self._session(ttl_sec=1801))
        invalid_ttl = invalid_ttl_collector.collect_once(now_ts=1001.0)
        self.assertEqual((invalid_ttl["status"], invalid_ttl["reason"]), ("BLOCKED", "INVALID_TTL"))

    def test_delivery_cap_one_per_session(self):
        frames = [
            self._event(),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),), pixel_hash="pixel-1"),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 B"),), pixel_hash="pixel-2"),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0, 1002.0])
        self.assertEqual(results[1]["status"], "DELIVERED")
        self.assertEqual(results[2]["status"], "BLOCKED")
        self.assertEqual(results[2]["reason"], "SESSION_DELIVERY_LIMIT_REACHED")
        self.assertEqual(sink.calls, 1)
        self.assertEqual(collector.session.egress_issued_count, 1)
        self.assertEqual(collector.session.egress_consumed_count, 1)
        self.assertEqual(collector.halted_reason, "SESSION_DELIVERY_LIMIT_REACHED")
        self.assertTrue(collector.session.revoked)

    def test_debounce_duplicate_events(self):
        base = self._event()
        event_a = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            ocr_lines=("초기 화면", "추가 A"),
            pixel_hash="pixel-1",
        )
        event_b = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 B"),),
            ocr_lines=("초기 화면", "추가 B"),
            pixel_hash="pixel-2",
        )
        frames = [base, event_a, event_a, event_a, event_b, event_b]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=2.0, max_deliveries_per_session=5)
        collector = self._collector(adapter, policy=policy, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0, 1001.5, 1002.0, 1002.2, 1002.3])

        self.assertEqual([r["status"] for r in results], [
            "BASELINE", "DELIVERED", "DEBOUNCED", "DEBOUNCED", "DELIVERED", "DEBOUNCED",
        ])
        self.assertEqual(results[2]["reason"], "DUPLICATE_EVENT")
        self.assertEqual(collector.delivered_count, 2)
        self.assertEqual(collector.debounced_count, 3)
        self.assertEqual(sink.calls, 2)
        self.assertEqual(collector.session.egress_issued_count, 2)

    def test_debounce_window_boundary_and_zero_disabled(self):
        base = self._event()
        event_a = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, event_a, event_a])
        sink = CaptureSink()
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=2.0, max_deliveries_per_session=5)
        collector = self._collector(adapter, policy=policy, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0, 1003.5])
        self.assertEqual([r["status"] for r in results], ["BASELINE", "DELIVERED", "DELIVERED"])
        self.assertEqual(sink.calls, 2)

        adapter2 = ScriptedDesktopAdapter([base, event_a, event_a])
        sink2 = CaptureSink()
        policy2 = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5)
        collector2 = self._collector(adapter2, policy=policy2, sink=sink2)
        results2 = self._run(collector2, adapter2, [1000.0, 1001.0, 1001.1])
        self.assertEqual([r["status"] for r in results2], ["BASELINE", "DELIVERED", "DELIVERED"])
        self.assertEqual(collector2.debounced_count, 0)
        self.assertEqual(sink2.calls, 2)

    def test_debounce_clock_skew_blocked(self):
        base = self._event()
        event_a = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, event_a, event_a])
        sink = CaptureSink()
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=2.0, max_deliveries_per_session=5)
        collector = self._collector(adapter, policy=policy, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0, 1000.5])
        self.assertEqual(results[1]["status"], "DELIVERED")
        self.assertEqual(results[2]["status"], "BLOCKED")
        self.assertEqual(results[2]["reason"], "CLOCK_SKEW_BLOCKED")
        self.assertEqual(sink.calls, 1)

    def test_revocation_during_capture_blocks(self):
        holder: dict = {}
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )

        def revoke_on_second_capture():
            if adapter.capture_calls == 2:
                holder["session"].revoke("USER_REVOKED")

        adapter = CallbackScriptedAdapter([base, changed], revoke_on_second_capture)
        session = self._session()
        holder["session"] = session
        sink = CaptureSink()
        collector = self._collector(adapter, session=session, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "BLOCKED")
        self.assertEqual(results[1]["reason"], "CONSENT_REVOKED")
        self.assertEqual(sink.calls, 0)
        self.assertTrue(session.revoked)

    def test_stop_flip_during_capture_blocks(self):
        flags = {"stopped": False}
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )

        def flip_stop():
            if adapter.capture_calls == 2:
                flags["stopped"] = True

        adapter = CallbackScriptedAdapter([base, changed], flip_stop)
        session = self._session(stop_checker=lambda: flags["stopped"])
        sink = CaptureSink()
        collector = self._collector(adapter, session=session, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "BLOCKED")
        self.assertEqual(results[1]["reason"], "STOP_ACTIVE")
        self.assertEqual(sink.calls, 0)

    def test_lock_flip_during_capture_blocks(self):
        flags = {"locked": False}
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )

        def flip_lock():
            if adapter.capture_calls == 2:
                flags["locked"] = True

        adapter = CallbackScriptedAdapter([base, changed], flip_lock)
        session = self._session(lock_checker=lambda: flags["locked"])
        sink = CaptureSink()
        collector = self._collector(adapter, session=session, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "BLOCKED")
        self.assertEqual(results[1]["reason"], "WORKSTATION_LOCKED")
        self.assertEqual(sink.calls, 0)

    def test_sink_exception_blocks_and_halts(self):
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )
        calls = {"n": 0}

        def failing_sink(raw):
            calls["n"] += 1
            raise RuntimeError("sink down")

        adapter = ScriptedDesktopAdapter([base, changed])
        collector = self._collector(adapter, sink=failing_sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "BLOCKED")
        self.assertEqual(results[1]["reason"], "DELIVERY_FAILED")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(collector.halted_reason, "DELIVERY_FAILED")
        third = collector.collect_once(now_ts=1002.0)
        self.assertEqual(third["status"], "BLOCKED")
        self.assertEqual(third["reason"], "DELIVERY_FAILED")
        self.assertIs(third["halted"], True)

    def test_gate_stats_recorded_on_delivery(self):
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, changed])
        sink = CaptureSink()
        gate = EgressGate()
        collector = self._collector(adapter, sink=sink, gate=gate)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[1]["status"], "DELIVERED")
        stats = collector.stats()
        self.assertEqual(stats["adapter"], "scripted-synthetic")
        self.assertIs(stats["is_live_adapter"], False)
        self.assertEqual(stats["observed_count"], 2)
        self.assertEqual(stats["baseline_count"], 1)
        self.assertEqual(stats["delivered_count"], 1)
        self.assertEqual(stats["debounced_count"], 0)
        self.assertEqual(stats["blocked_count"], 0)
        self.assertEqual(stats["max_deliveries_per_session"], 1)
        self.assertEqual(stats["gate_stats"]["allowed_count"], 1)
        self.assertEqual(stats["gate_stats"]["blocked_count"], 0)
        self.assertEqual(stats["gate_stats"]["allowed_bytes_total"], results[1]["payload_bytes"])
        self.assertIsInstance(stats, MappingProxyType)


class CollectorBlockingTests(CollectorTestBase):
    def test_stop_default_session_blocks(self):
        session = ObservationSession(
            session_id="sess-d-default",
            selected_window_id="win-note-1",
            selected_window_title="업무 메모 - 메모장",
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            work_dir=str(self.tmp_path),
            lock_checker=lambda: False,
        )
        self.assertIs(session.stop_active, True)
        adapter = ScriptedDesktopAdapter([self._event()])
        sink = CaptureSink()
        collector = self._collector(adapter, session=session, sink=sink)
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        self.assertEqual(adapter.list_calls, 0)
        self.assertEqual(adapter.capture_calls, 0)
        self.assertEqual(sink.calls, 0)

    def test_stop_env_file_and_checker_block(self):
        stop_file = self.tmp_path / "STOP"
        stop_file.write_text("STOP", encoding="utf-8")
        adapter = ScriptedDesktopAdapter([self._event()])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        self.assertEqual(adapter.capture_calls, 0)
        stop_file.unlink()

        empty_dir = self.tmp_path / "empty"
        empty_dir.mkdir()
        os.environ["PC_ASSIST_STOP"] = "yes"
        try:
            adapter_env = ScriptedDesktopAdapter([self._event()])
            collector_env = self._collector(
                adapter_env, session=self._session(work_dir=str(empty_dir)), sink=CaptureSink()
            )
            env_result = collector_env.collect_once(now_ts=1001.0)
            self.assertEqual((env_result["status"], env_result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        finally:
            os.environ.pop("PC_ASSIST_STOP", None)

        flags = {"stop": False}
        base = self._event()
        changed = self._event(pixel_hash="pixel-1")
        adapter2 = ScriptedDesktopAdapter([base, changed])
        sink2 = CaptureSink()
        session2 = self._session(work_dir=str(empty_dir), stop_checker=lambda: flags["stop"])
        collector2 = self._collector(adapter2, session=session2, sink=sink2)
        first = collector2.collect_once(now_ts=1000.0)
        self.assertEqual(first["status"], "BASELINE")
        flags["stop"] = True
        adapter2.advance()
        second = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((second["status"], second["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        self.assertEqual(sink2.calls, 0)

        for bad_checker in (lambda: 0, lambda: None, lambda: "false"):
            adapter3 = ScriptedDesktopAdapter([self._event()])
            collector3 = self._collector(
                adapter3,
                session=self._session(work_dir=str(empty_dir), stop_checker=bad_checker),
                sink=CaptureSink(),
            )
            result3 = collector3.collect_once(now_ts=1001.0)
            self.assertEqual(result3["reason"], "STOP_ACTIVE")

    def test_consent_and_indicator_required(self):
        for consent in (False, "true", 1, None):
            adapter = ScriptedDesktopAdapter([self._event()])
            collector = self._collector(adapter, session=self._session(consent_granted=consent), sink=CaptureSink())
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "CONSENT_REQUIRED"))
            self.assertEqual(adapter.capture_calls, 0)
        for indicator in (False, 1, "yes", None):
            adapter = ScriptedDesktopAdapter([self._event()])
            collector = self._collector(adapter, session=self._session(indicator_visible=indicator), sink=CaptureSink())
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "INDICATOR_REQUIRED"))
            self.assertEqual(adapter.capture_calls, 0)

    def test_sensitive_windows_blocked(self):
        cases = [
            ("국민은행 자동이체", "Chrome", "chrome.exe"),
            ("업무 메모 - 메모장", "1Password", "1password.exe"),
            ("업무 메모 - 메모장", "1pass" + ZWSP + "word", "app.exe"),
            ("ＫＢ스타뱅킹 메모", "Chrome", "chrome.exe"),
            ("업무 메모 - 메모장", "메모장", "KakaoPay.exe"),
        ]
        for title, app_name, process_name in cases:
            adapter = ScriptedDesktopAdapter(
                [self._event(window_title=title, app_name=app_name, process_name=process_name)]
            )
            collector = self._collector(
                adapter,
                session=self._session(selected_window_title=title),
                sink=CaptureSink(),
            )
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["reason"], "SENSITIVE_WINDOW_BLOCKED")
            self.assertEqual(adapter.capture_calls, 0)

    def test_title_change_and_unselected_and_closed(self):
        base = self._event()
        changed_title = self._event(window_title="업무 메모 - 메모장 (변경)", pixel_hash="pixel-1")
        adapter = ScriptedDesktopAdapter([base, changed_title])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1001.0])
        self.assertEqual(results[0]["status"], "BASELINE")
        self.assertEqual(results[1]["status"], "BLOCKED")
        self.assertEqual(results[1]["reason"], "WINDOW_STATE_CHANGED")
        self.assertEqual(sink.calls, 0)
        self.assertTrue(collector.session.revoked)
        again = collector.collect_once(now_ts=1002.0)
        self.assertEqual(again["reason"], "WINDOW_STATE_CHANGED")
        self.assertIs(again["halted"], True)

        selected_descriptor = base.to_descriptor()
        other_snapshot = self._event(
            window_id="win-other-1",
            elements=(SyntheticUIElement("e1", "내용", "Edit", "다른 창"),),
        ).to_snapshot()
        static_adapter = StaticAdapter(
            listing=AdapterCapture("OK", "OK", windows=(selected_descriptor,)),
            capture=AdapterCapture("OK", "OK", snapshot=other_snapshot),
        )
        collector2 = self._collector(static_adapter, sink=CaptureSink())
        result2 = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "UNSELECTED_WINDOW"))
        self.assertEqual(static_adapter.capture_calls, 1)

        closed = self._event(exists=False)
        adapter3 = ScriptedDesktopAdapter([base, closed])
        sink3 = CaptureSink()
        session3 = self._session()
        collector3 = self._collector(adapter3, session=session3, sink=sink3)
        results3 = self._run(collector3, adapter3, [1000.0, 1001.0])
        self.assertEqual(results3[0]["status"], "BASELINE")
        self.assertEqual(results3[1]["status"], "BLOCKED")
        self.assertEqual(results3[1]["reason"], "WINDOW_CLOSED")
        self.assertTrue(session3.revoked)
        self.assertEqual(sink3.calls, 0)
        # A brand-new collector reusing the same session cannot resume.
        new_collector = self._collector(ScriptedDesktopAdapter([base]), session=session3, sink=CaptureSink())
        new_result = new_collector.collect_once(now_ts=1002.0)
        self.assertEqual((new_result["status"], new_result["reason"]), ("BLOCKED", "CONSENT_REVOKED"))

        other_only = self._event(window_id="win-other-2", window_title="다른 창")
        adapter4 = ScriptedDesktopAdapter([(other_only,)])
        collector4 = self._collector(adapter4, sink=CaptureSink())
        result4 = collector4.collect_once(now_ts=1001.0)
        self.assertEqual((result4["status"], result4["reason"]), ("BLOCKED", "WINDOW_CLOSED"))
        self.assertEqual(adapter4.capture_calls, 0)

    def test_focus_overlay_lock_snapshot_blocks(self):
        cases = [
            ({"is_focused": False}, "UNFOCUSED_WINDOW"),
            ({"is_focused": 1}, "UNFOCUSED_WINDOW"),
            ({"has_overlay": True}, "OVERLAY_DETECTED"),
            ({"has_overlay": "false"}, "OVERLAY_DETECTED"),
            ({"is_locked": True}, "WORKSTATION_LOCKED"),
            ({"is_locked": 0}, "WORKSTATION_LOCKED"),
        ]
        for overrides, expected in cases:
            adapter = ScriptedDesktopAdapter([self._event(**overrides)])
            sink = CaptureSink()
            collector = self._collector(adapter, sink=sink)
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual((result["status"], result["reason"]), ("BLOCKED", expected))
            self.assertEqual(adapter.capture_calls, 0)
            self.assertEqual(sink.calls, 0)

        # Snapshot-only flag mismatch is still caught after capture.
        descriptor = self._event().to_descriptor()
        snapshot = self._event(has_overlay=True).to_snapshot()
        static_adapter = StaticAdapter(
            listing=AdapterCapture("OK", "OK", windows=(descriptor,)),
            capture=AdapterCapture("OK", "OK", snapshot=snapshot),
        )
        collector = self._collector(static_adapter, sink=CaptureSink())
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "OVERLAY_DETECTED"))
        self.assertEqual(static_adapter.capture_calls, 1)

    def test_live_lock_checker_required_and_strict_bool(self):
        adapter = ScriptedDesktopAdapter([self._event()])
        session = self._session(lock_checker=None)
        collector = self._collector(adapter, session=session, sink=CaptureSink())
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "LOCK_CHECKER_REQUIRED"))
        self.assertEqual(adapter.list_calls, 0)
        self.assertEqual(adapter.capture_calls, 0)

        for checker in (lambda: True, lambda: 1, lambda: None, lambda: "false"):
            adapter2 = ScriptedDesktopAdapter([self._event()])
            collector2 = self._collector(
                adapter2,
                session=self._session(lock_checker=checker),
                sink=CaptureSink(),
            )
            result2 = collector2.collect_once(now_ts=1001.0)
            self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "WORKSTATION_LOCKED"))
            self.assertEqual(adapter2.capture_calls, 0)

        def raising_lock():
            raise RuntimeError("lock probe failed")

        adapter3 = ScriptedDesktopAdapter([self._event()])
        collector3 = self._collector(
            adapter3,
            session=self._session(lock_checker=raising_lock),
            sink=CaptureSink(),
        )
        self.assertEqual(collector3.collect_once(now_ts=1001.0)["reason"], "WORKSTATION_LOCKED")

        # Explicit collector lock_checker overrides the session signal (AND-style fail-closed).
        adapter4 = ScriptedDesktopAdapter([self._event()])
        collector4 = self._collector(
            adapter4,
            session=self._session(lock_checker=lambda: False),
            sink=CaptureSink(),
            lock_checker=lambda: True,
        )
        self.assertEqual(collector4.collect_once(now_ts=1001.0)["reason"], "WORKSTATION_LOCKED")

        # Opting out of the live lock requirement must be explicit via policy.
        base = self._event()
        changed = self._event(
            elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 A"),),
            pixel_hash="pixel-1",
        )
        adapter5 = ScriptedDesktopAdapter([base, changed])
        sink5 = CaptureSink()
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), require_live_lock_checker=False)
        collector5 = self._collector(
            adapter5,
            session=self._session(lock_checker=None),
            policy=policy,
            sink=sink5,
        )
        results5 = self._run(collector5, adapter5, [1000.0, 1001.0])
        self.assertEqual([r["status"] for r in results5], ["BASELINE", "DELIVERED"])
        self.assertEqual(sink5.calls, 1)

    def test_process_allowlist_and_minimized(self):
        policy = CollectorPolicy(allowed_processes=["notepad.exe"])
        adapter = ScriptedDesktopAdapter(
            [self._event(process_name="C:\\Windows\\System32\\NOTEPAD.EXE")]
        )
        collector = self._collector(adapter, policy=policy, sink=CaptureSink())
        self.assertEqual(collector.collect_once(now_ts=1001.0)["status"], "BASELINE")

        adapter2 = ScriptedDesktopAdapter([self._event(process_name="chrome.exe")])
        sink2 = CaptureSink()
        collector2 = self._collector(adapter2, policy=policy, sink=sink2)
        result2 = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "PROCESS_NOT_ALLOWED"))
        self.assertEqual(adapter2.capture_calls, 0)
        self.assertEqual(sink2.calls, 0)

        adapter3 = ScriptedDesktopAdapter([self._event(process_name="")])
        collector3 = self._collector(adapter3, policy=policy, sink=CaptureSink())
        self.assertEqual(collector3.collect_once(now_ts=1001.0)["reason"], "PROCESS_NOT_ALLOWED")

        adapter4 = ScriptedDesktopAdapter([self._event(is_minimized=True)])
        collector4 = self._collector(adapter4, sink=CaptureSink())
        result4 = collector4.collect_once(now_ts=1001.0)
        self.assertEqual((result4["status"], result4["reason"]), ("BLOCKED", "WINDOW_MINIMIZED"))
        self.assertEqual(adapter4.capture_calls, 0)

    def test_observation_limits(self):
        many_elements = (
            SyntheticUIElement("e1", "내용", "Edit", "하나"),
            SyntheticUIElement("e2", "내용2", "Edit", "둘"),
        )
        adapter = ScriptedDesktopAdapter([self._event(elements=many_elements)])
        collector = self._collector(
            adapter,
            policy=CollectorPolicy(allowed_processes=("notepad.exe",), max_elements=1),
            sink=CaptureSink(),
        )
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "OBSERVATION_LIMIT_EXCEEDED"))
        self.assertEqual(adapter.capture_calls, 1)

        adapter2 = ScriptedDesktopAdapter([self._event(ocr_lines=("첫 줄", "둘째 줄"))])
        collector2 = self._collector(
            adapter2,
            policy=CollectorPolicy(allowed_processes=("notepad.exe",), max_ocr_lines=1),
            sink=CaptureSink(),
        )
        result2 = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "OBSERVATION_LIMIT_EXCEEDED"))

    def test_live_adapter_blocked(self):
        adapter = LiveScriptedAdapter([self._event()])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "LIVE_ADAPTER_BLOCKED"))
        self.assertEqual(adapter.list_calls, 0)
        self.assertEqual(adapter.capture_calls, 0)
        self.assertEqual(sink.calls, 0)

    def test_adapter_unavailable_offline_blocks(self):
        adapter = WindowsUiaOcrAdapter(
            stop_active=False,
            work_dir=str(self.tmp_path),
            platform_name="linux",
        )
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason"], "UNAVAILABLE_OFFLINE")
        self.assertEqual(result["detail"], "NOT_WINDOWS")
        self.assertEqual(sink.calls, 0)

        adapter_stop = WindowsUiaOcrAdapter(stop_active=True, work_dir=str(self.tmp_path))
        collector_stop = self._collector(adapter_stop, sink=CaptureSink())
        result_stop = collector_stop.collect_once(now_ts=1001.0)
        self.assertEqual((result_stop["status"], result_stop["reason"]), ("BLOCKED", "STOP_ACTIVE"))

    def test_adapter_exceptions_fail_closed(self):
        cases = [
            ("is_live", "IS_LIVE_EXCEPTION"),
            ("availability", "AVAILABILITY_EXCEPTION"),
            ("list", "LIST_WINDOWS_EXCEPTION"),
            ("capture", "CAPTURE_EXCEPTION"),
        ]
        for where, detail in cases:
            adapter = RaisingAdapter(where)
            sink = CaptureSink()
            collector = self._collector(adapter, sink=sink)
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "ADAPTER_ERROR"))
            self.assertEqual(result["detail"], detail)
            self.assertEqual(sink.calls, 0)

        bad_status_adapter = StaticAdapter(availability="OK")
        collector2 = self._collector(bad_status_adapter, sink=CaptureSink())
        result2 = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "ADAPTER_ERROR"))
        self.assertEqual(result2["detail"], "INVALID_ADAPTER_STATUS")

    def test_malformed_descriptor_and_snapshot_blocked(self):
        base = self._event()
        bad_descriptor = WindowDescriptor(window_id="win-note-1", window_title=123)  # type: ignore[arg-type]
        adapter = StaticAdapter(listing=AdapterCapture("OK", "OK", windows=(bad_descriptor,)))
        collector = self._collector(adapter, sink=CaptureSink())
        result = collector.collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "INVALID_INPUT"))

        snapshot = base.to_snapshot()
        adapter2 = StaticAdapter(
            listing=AdapterCapture("OK", "OK", windows=(base.to_descriptor(),)),
            capture=AdapterCapture("OK", "OK", snapshot="not-a-snapshot"),  # type: ignore[arg-type]
        )
        collector2 = self._collector(adapter2, sink=CaptureSink())
        result2 = collector2.collect_once(now_ts=1001.0)
        self.assertEqual((result2["status"], result2["reason"]), ("BLOCKED", "INVALID_INPUT"))

        adapter3 = StaticAdapter(
            listing=AdapterCapture("OK", "OK", windows=(base.to_descriptor(),)),
            capture=AdapterCapture("OK", "OK", snapshot=snapshot),
            availability="OK",  # invalid status type also blocked
        )
        collector3 = self._collector(adapter3, sink=CaptureSink())
        self.assertEqual(collector3.collect_once(now_ts=1001.0)["reason"], "ADAPTER_ERROR")

    def test_restart_is_stop_locked_and_consent_less(self):
        prior = CollectorRunConfig(
            session_id="sess-prior",
            selected_window_id="win-note-1",
            selected_window_title="업무 메모 - 메모장",
            created_at_ts=1000.0,
            ttl_sec=300,
            consent_granted=True,
            indicator_visible=True,
            stop_active=False,
            work_dir=str(self.tmp_path),
        )
        restarted = CollectorRunConfig.after_restart(prior, now_ts=2000.0, new_session_id="sess-restart")
        self.assertIs(restarted.stop_active, True)
        self.assertIs(restarted.consent_granted, False)
        self.assertIs(restarted.indicator_visible, False)
        self.assertEqual(restarted.created_at_ts, 2000.0)
        self.assertEqual(restarted.session_id, "sess-restart")
        # The prior config is immutable and unchanged.
        self.assertIs(prior.stop_active, False)
        self.assertIs(prior.consent_granted, True)

        session = restarted.build_session(lock_checker=lambda: False)
        self.assertIs(session.stop_active, True)
        self.assertIs(session.consent_granted, False)
        self.assertIs(session.indicator_visible, False)
        adapter = ScriptedDesktopAdapter([self._event()])
        sink = CaptureSink()
        collector = self._collector(adapter, session=session, sink=sink)
        result = collector.collect_once(now_ts=2001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        self.assertEqual(adapter.list_calls, 0)
        self.assertEqual(adapter.capture_calls, 0)
        self.assertEqual(sink.calls, 0)

        fresh = CollectorRunConfig.fresh_locked(
            session_id="sess-fresh",
            selected_window_id="win-note-1",
            selected_window_title="업무 메모 - 메모장",
            created_at_ts=3000.0,
            work_dir=str(self.tmp_path),
        )
        self.assertIs(fresh.stop_active, True)
        self.assertIs(fresh.consent_granted, False)
        self.assertIs(fresh.indicator_visible, False)

        with self.assertRaises(TypeError):
            CollectorRunConfig.after_restart(None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CollectorRunConfig.after_restart(prior, now_ts=math.nan)

    def test_blocked_session_cannot_resume_with_new_collector(self):
        base = self._event()
        changed_title = self._event(window_title="업무 메모 - 메모장 (변경)", pixel_hash="pixel-1")
        session = self._session()
        adapter = ScriptedDesktopAdapter([base, changed_title])
        collector1 = self._collector(adapter, session=session, sink=CaptureSink())
        results = self._run(collector1, adapter, [1000.0, 1001.0])
        self.assertEqual(results[1]["reason"], "WINDOW_STATE_CHANGED")
        self.assertTrue(session.revoked)
        self.assertEqual(session.revocation_reason, "WINDOW_STATE_CHANGED")

        adapter2 = ScriptedDesktopAdapter([base])
        sink2 = CaptureSink()
        collector2 = self._collector(adapter2, session=session, sink=sink2)
        result = collector2.collect_once(now_ts=1002.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "CONSENT_REVOKED"))
        self.assertEqual(adapter2.capture_calls, 0)
        self.assertEqual(sink2.calls, 0)


class CollectorHelperTests(CollectorTestBase):
    def test_sanitize_observation_text_masks_and_truncates(self):
        text = "연락처 " + SAMPLE_PHONE + " 메일 " + SAMPLE_EMAIL + " 주민 " + SAMPLE_RRN
        masked = sanitize_observation_text(text)
        for secret in (SAMPLE_PHONE, SAMPLE_EMAIL, SAMPLE_RRN):
            self.assertNotIn(secret, masked)
        for tag in ("[REDACTED:PHONE]", "[REDACTED:EMAIL]", "[REDACTED:RRN]"):
            self.assertIn(tag, masked)

        card_masked = sanitize_observation_text("카드 " + SAMPLE_CARD)
        self.assertNotIn(SAMPLE_CARD, card_masked)
        self.assertIn("[REDACTED:CARD]", card_masked)

        otp_masked = sanitize_observation_text("인증번호: " + SAMPLE_OTP)
        self.assertNotIn(SAMPLE_OTP, otp_masked)
        self.assertIn("[REDACTED:OTP]", otp_masked)

        pw_masked = sanitize_observation_text("비밀번호: " + SAMPLE_PASSWORD)
        self.assertNotIn(SAMPLE_PASSWORD, pw_masked)
        self.assertIn("[REDACTED:PASSWORD]", pw_masked)

        zw_masked = sanitize_observation_text("010" + ZWSP + "-" + "1234-" + "5678")
        self.assertIn("[REDACTED:PHONE]", zw_masked)

        self.assertEqual(sanitize_observation_text("가" * 50, max_chars=10), "가" * 7 + "...")
        self.assertEqual(sanitize_observation_text("가" * 50, max_chars=2), "가가")
        self.assertEqual(sanitize_observation_text(None), "")
        self.assertEqual(sanitize_observation_text(123), "")
        self.assertEqual(sanitize_observation_text("text", max_chars=0), "")

    def test_is_sensitive_descriptor_variants(self):
        normal = WindowDescriptor(window_id="win-note-1", window_title="업무 메모 - 메모장", app_name="메모장", process_name="notepad.exe")
        self.assertIs(is_sensitive_descriptor(normal), False)
        self.assertIs(is_sensitive_descriptor(WindowDescriptor(window_id="w", window_title="국민은행")), True)
        self.assertIs(is_sensitive_descriptor(WindowDescriptor(window_id="w", window_title="메모", app_name="1pass" + ZWSP + "word")), True)
        self.assertIs(is_sensitive_descriptor(WindowDescriptor(window_id="w", window_title="ＫＢ스타뱅킹")), True)
        self.assertIs(is_sensitive_descriptor(WindowDescriptor(window_id="w", window_title="메모", process_name="KakaoPay.exe")), True)
        self.assertIs(is_sensitive_descriptor(WindowDescriptor(window_id="w", window_title=123)), True)  # type: ignore[arg-type]
        self.assertIs(is_sensitive_descriptor("not-a-descriptor"), True)  # type: ignore[arg-type]

    def test_masked_event_fingerprint_is_stable_and_masked(self):
        event_a = self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "연락처 " + SAMPLE_PHONE_2),))
        event_b = self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "연락처 " + SAMPLE_PHONE_3),))
        event_c = self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "다른 일반 텍스트"),))
        fp_a = masked_event_fingerprint(event_a.to_snapshot())
        fp_a2 = masked_event_fingerprint(event_a.to_snapshot())
        fp_b = masked_event_fingerprint(event_b.to_snapshot())
        fp_c = masked_event_fingerprint(event_c.to_snapshot())
        self.assertEqual(fp_a, fp_a2)
        self.assertRegex(fp_a, r"^[0-9a-f]{64}$")
        # Raw secret values are masked before hashing: different phone digits map to the same fingerprint.
        self.assertEqual(fp_a, fp_b)
        self.assertNotEqual(fp_a, fp_c)
        self.assertNotIn(SAMPLE_PHONE_2, fp_a)
        with self.assertRaises(TypeError):
            masked_event_fingerprint("not-a-snapshot")  # type: ignore[arg-type]

    def test_policy_and_config_validation(self):
        with self.assertRaises(ValueError):
            CollectorPolicy(debounce_sec=-1.0)
        with self.assertRaises(ValueError):
            CollectorPolicy(debounce_sec=math.nan)
        with self.assertRaises(ValueError):
            CollectorPolicy(debounce_sec=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CollectorPolicy(max_elements=-1)
        with self.assertRaises(ValueError):
            CollectorPolicy(max_elements=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CollectorPolicy(max_ocr_lines=-1)
        with self.assertRaises(ValueError):
            CollectorPolicy(max_deliveries_per_session=-1)
        with self.assertRaises(TypeError):
            CollectorPolicy(allowed_processes="notepad.exe")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CollectorPolicy(allowed_processes=[" "])
        with self.assertRaises(TypeError):
            CollectorPolicy(require_live_lock_checker="yes")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            CollectorPolicy(allow_live_adapter=1)  # type: ignore[arg-type]

        policy = CollectorPolicy(allowed_processes=["C:\\Windows\\NOTEPAD.EXE", "notepad.exe"])
        self.assertEqual(policy.allowed_processes, frozenset({"notepad.exe"}))
        self.assertEqual(CollectorPolicy().allowed_processes, frozenset())

    def test_collector_constructor_validation(self):
        adapter = ScriptedDesktopAdapter([self._event()])
        session = self._session()
        with self.assertRaises(TypeError):
            ScreenObservationCollector(None, adapter)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(session, object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(session, adapter, policy=object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(session, adapter, sink=1)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(session, adapter, gate=object())  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(session, adapter, lock_checker=1)  # type: ignore[arg-type]

        default_sink = DiscardingLocalSink()
        self.assertEqual(default_sink.delivered_count, 0)
        self.assertIsNone(default_sink.last_sha256)
        default_sink(b"abc")
        self.assertEqual(default_sink.delivered_count, 1)
        self.assertEqual(default_sink.delivered_bytes, 3)
        self.assertRegex(default_sink.last_sha256 or "", r"^[0-9a-f]{64}$")
        with self.assertRaises(TypeError):
            default_sink("not-bytes")  # type: ignore[arg-type]

    def test_module_source_has_no_os_network_or_file_apis(self):
        files = [
            REPO_ROOT / "lab" / "pc_assist" / "collector.py",
            REPO_ROOT / "lab" / "pc_assist" / "collector_adapters.py",
            REPO_ROOT / "lab" / "pc_assist" / "synthetic_adapter.py",
        ]
        forbidden_import = re.compile(
            r"^\s*(?:import|from)\s+(?:pywinauto|uiautomation|winocr|urllib|http|requests|socket|"
            r"subprocess|ctypes|win32gui|win32api|win32con|PIL|pytesseract|mss)\b",
            re.MULTILINE,
        )
        forbidden_tokens = (
            "open(",
            "write_text(",
            "write_bytes(",
            "json.dump(",
            "tempfile",
            "os.mkdir",
            "shutil.",
            "ImageGrab",
            "SendInput",
            "PostMessage",
        )
        for path in files:
            source = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden_import.search(source), f"forbidden import in {path.name}")
            for token in forbidden_tokens:
                self.assertNotIn(token, source, f"forbidden token {token} in {path.name}")

    def test_run_config_build_session_defaults(self):
        config = CollectorRunConfig(
            session_id="sess-config",
            selected_window_id="win-note-1",
            selected_window_title="업무 메모 - 메모장",
            created_at_ts=1000.0,
            work_dir=str(self.tmp_path),
        )
        self.assertIs(config.stop_active, True)
        self.assertIs(config.consent_granted, False)
        self.assertIs(config.indicator_visible, False)
        self.assertEqual(config.ttl_sec, 300)
        session = config.build_session(lock_checker=lambda: False)
        self.assertIsInstance(session, ObservationSession)
        self.assertEqual(session.session_id, "sess-config")
        self.assertIs(session.stop_active, True)


class CollectorHardeningRegressionTests(CollectorTestBase):
    """PKL3-RP-057 P2 regressions: F-01 percent-encoded masking, F-02 empty allowlist."""

    @staticmethod
    def _pct_all(text: str) -> str:
        return "".join("%%%02X" % byte for byte in text.encode("utf-8"))

    def _pct_times(self, text: str, layers: int) -> str:
        encoded = text
        for _ in range(layers):
            encoded = self._pct_all(encoded)
        return encoded

    def test_empty_allowed_processes_always_process_not_allowed(self):
        for policy in (
            CollectorPolicy(),
            CollectorPolicy(allowed_processes=()),
            CollectorPolicy(allowed_processes=frozenset()),
            CollectorPolicy(allowed_processes=[]),
        ):
            self.assertEqual(policy.allowed_processes, frozenset())
            for process_name in ("notepad.exe", "chrome.exe"):
                adapter = ScriptedDesktopAdapter([self._event(process_name=process_name)])
                sink = CaptureSink()
                collector = self._collector(adapter, policy=policy, sink=sink)
                result = collector.collect_once(now_ts=1001.0)
                self.assertEqual(
                    (result["status"], result["reason"]), ("BLOCKED", "PROCESS_NOT_ALLOWED")
                )
                self.assertIs(collector.session.revoked, True)
                self.assertEqual(collector.session.revocation_reason, "PROCESS_NOT_ALLOWED")
                self.assertEqual(adapter.capture_calls, 0)
                self.assertEqual(sink.calls, 0)
                again = collector.collect_once(now_ts=1002.0)
                self.assertEqual(again["status"], "BLOCKED")
                self.assertIs(again.get("halted"), True)

    def test_percent_encoded_pii_masked_for_1_to_3_layers(self):
        secrets = (
            (SAMPLE_PHONE, SAMPLE_PHONE[:8], "[REDACTED:PHONE]"),
            (SAMPLE_EMAIL, "tester", "[REDACTED:EMAIL]"),
            (SAMPLE_RRN, SAMPLE_RRN[:6], "[REDACTED:RRN]"),
        )
        for secret, token, marker in secrets:
            for layers in (1, 2, 3):
                encoded = self._pct_times(secret, layers)
                masked = sanitize_observation_text("값 " + encoded + " 끝")
                self.assertNotIn(token, masked)
                self.assertNotIn(encoded, masked)
                self.assertIn(marker, masked)
                # observer_poc.mask_sensitive_text is rebound in memory when collector imports.
                self.assertNotIn(token, mask_sensitive_text("값 " + encoded + " 끝"))

    def test_percent_encoded_pii_removed_from_delivered_payload(self):
        encoded_phone = self._pct_times(SAMPLE_PHONE, 2)
        encoded_email = self._pct_times(SAMPLE_EMAIL, 3)
        encoded_rrn = self._pct_times(SAMPLE_RRN, 1)
        base = self._event(pixel_hash="pixel-0")
        changed = self._event(
            elements=(
                SyntheticUIElement("e1", "내용", "Edit", "메일 " + encoded_email),
                SyntheticUIElement("e2", "메모", "Edit", "주민 " + encoded_rrn),
            ),
            ocr_lines=("코드 " + encoded_phone,),
            pixel_hash="pixel-1",
        )
        adapter = ScriptedDesktopAdapter([base, changed])
        sink = CaptureSink()
        collector = self._collector(adapter, sink=sink)
        results = self._run(collector, adapter, [1000.0, 1005.0])
        self.assertEqual(results[1]["status"], "DELIVERED")
        blob = sink.payloads[0].decode("utf-8", errors="replace")
        one_layer_phone = self._pct_times(SAMPLE_PHONE, 1)
        for forbidden in (
            encoded_phone,
            encoded_email,
            encoded_rrn,
            one_layer_phone,
            "010-1234",
            "tester",
            "900101",
        ):
            self.assertNotIn(forbidden, blob)
        self.assertIn("[REDACTED:PHONE]", blob)
        self.assertIn("[REDACTED:EMAIL]", blob)
        self.assertIn("[REDACTED:RRN]", blob)

    def test_percent_decoding_is_bounded_and_preserves_benign_text(self):
        benign = "진행률 100%25 완료"
        self.assertEqual(sanitize_observation_text(benign), benign)
        deep = self._pct_times(SAMPLE_PHONE, 8)
        masked_deep = sanitize_observation_text("값 " + deep + " 끝")
        self.assertNotIn("010", masked_deep)
        self.assertNotIn("5678", masked_deep)
        self.assertIsInstance(sanitize_observation_text("%25" * 4000), str)
        self.assertIsInstance(sanitize_observation_text("가" * 50000, max_chars=300), str)
        self.assertEqual(sanitize_observation_text("100% ZZ %2"), "100% ZZ %2")
        fullwidth_percent = self._pct_times(SAMPLE_PHONE, 1).replace("%", "\uff05")
        masked_fullwidth = sanitize_observation_text("값 " + fullwidth_percent + " 끝")
        self.assertNotIn("010", masked_fullwidth)
        self.assertIn("[REDACTED:PHONE]", masked_fullwidth)


class CollectorP3HardeningRegressionTests(CollectorTestBase):
    """PKL3-RP-058 P3 regressions: F-03 env STOP, F-10 percent-safe boundary reload."""

    @staticmethod
    def _pct_all(text: str) -> str:
        return "".join("%%%02X" % byte for byte in text.encode("utf-8"))

    def _pct_times(self, text: str, layers: int) -> str:
        encoded = text
        for _ in range(layers):
            encoded = self._pct_all(encoded)
        return encoded

    def test_env_stop_variable_fail_closed_for_collector(self):
        empty_dir = self.tmp_path / "env_stop_empty"
        empty_dir.mkdir()
        for value in ("TRUE", "true", "1", "yes", "on", "halt"):
            os.environ["STOP"] = value
            try:
                self.assertIs(env_stop_signal_active(), True)
                self.assertEqual(env_stop_state("STOP"), (True, True))
                adapter = ScriptedDesktopAdapter([self._event()])
                sink = CaptureSink()
                collector = self._collector(
                    adapter, session=self._session(work_dir=str(empty_dir)), sink=sink
                )
                result = collector.collect_once(now_ts=1001.0)
                self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
                self.assertEqual(adapter.list_calls, 0)
                self.assertEqual(adapter.capture_calls, 0)
                self.assertEqual(sink.calls, 0)
                self.assertIs(collector.session.revoked, True)
            finally:
                os.environ.pop("STOP", None)

        for value in ("0", "false", "no", "off", " Off "):
            os.environ["STOP"] = value
            try:
                self.assertIs(env_stop_signal_active(), False)
                self.assertEqual(env_stop_state("STOP"), (True, False))
                adapter = ScriptedDesktopAdapter([self._event()])
                collector = self._collector(
                    adapter, session=self._session(work_dir=str(empty_dir)), sink=CaptureSink()
                )
                result = collector.collect_once(now_ts=1001.0)
                self.assertEqual(result["status"], "BASELINE")
            finally:
                os.environ.pop("STOP", None)

        self.assertEqual(env_stop_state("STOP"), (False, False))
        self.assertIs(env_stop_signal_active(), False)

    def test_env_pc_assist_stop_still_blocks_with_env_stop_absent(self):
        empty_dir = self.tmp_path / "env_stop_pc"
        empty_dir.mkdir()
        os.environ["PC_ASSIST_STOP"] = "TRUE"
        try:
            self.assertEqual(env_stop_state("PC_ASSIST_STOP"), (True, True))
            adapter = ScriptedDesktopAdapter([self._event()])
            collector = self._collector(
                adapter, session=self._session(work_dir=str(empty_dir)), sink=CaptureSink()
            )
            result = collector.collect_once(now_ts=1001.0)
            self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
            self.assertEqual(adapter.capture_calls, 0)
        finally:
            os.environ.pop("PC_ASSIST_STOP", None)

    def test_percent_safe_binding_self_heals_and_utility_restores(self):
        encoded = self._pct_times(SAMPLE_EMAIL, 2)
        raw = collector_module._RAW_MASK_SENSITIVE_TEXT
        wrapper = collector_module._mask_sensitive_text_percent_safe
        self.assertIs(observer_poc_module.mask_sensitive_text, wrapper)
        self.assertIs(ensure_percent_safe_mask_binding(), False)

        try:
            # Simulate an observer_poc rebind loss (what importlib.reload(observer_poc) does
            # to the module dict) without reloading the shared module object in-process.
            observer_poc_module.__dict__["mask_sensitive_text"] = raw
            self.assertIs(observer_poc_module.__dict__["mask_sensitive_text"], raw)
            # Direct collector calls never depend on the module attribute rebinding.
            self.assertNotIn("tester", sanitize_observation_text("값 " + encoded + " 끝"))
            # Attribute access self-heals through the module hook.
            self.assertIs(observer_poc_module.mask_sensitive_text, wrapper)
            self.assertIs(observer_poc_module.__dict__["mask_sensitive_text"], wrapper)
            masked = observer_poc_module.mask_sensitive_text("값 " + encoded + " 끝")
            self.assertNotIn("tester", masked)
            self.assertIn("[REDACTED:EMAIL]", masked)

            # The explicit rebind utility also restores a lost binding and reports it.
            observer_poc_module.__dict__["mask_sensitive_text"] = raw
            self.assertIs(ensure_percent_safe_mask_binding(), True)
            self.assertIs(observer_poc_module.__dict__["mask_sensitive_text"], wrapper)
            self.assertIs(ensure_percent_safe_mask_binding(), False)

            # Fingerprint path calls the rebind utility itself before observer helpers.
            observer_poc_module.__dict__["mask_sensitive_text"] = raw
            snapshot = SyntheticWindowSnapshot(
                window_id="win-note-1",
                window_title="업무 메모 - 메모장",
                elements=[SyntheticUIElement("e1", "내용", "Edit", "값 " + encoded)],
                ocr_lines=[],
                pixel_hash="h-0",
                is_focused=True,
                has_overlay=False,
                is_locked=False,
            )
            digest = masked_event_fingerprint(snapshot)
            self.assertRegex(digest, r"[0-9a-f]{64}\Z")
            self.assertIs(observer_poc_module.__dict__["mask_sensitive_text"], wrapper)
        finally:
            ensure_percent_safe_mask_binding()

    def test_observer_poc_reload_keeps_percent_safe_boundary_subprocess(self):
        email = "hong." + "gildong" + "@" + "example.com"
        phone = "010-" + "1234" + "-" + "5678"
        script = "\n".join(
            [
                "import importlib, json",
                "from lab.pc_assist import collector as col",
                "from lab.pc_assist import observer_poc as op",
                f"email = {email!r}",
                f"phone = {phone!r}",
                "def enc(s, n):",
                "    for _ in range(n):",
                "        s = ''.join('%%%02X' % b for b in s.encode())",
                "    return s",
                "e2 = enc(email, 2)",
                "e4 = enc(email, 4)",
                "p4 = enc(phone, 4)",
                "out = {}",
                "out['before_is_wrapper'] = op.mask_sensitive_text is col._mask_sensitive_text_percent_safe",
                "out['before_mask'] = op.mask_sensitive_text('v ' + e2 + ' x')",
                "op2 = importlib.reload(op)",
                "out['same_module'] = op2 is op",
                "out['after_is_wrapper'] = op.mask_sensitive_text is col._mask_sensitive_text_percent_safe",
                "out['after_mask'] = op.mask_sensitive_text('v ' + e2 + ' x')",
                "out['after_mask_4'] = op.mask_sensitive_text('v ' + p4 + ' x')",
                "out['sanitize'] = col.sanitize_observation_text('v ' + e2 + ' x')",
                "col2 = importlib.reload(col)",
                "out['after_col_is_wrapper'] = op.mask_sensitive_text is col2._mask_sensitive_text_percent_safe",
                "out['after_col_mask'] = op.mask_sensitive_text('v ' + e4 + ' x')",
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
        self.assertIs(data["before_is_wrapper"], True)
        self.assertIs(data["same_module"], True)
        self.assertIs(data["after_is_wrapper"], True)
        self.assertIs(data["after_col_is_wrapper"], True)
        for key in ("before_mask", "after_mask", "after_mask_4", "sanitize", "after_col_mask"):
            value = str(data[key])
            self.assertIn("[REDACTED", value, key)
            self.assertNotIn("hong.gildong", value, key)
            self.assertNotIn("%68", value, key)
            self.assertNotIn("010-1234", value, key)


class CollectorF04F08HardeningTests(CollectorTestBase):
    """PKL3-RP-059 remaining P3/GAP items F-04..F-08 (offline contract + synthetic)."""

    BINDING = {
        "pid": 987654,
        "start_time": 111.5,
        "module_path": "C:\\Windows\\System32\\notepad.exe",
        "hwnd": 65536,
    }

    def _bound_event(self, **overrides):
        params = dict(self.BINDING)
        params.update(overrides)
        return self._event(**params)

    def _assert_stop_blocked(self, result, adapter):
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "STOP_ACTIVE"))
        self.assertEqual(adapter.capture_calls, 0)

    # --- F-04 (R-S-04): custom config.stop_file / HALT marker ---
    def test_halt_marker_blocks_default_collector(self):
        halt = self.tmp_path / "HALT"
        halt.write_text("{}", encoding="utf-8")
        adapter = ScriptedDesktopAdapter([self._event()])
        collector = self._collector(adapter)
        result = collector.collect_once(now_ts=1001.0)
        self._assert_stop_blocked(result, adapter)
        self.assertEqual(adapter.list_calls, 0)
        self.assertTrue(collector.session.revoked)

        halt.unlink()
        halt.mkdir()
        adapter_dir = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(self._collector(adapter_dir).collect_once(now_ts=1001.0), adapter_dir)
        halt.rmdir()

        os.symlink(str(self.tmp_path / "missing-target"), str(halt))
        adapter_link = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(self._collector(adapter_link).collect_once(now_ts=1001.0), adapter_link)
        halt.unlink()

        adapter_ok = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(self._collector(adapter_ok).collect_once(now_ts=1001.0)["status"], "BASELINE")

    def test_config_json_stop_file_and_invalid_config_fail_closed(self):
        cfg = self.tmp_path / "config.json"
        cfg.write_text(json.dumps({"stop_file": "ALT_HALT"}), encoding="utf-8")
        adapter_ok = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(self._collector(adapter_ok).collect_once(now_ts=1001.0)["status"], "BASELINE")

        alt = self.tmp_path / "ALT_HALT"
        alt.write_text("halt", encoding="utf-8")
        adapter_block = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(self._collector(adapter_block).collect_once(now_ts=1001.0), adapter_block)
        alt.unlink()

        # Absolute config.stop_file path outside work_dir.
        other_dir = Path(tempfile.mkdtemp(prefix="d-collector-abs-"))
        self.addCleanup(shutil.rmtree, str(other_dir), True)
        abs_marker = other_dir / "ABS_HALT"
        cfg.write_text(json.dumps({"stop_file": str(abs_marker)}), encoding="utf-8")
        adapter_abs_ok = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(self._collector(adapter_abs_ok).collect_once(now_ts=1001.0)["status"], "BASELINE")
        abs_marker.write_text("x", encoding="utf-8")
        adapter_abs = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(self._collector(adapter_abs).collect_once(now_ts=1001.0), adapter_abs)

        # Traversal / corrupt / non-object / empty / wrong type / oversized: fail closed.
        bad_payloads = (
            json.dumps({"stop_file": "../outside"}),
            "{not json",
            "[]",
            json.dumps({"stop_file": ""}),
            json.dumps({"stop_file": 123}),
            json.dumps({"stop_file": "x"}) + " " * 70000,
        )
        for payload in bad_payloads:
            cfg.write_text(payload, encoding="utf-8")
            adapter_bad = ScriptedDesktopAdapter([self._event()])
            self._assert_stop_blocked(self._collector(adapter_bad).collect_once(now_ts=1001.0), adapter_bad)

        cfg.write_text(json.dumps({"worker_id": "win-pc-01"}), encoding="utf-8")
        adapter_nokey = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(self._collector(adapter_nokey).collect_once(now_ts=1001.0)["status"], "BASELINE")

        cfg.unlink()
        cfg.mkdir()
        adapter_cfgdir = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(self._collector(adapter_cfgdir).collect_once(now_ts=1001.0), adapter_cfgdir)

    def test_stop_markers_resolver_rules(self):
        from lab.pc_assist import stop_markers

        path, error = stop_markers.resolve_stop_file_marker("/tmp/work", "HALT")
        self.assertEqual(Path(path), Path("/tmp/work/HALT"))
        self.assertIsNone(error)
        self.assertEqual(
            stop_markers.resolve_stop_file_marker("/tmp/work", "../HALT"),
            (None, "STOP_FILE_OUTSIDE_WORK_DIR"),
        )
        self.assertEqual(stop_markers.resolve_stop_file_marker("/tmp/work", ""), (None, "INVALID_STOP_FILE"))
        self.assertEqual(stop_markers.resolve_stop_file_marker("/tmp/work", "a\x00b"), (None, "INVALID_STOP_FILE"))
        self.assertEqual(
            stop_markers.resolve_stop_file_marker("/tmp/work", "/var/tmp/HALT"),
            ("/var/tmp/HALT", None),
        )
        status = stop_markers.custom_stop_status(self.tmp_path)
        self.assertIs(status["active"], False)
        self.assertEqual(status["configured_stop_file"], "STOP")
        self.assertIs(stop_markers.custom_stop_signal_active(None), True)  # fail-closed
        self.assertIs(stop_markers.custom_stop_signal_active("   "), True)

    # --- F-05 (R-P-04): hourly/daily rate caps ---
    def test_rate_caps_hourly_boundary_and_no_adapter_call(self):
        frames = [
            self._event(pixel_hash="p0"),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 1"),), pixel_hash="p1"),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 2"),), pixel_hash="p2"),
            self._event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경 3"),), pixel_hash="p3"),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",),
            debounce_sec=0,
            max_deliveries_per_session=10,
            max_per_hour=2,
            max_per_day=5,
        )
        collector = self._collector(adapter, policy=policy, sink=sink)
        r0 = collector.collect_once(now_ts=1000.0)
        adapter.advance()
        r1 = collector.collect_once(now_ts=1001.0)
        adapter.advance()
        r2 = collector.collect_once(now_ts=1002.0)
        adapter.advance()
        list_before = adapter.list_calls
        r3 = collector.collect_once(now_ts=1003.0)
        self.assertEqual([r0["status"], r1["status"], r2["status"]], ["BASELINE", "DELIVERED", "DELIVERED"])
        self.assertEqual((r3["status"], r3["reason"]), ("BLOCKED", "RATE_LIMIT_HOURLY_EXCEEDED"))
        self.assertEqual(adapter.list_calls, list_before)
        self.assertEqual(sink.calls, 2)
        self.assertTrue(collector.session.revoked)
        stats = dict(collector.stats())
        self.assertEqual(stats["max_per_hour"], 2)
        self.assertEqual(stats["max_per_day"], 5)
        self.assertEqual(stats["rate_limiter"]["last_hour"], 2)
        self.assertEqual(stats["rate_limiter"]["last_day"], 2)

    def test_rate_limiter_shared_across_sessions_and_window_boundaries(self):
        limiter = CollectionRateLimiter(max_per_hour=2, max_per_day=3)
        self.assertEqual(limiter.max_per_hour, 2)
        self.assertEqual(limiter.max_per_day, 3)

        def deliver_at(now_ts, idx):
            frames = [
                self._event(pixel_hash="a%d" % idx),
                self._event(
                    elements=(SyntheticUIElement("e1", "내용", "Edit", "내용 %d" % idx),),
                    pixel_hash="b%d" % idx,
                ),
            ]
            adapter = ScriptedDesktopAdapter(frames)
            sink = CaptureSink()
            policy = CollectorPolicy(
                allowed_processes=("notepad.exe",),
                debounce_sec=0,
                max_deliveries_per_session=5,
                max_per_hour=2,
                max_per_day=3,
            )
            collector = ScreenObservationCollector(
                self._session(),
                adapter,
                policy=policy,
                sink=sink,
                lock_checker=lambda: False,
                rate_limiter=limiter,
            )
            baseline = collector.collect_once(now_ts=now_ts)
            adapter.advance()
            delivered = collector.collect_once(now_ts=now_ts + 1.0)
            return baseline, delivered, sink

        self.assertEqual(deliver_at(1000.0, 1)[1]["status"], "DELIVERED")  # 1001
        self.assertEqual(deliver_at(1002.0, 2)[1]["status"], "DELIVERED")  # 1003

        frames3 = [
            self._event(pixel_hash="x0"),
            self._event(elements=(SyntheticUIElement("e1", "n", "Edit", "X"),), pixel_hash="x1"),
        ]
        adapter3 = ScriptedDesktopAdapter(frames3)
        policy3 = CollectorPolicy(
            allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5, max_per_hour=2, max_per_day=3
        )
        collector3 = ScreenObservationCollector(
            self._session(), adapter3, policy=policy3, sink=CaptureSink(), lock_checker=lambda: False, rate_limiter=limiter
        )
        r3 = collector3.collect_once(now_ts=1004.0)
        self.assertEqual((r3["status"], r3["reason"]), ("BLOCKED", "RATE_LIMIT_HOURLY_EXCEEDED"))
        self.assertEqual(adapter3.list_calls, 0)

        # Sliding hourly window: 1001 expires at now - 3600 == 1001 (strict >).
        self.assertEqual(limiter.check(4600.0), "RATE_LIMIT_HOURLY_EXCEEDED")
        self.assertIsNone(limiter.check(4601.0))
        limiter.record(4601.0)
        # Daily cap 3 reached (1001, 1003, 4601).
        self.assertEqual(limiter.check(4602.0), "RATE_LIMIT_DAILY_EXCEEDED")
        snapshot = limiter.snapshot(4602.0)
        self.assertEqual(snapshot["last_day"], 3)
        self.assertEqual(snapshot["max_per_day"], 3)
        # After 24h from 1001 the day window drops the oldest entry (2 remain).
        self.assertIsNone(limiter.check(87402.0))
        with self.assertRaises(ValueError):
            limiter.check(math.nan)
        with self.assertRaises(ValueError):
            limiter.record(True)  # type: ignore[arg-type]

    def test_rate_cap_and_guard_policy_validation(self):
        for kwargs in ({"max_per_hour": -1}, {"max_per_day": -1}, {"max_per_hour": True}, {"max_per_day": 1.5}):
            with self.assertRaises(ValueError):
                CollectorPolicy(**kwargs)  # type: ignore[arg-type]
        for kwargs in ({"require_window_binding": "yes"}, {"require_console_session": 1}):
            with self.assertRaises(TypeError):
                CollectorPolicy(**kwargs)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            CollectionRateLimiter(max_per_hour=-1)
        with self.assertRaises(ValueError):
            CollectionRateLimiter(max_per_day=True)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ScreenObservationCollector(self._session(), ScriptedDesktopAdapter([self._event()]), rate_limiter=object())  # type: ignore[arg-type]

        zero_policy = CollectorPolicy(allowed_processes=("notepad.exe",), max_per_hour=0)
        adapter = ScriptedDesktopAdapter([self._event()])
        result = self._collector(adapter, policy=zero_policy).collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "RATE_LIMIT_HOURLY_EXCEEDED"))
        self.assertEqual(adapter.list_calls, 0)

    # --- F-06 (R-W-09 / C-05): PID+start_time+module_path+hwnd binding ---
    def test_window_binding_pins_identity_and_blocks_change(self):
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",),
            debounce_sec=0,
            max_deliveries_per_session=5,
            require_window_binding=True,
        )
        frames = [
            self._bound_event(pixel_hash="p0"),
            self._bound_event(elements=(SyntheticUIElement("e1", "내용", "Edit", "변경"),), pixel_hash="p1"),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        collector = self._collector(adapter, policy=policy, sink=sink)
        r0 = collector.collect_once(now_ts=1001.0)
        adapter.advance()
        r1 = collector.collect_once(now_ts=1002.0)
        self.assertEqual([r0["status"], r1["status"]], ["BASELINE", "DELIVERED"])
        text = json.dumps([dict(r0), dict(r1), dict(collector.stats())], ensure_ascii=False, default=str)
        self.assertNotIn("987654", text)
        self.assertNotIn("System32", text)

        for changed in (
            {"pid": 987655},
            {"start_time": 222.5},
            {"module_path": "C:\\Windows\\System32\\evil.exe"},
            {"hwnd": 65537},
        ):
            frames_bad = [
                self._bound_event(pixel_hash="q0"),
                self._bound_event(
                    elements=(SyntheticUIElement("e1", "내용", "Edit", "변경"),),
                    pixel_hash="q1",
                    **changed,
                ),
            ]
            adapter_bad = ScriptedDesktopAdapter(frames_bad)
            collector_bad = self._collector(adapter_bad, policy=policy, sink=CaptureSink())
            self.assertEqual(collector_bad.collect_once(now_ts=1001.0)["status"], "BASELINE")
            adapter_bad.advance()
            rb = collector_bad.collect_once(now_ts=1002.0)
            self.assertEqual((rb["status"], rb["reason"]), ("BLOCKED", "WINDOW_IDENTITY_CHANGED"), changed)
            self.assertEqual(adapter_bad.capture_calls, 1)
            self.assertTrue(collector_bad.session.revoked)

    def test_window_binding_required_and_invalid_values_fail_closed(self):
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), require_window_binding=True)
        adapter = ScriptedDesktopAdapter([self._event()])
        result = self._collector(adapter, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "WINDOW_BINDING_REQUIRED"))
        self.assertEqual(adapter.list_calls, 1)
        self.assertEqual(adapter.capture_calls, 0)

        invalid_variants = (
            {"pid": 0},
            {"pid": True},
            {"pid": "987654"},
            {"start_time": 0},
            {"start_time": -1.0},
            {"start_time": math.nan},
            {"start_time": True},
            {"module_path": "  "},
            {"module_path": 5},
            {"hwnd": 0},
            {"hwnd": ""},
            {"hwnd": True},
            {"hwnd": None},
        )
        for variant in invalid_variants:
            params = dict(self.BINDING)
            params.update(variant)
            adapter_bad = ScriptedDesktopAdapter([self._event(**params)])
            result_bad = self._collector(adapter_bad, policy=policy).collect_once(now_ts=1001.0)
            self.assertEqual((result_bad["status"], result_bad["reason"]), ("BLOCKED", "WINDOW_BINDING_INVALID"), variant)
            self.assertEqual(adapter_bad.capture_calls, 0)

        adapter_supplied = ScriptedDesktopAdapter([self._bound_event(pid=0)])
        result_supplied = self._collector(adapter_supplied).collect_once(now_ts=1001.0)
        self.assertEqual((result_supplied["status"], result_supplied["reason"]), ("BLOCKED", "WINDOW_BINDING_INVALID"))

        live_policy = CollectorPolicy(allowed_processes=("notepad.exe",), allow_live_adapter=True)
        adapter_live = LiveScriptedAdapter([self._bound_event()])
        result_live = self._collector(adapter_live, policy=live_policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_live["status"], result_live["reason"]), ("BLOCKED", "LIVE_ADAPTER_HARDENING_REQUIRED"))
        self.assertEqual(adapter_live.capture_calls, 0)

    # --- F-07 (R-W-11 / C-02): cross-window Z-order occlusion ---
    def test_z_order_and_occlusion_guard(self):
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5)

        adapter_flag = ScriptedDesktopAdapter([self._event(is_occluded=True)])
        result_flag = self._collector(adapter_flag, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_flag["status"], result_flag["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))
        self.assertEqual(adapter_flag.capture_calls, 0)

        adapter_invalid = ScriptedDesktopAdapter([self._event(is_occluded=1)])
        result_invalid = self._collector(adapter_invalid, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_invalid["status"], result_invalid["reason"]), ("BLOCKED", "OCCLUSION_STATE_INVALID"))

        adapter_occluders = ScriptedDesktopAdapter([self._event(occluders=("win-over",))])
        result_occ = self._collector(adapter_occluders, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_occ["status"], result_occ["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))

        adapter_self = ScriptedDesktopAdapter([self._event(occluders=("win-note-1",))])
        self.assertEqual(self._collector(adapter_self, policy=policy).collect_once(now_ts=1001.0)["status"], "BASELINE")

        selected = self._event(z_order=1, bounds=(0, 0, 100, 100), pixel_hash="s")
        above_overlap = self._event(
            window_id="win-over",
            window_title="겹친 알림창",
            app_name="알림",
            process_name="notify.exe",
            z_order=0,
            bounds=(50, 50, 150, 150),
            pixel_hash="o",
        )
        adapter_z = ScriptedDesktopAdapter([(selected, above_overlap)])
        result_z = self._collector(adapter_z, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_z["status"], result_z["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))

        above_far = self._event(
            window_id="win-over",
            window_title="옆 창",
            app_name="알림",
            process_name="notify.exe",
            z_order=0,
            bounds=(200, 0, 300, 100),
            pixel_hash="o",
        )
        adapter_far = ScriptedDesktopAdapter([(selected, above_far)])
        self.assertEqual(self._collector(adapter_far, policy=policy).collect_once(now_ts=1001.0)["status"], "BASELINE")

        below = self._event(
            window_id="win-over",
            window_title="아래 창",
            app_name="알림",
            process_name="notify.exe",
            z_order=2,
            bounds=(0, 0, 100, 100),
            pixel_hash="o",
        )
        adapter_below = ScriptedDesktopAdapter([(selected, below)])
        self.assertEqual(self._collector(adapter_below, policy=policy).collect_once(now_ts=1001.0)["status"], "BASELINE")

        above_nogeo = self._event(
            window_id="win-over",
            window_title="겹친 알림창",
            app_name="알림",
            process_name="notify.exe",
            z_order=0,
            pixel_hash="o",
        )
        adapter_nogeo = ScriptedDesktopAdapter([(selected, above_nogeo)])
        result_nogeo = self._collector(adapter_nogeo, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_nogeo["status"], result_nogeo["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))

        for bad in ({"z_order": -1}, {"z_order": True}, {"z_order": "0"}, {"bounds": (0, 0, 100)}):
            params = {"pixel_hash": "b"}
            params.update(bad)
            adapter_bad = ScriptedDesktopAdapter([self._event(**params)])
            result_bad = self._collector(adapter_bad, policy=policy).collect_once(now_ts=1001.0)
            self.assertEqual((result_bad["status"], result_bad["reason"]), ("BLOCKED", "OCCLUSION_STATE_INVALID"), bad)

    # --- F-08 (R-W-10 / C-04, C-09): RDP/WTS session + remote control ---
    def test_remote_session_guard(self):
        good = {
            "session_type": "console",
            "session_connected": True,
            "active_console_session": True,
            "remote_control_active": False,
        }
        policy = CollectorPolicy(allowed_processes=("notepad.exe",), require_console_session=True)
        adapter_ok = ScriptedDesktopAdapter([self._event(**good)])
        self.assertEqual(self._collector(adapter_ok, policy=policy).collect_once(now_ts=1001.0)["status"], "BASELINE")

        adapter_missing = ScriptedDesktopAdapter([self._event()])
        result_missing = self._collector(adapter_missing, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_missing["status"], result_missing["reason"]), ("BLOCKED", "REMOTE_SESSION_STATE_UNKNOWN"))

        cases = (
            ({"session_type": "rdp"}, "REMOTE_SESSION_BLOCKED"),
            ({"session_type": "RDP"}, "REMOTE_SESSION_BLOCKED"),
            ({"session_type": "remote_session"}, "REMOTE_SESSION_BLOCKED"),
            ({"session_type": "weird"}, "REMOTE_SESSION_STATE_INVALID"),
            ({"session_connected": False}, "SESSION_DISCONNECTED"),
            ({"session_connected": None}, "SESSION_DISCONNECTED"),
            ({"session_connected": 1}, "SESSION_DISCONNECTED"),
            ({"active_console_session": False}, "NON_CONSOLE_SESSION"),
            ({"remote_control_active": True}, "REMOTE_CONTROL_DETECTED"),
            ({"remote_control_active": None}, "REMOTE_CONTROL_DETECTED"),
            ({"remote_control_active": 0}, "REMOTE_CONTROL_DETECTED"),
        )
        for override, reason in cases:
            params = dict(good)
            params.update(override)
            adapter_b = ScriptedDesktopAdapter([self._event(**params)])
            result_b = self._collector(adapter_b, policy=policy).collect_once(now_ts=1001.0)
            self.assertEqual((result_b["status"], result_b["reason"]), ("BLOCKED", reason), override)
            self.assertEqual(adapter_b.capture_calls, 0)

        # Supplied session state is enforced even without the policy flag.
        adapter_supplied = ScriptedDesktopAdapter(
            [
                self._event(
                    session_type="rdp",
                    session_connected=True,
                    active_console_session=True,
                    remote_control_active=False,
                )
            ]
        )
        result_supplied = self._collector(adapter_supplied).collect_once(now_ts=1001.0)
        self.assertEqual((result_supplied["status"], result_supplied["reason"]), ("BLOCKED", "REMOTE_SESSION_BLOCKED"))

        # Default policy + no session fields stays allowed for the synthetic prep phase.
        adapter_default = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(self._collector(adapter_default).collect_once(now_ts=1001.0)["status"], "BASELINE")

    def test_windows_stub_reports_hardening_capabilities_without_os(self):
        stub = WindowsUiaOcrAdapter()
        caps = stub.hardening_capabilities()
        self.assertIs(caps["window_binding_contract"], True)
        self.assertIs(caps["window_binding_os_acquisition"], False)
        self.assertIs(caps["z_order_occlusion_contract"], True)
        self.assertIs(caps["z_order_occlusion_os_acquisition"], False)
        self.assertIs(caps["remote_session_contract"], True)
        self.assertIs(caps["remote_session_os_acquisition"], False)
        self.assertEqual(caps["os_capture_calls"], 0)
        fields = set(WindowDescriptor.__dataclass_fields__)
        for name in (
            "pid",
            "start_time",
            "module_path",
            "hwnd",
            "z_order",
            "is_occluded",
            "occluders",
            "session_type",
            "session_connected",
            "active_console_session",
            "remote_control_active",
        ):
            self.assertIn(name, fields)

    # --- PKL3-RP-063 P3-1..P3-4: PathLike work_dir, atomic limiter slot, sticky guards, partial z-order ---
    def test_pathlike_work_dir_honors_custom_stop_markers(self):
        halt = self.tmp_path / "HALT"
        halt.write_text("halt", encoding="utf-8")
        session = self._session(work_dir=self.tmp_path)
        self.assertIsInstance(session.work_dir, Path)
        adapter = ScriptedDesktopAdapter([self._event()])
        collector = self._collector(adapter, session=session)
        self._assert_stop_blocked(collector.collect_once(now_ts=1001.0), adapter)
        self.assertEqual(adapter.list_calls, 0)
        self.assertTrue(collector.session.revoked)
        halt.unlink()

        cfg = self.tmp_path / "config.json"
        cfg.write_text(json.dumps({"stop_file": "ALT_HALT"}), encoding="utf-8")
        adapter_ok = ScriptedDesktopAdapter([self._event()])
        self.assertEqual(
            self._collector(adapter_ok, session=self._session(work_dir=self.tmp_path)).collect_once(now_ts=1001.0)["status"],
            "BASELINE",
        )
        alt = self.tmp_path / "ALT_HALT"
        alt.write_text("halt", encoding="utf-8")
        adapter_alt = ScriptedDesktopAdapter([self._event()])
        self._assert_stop_blocked(
            self._collector(adapter_alt, session=self._session(work_dir=self.tmp_path)).collect_once(now_ts=1001.0),
            adapter_alt,
        )
        alt.unlink()
        cfg.unlink()

        from lab.pc_assist import stop_markers

        self.assertEqual(stop_markers.normalize_work_dir(self.tmp_path), str(self.tmp_path))
        self.assertIsNone(stop_markers.normalize_work_dir(None))
        self.assertIsNone(stop_markers.normalize_work_dir(b"/tmp/x"))
        self.assertIsNone(stop_markers.normalize_work_dir("   "))
        self.assertIsNone(stop_markers.normalize_work_dir("bad\x00dir"))

    def test_rate_limiter_reserve_commit_cancel_is_atomic(self):
        limiter = CollectionRateLimiter(max_per_hour=1, max_per_day=5)
        reason, token = limiter.reserve(1000.0)
        self.assertIsNone(reason)
        self.assertIsInstance(token, int)
        self.assertEqual(limiter.reserve(1000.0)[0], "RATE_LIMIT_HOURLY_EXCEEDED")
        self.assertEqual(limiter.check(1000.0), "RATE_LIMIT_HOURLY_EXCEEDED")
        self.assertEqual(limiter.snapshot(1000.0)["last_hour"], 1)
        self.assertTrue(limiter.cancel(token))
        self.assertFalse(limiter.cancel(token))
        self.assertIsNone(limiter.check(1000.0))
        self.assertEqual(limiter.snapshot(1000.0)["last_hour"], 0)

        reason2, token2 = limiter.reserve(1001.0)
        self.assertIsNone(reason2)
        self.assertTrue(limiter.commit(token2))
        self.assertFalse(limiter.commit(token2))
        self.assertEqual(limiter.check(1001.0), "RATE_LIMIT_HOURLY_EXCEEDED")
        self.assertEqual(limiter.snapshot(1001.0)["last_hour"], 1)
        self.assertEqual(limiter.snapshot(1001.0)["last_day"], 1)
        with self.assertRaises(ValueError):
            limiter.reserve(math.nan)
        self.assertFalse(limiter.commit(True))
        self.assertFalse(limiter.cancel("1"))

    def test_shared_limiter_concurrent_collectors_cannot_exceed_cap(self):
        barrier = threading.Barrier(2)
        limiter = CollectionRateLimiter(max_per_hour=1, max_per_day=5)
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",),
            debounce_sec=0,
            max_deliveries_per_session=5,
            max_per_hour=1,
            max_per_day=5,
        )

        class BarrierAdapter(ScriptedDesktopAdapter):
            block_capture = False

            def capture_window(self, window_id):
                capture = super().capture_window(window_id)
                if self.block_capture:
                    barrier.wait(timeout=10)
                return capture

        collectors = []
        for idx in range(2):
            frames = [
                self._event(pixel_hash="base%d" % idx),
                self._event(
                    elements=(SyntheticUIElement("e1", "내용", "Edit", "새 내용 %d" % idx),),
                    pixel_hash="new%d" % idx,
                ),
            ]
            adapter = BarrierAdapter(frames)
            collector = ScreenObservationCollector(
                self._session(session_id="conc-%d" % idx),
                adapter,
                policy=policy,
                sink=CaptureSink(),
                lock_checker=lambda: False,
                rate_limiter=limiter,
            )
            self.assertEqual(collector.collect_once(now_ts=1000.0)["status"], "BASELINE")
            adapter.advance()
            adapter.block_capture = True
            collectors.append(collector)

        results = [None, None]
        errors = []

        def worker(index):
            try:
                results[index] = dict(collectors[index].collect_once(now_ts=1002.0))
            except Exception as exc:  # pragma: no cover - failure path
                errors.append("%s: %s" % (type(exc).__name__, exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertFalse(errors)
        outcomes = [(r["status"], r["reason"]) for r in results if isinstance(r, dict)]
        self.assertEqual(outcomes.count(("DELIVERED", "OK")), 1, outcomes)
        self.assertEqual(outcomes.count(("BLOCKED", "RATE_LIMIT_HOURLY_EXCEEDED")), 1, outcomes)
        snapshot = limiter.snapshot(1002.0)
        self.assertEqual(snapshot["last_hour"], 1)
        self.assertEqual(snapshot["last_day"], 1)

    def test_window_binding_sticky_after_first_supplied_frame(self):
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5
        )
        frames = [
            self._bound_event(pixel_hash="p0"),
            self._event(
                elements=(SyntheticUIElement("e1", "내용", "Edit", "변경"),),
                pixel_hash="p1",
            ),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        sink = CaptureSink()
        collector = self._collector(adapter, policy=policy, sink=sink)
        self.assertEqual(collector.collect_once(now_ts=1001.0)["status"], "BASELINE")
        adapter.advance()
        result = collector.collect_once(now_ts=1002.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "WINDOW_BINDING_REQUIRED"))
        self.assertEqual(adapter.capture_calls, 1)
        self.assertEqual(sink.calls, 0)
        self.assertTrue(collector.session.revoked)

    def test_session_guard_sticky_after_first_supplied_frame(self):
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5
        )
        good = {
            "session_type": "console",
            "session_connected": True,
            "active_console_session": True,
            "remote_control_active": False,
        }
        frames = [
            self._event(**good, pixel_hash="p0"),
            self._event(
                elements=(SyntheticUIElement("e1", "내용", "Edit", "변경"),),
                pixel_hash="p1",
            ),
        ]
        adapter = ScriptedDesktopAdapter(frames)
        collector = self._collector(adapter, policy=policy)
        self.assertEqual(collector.collect_once(now_ts=1001.0)["status"], "BASELINE")
        adapter.advance()
        result = collector.collect_once(now_ts=1002.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "REMOTE_SESSION_STATE_UNKNOWN"))
        self.assertEqual(adapter.capture_calls, 1)

    def test_occlusion_selected_z_unknown_with_known_other_z_fails_closed(self):
        policy = CollectorPolicy(
            allowed_processes=("notepad.exe",), debounce_sec=0, max_deliveries_per_session=5
        )
        selected_no_z = self._event(bounds=(0, 0, 100, 100), pixel_hash="s")
        other_over = self._event(
            window_id="win-over",
            window_title="겹친 알림창",
            app_name="알림",
            process_name="notify.exe",
            z_order=0,
            bounds=(50, 50, 150, 150),
            pixel_hash="o",
        )
        adapter = ScriptedDesktopAdapter([(selected_no_z, other_over)])
        result = self._collector(adapter, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result["status"], result["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))
        self.assertEqual(adapter.capture_calls, 0)

        other_far = self._event(
            window_id="win-over",
            window_title="옆 창",
            app_name="알림",
            process_name="notify.exe",
            z_order=0,
            bounds=(200, 0, 300, 100),
            pixel_hash="o",
        )
        adapter_far = ScriptedDesktopAdapter([(selected_no_z, other_far)])
        self.assertEqual(
            self._collector(adapter_far, policy=policy).collect_once(now_ts=1001.0)["status"], "BASELINE"
        )

        selected_unknown = self._event(pixel_hash="s")
        adapter_unknown = ScriptedDesktopAdapter([(selected_unknown, other_over)])
        result_unknown = self._collector(adapter_unknown, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_unknown["status"], result_unknown["reason"]), ("BLOCKED", "OCCLUDING_WINDOW_DETECTED"))

        other_bad_z = self._event(
            window_id="win-over",
            window_title="겹친 알림창",
            app_name="알림",
            process_name="notify.exe",
            z_order=-1,
            bounds=(50, 50, 150, 150),
            pixel_hash="o",
        )
        adapter_bad_z = ScriptedDesktopAdapter([(selected_no_z, other_bad_z)])
        result_bad_z = self._collector(adapter_bad_z, policy=policy).collect_once(now_ts=1001.0)
        self.assertEqual((result_bad_z["status"], result_bad_z["reason"]), ("BLOCKED", "OCCLUSION_STATE_INVALID"))


if __name__ == "__main__":
    unittest.main()
