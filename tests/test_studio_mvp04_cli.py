"""STUDIO-MVP-04 CLI·슬롯 대조 모듈 단위 테스트 — 오프라인·합성(가상) 전용.

검증 범위:
* ``lab/studio_mvp04/cli.py`` — ``--matrix`` · ``--simulate`` · ``--handoff`` ·
  ``--verify-contract`` · ``--slot-sync``, 잘못된 입력 fail-closed, ``STOP=TRUE`` 잠금.
* ``lab/studio_mvp04/slot_sync.py`` — 내장 스냅샷 검증, JS 정적 문자열 대조(파서 포함),
  불일치·파싱 오류 리포트, 오프라인 폴백.
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lab.studio_mvp04 import cli
from lab.studio_mvp04 import contracts as C
from lab.studio_mvp04 import mock_adapters as M
from lab.studio_mvp04 import policy as P
from lab.studio_mvp04 import slot_sync as S

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC_PATH = REPO_ROOT / "docs" / "STUDIO_MVP_04_MOCK_CONTRACT.md"
CHANGELOG_PATH = REPO_ROOT / "CHANGELOG.md"
VALID_OPERATIONS = {
    "higgsfield": "storyboard",
    "capcut": "edit-plan",
    "skydive": "manual-checklist",
    "ffmpeg": "trim-plan",
}


def run_cli(argv):
    """``cli.main`` 을 문자열 버퍼로 실행하고 (exit_code, parsed_json, raw_text)."""
    buffer = io.StringIO()
    code = cli.main(argv, out=buffer)
    text = buffer.getvalue()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    return code, data, text


def _js_quote(text: str) -> str:
    escaped = (
        str(text)
        .replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
    )
    return "'" + escaped + "'"


def _js_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _js_quote(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_js_value(item) for item in value) + "]"
    if isinstance(value, dict):
        body = ", ".join(f"{key}: {_js_value(item)}" for key, item in value.items())
        return "{ " + body + " }"
    raise TypeError(f"unsupported fixture value: {type(value)!r}")


def build_slot_js_fixture(*, schema=None, draft=None, states=None, state_order=None, tools=None, transitions=None):
    """실계약 데이터로 ``studio_integrations.js`` 슬롯 상수 블록 모양의 픽스처를 만든다."""
    schema = C.ADAPTER_SCHEMA if schema is None else schema
    draft = C.DRAFT_LABEL if draft is None else draft
    states = {code: spec.as_contract_dict() for code, spec in C.STATES.items()} if states is None else states
    state_order = list(C.STATE_ORDER) if state_order is None else state_order
    tools = C.tool_core_rows() if tools is None else tools
    transitions = {code: list(v) for code, v in C.TRANSITIONS.items()} if transitions is None else transitions
    return "\n".join(
        [
            "/* STUDIO-MVP-04 테스트용 슬롯 상수 픽스처(합성) */",
            f"var ADAPTER_SCHEMA = {_js_value(schema)};",
            f"var DRAFT_LABEL = {_js_value(draft)};",
            f"var MOCK_ADAPTER_STATES = {_js_value(states)};",
            f"var MOCK_ADAPTER_STATE_ORDER = {_js_value(state_order)};",
            f"var MOCK_TOOLS = {_js_value(tools)};",
            f"var MOCK_TRANSITIONS = {_js_value(transitions)};",
            "",
        ]
    )


# ---------------------------------------------------------------------------
# 계약 상수 추가분
# ---------------------------------------------------------------------------


class ContractSlotExportTests(unittest.TestCase):
    def test_slot_contract_exports_match_contracts(self):
        self.assertEqual(C.SLOT_CONTRACT_VERSION, "studio-mvp-01-mock-adapter/1")
        self.assertEqual(C.SLOT_CONTRACT_VERSION, C.ADAPTER_SCHEMA)
        self.assertEqual(
            tuple(C.TOOL_CORE_FIELDS),
            ("id", "name", "category", "purpose", "initialState", "manualFallback"),
        )
        self.assertEqual(dict(C.STATE_LABELS), {code: spec.label for code, spec in C.STATES.items()})
        self.assertEqual(
            dict(C.MANUAL_FALLBACKS), {tool.tool_id: tool.manual_fallback for tool in C.TOOLS}
        )
        self.assertEqual(len(C.SUPPORT_MATRIX), 4)
        self.assertEqual(C.tool_core_rows(), [tool.core_dict() for tool in C.TOOLS])

    def test_support_matrix_constant_is_immutable_and_matches_function(self):
        with self.assertRaises(TypeError):
            C.SUPPORT_MATRIX[0]["tool"] = "x"  # type: ignore[index]
        self.assertEqual([dict(row) for row in C.SUPPORT_MATRIX], C.support_matrix())

    def test_package_exports_cli_and_slot_sync(self):
        import lab.studio_mvp04 as pkg

        self.assertIn("cli", pkg.__all__)
        self.assertIn("slot_sync", pkg.__all__)
        self.assertIs(pkg.cli, cli)
        self.assertIs(pkg.slot_sync, S)


# ---------------------------------------------------------------------------
# CLI 공통 / 안전 플래그
# ---------------------------------------------------------------------------


class CliCommonTests(unittest.TestCase):
    def test_cli_safety_flags_are_false(self):
        self.assertIs(cli.NETWORK_ENABLED, False)
        self.assertIs(cli.REAL_PC_CONTROL, False)

    def test_no_command_fails_closed(self):
        code, data, _ = run_cli([])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "INVALID_ARGS")
        self.assertTrue(data["stop"])
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertEqual(data["costKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)

    def test_multiple_commands_fail_closed(self):
        code, data, _ = run_cli(["--matrix", "--verify-contract"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_unknown_option_fails_closed(self):
        code, data, _ = run_cli(["--does-not-exist"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_invalid_format_fails_closed(self):
        code, data, _ = run_cli(["--matrix", "--format", "xml"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_abbreviated_option_is_rejected(self):
        code, data, _ = run_cli(["--mat"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_help_returns_zero(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = cli.main(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("--matrix", buffer.getvalue())
        self.assertIn("--simulate", buffer.getvalue())

    def test_error_payload_is_always_zero_cost_and_stop_locked(self):
        _code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg"])
        self.assertFalse(data["ok"])
        self.assertTrue(data["stop"])
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertEqual(data["costKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)
        self.assertFalse(data["networkEnabled"])
        self.assertFalse(data["realPcControl"])
        self.assertFalse(data["operational"])


# ---------------------------------------------------------------------------
# --matrix
# ---------------------------------------------------------------------------


class CliMatrixTests(unittest.TestCase):
    def test_matrix_json_ok_with_four_tools(self):
        code, data, _ = run_cli(["--matrix"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "matrix")
        self.assertEqual(data["toolCount"], 4)
        self.assertEqual([t["id"] for t in data["tools"]], ["higgsfield", "capcut", "skydive", "ffmpeg"])
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertTrue(data["stop"])
        self.assertEqual(data["costLimitKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)
        self.assertFalse(data["networkEnabled"])
        self.assertFalse(data["realPcControl"])
        self.assertFalse(data["operational"])
        self.assertTrue(data["syntheticOnly"])
        self.assertEqual(data["draftLabel"], C.DRAFT_LABEL)

    def test_matrix_includes_support_rows_and_state_summary(self):
        _code, data, _ = run_cli(["--matrix"])
        self.assertEqual(len(data["supportMatrix"]), 4)
        self.assertEqual([row["tool"] for row in data["supportMatrix"]], ["Higgsfield", "CapCut", "Skydive", "FFmpeg"])
        self.assertEqual(data["stateOrder"], list(C.STATE_ORDER))
        self.assertEqual(sorted(data["stateSummary"].keys()), sorted(C.STATE_ORDER))
        self.assertEqual(data["stateSummary"]["SIMULATED"]["blocked"], False)
        self.assertEqual(data["stateSummary"]["AUTH_REQUIRED"]["requiresAuth"], True)
        self.assertEqual(data["invariants"]["stop"], True)
        self.assertEqual(data["invariants"]["costLimitKrw"], 0)

    def test_matrix_tools_carry_official_status_and_operations(self):
        _code, data, _ = run_cli(["--matrix"])
        by_id = {tool["id"]: tool for tool in data["tools"]}
        self.assertEqual(by_id["higgsfield"]["zeroCostDecision"], "ZERO_COST_BLOCKED")
        self.assertEqual(by_id["ffmpeg"]["zeroCostDecision"], "COST_ZERO_LOCAL_ONLY")
        for tool in data["tools"]:
            self.assertTrue(tool["supportStatus"])
            self.assertTrue(tool["mockOperations"])
            self.assertTrue(tool["forbiddenOperations"])
            self.assertTrue(tool["sources"])
            self.assertEqual(tool["initialState"], "UNCONNECTED")

    def test_matrix_text_format_has_all_tools_and_labels(self):
        code, _data, text = run_cli(["--matrix", "--format", "text"])
        self.assertEqual(code, cli.EXIT_OK)
        for keyword in ("Higgsfield", "CapCut", "Skydive", "FFmpeg", "STOP=TRUE", "모의 실행", "승인 대기", "operational=false"):
            self.assertIn(keyword, text)

    def test_matrix_rejects_tool_option(self):
        code, data, _ = run_cli(["--matrix", "--tool", "ffmpeg"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_matrix_rejects_op_option(self):
        code, data, _ = run_cli(["--matrix", "--op", "storyboard"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")


# ---------------------------------------------------------------------------
# --simulate
# ---------------------------------------------------------------------------


class CliSimulateTests(unittest.TestCase):
    def test_simulate_valid_op_is_stop_blocked_zero_cost(self):
        code, data, _ = run_cli(["--simulate", "--tool", "higgsfield", "--op", "storyboard"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "simulate")
        self.assertFalse(data["allowed"])
        self.assertFalse(data["simulated"])
        self.assertTrue(data["stop"])
        self.assertTrue(data["stopActive"])
        self.assertIn("STOP_ACTIVE", data["blockedBy"])
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertEqual(data["costKrw"], 0)
        self.assertEqual(data["budgetLimitKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)
        self.assertEqual(data["networkCalls"], 0)
        self.assertEqual(data["localExecCalls"], 0)
        self.assertFalse(data["installCode"])
        self.assertFalse(data["paidCreditsUsed"])
        self.assertFalse(data["realPcControl"])
        self.assertTrue(data["syntheticOnly"])
        self.assertFalse(data["operational"])
        self.assertFalse(data["approved"])
        self.assertEqual(data["result"]["allowed"], False)
        self.assertEqual(data["result"]["externalCalls"], 0)
        self.assertEqual(data["result"]["costKrw"], 0)
        self.assertEqual(data["result"]["output"], {})

    def test_simulate_all_four_tools_blocked(self):
        for tool_id, op in VALID_OPERATIONS.items():
            code, data, _ = run_cli(["--simulate", "--tool", tool_id, "--op", op])
            self.assertEqual(code, cli.EXIT_OK, tool_id)
            self.assertEqual(data["toolId"], tool_id)
            self.assertFalse(data["allowed"], tool_id)
            self.assertTrue(data["stopActive"], tool_id)
            self.assertIn("STOP_ACTIVE", data["blockedBy"], tool_id)
            self.assertEqual(data["costKrw"], 0, tool_id)
            self.assertEqual(data["externalCalls"], 0, tool_id)

    def test_simulate_every_mock_operation_is_blocked_under_stop(self):
        for tool in C.TOOLS:
            for op in tool.mock_operations:
                payload = cli.run_simulate(tool.tool_id, op)
                self.assertFalse(payload["allowed"], f"{tool.tool_id}:{op}")
                self.assertFalse(payload["simulated"], f"{tool.tool_id}:{op}")
                self.assertIn("STOP_ACTIVE", payload["blockedBy"], f"{tool.tool_id}:{op}")
                self.assertEqual(payload["result"]["output"], {}, f"{tool.tool_id}:{op}")

    def test_simulate_common_forbidden_operations_return_safe_code(self):
        for op in ("connect", "install", "login", "purchase", "pay", "control-pc", "capture-screen", "send-external"):
            code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg", "--op", op])
            self.assertEqual(code, cli.EXIT_OK, op)
            self.assertEqual(data["code"], "FORBIDDEN_OPERATION", op)
            self.assertEqual(data["blockedBy"][0], "FORBIDDEN_OPERATION", op)
            self.assertFalse(data["allowed"], op)
            self.assertTrue(data["stop"], op)
            self.assertEqual(data["costKrw"], 0, op)
            self.assertEqual(data["externalCalls"], 0, op)
            self.assertEqual(data["result"]["output"], {}, op)

    def test_simulate_tool_specific_forbidden_operations(self):
        pairs = (
            ("higgsfield", "generate-paid"),
            ("higgsfield", "use-credits"),
            ("capcut", "export-video"),
            ("capcut", "use-credits"),
            ("skydive", "screen-capture"),
            ("skydive", "control-mouse"),
            ("skydive", "control-keyboard"),
            ("ffmpeg", "exec-transcode"),
            ("ffmpeg", "install-binary"),
        )
        for tool_id, op in pairs:
            code, data, _ = run_cli(["--simulate", "--tool", tool_id, "--op", op])
            self.assertEqual(code, cli.EXIT_OK, f"{tool_id}:{op}")
            self.assertEqual(data["code"], "FORBIDDEN_OPERATION", f"{tool_id}:{op}")
            self.assertFalse(data["allowed"], f"{tool_id}:{op}")

    def test_simulate_unsupported_operation_returned(self):
        code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg", "--op", "storyboard"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["code"], "UNSUPPORTED_OPERATION")
        self.assertEqual(data["blockedBy"][0], "UNSUPPORTED_OPERATION")
        self.assertFalse(data["allowed"])
        self.assertTrue(data["stopActive"])

    def test_simulate_operation_is_normalized(self):
        code, data, _ = run_cli(["--simulate", "--tool", "higgsfield", "--op", "STORYBOARD"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["operation"], "storyboard")
        self.assertNotEqual(data["code"], "UNSUPPORTED_OPERATION")
        code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg", "--op", "trim_plan"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["operation"], "trim-plan")
        self.assertNotEqual(data["code"], "UNSUPPORTED_OPERATION")

    def test_simulate_empty_operation_string_is_blocked(self):
        code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg", "--op", ""])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["code"], "INVALID_REQUEST")
        self.assertFalse(data["allowed"])
        self.assertTrue(data["stop"])
        self.assertEqual(data["costKrw"], 0)

    def test_simulate_tool_name_is_accepted_case_insensitively(self):
        code, data, _ = run_cli(["--simulate", "--tool", "FFmpeg", "--op", "trim-plan"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["toolId"], "ffmpeg")

    def test_simulate_unknown_tool_fails_closed(self):
        code, data, _ = run_cli(["--simulate", "--tool", "unknown-tool", "--op", "storyboard"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "UNKNOWN_TOOL")

    def test_simulate_missing_op_fails_closed(self):
        code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_simulate_missing_tool_fails_closed(self):
        code, data, _ = run_cli(["--simulate", "--op", "trim-plan"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_simulate_rejects_js_option(self):
        code, data, _ = run_cli(["--simulate", "--tool", "ffmpeg", "--op", "trim-plan", "--js", "x.js"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_simulate_purpose_and_requested_by_are_recorded(self):
        code, data, _ = run_cli(
            ["--simulate", "--tool", "capcut", "--op", "edit-plan", "--purpose", "합성 편집 계획 확인", "--requested-by", "tester"]
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(data["purpose"], "합성 편집 계획 확인")
        self.assertFalse(data["allowed"])

    def test_simulate_is_repeatable_and_stateless(self):
        first = cli.run_simulate("skydive", "manual-checklist")
        second = cli.run_simulate("skydive", "manual-checklist")
        self.assertEqual(first, second)
        self.assertFalse(first["allowed"])


# ---------------------------------------------------------------------------
# --handoff
# ---------------------------------------------------------------------------


class CliHandoffTests(unittest.TestCase):
    def test_handoff_builds_valid_thirteen_field_draft(self):
        code, data, _ = run_cli(["--handoff", "--tool", "ffmpeg", "--op", "trim-plan"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["code"], "OK")
        self.assertEqual(data["validation"], {"ok": True, "code": "OK", "errors": []})
        self.assertEqual(data["missingFields"], [])
        self.assertEqual(data["requiredFields"], list(C.MANUAL_HANDOFF_REQUIRED_FIELDS))
        handoff = data["handoff"]
        self.assertEqual(set(handoff.keys()), set(C.MANUAL_HANDOFF_REQUIRED_FIELDS))
        self.assertEqual(len(handoff), 13)
        self.assertEqual(handoff["toolId"], "ffmpeg")
        self.assertEqual(handoff["costKrw"], 0)
        self.assertEqual(handoff["externalCalls"], 0)
        self.assertIs(handoff["approvalRequired"], True)
        self.assertEqual(handoff["stopFlag"], "STOP=TRUE")
        self.assertTrue(handoff["manualSteps"])
        self.assertTrue(handoff["handoffId"].startswith("HO-FFMPEG-"))
        self.assertTrue(handoff["approvalId"].startswith("AP-FFMPEG-"))
        self.assertEqual(C.validate_manual_handoff(handoff).ok, True)

    def test_handoff_all_four_tools_valid(self):
        for tool_id, op in VALID_OPERATIONS.items():
            code, data, _ = run_cli(["--handoff", "--tool", tool_id, "--op", op])
            self.assertEqual(code, cli.EXIT_OK, tool_id)
            self.assertTrue(data["ok"], tool_id)
            self.assertEqual(data["handoff"]["toolId"], tool_id)
            self.assertEqual(len(data["handoff"]), 13, tool_id)
            self.assertEqual(C.validate_manual_handoff(data["handoff"]).ok, True, tool_id)

    def test_handoff_custom_purpose_and_ids(self):
        code, data, _ = run_cli(
            [
                "--handoff",
                "--tool",
                "skydive",
                "--op",
                "manual-checklist",
                "--purpose",
                "수동 체크리스트 초안 정리(합성)",
                "--handoff-id",
                "HO-CLI-001",
                "--approval-id",
                "AP-CLI-001",
                "--requested-by",
                "tester",
            ]
        )
        self.assertEqual(code, cli.EXIT_OK)
        handoff = data["handoff"]
        self.assertEqual(handoff["purpose"], "수동 체크리스트 초안 정리(합성)")
        self.assertEqual(handoff["handoffId"], "HO-CLI-001")
        self.assertEqual(handoff["approvalId"], "AP-CLI-001")
        self.assertEqual(handoff["requestedBy"], "tester")

    def test_handoff_forbidden_tool_operation_rejected(self):
        code, data, _ = run_cli(["--handoff", "--tool", "ffmpeg", "--op", "exec-transcode"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "FORBIDDEN_OPERATION")

    def test_handoff_common_forbidden_operation_rejected(self):
        for op in ("login", "purchase", "control-pc"):
            code, data, _ = run_cli(["--handoff", "--tool", "capcut", "--op", op])
            self.assertEqual(code, cli.EXIT_USAGE, op)
            self.assertEqual(data["code"], "FORBIDDEN_OPERATION", op)

    def test_handoff_unknown_tool_fails_closed(self):
        code, data, _ = run_cli(["--handoff", "--tool", "nope", "--op", "trim-plan"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "UNKNOWN_TOOL")

    def test_handoff_missing_op_fails_closed(self):
        code, data, _ = run_cli(["--handoff", "--tool", "ffmpeg"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_handoff_empty_op_fails_closed(self):
        code, data, _ = run_cli(["--handoff", "--tool", "ffmpeg", "--op", "   "])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_handoff_missing_tool_fails_closed(self):
        code, data, _ = run_cli(["--handoff", "--op", "trim-plan"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_handoff_credential_term_in_purpose_rejected(self):
        code, data, _ = run_cli(
            ["--handoff", "--tool", "ffmpeg", "--op", "trim-plan", "--purpose", "비밀번호 정리 메모"]
        )
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "FORBIDDEN_CONTENT")

    def test_handoff_email_like_purpose_rejected(self):
        email_like = "user" + "@" + "example.com"
        code, data, _ = run_cli(
            ["--handoff", "--tool", "ffmpeg", "--op", "trim-plan", "--purpose", f"연락 {email_like}"]
        )
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "FORBIDDEN_CONTENT")

    def test_handoff_phone_like_purpose_rejected(self):
        phone_like = "010" + "-" + "1234" + "-" + "5678"
        code, data, _ = run_cli(
            ["--handoff", "--tool", "ffmpeg", "--op", "trim-plan", "--purpose", f"번호 {phone_like}"]
        )
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "FORBIDDEN_CONTENT")


# ---------------------------------------------------------------------------
# --verify-contract
# ---------------------------------------------------------------------------


class CliVerifyContractTests(unittest.TestCase):
    def test_verify_contract_ok_and_stop_locked(self):
        code, data, _ = run_cli(["--verify-contract"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "verify-contract")
        self.assertGreaterEqual(data["checkCount"], 25)
        self.assertEqual(data["failedCount"], 0)
        self.assertEqual(data["failedChecks"], [])
        self.assertTrue(data["stop"])
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertEqual(data["costKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)

    def test_verify_contract_contains_lock_and_slot_checks(self):
        _code, data, _ = run_cli(["--verify-contract"])
        by_id = {entry["id"]: entry for entry in data["checks"]}
        for check_id in (
            "stop.flag",
            "states.order",
            "transitions.shape",
            "tools.order",
            "invariants.locked",
            "manual_handoff.fields",
            "policy.stop_locked",
            "policy.no_unlock_method",
            "policy.gate_default_blocks_all",
            "policy.gate_only_simulated_allows",
            "policy.transition_stop_blocks",
            "adapters.registry",
            "adapters.snapshot_locked",
            "adapters.simulate_default_blocked",
            "adapters.forbidden_operations_blocked",
            "cli.flags_locked",
            "slot.builtin_snapshot_sync",
        ):
            self.assertIn(check_id, by_id, check_id)
            self.assertTrue(by_id[check_id]["ok"], check_id)

    def test_verify_contract_rejects_tool_option(self):
        code, data, _ = run_cli(["--verify-contract", "--tool", "ffmpeg"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")


# ---------------------------------------------------------------------------
# slot_sync (내장 스냅샷 · JS 정적 대조)
# ---------------------------------------------------------------------------


class SlotSyncBuiltinTests(unittest.TestCase):
    def test_builtin_snapshot_ok_without_js(self):
        report = S.verify_slot_contract()
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "builtin-snapshot")
        self.assertFalse(report["jsCompared"])
        self.assertIsNone(report["jsSource"])
        self.assertEqual(report["failedCount"], 0)
        self.assertEqual(report["mismatches"], [])
        self.assertTrue(all(entry["ok"] for entry in report["checks"]))
        self.assertEqual(report["schema"], S.SLOT_SYNC_SCHEMA)
        self.assertEqual(report["slotContractVersion"], "studio-mvp-01-mock-adapter/1")
        self.assertTrue(report["stop"])
        self.assertEqual(report["costKrw"], 0)
        self.assertEqual(report["externalCalls"], 0)

    def test_builtin_snapshot_core_contents(self):
        report = S.verify_slot_contract()
        by_id = {entry["id"]: entry for entry in report["checks"]}
        for check_id in (
            "slot.adapter_schema",
            "slot.draft_label",
            "slot.state_order",
            "slot.state_labels",
            "slot.states",
            "slot.transitions",
            "slot.tools_core",
            "slot.tool_core_fields",
            "slot.manual_fallbacks",
            "slot.handoff_fields",
            "slot.support_matrix_rows",
            "slot.support_matrix_complete",
            "slot.support_matrix_sources",
            "registry.tool_order",
            "registry.adapter_count",
            "registry.initial_states",
            "registry.locked_defaults",
            "registry.adapter_invariants",
            "registry.default_simulate_blocked",
            "registry.forbidden_operations_blocked",
            "registry.manual_handoff_valid",
        ):
            self.assertIn(check_id, by_id, check_id)
            self.assertTrue(by_id[check_id]["ok"], check_id)
        summary = report["summary"]
        self.assertEqual(summary["states"], 5)
        self.assertEqual(summary["tools"], 4)
        self.assertEqual(summary["transitions"], 11)
        self.assertEqual(summary["supportRows"], 4)
        self.assertEqual(summary["failedCount"], 0)

    def test_builtin_slot_snapshot_function(self):
        snapshot = S.builtin_slot_snapshot()
        self.assertEqual(snapshot["schema"], "studio-mvp-01-mock-adapter/1")
        self.assertEqual(snapshot["stateOrder"], list(C.STATE_ORDER))
        self.assertEqual(len(snapshot["tools"]), 4)
        self.assertEqual(
            list(snapshot["tools"][0].keys()),
            ["id", "name", "category", "purpose", "initialState", "manualFallback"],
        )

    def test_from_missing_file_falls_back_offline_without_fail(self):
        report = S.verify_slot_contract_from_file("/nonexistent/studio_integrations.js")
        self.assertTrue(report["ok"])
        self.assertEqual(report["mode"], "builtin-snapshot")
        self.assertFalse(report["jsCompared"])
        self.assertEqual(report["failedCount"], 0)

    def test_from_none_path_falls_back_offline(self):
        report = S.verify_slot_contract_from_file(None)
        self.assertTrue(report["ok"])
        self.assertFalse(report["jsCompared"])

    def test_read_js_text_missing_returns_none(self):
        self.assertIsNone(S.read_js_text("/nonexistent/none.js"))
        self.assertIsNone(S.read_js_text(""))
        self.assertIsNone(S.read_js_text(None))


class SlotSyncJsCompareTests(unittest.TestCase):
    def test_js_fixture_matches_contract_static_compare(self):
        js_text = build_slot_js_fixture()
        report = S.verify_slot_contract(js_text, js_source="fixture.js")
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(report["mode"], "js-static-compare")
        self.assertTrue(report["jsCompared"])
        self.assertEqual(report["jsSource"], "fixture.js")
        by_id = {entry["id"]: entry for entry in report["checks"]}
        for check_id in (
            "js.parse",
            "js.adapter_schema",
            "js.draft_label",
            "js.state_order",
            "js.states",
            "js.tools",
            "js.transitions",
        ):
            self.assertIn(check_id, by_id, check_id)
            self.assertTrue(by_id[check_id]["ok"], check_id)

    def test_js_mismatch_label_is_detected(self):
        states = {code: spec.as_contract_dict() for code, spec in C.STATES.items()}
        states["SIMULATED"]["label"] = "다른 라벨"
        report = S.verify_slot_contract(build_slot_js_fixture(states=states))
        self.assertFalse(report["ok"])
        self.assertGreaterEqual(report["failedCount"], 1)
        self.assertIn("js.states", [m["check"] for m in report["mismatches"]])

    def test_js_mismatch_tools_fallback_is_detected(self):
        tools = C.tool_core_rows()
        tools[0]["manualFallback"] = "다른 수동 대체 문구"
        report = S.verify_slot_contract(build_slot_js_fixture(tools=tools))
        self.assertFalse(report["ok"])
        self.assertIn("js.tools", [m["check"] for m in report["mismatches"]])

    def test_js_mismatch_schema_and_draft_label_detected(self):
        report = S.verify_slot_contract(build_slot_js_fixture(schema="other-schema/2", draft="OTHER"))
        self.assertFalse(report["ok"])
        checks = [m["check"] for m in report["mismatches"]]
        self.assertIn("js.adapter_schema", checks)
        self.assertIn("js.draft_label", checks)

    def test_js_mismatch_state_order_and_transitions_detected(self):
        transitions = {code: list(v) for code, v in C.TRANSITIONS.items()}
        transitions["UNCONNECTED"] = ["AUTH_REQUIRED"]
        report = S.verify_slot_contract(
            build_slot_js_fixture(state_order=list(reversed(list(C.STATE_ORDER))), transitions=transitions)
        )
        self.assertFalse(report["ok"])
        checks = [m["check"] for m in report["mismatches"]]
        self.assertIn("js.state_order", checks)
        self.assertIn("js.transitions", checks)

    def test_js_missing_variable_reports_parse_failure(self):
        report = S.verify_slot_contract("var SOMETHING_ELSE = 1;")
        self.assertFalse(report["ok"])
        self.assertEqual(report["failedCount"], 1)
        mismatch = report["mismatches"][0]
        self.assertEqual(mismatch["check"], "js.parse")
        self.assertIn("SLOT_JS_LITERAL_MISSING", mismatch["detail"])

    def test_js_malformed_literal_reports_parse_failure_not_exception(self):
        broken = "var ADAPTER_SCHEMA = 'x';\nvar DRAFT_LABEL = {broken: ;\n"
        report = S.verify_slot_contract(broken)
        self.assertFalse(report["ok"])
        self.assertEqual(report["mismatches"][0]["check"], "js.parse")
        self.assertIn("SLOT_JS_PARSE_ERROR", report["mismatches"][0]["detail"])

    def test_js_parser_handles_comments_escapes_and_trailing_commas(self):
        text = "\n".join(
            [
                "// 주석",
                "/* 블록 주석 */",
                "var ADAPTER_SCHEMA = 'studio-mvp-01-mock-adapter/1';",
                "var VALUE = { a: 'it\\'s ok', b: [1, 2, 3,], c: true, d: null, };",
            ]
        )
        self.assertEqual(S.extract_js_literal(text, "ADAPTER_SCHEMA"), "studio-mvp-01-mock-adapter/1")
        value = S.extract_js_literal(text, "VALUE")
        self.assertEqual(value, {"a": "it's ok", "b": [1, 2, 3], "c": True, "d": None})

    def test_js_parser_rejects_non_string_input_and_unknown_tokens(self):
        with self.assertRaises(S.SlotSyncError):
            S.extract_js_literal(None, "ADAPTER_SCHEMA")  # type: ignore[arg-type]
        with self.assertRaises(S.SlotSyncError):
            S.extract_js_literal("var X = someFunction();", "X")

    def test_parse_slot_js_literals_returns_six_variables(self):
        literals = S.parse_slot_js_literals(build_slot_js_fixture())
        self.assertEqual(set(literals.keys()), set(S.SLOT_JS_VARIABLES))
        self.assertEqual(len(literals), 6)

    def test_summarize_report_and_text_renderer(self):
        report = S.verify_slot_contract()
        summary = S.summarize_report(report)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["checkCount"], report["checkCount"])
        self.assertNotIn("checks", summary)
        text = S.render_report_text(report)
        self.assertIn("slot-sync OK", text)
        self.assertIn("studio-mvp-01-mock-adapter/1", text)
        self.assertIn("STOP=TRUE", text)

    def test_real_branch_js_static_compare_if_available(self):
        rel = S.SLOT_JS_RELPATH
        try:
            completed = subprocess.run(
                ["git", "show", f"{S.SLOT_JS_BRANCH}:{rel}"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            self.skipTest("git 실행 불가")
        if completed.returncode != 0 or not completed.stdout.strip():
            self.skipTest("studio-mvp-01-ext 브랜치 JS를 로컬 git에서 읽을 수 없음")
        report = S.verify_slot_contract(completed.stdout, js_source=f"{S.SLOT_JS_BRANCH}:{rel}")
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(report["mode"], "js-static-compare")
        self.assertEqual(report["jsCompared"], True)
        self.assertEqual(report["failedCount"], 0)


# ---------------------------------------------------------------------------
# --slot-sync CLI
# ---------------------------------------------------------------------------


class CliSlotSyncTests(unittest.TestCase):
    def test_cli_slot_sync_builtin_ok(self):
        code, data, _ = run_cli(["--slot-sync"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["command"], "slot-sync")
        self.assertTrue(data["report"]["ok"])
        self.assertEqual(data["report"]["mode"], "builtin-snapshot")
        self.assertEqual(data["stopFlag"], "STOP=TRUE")
        self.assertEqual(data["costKrw"], 0)
        self.assertEqual(data["externalCalls"], 0)

    def test_cli_slot_sync_with_js_file_static_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            js_path = Path(tmp) / "studio_integrations.js"
            js_path.write_text(build_slot_js_fixture(), encoding="utf-8")
            code, data, _ = run_cli(["--slot-sync", "--js", str(js_path)])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["report"]["mode"], "js-static-compare")
        self.assertEqual(data["report"]["jsCompared"], True)
        self.assertEqual(data["report"]["failedCount"], 0)

    def test_cli_slot_sync_with_mismatched_js_file_fails(self):
        states = {code: spec.as_contract_dict() for code, spec in C.STATES.items()}
        states["APPROVAL_REQUIRED"]["label"] = "다른 대기"
        with tempfile.TemporaryDirectory() as tmp:
            js_path = Path(tmp) / "studio_integrations.js"
            js_path.write_text(build_slot_js_fixture(states=states), encoding="utf-8")
            code, data, _ = run_cli(["--slot-sync", "--js", str(js_path)])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertFalse(data["ok"])
        self.assertEqual(data["report"]["mode"], "js-static-compare")
        self.assertGreaterEqual(data["report"]["failedCount"], 1)

    def test_cli_slot_sync_missing_js_file_falls_back_offline(self):
        code, data, _ = run_cli(["--slot-sync", "--js", "/nonexistent/nope.js"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(data["ok"])
        self.assertEqual(data["report"]["mode"], "builtin-snapshot")
        self.assertFalse(data["report"]["jsCompared"])

    def test_cli_slot_sync_text_format(self):
        code, _data, text = run_cli(["--slot-sync", "--format", "text"])
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("slot-sync OK", text)
        self.assertIn("STOP=TRUE", text)

    def test_cli_slot_sync_rejects_tool_option(self):
        code, data, _ = run_cli(["--slot-sync", "--tool", "ffmpeg"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(data["code"], "INVALID_ARGS")


# ---------------------------------------------------------------------------
# 모듈 실행 진입점 · 소스 경계 · 문서
# ---------------------------------------------------------------------------


class CliEntrypointAndDocsTests(unittest.TestCase):
    def test_module_entrypoint_runs_matrix_without_warning(self):
        completed = subprocess.run(
            [sys.executable, "-m", "lab.studio_mvp04.cli", "--matrix"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr.strip(), "")
        data = json.loads(completed.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["toolCount"], 4)

    def test_module_entrypoint_verify_contract_exit_zero(self):
        completed = subprocess.run(
            [sys.executable, "-m", "lab.studio_mvp04.cli", "--verify-contract"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(json.loads(completed.stdout)["ok"])

    def test_module_entrypoint_invalid_input_exit_two(self):
        completed = subprocess.run(
            [sys.executable, "-m", "lab.studio_mvp04.cli", "--simulate", "--tool", "ffmpeg"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        data = json.loads(completed.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(data["code"], "INVALID_ARGS")

    def test_slot_sync_source_has_no_subprocess_or_network_import(self):
        source = (REPO_ROOT / "lab" / "studio_mvp04" / "slot_sync.py").read_text(encoding="utf-8")
        for forbidden in ("import subprocess", "import socket", "import urllib", "import requests"):
            self.assertNotIn(forbidden, source)

    def test_cli_source_has_no_network_or_process_import(self):
        source = (REPO_ROOT / "lab" / "studio_mvp04" / "cli.py").read_text(encoding="utf-8")
        for forbidden in ("import subprocess", "import socket", "import urllib", "import os", "import sys"):
            self.assertNotIn(forbidden, source)

    def test_docs_describe_cli_and_slot_sync(self):
        text = DOC_PATH.read_text(encoding="utf-8")
        for keyword in (
            "lab/studio_mvp04/cli.py",
            "lab/studio_mvp04/slot_sync.py",
            "--matrix",
            "--simulate",
            "--handoff",
            "--verify-contract",
            "--slot-sync",
            "SLOT_CONTRACT_VERSION",
            "SUPPORT_MATRIX",
            "STATE_LABELS",
            "MANUAL_FALLBACKS",
        ):
            self.assertIn(keyword, text, keyword)

    def test_changelog_has_version_0_7_11(self):
        text = CHANGELOG_PATH.read_text(encoding="utf-8")
        self.assertIn("## 0.7.11", text)
        self.assertIn("studio_mvp04/cli.py", text)
        self.assertIn("studio_mvp04/slot_sync.py", text)


if __name__ == "__main__":
    unittest.main()
