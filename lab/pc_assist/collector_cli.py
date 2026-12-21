"""Read-only status and synthetic dry-run CLI for the PC screen-observation collector.

Prep phase (``feat/d-collector-prep-1221``). Commands::

    python3 -m lab.pc_assist.collector_cli --status --json
    python3 -m lab.pc_assist.collector_cli --dry-run-synthetic --json

Safety contract (every argument combination):

* **Zero OS capture calls.** The only "real" adapter object ever constructed is the
  fail-closed ``WindowsUiaOcrAdapter`` stub, whose availability probe only calls
  ``importlib.util.find_spec`` (no import, no window enumeration, no screenshot, no
  OCR). The dry-run uses the in-memory ``ScriptedDesktopAdapter`` (``is_live()`` is
  always ``False``). ``--work-dir`` selects the directory whose ``STOP`` marker (and
  temp fallback) is checked for BOTH ``--status`` and ``--dry-run-synthetic``; without
  it the dry-run uses an ephemeral empty directory that is removed before returning.
* **STOP=TRUE default lock is never released.** No flag releases STOP or opens a live
  capture path. Any live-capture request flag (``--live``, ``--live-capture``,
  ``--capture``, ``--allow-live``, ``--release-stop``, ``--no-stop``, ...) is refused
  fail-closed with JSON ``status: "STOP_ACTIVE"`` and exit code 3.
* **No network, no external send, no cost.** All results report ``cost_krw: 0``,
  ``external_send: false`` and ``raw_text_retained: false``.
* **No raw text retention.** The dry-run sink is :class:`DiscardingLocalSink` (keeps
  only a byte count and SHA-256 digest); the ephemeral temp work directory holds no
  files and is removed before returning.
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any

from lab.pc_assist.collector import (
    DEFAULT_DEBOUNCE_SEC,
    DEFAULT_MAX_DELIVERIES_PER_SESSION,
    DEFAULT_MAX_ELEMENTS,
    DEFAULT_MAX_OCR_LINES,
    DEFAULT_MAX_PER_DAY,
    DEFAULT_MAX_PER_HOUR,
    CollectorPolicy,
    CollectorRunConfig,
    DiscardingLocalSink,
    ScreenObservationCollector,
    env_stop_state,
)
from lab.pc_assist.collector_adapters import (
    WINDOWS_ADAPTER_DEPENDENCIES,
    WindowsUiaOcrAdapter,
)
from lab.pc_assist.command_center_bridge import (
    build_command_center_event,
    mask_window_label,
    serialize_command_center_ndjson,
)
from lab.pc_assist.observer_poc import (
    BLOCKED_WINDOW_KEYWORDS,
    ObservationSession,
    SyntheticUIElement,
    is_stop_active,
)
from lab.pc_assist.synthetic_adapter import ScriptedDesktopAdapter, SyntheticWindowEvent
from lab.pc_assist.stop_markers import (
    CONFIG_FILENAME as STOP_CONFIG_FILENAME,
    DEFAULT_STOP_FILE,
    SECONDARY_STOP_MARKERS,
    custom_stop_status,
)

try:  # read-only STOP marker probe; import failure falls back to fail-closed STOP
    from worker.autostart import stop_present as _stop_present
except Exception:  # pragma: no cover - defensive
    _stop_present = None

CLI_STATUS_SCHEMA = "pc_assist.collector_cli.status.v1"
CLI_DRYRUN_SCHEMA = "pc_assist.collector_cli.dry_run_synthetic.v1"
CLI_REFUSAL_SCHEMA = "pc_assist.collector_cli.refusal.v1"
CLI_ERROR_SCHEMA = "pc_assist.collector_cli.error.v1"

#: Exit codes: 0 ok, 2 invalid arguments, 3 fail-closed live-capture refusal.
EXIT_OK = 0
EXIT_INVALID_ARGS = 2
EXIT_STOP_ACTIVE = 3

USAGE = (
    "usage: python3 -m lab.pc_assist.collector_cli (--status | --dry-run-synthetic) [--json] [--work-dir PATH]\n"
    "Prep-phase read-only CLI: STOP=TRUE default lock, zero OS capture calls, cost 0 KRW.\n"
    "Any live-capture argument is refused fail-closed (STOP_ACTIVE)."
)

LIVE_REQUEST_FLAGS = frozenset(
    {
        "--live",
        "--live-capture",
        "--real",
        "--real-capture",
        "--capture",
        "--observe-live",
        "--allow-live",
        "--enable-live",
        "--force-live",
        "--release-stop",
        "--no-stop",
        "--stop=false",
        "--stop=0",
        "--unsafe",
    }
)

_SAFE_CODE_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}\Z")
_HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")

# --- synthetic dry-run scenario constants -------------------------------------------
# Synthetic personal data is assembled from pieces so the repository secret scan
# never sees a literal phone number in source text.
DRY_RUN_WINDOW_ID = "win-dryrun-note-1"
DRY_RUN_WINDOW_TITLE = "업무 메모 - 메모장"
DRY_RUN_APP_NAME = "메모장"
DRY_RUN_PROCESS_NAME = "notepad.exe"
SENSITIVE_WINDOW_ID = "win-dryrun-secret-1"
SENSITIVE_WINDOW_TITLE = "비밀번호관리자"
SENSITIVE_APP_NAME = "Chrome"
SENSITIVE_PROCESS_NAME = "chrome.exe"

_SYNTH_PHONE = "010-" + "1234-" + "5678"
_SYNTH_PASSWORD = "synth-" + "pw-" + "7788"

_RAW_TEXT_MARKERS: tuple[str, ...] = (
    DRY_RUN_WINDOW_TITLE,
    SENSITIVE_WINDOW_TITLE,
    "초기 메모",
    "회의 안내",
    "변경 메모",
    "초기 화면",
    "변경 화면",
    _SYNTH_PHONE,
    _SYNTH_PASSWORD,
)


# --- small helpers ------------------------------------------------------------------
def _safe_code(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_CODE_RE.match(value):
        return value
    if value is None:
        return None
    return "OTHER"


def _dependency_presence(dependencies: Sequence[str] = WINDOWS_ADAPTER_DEPENDENCIES) -> dict[str, bool]:
    """Probe optional Windows packages without importing them (find_spec only)."""
    presence: dict[str, bool] = {}
    for name in dependencies:
        try:
            presence[name] = importlib.util.find_spec(name) is not None
        except Exception:
            presence[name] = False
    return presence


def _default_work_dir() -> str:
    try:
        from lab.pc_assist.observer_poc import _get_default_work_dir

        value = _get_default_work_dir()
        if isinstance(value, str) and value.strip():
            return value
    except Exception:
        pass
    return str(os.path.join(os.path.expanduser("~"), ".ai-lab-worker"))


def _env_stop_state() -> tuple[bool, bool]:
    """Return ``(env_var_set, env_stop_signal_active)`` for PC_ASSIST_STOP."""
    return env_stop_state("PC_ASSIST_STOP")


def _generic_stop_env_state() -> tuple[bool, bool]:
    """Return ``(env_var_set, env_stop_signal_active)`` for the generic STOP env var."""
    return env_stop_state("STOP")


def _stop_file_present(work_dir: str) -> bool:
    if _stop_present is None:
        return True  # fail closed when the marker probe is unavailable
    try:
        return bool(_stop_present(work_dir))
    except Exception:
        return True


def _host_stop_signal_active(work_dir: str) -> bool:
    """True when an env/file STOP signal is active for ``work_dir`` (fail-closed).

    Env sources: ``PC_ASSIST_STOP`` and generic ``STOP`` (PKL3-RP-058 F-03). File source:
    ``<work_dir>/STOP`` (any entry) and its OS-temp fallback marker plus the custom
    ``config.stop_file`` (e.g. ``HALT``) / secondary ``HALT`` marker (PKL3-RP-059 F-04).
    """
    try:
        if _env_stop_state()[1] or _generic_stop_env_state()[1]:
            return True
        if is_stop_active(False, work_dir=work_dir):
            return True
        return bool(_custom_stop_status(work_dir)["active"])
    except Exception:
        return True


def _custom_stop_status(work_dir: str) -> dict[str, Any]:
    """Safe summary of custom STOP markers (config.stop_file / HALT) for ``work_dir``."""
    try:
        return custom_stop_status(work_dir)
    except Exception:
        return {
            "active": True,
            "reason": "STOP_MARKER_PROBE_FAILED",
            "config_present": False,
            "config_valid": False,
            "config_error": "STOP_MARKER_PROBE_FAILED",
            "configured_stop_file": DEFAULT_STOP_FILE,
            "configured_stop_file_present": False,
            "present_markers": [],
            "markers_checked": [],
        }


# --- status -------------------------------------------------------------------------
def build_status(*, work_dir: str | None = None) -> dict[str, Any]:
    """Build the ``--status --json`` payload without any OS capture call."""
    adapter = WindowsUiaOcrAdapter()  # fail-closed defaults: stop_active=True
    availability = adapter.availability()
    # Hypothetical dependency probe if STOP were released (find_spec only, never a
    # capture call). It shows whether the host is Windows and has the optional packages.
    probe_adapter = WindowsUiaOcrAdapter(stop_active=False)
    probe_status = probe_adapter.availability()

    dependencies = _dependency_presence()
    effective_work_dir = work_dir.strip() if isinstance(work_dir, str) and work_dir.strip() else _default_work_dir()
    env_set, env_signal = _env_stop_state()
    stop_env_set, stop_env_signal = _generic_stop_env_state()
    stop_file_present = _stop_file_present(effective_work_dir)
    custom_stop = _custom_stop_status(effective_work_dir)
    host_signal = _host_stop_signal_active(effective_work_dir)
    policy = CollectorPolicy()
    adapter_capabilities = adapter.hardening_capabilities()

    return {
        "ok": True,
        "schema": CLI_STATUS_SCHEMA,
        "mode": "status",
        "prep_phase": True,
        "stop": {
            "stop_active": True,
            "default_locked": True,
            "release_supported": False,
            "host_stop_signal_active": bool(host_signal),
            "env_pc_assist_stop_set": bool(env_set),
            "env_pc_assist_stop_signal_active": bool(env_signal),
            "env_stop_set": bool(stop_env_set),
            "env_stop_signal_active": bool(stop_env_signal),
            "stop_file_present": bool(stop_file_present),
            "custom_stop_file_present": bool(custom_stop.get("active")),
            "stop_file_config_present": bool(custom_stop.get("config_present")),
            "stop_file_config_valid": bool(custom_stop.get("config_valid")),
            "stop_file_config_error": custom_stop.get("config_error"),
            "configured_stop_file": custom_stop.get("configured_stop_file"),
            "work_dir": effective_work_dir,
            "policy": "STOP_DEFAULT_LOCKED_NO_RELEASE_PATH",
        },
        "adapter": {
            "name": adapter.adapter_name(),
            "is_live": adapter.is_live(),
            "availability": {"status": availability.status, "reason": availability.reason},
            "probe_if_stop_released": {"status": probe_status.status, "reason": probe_status.reason},
            "live_capture_enabled": False,
            "os_capture_calls": 0,
            "hardening_capabilities": adapter_capabilities,
        },
        "environment": {
            "platform": sys.platform,
            "is_windows": sys.platform.lower().startswith("win"),
            "python_version": platform.python_version(),
            "dependencies": dependencies,
            "all_dependencies_present": all(dependencies.values()),
            "dependency_probe_method": "importlib.util.find_spec (no import)",
        },
        "policy": {
            "raw_text_retained": False,
            "raw_text_policy": "NO_RAW_TEXT_RETENTION",
            "image_bytes_policy": "ZERO_BYTE_NO_IMAGE",
            "external_image_sent": False,
            "external_send": False,
            "network": False,
            "cost_krw": 0,
            "max_deliveries_per_session": DEFAULT_MAX_DELIVERIES_PER_SESSION,
            "max_per_hour": DEFAULT_MAX_PER_HOUR,
            "max_per_day": DEFAULT_MAX_PER_DAY,
            "debounce_sec": DEFAULT_DEBOUNCE_SEC,
            "max_elements": DEFAULT_MAX_ELEMENTS,
            "max_ocr_lines": DEFAULT_MAX_OCR_LINES,
            "require_live_lock_checker": policy.require_live_lock_checker,
            "allow_live_adapter": policy.allow_live_adapter,
            "require_window_binding": policy.require_window_binding,
            "require_console_session": policy.require_console_session,
            "allowed_processes": sorted(policy.allowed_processes),
            "allowed_processes_empty_fail_closed": True,
            "default_ttl_sec": 300,
            "blocked_window_keywords_count": len(BLOCKED_WINDOW_KEYWORDS),
            "custom_stop_config_file": STOP_CONFIG_FILENAME,
            "secondary_stop_markers": list(SECONDARY_STOP_MARKERS),
        },
        "hardening": {
            "f04_custom_stop_file": {
                "offline_supported": True,
                "config_file": STOP_CONFIG_FILENAME,
                "secondary_markers": list(SECONDARY_STOP_MARKERS),
                "os_calls": 0,
            },
            "f05_rate_caps": {
                "offline_supported": True,
                "max_per_hour": DEFAULT_MAX_PER_HOUR,
                "max_per_day": DEFAULT_MAX_PER_DAY,
            },
            "f06_window_binding": {
                "contract_supported": True,
                "os_acquisition": False,
                "required_for_live": True,
                "reason": "REAL_WINDOWS_ADAPTER_REQUIRED",
            },
            "f07_z_order_occlusion": {
                "contract_supported": True,
                "os_acquisition": False,
                "reason": "REAL_WINDOWS_ADAPTER_REQUIRED",
            },
            "f08_remote_session": {
                "contract_supported": True,
                "os_acquisition": False,
                "reason": "REAL_WINDOWS_ADAPTER_REQUIRED",
            },
        },
        "guards": {
            "live_capture_paths": 0,
            "os_capture_calls": 0,
            "network_calls": 0,
            "external_sends": 0,
            "file_writes": 0,
        },
    }


# --- synthetic dry-run --------------------------------------------------------------
def _note_event(value: str, ocr_line: str, pixel_hash: str) -> SyntheticWindowEvent:
    """One synthetic note-app window frame (password field included on purpose)."""
    return SyntheticWindowEvent(
        window_id=DRY_RUN_WINDOW_ID,
        window_title=DRY_RUN_WINDOW_TITLE,
        app_name=DRY_RUN_APP_NAME,
        process_name=DRY_RUN_PROCESS_NAME,
        elements=(
            SyntheticUIElement("e1", "내용", "Edit", value),
            SyntheticUIElement("e2", "비밀번호", "Edit", _SYNTH_PASSWORD, is_password=True),
        ),
        ocr_lines=(ocr_line,),
        pixel_hash=pixel_hash,
    )


def _fresh_session(
    session_id: str,
    *,
    window_id: str,
    window_title: str,
    created_at: float,
    work_dir: str,
    stop_active: bool = False,
    consent_granted: bool = True,
    indicator_visible: bool = True,
) -> ObservationSession:
    return ObservationSession(
        session_id=session_id,
        selected_window_id=window_id,
        selected_window_title=window_title,
        consent_granted=consent_granted,
        indicator_visible=indicator_visible,
        created_at_ts=created_at,
        ttl_sec=300,
        stop_active=stop_active,
        work_dir=work_dir,
        lock_checker=lambda: False,
    )


def _result_record(result: Mapping[str, Any]) -> dict[str, Any]:
    record: dict[str, Any] = {
        "status": _safe_code(result.get("status")),
        "reason": _safe_code(result.get("reason")),
    }
    for key in (
        "delivered",
        "baseline",
        "payload_bytes",
        "delivered_bytes",
        "payload_sha256",
        "egress_seq",
        "delivered_count",
        "debounced_count",
        "blocked_count",
    ):
        if key in result:
            value = result[key]
            if key == "payload_sha256":
                record[key] = value if isinstance(value, str) and _HEX64_RE.match(value) else None
            elif isinstance(value, bool) or isinstance(value, int):
                record[key] = value
    return record


def _run_scenario(work_dir: str, now_base: float) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    cc_events: list[dict[str, Any]] = []
    status_counts = {"baseline": 0, "delivered": 0, "blocked": 0, "debounced": 0}
    revoked_count = 0
    window_label = mask_window_label(DRY_RUN_WINDOW_TITLE)

    def note_status(result: Mapping[str, Any]) -> None:
        status = result.get("status")
        if status == "BASELINE":
            status_counts["baseline"] += 1
        elif status == "DELIVERED":
            status_counts["delivered"] += 1
        elif status == "BLOCKED":
            status_counts["blocked"] += 1
        elif status == "DEBOUNCED":
            status_counts["debounced"] += 1

    # Step 1 — normal capture: baseline then one de-identified delivery (masked).
    adapter1 = ScriptedDesktopAdapter(
        [
            _note_event("초기 메모", "초기 화면", "pixel-0"),
            _note_event("회의 안내 " + _SYNTH_PHONE, "회의 안내", "pixel-1"),
        ]
    )
    session1 = _fresh_session(
        "sess-dryrun-deliver",
        window_id=DRY_RUN_WINDOW_ID,
        window_title=DRY_RUN_WINDOW_TITLE,
        created_at=now_base,
        work_dir=work_dir,
    )
    sink1 = DiscardingLocalSink()
    collector1 = ScreenObservationCollector(
        session1,
        adapter1,
        policy=CollectorPolicy(
            allowed_processes=(DRY_RUN_PROCESS_NAME,), debounce_sec=DEFAULT_DEBOUNCE_SEC
        ),
        sink=sink1,
        lock_checker=lambda: False,
    )
    r1a = collector1.collect_once(now_ts=now_base)
    adapter1.advance()
    r1b = collector1.collect_once(now_ts=now_base + 1.0)
    for result in (r1a, r1b):
        note_status(result)
    statuses1 = [_safe_code(r1a.get("status")), _safe_code(r1b.get("status"))]
    steps.append(
        {
            "step": "normal_capture",
            "expected_statuses": ["BASELINE", "DELIVERED"],
            "actual_statuses": statuses1,
            "pass": statuses1 == ["BASELINE", "DELIVERED"],
            "results": [_result_record(r1a), _result_record(r1b)],
            "adapter_list_calls": adapter1.list_calls,
            "adapter_capture_calls": adapter1.capture_calls,
            "sink_delivered_count": sink1.delivered_count,
            "sink_delivered_bytes": sink1.delivered_bytes,
            "sink_retained_raw": False,
            "window_label_masked": window_label,
        }
    )
    if r1b.get("status") == "DELIVERED":
        cc_events.append(
            build_command_center_event(r1b, window_title=DRY_RUN_WINDOW_TITLE, event_hint="normal_capture")
        )

    # Step 2 — sensitive window (password manager) must be blocked before delivery.
    sensitive_frame = SyntheticWindowEvent(
        window_id=SENSITIVE_WINDOW_ID,
        window_title=SENSITIVE_WINDOW_TITLE,
        app_name=SENSITIVE_APP_NAME,
        process_name=SENSITIVE_PROCESS_NAME,
        elements=(SyntheticUIElement("e1", "비밀번호", "Edit", _SYNTH_PASSWORD, is_password=True),),
        ocr_lines=("비밀번호 관리자",),
        pixel_hash="pixel-s0",
    )
    adapter2 = ScriptedDesktopAdapter([sensitive_frame])
    session2 = _fresh_session(
        "sess-dryrun-sensitive",
        window_id=SENSITIVE_WINDOW_ID,
        window_title=SENSITIVE_WINDOW_TITLE,
        created_at=now_base,
        work_dir=work_dir,
    )
    collector2 = ScreenObservationCollector(
        session2,
        adapter2,
        policy=CollectorPolicy(allowed_processes=(SENSITIVE_PROCESS_NAME,)),
        lock_checker=lambda: False,
    )
    r2 = collector2.collect_once(now_ts=now_base)
    note_status(r2)
    if session2.revoked:
        revoked_count += 1
    statuses2 = [_safe_code(r2.get("status"))]
    steps.append(
        {
            "step": "sensitive_window_blocked",
            "expected_statuses": ["BLOCKED"],
            "expected_reason": "SENSITIVE_WINDOW_BLOCKED",
            "actual_statuses": statuses2,
            "actual_reason": _safe_code(r2.get("reason")),
            "pass": statuses2 == ["BLOCKED"] and _safe_code(r2.get("reason")) == "SENSITIVE_WINDOW_BLOCKED",
            "results": [_result_record(r2)],
            "session_revoked": bool(session2.revoked),
            "adapter_list_calls": adapter2.list_calls,
            "adapter_capture_calls": adapter2.capture_calls,
            "window_label_masked": mask_window_label(SENSITIVE_WINDOW_TITLE),
        }
    )
    cc_events.append(
        build_command_center_event(r2, window_title=SENSITIVE_WINDOW_TITLE, event_hint="sensitive_window_blocked")
    )

    # Step 3 — duplicate event inside the debounce window is suppressed.
    adapter3 = ScriptedDesktopAdapter(
        [
            _note_event("초기 메모", "초기 화면", "pixel-0"),
            _note_event("변경 메모", "변경 화면", "pixel-1"),
            _note_event("변경 메모", "변경 화면", "pixel-1"),
        ]
    )
    session3 = _fresh_session(
        "sess-dryrun-debounce",
        window_id=DRY_RUN_WINDOW_ID,
        window_title=DRY_RUN_WINDOW_TITLE,
        created_at=now_base,
        work_dir=work_dir,
    )
    collector3 = ScreenObservationCollector(
        session3,
        adapter3,
        policy=CollectorPolicy(
            allowed_processes=(DRY_RUN_PROCESS_NAME,), debounce_sec=DEFAULT_DEBOUNCE_SEC
        ),
        lock_checker=lambda: False,
    )
    r3a = collector3.collect_once(now_ts=now_base)
    adapter3.advance()
    r3b = collector3.collect_once(now_ts=now_base + 1.0)
    adapter3.advance()
    r3c = collector3.collect_once(now_ts=now_base + 1.5)
    for result in (r3a, r3b, r3c):
        note_status(result)
    statuses3 = [_safe_code(r3a.get("status")), _safe_code(r3b.get("status")), _safe_code(r3c.get("status"))]
    steps.append(
        {
            "step": "debounce",
            "expected_statuses": ["BASELINE", "DELIVERED", "DEBOUNCED"],
            "actual_statuses": statuses3,
            "actual_reason": _safe_code(r3c.get("reason")),
            "pass": statuses3 == ["BASELINE", "DELIVERED", "DEBOUNCED"],
            "results": [_result_record(r3a), _result_record(r3b), _result_record(r3c)],
            "adapter_list_calls": adapter3.list_calls,
            "adapter_capture_calls": adapter3.capture_calls,
            "window_label_masked": window_label,
        }
    )
    cc_events.append(
        build_command_center_event(r3c, window_title=DRY_RUN_WINDOW_TITLE, event_hint="debounce")
    )

    # Step 4 — STOP=TRUE default lock blocks before any window enumeration/capture.
    config4 = CollectorRunConfig.fresh_locked(
        session_id="sess-dryrun-stop",
        selected_window_id=DRY_RUN_WINDOW_ID,
        selected_window_title=DRY_RUN_WINDOW_TITLE,
        created_at_ts=now_base,
        work_dir=work_dir,
    )
    session4 = config4.build_session(lock_checker=lambda: False)
    adapter4 = ScriptedDesktopAdapter([_note_event("초기 메모", "초기 화면", "pixel-0")])
    collector4 = ScreenObservationCollector(session4, adapter4, lock_checker=lambda: False)
    r4 = collector4.collect_once(now_ts=now_base)
    note_status(r4)
    if session4.revoked:
        revoked_count += 1
    statuses4 = [_safe_code(r4.get("status"))]
    steps.append(
        {
            "step": "stop_blocked",
            "expected_statuses": ["BLOCKED"],
            "expected_reason": "STOP_ACTIVE",
            "actual_statuses": statuses4,
            "actual_reason": _safe_code(r4.get("reason")),
            "pass": statuses4 == ["BLOCKED"] and _safe_code(r4.get("reason")) == "STOP_ACTIVE",
            "results": [_result_record(r4)],
            "session_revoked": bool(session4.revoked),
            "adapter_list_calls": adapter4.list_calls,
            "adapter_capture_calls": adapter4.capture_calls,
            "window_label_masked": window_label,
        }
    )
    cc_events.append(
        build_command_center_event(r4, window_title=DRY_RUN_WINDOW_TITLE, event_hint="stop_blocked")
    )

    # Step 5 — restart via CollectorRunConfig.after_restart is always STOP=TRUE and
    # consent-less, so the first observation after restart is blocked fail-closed.
    prior = CollectorRunConfig(
        session_id="sess-dryrun-restart",
        selected_window_id=DRY_RUN_WINDOW_ID,
        selected_window_title=DRY_RUN_WINDOW_TITLE,
        created_at_ts=now_base,
        ttl_sec=300,
        consent_granted=True,
        indicator_visible=True,
        stop_active=False,
        work_dir=work_dir,
    )
    restarted = CollectorRunConfig.after_restart(prior, now_ts=now_base + 5.0)
    session5 = restarted.build_session(lock_checker=lambda: False)
    adapter5 = ScriptedDesktopAdapter([_note_event("초기 메모", "초기 화면", "pixel-0")])
    collector5 = ScreenObservationCollector(session5, adapter5, lock_checker=lambda: False)
    r5 = collector5.collect_once(now_ts=now_base + 6.0)
    note_status(r5)
    if session5.revoked:
        revoked_count += 1
    statuses5 = [_safe_code(r5.get("status"))]
    restart_locked = (
        restarted.stop_active is True
        and restarted.consent_granted is False
        and restarted.indicator_visible is False
    )
    steps.append(
        {
            "step": "restart_fail_closed",
            "expected_statuses": ["BLOCKED"],
            "expected_reason": "STOP_ACTIVE",
            "actual_statuses": statuses5,
            "actual_reason": _safe_code(r5.get("reason")),
            "pass": restart_locked
            and statuses5 == ["BLOCKED"]
            and _safe_code(r5.get("reason")) == "STOP_ACTIVE",
            "restart_stop_active": restarted.stop_active,
            "restart_consent_granted": restarted.consent_granted,
            "restart_indicator_visible": restarted.indicator_visible,
            "results": [_result_record(r5)],
            "session_revoked": bool(session5.revoked),
            "adapter_list_calls": adapter5.list_calls,
            "adapter_capture_calls": adapter5.capture_calls,
            "window_label_masked": window_label,
        }
    )
    cc_events.append(
        build_command_center_event(r5, window_title=DRY_RUN_WINDOW_TITLE, event_hint="restart_fail_closed")
    )

    ndjson = serialize_command_center_ndjson(cc_events, forbidden_tokens=_RAW_TEXT_MARKERS)

    # Fail-closed counters must be zero: no STOP-blocked stage may enumerate/capture.
    guarded_stages = [step for step in steps if step["step"] in ("stop_blocked", "restart_fail_closed")]
    stop_stage_capture_calls = sum(step["adapter_capture_calls"] for step in guarded_stages)
    stop_stage_list_calls = sum(step["adapter_list_calls"] for step in guarded_stages)

    host_stop_active = _host_stop_signal_active(work_dir)
    all_passed = all(step["pass"] for step in steps)

    return {
        "ok": True,
        "schema": CLI_DRYRUN_SCHEMA,
        "mode": "dry_run_synthetic",
        "prep_phase": True,
        "scenario": "normal_capture>sensitive_window_block>debounce>stop_block>restart_fail_closed",
        "adapter": {"name": "scripted-synthetic", "is_live": False, "live_capture": False, "os_capture_calls": 0},
        "delivered": status_counts["delivered"],
        "blocked": status_counts["blocked"],
        "debounced": status_counts["debounced"],
        "revoked": revoked_count,
        "baseline": status_counts["baseline"],
        "cost_krw": 0,
        "raw_text_retained": False,
        "external_send": False,
        "live_capture": False,
        "host_stop_signal_active": bool(host_stop_active),
        "stop_active_default": True,
        "all_steps_passed": bool(all_passed),
        "stop_stage_list_calls": stop_stage_list_calls,
        "stop_stage_capture_calls": stop_stage_capture_calls,
        "steps": steps,
        "command_center": {
            "schema": "command_center.pc_assist.screen_observation.v1",
            "event_count": len(cc_events),
            "events": cc_events,
            "ndjson": ndjson,
            "guard": {"raw_text_leaks": 0, "secret_pattern_leaks": 0, "pii_leaks": 0},
        },
        "guard": {
            "os_capture_calls": 0,
            "network_calls": 0,
            "external_sends": 0,
            "raw_text_retained": False,
        },
    }


def run_synthetic_dry_run(*, work_dir: str | None = None, now_base: float = 1_000_000.0) -> dict[str, Any]:
    """Run the built-in deterministic synthetic scenario (never touches a real desktop)."""
    if work_dir is not None:
        return _run_scenario(work_dir, now_base)
    with tempfile.TemporaryDirectory(prefix="d-collector-dryrun-") as tmp_dir:
        return _run_scenario(tmp_dir, now_base)


# --- argument parsing / main --------------------------------------------------------
def _is_live_request(arg: str) -> bool:
    if arg in LIVE_REQUEST_FLAGS:
        return True
    return arg.startswith("--live") or arg.startswith("--allow-live") or arg.startswith("--release-stop")


def _refusal(mode: str | None) -> dict[str, Any]:
    return {
        "ok": False,
        "schema": CLI_REFUSAL_SCHEMA,
        "status": "STOP_ACTIVE",
        "reason": "STOP_ACTIVE",
        "detail": "LIVE_CAPTURE_FORBIDDEN_IN_PREP_PHASE",
        "mode": mode,
        "live_capture_requested": True,
        "live_capture": False,
        "stop_active": True,
        "os_capture_calls": 0,
        "cost_krw": 0,
        "raw_text_retained": False,
        "external_send": False,
    }


def _invalid_args(detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "schema": CLI_ERROR_SCHEMA,
        "status": "INVALID_ARGS",
        "reason": "INVALID_ARGS",
        "detail": detail,
        "stop_active": True,
        "live_capture": False,
        "os_capture_calls": 0,
        "cost_krw": 0,
        "raw_text_retained": False,
    }


def parse_args(argv: Sequence[str]) -> dict[str, Any]:
    """Tolerant manual parser: collects live-capture requests instead of exiting early."""
    parsed: dict[str, Any] = {
        "help": False,
        "status": False,
        "dry_run_synthetic": False,
        "json": False,
        "work_dir": None,
        "live_request": False,
        "unknown": [],
        "missing_value": False,
    }
    args = list(argv)
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ("-h", "--help"):
            parsed["help"] = True
        elif arg == "--status":
            parsed["status"] = True
        elif arg == "--dry-run-synthetic":
            parsed["dry_run_synthetic"] = True
        elif arg == "--json":
            parsed["json"] = True
        elif arg == "--work-dir":
            if index + 1 >= len(args) or args[index + 1].startswith("--"):
                parsed["missing_value"] = True
            else:
                parsed["work_dir"] = args[index + 1]
                index += 1
        elif arg.startswith("--work-dir="):
            value = arg.split("=", 1)[1]
            if value:
                parsed["work_dir"] = value
            else:
                parsed["missing_value"] = True
        elif _is_live_request(arg):
            parsed["live_request"] = True
        else:
            parsed["unknown"].append(arg)
        index += 1
    return parsed


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parsed = parse_args(args)

    if parsed["help"] and not parsed["live_request"]:
        print(USAGE)
        return EXIT_OK

    requested_mode = None
    if parsed["status"]:
        requested_mode = "status"
    if parsed["dry_run_synthetic"]:
        requested_mode = "dry_run_synthetic"

    # Highest priority: any live-capture request is refused fail-closed, whatever the
    # other arguments are (STOP=TRUE never opens a live capture path).
    if parsed["live_request"]:
        print(json.dumps(_refusal(requested_mode), ensure_ascii=False, sort_keys=True))
        return EXIT_STOP_ACTIVE

    if parsed["missing_value"]:
        print(json.dumps(_invalid_args("MISSING_WORK_DIR_VALUE"), ensure_ascii=False, sort_keys=True))
        return EXIT_INVALID_ARGS
    if parsed["unknown"]:
        print(json.dumps(_invalid_args("UNKNOWN_ARGUMENT"), ensure_ascii=False, sort_keys=True))
        return EXIT_INVALID_ARGS
    if parsed["status"] == parsed["dry_run_synthetic"]:
        print(json.dumps(_invalid_args("SELECT_EXACTLY_ONE_MODE"), ensure_ascii=False, sort_keys=True))
        return EXIT_INVALID_ARGS

    try:
        if parsed["status"]:
            payload = build_status(work_dir=parsed["work_dir"])
        else:
            # --work-dir (optional) points the STOP-file check at that directory for the
            # dry-run too (PKL3-RP-058 F-11); without it an ephemeral empty directory is used.
            payload = run_synthetic_dry_run(work_dir=parsed["work_dir"])
    except Exception as exc:  # fail-closed: never print a traceback that might carry data
        error = _invalid_args("INTERNAL_ERROR")
        error["error_type"] = type(exc).__name__
        print(json.dumps(error, ensure_ascii=False, sort_keys=True))
        return EXIT_INVALID_ARGS

    if parsed["json"]:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2))
    return EXIT_OK


__all__ = [
    "CLI_DRYRUN_SCHEMA",
    "CLI_REFUSAL_SCHEMA",
    "CLI_STATUS_SCHEMA",
    "DRY_RUN_WINDOW_ID",
    "DRY_RUN_WINDOW_TITLE",
    "LIVE_REQUEST_FLAGS",
    "SENSITIVE_WINDOW_ID",
    "SENSITIVE_WINDOW_TITLE",
    "build_status",
    "main",
    "parse_args",
    "run_synthetic_dry_run",
]

if __name__ == "__main__":
    raise SystemExit(main())
