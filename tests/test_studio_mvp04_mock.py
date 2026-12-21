"""STUDIO-MVP-04 MOCK adapter 단위 테스트 — 오프라인·합성(가상) 전용.

검증 범위: 계약 상수, 5종 상태·전이, 게이트 fail-closed, 0원 차단, 명시 승인/철회,
수동 인계 계약, 4종 MOCK 어댑터(외부 호출·실행 0), 소스 안전 스캔.
"""
from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

from lab.studio_mvp04 import contracts as C
from lab.studio_mvp04 import mock_adapters as M
from lab.studio_mvp04 import policy as P

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = REPO_ROOT / "lab" / "studio_mvp04"
DOC_PATH = REPO_ROOT / "docs" / "STUDIO_MVP_04_MOCK_CONTRACT.md"

APPROVED_AT = "2026-12-21T12:30:00+09:00"
EXPIRES_AT = "2099-01-01T00:00:00+09:00"
SIMULATED_OK_CTX = {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
VALID_OPERATIONS = {
    "higgsfield": "storyboard",
    "capcut": "edit-plan",
    "skydive": "manual-checklist",
    "ffmpeg": "trim-plan",
}


def make_approval(**overrides):
    data = {
        "approvalId": "AP-STUDIO-MVP04-001",
        "handoffId": "HO-STUDIO-MVP04-001",
        "toolId": "higgsfield",
        "approved": True,
        "approvedBy": "user",
        "approvedAt": APPROVED_AT,
        "expiresAt": EXPIRES_AT,
        "maxCostKrw": 0,
        "scopeNote": "모의 표시(SIMULATED) 확인 한정. 외부 호출·과금·설치 없음.",
    }
    data.update(overrides)
    return data


def make_handoff_payload(**overrides):
    payload = {
        "handoffId": "HO-STUDIO-MVP04-101",
        "toolId": "higgsfield",
        "createdAt": C.SYNTHETIC_CREATED_AT,
        "requestedBy": "pickle-1",
        "purpose": "3단계 스토리보드의 샷 목록을 수동으로 정리",
        "inputs": ["합성 샘플 스토리보드(가상)"],
        "expectedOutputs": ["샷 목록 표(가상)", "수동 검토 메모"],
        "manualSteps": [
            "외부 도구 연결 없이 스토리보드·샷 목록을 수동 작성",
            "영상 클립 대신 합성 예시 자료 사용",
        ],
        "costKrw": 0,
        "externalCalls": 0,
        "approvalRequired": True,
        "approvalId": "AP-STUDIO-MVP04-101",
        "stopFlag": "STOP=TRUE",
    }
    payload.update(overrides)
    return payload


def simulate_ready_adapter(tool_id="higgsfield", approval_id="AP-1", handoff_id="HO-1"):
    """합성 계약 시험용: 승인 원장 등록 + stop=False 문맥으로 SIMULATED 상태까지 전이."""
    ledger = P.ApprovalLedger()
    ledger.register(
        make_approval(approvalId=approval_id, handoffId=handoff_id, toolId=tool_id)
    )
    adapter = M.create_default_registry(ledger).get(tool_id)
    first = adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
    second = adapter.transition(
        C.SIMULATED, context={"stop": False}, approval_id=approval_id, handoff_id=handoff_id
    )
    return adapter, ledger, first, second


class ContractTests(unittest.TestCase):
    def test_adapter_schema_matches_slot_schema(self):
        self.assertEqual(C.ADAPTER_SCHEMA, "studio-mvp-01-mock-adapter/1")
        self.assertEqual(C.CONTRACT_SCHEMA, "studio-mvp-04-mock/1")
        self.assertEqual(C.STOP_FLAG, "STOP=TRUE")
        self.assertEqual(C.DRAFT_LABEL, "DRAFT (SYNTHETIC)")

    def test_state_order_exact_five(self):
        expected = (
            "UNCONNECTED",
            "AUTH_REQUIRED",
            "ZERO_COST_BLOCKED",
            "SIMULATED",
            "APPROVAL_REQUIRED",
        )
        self.assertEqual(C.STATE_ORDER, expected)
        self.assertEqual(tuple(C.STATES.keys()), expected)

    def test_states_shape_and_labels(self):
        expected_labels = {
            "UNCONNECTED": ("미연결", True, False),
            "AUTH_REQUIRED": ("인증 필요", True, True),
            "ZERO_COST_BLOCKED": ("0원 원칙 차단", True, False),
            "SIMULATED": ("모의 실행", False, False),
            "APPROVAL_REQUIRED": ("승인 대기", True, False),
        }
        for code, spec in C.STATES.items():
            data = spec.as_contract_dict()
            self.assertEqual(
                set(data.keys()), {"code", "label", "blocked", "requiresAuth", "description"}
            )
            self.assertEqual(data["code"], code)
            self.assertEqual((spec.label, spec.blocked, spec.requires_auth), expected_labels[code])
            self.assertGreater(len(spec.description), 5)

    def test_states_mapping_is_immutable(self):
        with self.assertRaises(TypeError):
            C.STATES["SIMULATED"] = C.STATES["UNCONNECTED"]  # type: ignore[index]
        with self.assertRaises(TypeError):
            C.INVARIANTS["stop"] = False  # type: ignore[index]

    def test_tools_exact_four_in_order(self):
        self.assertEqual(C.list_tool_ids(), ("higgsfield", "capcut", "skydive", "ffmpeg"))
        self.assertEqual([t.name for t in C.TOOLS], ["Higgsfield", "CapCut", "Skydive", "FFmpeg"])

    def test_tool_core_fields_match_slot_strings(self):
        expected = {
            "higgsfield": (
                "AI 영상 생성(외부 서비스)",
                "AI 영상 생성 도구 — 이 슬롯은 모의 상태 계약만 다룹니다.",
                "외부 호출 없이 스토리보드·샷 목록을 수동 작성하고, 영상 클립은 합성 예시 자료로 대체합니다.",
            ),
            "capcut": (
                "영상 편집(설치형·앱)",
                "영상 편집 도구 — 설치·로그인 없이 모의 상태만 표시합니다.",
                "설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체합니다.",
            ),
            "skydive": (
                "외부 연동 도구(모의)",
                "외부 연동 도구 — 실제 호출 0건.",
                "수동 인계서와 체크리스트로 대체하고, 결과 점수는 3단계 가중 평가 표에 기록합니다.",
            ),
            "ffmpeg": (
                "로컬 영상 변환(설치 필요)",
                "로컬 영상 변환 도구 — 설치·실행 코드 0줄.",
                "설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체합니다.",
            ),
        }
        for tool in C.TOOLS:
            core = tool.core_dict()
            self.assertEqual(
                set(core.keys()),
                {"id", "name", "category", "purpose", "initialState", "manualFallback"},
            )
            self.assertEqual(core["initialState"], "UNCONNECTED")
            self.assertEqual(
                (core["category"], core["purpose"], core["manualFallback"]), expected[tool.tool_id]
            )

    def test_transitions_match_slot_table(self):
        expected = {
            "UNCONNECTED": ("AUTH_REQUIRED", "ZERO_COST_BLOCKED", "APPROVAL_REQUIRED"),
            "AUTH_REQUIRED": ("UNCONNECTED", "ZERO_COST_BLOCKED"),
            "ZERO_COST_BLOCKED": ("UNCONNECTED", "APPROVAL_REQUIRED"),
            "APPROVAL_REQUIRED": ("SIMULATED", "UNCONNECTED"),
            "SIMULATED": ("APPROVAL_REQUIRED", "UNCONNECTED"),
        }
        self.assertEqual({k: tuple(v) for k, v in C.TRANSITIONS.items()}, expected)

    def test_invariants_are_zero_cost_stop_locked(self):
        inv = dict(C.INVARIANTS)
        self.assertIs(inv["stop"], True)
        self.assertEqual(inv["stopFlag"], "STOP=TRUE")
        self.assertEqual(inv["costLimitKrw"], 0)
        self.assertEqual(inv["budgetLimitKrw"], 0)
        self.assertEqual(inv["externalCalls"], 0)
        self.assertEqual(inv["authCalls"], 0)
        self.assertIs(inv["installCode"], False)
        self.assertIs(inv["cookieAccess"], False)
        self.assertIs(inv["realPcControl"], False)
        self.assertIs(inv["paidCreditsUsed"], False)
        self.assertEqual(inv["externalTransmission"], 0)
        self.assertIs(inv["approvalDefault"], False)
        self.assertIs(inv["failClosed"], True)

    def test_support_matrix_rows_have_status_cost_constraint_source(self):
        rows = C.support_matrix()
        self.assertEqual([row["tool"] for row in rows], ["Higgsfield", "CapCut", "Skydive", "FFmpeg"])
        for row in rows:
            for key in (
                "officialStatus",
                "supportSummary",
                "costPlan",
                "zeroCostDecision",
                "domesticAccountLimits",
                "manualFallback",
                "sources",
            ):
                self.assertTrue(row[key].strip(), f"{row['tool']}: {key}")
            self.assertTrue(row["sources"].startswith("https://"), row["tool"])

    def test_unconfirmed_items_are_marked_blocked(self):
        for tool in C.TOOLS:
            self.assertGreaterEqual(len(tool.unconfirmed), 1, tool.tool_id)
            joined = " ".join(tool.unconfirmed)
            self.assertIn("BLOCKED", joined, tool.tool_id)
            self.assertIn("미확인", joined, tool.tool_id)

    def test_zero_cost_decisions_and_expected_blockers(self):
        by_id = {t.tool_id: t for t in C.TOOLS}
        for tool_id in ("higgsfield", "capcut", "skydive"):
            self.assertEqual(by_id[tool_id].zero_cost_decision, "ZERO_COST_BLOCKED")
            self.assertIn("ZERO_COST_BLOCKED", by_id[tool_id].expected_blocked_by)
            self.assertIn("APPROVAL_REQUIRED", by_id[tool_id].expected_blocked_by)
        self.assertEqual(by_id["ffmpeg"].zero_cost_decision, "COST_ZERO_LOCAL_ONLY")
        self.assertIn("UNCONNECTED", by_id["ffmpeg"].expected_blocked_by)
        self.assertIn("STOP_ACTIVE", by_id["ffmpeg"].expected_blocked_by)

    def test_mock_and_forbidden_operations_are_disjoint(self):
        for tool in C.TOOLS:
            self.assertGreaterEqual(len(tool.mock_operations), 1, tool.tool_id)
            self.assertGreaterEqual(len(tool.forbidden_operations), 1, tool.tool_id)
            self.assertFalse(set(tool.mock_operations) & set(C.FORBIDDEN_OPERATIONS_COMMON))
            self.assertFalse(set(tool.mock_operations) & set(tool.forbidden_operations))
            for op in tuple(tool.mock_operations) + tuple(tool.forbidden_operations):
                self.assertEqual(op, M.normalize_operation(op), f"{tool.tool_id}:{op}")

    def test_get_tool_accepts_id_and_name(self):
        self.assertEqual(C.get_tool("higgsfield").tool_id, "higgsfield")
        self.assertEqual(C.get_tool("Higgsfield").tool_id, "higgsfield")
        self.assertEqual(C.get_tool("  capcut ").tool_id, "capcut")
        self.assertEqual(C.get_tool("SKYDIVE").tool_id, "skydive")
        self.assertEqual(C.get_tool("FFmpeg").tool_id, "ffmpeg")

    def test_unknown_tool_returns_none(self):
        for value in ("unknown-tool", "", None, 42, "ChatGPT"):
            self.assertIsNone(C.get_tool(value))

    def test_contract_summary_is_json_serializable(self):
        summary = C.contract_summary()
        text = json.dumps(summary, ensure_ascii=False)
        self.assertIn("studio-mvp-01-mock-adapter/1", text)
        self.assertEqual(summary["stateOrder"], list(C.STATE_ORDER))
        self.assertEqual(len(summary["tools"]), 4)
        self.assertEqual(summary["manualHandoff"]["requiredFields"][0], "handoffId")
        self.assertIs(summary["operational"], False)
        self.assertIs(summary["syntheticOnly"], True)


class NormalizeContextTests(unittest.TestCase):
    def test_defaults_stop_true_and_unapproved(self):
        ctx = P.normalize_context(None)
        self.assertIs(ctx.stop, True)
        self.assertIs(ctx.approved, False)
        self.assertEqual(ctx.cost_krw, 0)
        self.assertEqual(ctx.budget_limit_krw, 0)
        self.assertIs(ctx.invalid_cost, False)
        self.assertIs(ctx.invalid_budget, False)

    def test_non_boolean_stop_fails_closed(self):
        for value in ("false", "true", 0, 1, None, [], {}):
            ctx = P.normalize_context({"stop": value})
            self.assertIs(ctx.stop, True, repr(value))
        self.assertIs(P.normalize_context({"stop": False}).stop, False)

    def test_approved_only_exact_true(self):
        for value in (1, "true", "True", [1], {"a": 1}, None):
            self.assertIs(P.normalize_context({"approved": value}).approved, False, repr(value))
        self.assertIs(P.normalize_context({"approved": True}).approved, True)

    def test_invalid_cost_negative_bool_and_nan(self):
        for value in (-1, True, False, "0", None, float("nan"), float("inf")):
            ctx = P.normalize_context({"costKrw": value})
            self.assertIs(ctx.invalid_cost, True, repr(value))
            self.assertEqual(ctx.cost_krw, 0)
        for value in (0, 1, 0.5):
            ctx = P.normalize_context({"costKrw": value})
            self.assertIs(ctx.invalid_cost, False, repr(value))
            self.assertEqual(ctx.cost_krw, value)

    def test_invalid_budget_negative_bool_and_string(self):
        for value in (-1, True, "1000", None, float("-inf")):
            ctx = P.normalize_context({"budgetLimitKrw": value})
            self.assertIs(ctx.invalid_budget, True, repr(value))
            self.assertEqual(ctx.budget_limit_krw, 0)
        ctx = P.normalize_context({"budgetLimitKrw": 0})
        self.assertIs(ctx.invalid_budget, False)

    def test_accepts_snake_case_keys(self):
        ctx = P.normalize_context(
            {"stop": False, "approved": True, "cost_krw": 0, "budget_limit_krw": 0}
        )
        self.assertIs(ctx.stop, False)
        self.assertIs(ctx.approved, True)
        self.assertEqual(ctx.cost_krw, 0)
        self.assertEqual(ctx.budget_limit_krw, 0)

    def test_non_mapping_context_fails_closed(self):
        for value in ("approved=true", [1, 2], 3, object()):
            ctx = P.normalize_context(value)
            self.assertIs(ctx.stop, True)
            self.assertIs(ctx.approved, False)

    def test_context_dict_matches_slot_keys(self):
        data = P.normalize_context({"stop": False, "approved": True}).as_contract_dict()
        self.assertEqual(
            set(data.keys()),
            {"stop", "approved", "costKrw", "budgetLimitKrw", "invalidCost", "invalidBudget"},
        )


class GatePolicyTests(unittest.TestCase):
    def test_gate_stop_blocks_simulated_even_approved(self):
        result = P.evaluate_gate(
            "higgsfield", "SIMULATED", {"stop": True, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(result.blocked_by, ("STOP_ACTIVE",))
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(result.cost_krw, 0)

    def test_gate_stop_default_when_omitted(self):
        result = P.evaluate_gate("capcut", "SIMULATED", {"approved": True})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(result.blocked_by, ("STOP_ACTIVE",))
        self.assertIs(result.stop, True)

    def test_gate_unapproved_simulated_blocked(self):
        result = P.evaluate_gate("skydive", "SIMULATED", {"stop": False, "approved": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")
        self.assertEqual(result.blocked_by, ("APPROVAL_REQUIRED",))
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(result.cost_krw, 0)

    def test_gate_simulated_allowed_only_full_guard(self):
        result = P.evaluate_gate("ffmpeg", "SIMULATED", SIMULATED_OK_CTX)
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, "SIMULATED_OK")
        self.assertEqual(result.blocked_by, ())
        self.assertTrue(result.simulated)
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(result.cost_krw, 0)
        self.assertFalse(result.install_code)
        self.assertEqual(result.schema, "studio-mvp-01-mock-adapter/1")

    def test_gate_cost_blocks_zero_budget(self):
        result = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": 1, "budgetLimitKrw": 0}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")
        self.assertEqual(result.blocked_by, ("ZERO_COST_BLOCKED",))
        self.assertTrue(result.zero_cost_blocked)
        self.assertEqual(result.cost_krw, 0)
        self.assertEqual(result.external_calls, 0)

    def test_gate_negative_cost_blocked(self):
        result = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": -1, "budgetLimitKrw": 0}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "INVALID_COST")
        self.assertEqual(result.blocked_by, ("INVALID_COST",))
        self.assertEqual(result.cost_krw, 0)

    def test_gate_non_simulated_state_blocked(self):
        result = P.evaluate_gate(
            "higgsfield", "UNCONNECTED", {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "UNCONNECTED")
        self.assertEqual(result.blocked_by, ("UNCONNECTED",))
        self.assertEqual(result.state_label, "미연결")

    def test_gate_default_context_auth_required(self):
        result = P.evaluate_gate("higgsfield", "AUTH_REQUIRED", {})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "AUTH_REQUIRED")
        self.assertEqual(result.blocked_by, ("AUTH_REQUIRED", "STOP_ACTIVE"))
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(result.cost_krw, 0)

    def test_gate_zero_cost_state_in_default_context(self):
        result = P.evaluate_gate("capcut", "ZERO_COST_BLOCKED", None)
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")
        self.assertEqual(result.blocked_by, ("ZERO_COST_BLOCKED", "STOP_ACTIVE"))

    def test_gate_approval_required_state_unapproved(self):
        result = P.evaluate_gate(
            "skydive", "APPROVAL_REQUIRED", {"stop": False, "approved": False, "costKrw": 0, "budgetLimitKrw": 0}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")
        self.assertEqual(result.blocked_by, ("APPROVAL_REQUIRED",))
        self.assertTrue(result.approval_required)

    def test_gate_unknown_tool(self):
        result = P.evaluate_gate("unknown-tool", "SIMULATED", {"stop": False, "approved": True})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "UNKNOWN_TOOL")
        self.assertEqual(result.blocked_by, ("UNKNOWN_TOOL",))
        self.assertEqual(result.tool_name, "(알 수 없음)")
        self.assertEqual(result.manual_fallback, P.UNKNOWN_TOOL_FALLBACK)
        self.assertEqual(result.external_calls, 0)

    def test_gate_invalid_state(self):
        result = P.evaluate_gate("higgsfield", "CONNECTED", {"stop": False, "approved": True})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "INVALID_STATE")
        self.assertEqual(result.blocked_by, ("INVALID_STATE",))
        self.assertEqual(result.state_label, "(알 수 없는 상태)")

    def test_gate_non_string_state_is_invalid(self):
        for value in (None, 1, "simulated"):
            result = P.evaluate_gate("ffmpeg", value, SIMULATED_OK_CTX)
            self.assertEqual(result.code, "INVALID_STATE", repr(value))
            self.assertFalse(result.allowed)

    def test_gate_collects_all_blockers_in_order(self):
        result = P.evaluate_gate(
            "higgsfield", "UNCONNECTED", {"costKrw": 5, "budgetLimitKrw": 0, "approved": False}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "UNCONNECTED")
        self.assertEqual(result.blocked_by, ("UNCONNECTED", "STOP_ACTIVE", "ZERO_COST_BLOCKED"))

    def test_gate_blocked_result_carries_manual_fallback(self):
        for tool in C.TOOLS:
            result = P.evaluate_gate(tool.tool_id, tool.initial_state, None)
            self.assertFalse(result.allowed)
            self.assertEqual(result.manual_fallback, tool.manual_fallback, tool.tool_id)
            self.assertTrue(result.reason, tool.tool_id)

    def test_gate_never_allows_non_simulated_state_even_with_full_guard(self):
        for tool in C.TOOLS:
            for state in C.STATE_ORDER:
                result = P.evaluate_gate(tool.tool_id, state, SIMULATED_OK_CTX)
                if state == "SIMULATED":
                    self.assertTrue(result.allowed, f"{tool.tool_id}:{state}")
                else:
                    self.assertFalse(result.allowed, f"{tool.tool_id}:{state}")
                    self.assertEqual(result.code, state)
                self.assertEqual(result.external_calls, 0)
                self.assertEqual(result.cost_krw, 0)
                self.assertFalse(result.install_code)

    def test_gate_boundary_zero_cost_with_zero_budget(self):
        result = P.evaluate_gate(
            "higgsfield", "SIMULATED", {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
        )
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, "SIMULATED_OK")

    def test_gate_within_explicit_budget_matches_slot_rule(self):
        # 슬롯 규칙 그대로: 0 <= costKrw <= budgetLimitKrw 이면 통과.
        # 정책 계층(어댑터 simulate)은 예산을 0원으로 고정하므로 별도 테스트에서 차단을 확인한다.
        result = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": 500, "budgetLimitKrw": 1000}
        )
        self.assertTrue(result.allowed)
        self.assertEqual(result.cost_krw, 0)
        self.assertEqual(result.external_calls, 0)

    def test_gate_budget_exceeded_blocks(self):
        result = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": 1001, "budgetLimitKrw": 1000}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")

    def test_gate_invalid_budget_blocks_invalid_cost(self):
        result = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": "1000"}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "INVALID_COST")

    def test_gate_result_dict_matches_slot_result_shape(self):
        data = P.evaluate_gate("ffmpeg", "SIMULATED", SIMULATED_OK_CTX).as_contract_dict()
        self.assertEqual(
            set(data.keys()),
            {
                "schema",
                "toolId",
                "toolName",
                "state",
                "stateLabel",
                "allowed",
                "code",
                "blockedBy",
                "simulated",
                "externalCalls",
                "costKrw",
                "budgetLimitKrw",
                "stop",
                "approved",
                "installCode",
                "manualFallback",
                "reason",
            },
        )
        self.assertEqual(data["externalCalls"], 0)
        self.assertEqual(data["costKrw"], 0)
        self.assertIs(data["installCode"], False)
        self.assertIs(data["simulated"], True)

    def test_gate_resolves_tool_name_case_insensitively(self):
        result = P.evaluate_gate("Higgsfield", "UNCONNECTED", None)
        self.assertEqual(result.tool_id, "higgsfield")
        self.assertEqual(result.tool_name, "Higgsfield")


class TransitionTests(unittest.TestCase):
    def test_transition_valid_path_with_approval(self):
        result = P.transition_state(
            "higgsfield", "APPROVAL_REQUIRED", "SIMULATED", SIMULATED_OK_CTX
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "OK")
        self.assertEqual(result.state, "SIMULATED")
        self.assertTrue(result.allowed)
        self.assertEqual(result.external_calls, 0)

    def test_transition_stop_default_blocked(self):
        result = P.transition_state("higgsfield", "UNCONNECTED", "AUTH_REQUIRED")
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(result.state, "UNCONNECTED")
        self.assertFalse(result.allowed)
        self.assertEqual(result.external_calls, 0)

    def test_transition_stop_true_blocks_even_approved(self):
        result = P.transition_state(
            "higgsfield",
            "APPROVAL_REQUIRED",
            "SIMULATED",
            {"stop": True, "approved": True, "costKrw": 0, "budgetLimitKrw": 0},
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(result.state, "APPROVAL_REQUIRED")

    def test_transition_illegal_jump_blocked(self):
        result = P.transition_state(
            "higgsfield", "UNCONNECTED", "SIMULATED", {"stop": False, "approved": True}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_TRANSITION")
        self.assertEqual(result.state, "UNCONNECTED")
        self.assertFalse(result.allowed)

    def test_transition_same_state_is_invalid(self):
        result = P.transition_state(
            "capcut", "AUTH_REQUIRED", "AUTH_REQUIRED", {"stop": False, "approved": True}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_TRANSITION")

    def test_transition_simulated_cost_blocked(self):
        result = P.transition_state(
            "higgsfield",
            "APPROVAL_REQUIRED",
            "SIMULATED",
            {"stop": False, "approved": True, "costKrw": 5, "budgetLimitKrw": 0},
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")
        self.assertEqual(result.state, "APPROVAL_REQUIRED")
        self.assertFalse(result.allowed)

    def test_transition_simulated_unapproved_blocked(self):
        result = P.transition_state(
            "higgsfield", "APPROVAL_REQUIRED", "SIMULATED", {"stop": False, "approved": False}
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")
        self.assertEqual(result.state, "APPROVAL_REQUIRED")
        self.assertFalse(result.allowed)

    def test_transition_to_simulated_invalid_cost_blocked_as_zero_cost(self):
        result = P.transition_state(
            "higgsfield",
            "APPROVAL_REQUIRED",
            "SIMULATED",
            {"stop": False, "approved": True, "costKrw": -1, "budgetLimitKrw": 0},
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")

    def test_transition_unknown_tool(self):
        result = P.transition_state("nope", "UNCONNECTED", "AUTH_REQUIRED", {"stop": False})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "UNKNOWN_TOOL")

    def test_transition_invalid_state(self):
        for pair in (("BOGUS", "AUTH_REQUIRED"), ("UNCONNECTED", "BOGUS"), (None, "AUTH_REQUIRED")):
            result = P.transition_state("ffmpeg", pair[0], pair[1], {"stop": False})
            self.assertFalse(result.ok)
            self.assertEqual(result.code, "INVALID_STATE", repr(pair))

    def test_all_allowed_edges_per_slot_table(self):
        for from_state, targets in C.TRANSITIONS.items():
            for to_state in targets:
                context = {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
                result = P.transition_state("skydive", from_state, to_state, context)
                self.assertTrue(result.ok, f"{from_state}->{to_state}: {result.code}")
                self.assertEqual(result.code, "OK")
                self.assertEqual(result.state, to_state)
                self.assertEqual(result.allowed, to_state == "SIMULATED")
                self.assertEqual(result.external_calls, 0)

    def test_all_disallowed_edges_are_invalid_transition(self):
        for from_state in C.STATE_ORDER:
            for to_state in C.STATE_ORDER:
                if from_state == to_state or to_state in C.TRANSITIONS[from_state]:
                    continue
                context = {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0}
                result = P.transition_state("skydive", from_state, to_state, context)
                self.assertFalse(result.ok, f"{from_state}->{to_state}")
                self.assertEqual(result.code, "INVALID_TRANSITION", f"{from_state}->{to_state}")

    def test_create_registry_initial_values(self):
        registry = P.create_registry()
        self.assertEqual(
            registry,
            {
                "schema": "studio-mvp-01-mock-adapter/1",
                "stop": True,
                "approved": False,
                "budgetLimitKrw": 0,
                "externalCalls": 0,
                "installCode": False,
                "states": {
                    "higgsfield": "UNCONNECTED",
                    "capcut": "UNCONNECTED",
                    "skydive": "UNCONNECTED",
                    "ffmpeg": "UNCONNECTED",
                },
            },
        )
        registry["states"]["higgsfield"] = "SIMULATED"
        self.assertEqual(P.create_registry()["states"]["higgsfield"], "UNCONNECTED")

    def test_transition_result_dict_keys(self):
        data = P.transition_state("higgsfield", "APPROVAL_REQUIRED", "SIMULATED", SIMULATED_OK_CTX).as_contract_dict()
        self.assertEqual(
            set(data.keys()),
            {"ok", "code", "toolId", "from", "to", "state", "allowed", "stop", "approved", "externalCalls"},
        )
        self.assertEqual(data["externalCalls"], 0)


class ApprovalLedgerTests(unittest.TestCase):
    def test_register_valid_record_returns_copy(self):
        ledger = P.ApprovalLedger()
        stored = ledger.register(make_approval(toolId="Higgsfield"))
        self.assertEqual(stored.tool_id, "higgsfield")
        self.assertIs(stored.approved, True)
        self.assertIs(stored.revoked, False)
        self.assertEqual(len(ledger), 1)
        self.assertIn("AP-STUDIO-MVP04-001", ledger)
        stored.approved = False  # 원본 반환값 변조가 원장에 영향을 주지 않는다
        self.assertIs(ledger.get("AP-STUDIO-MVP04-001").approved, True)

    def test_register_rejects_non_approved_record(self):
        ledger = P.ApprovalLedger()
        for record in (make_approval(approved=False), make_approval(approved="true"), make_approval(approved=1)):
            with self.assertRaises(P.PolicyViolation) as ctx:
                ledger.register(record)
            self.assertEqual(ctx.exception.code, "APPROVAL_NOT_GRANTED")
        self.assertEqual(len(ledger), 0)

    def test_register_rejects_revoked_record(self):
        ledger = P.ApprovalLedger()
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval(revoked=True))
        self.assertEqual(ctx.exception.code, "APPROVAL_NOT_GRANTED")

    def test_register_rejects_nonzero_max_cost(self):
        ledger = P.ApprovalLedger()
        for value in (1, 0.5, True):
            with self.assertRaises(P.PolicyViolation) as ctx:
                ledger.register(make_approval(maxCostKrw=value))
            self.assertEqual(ctx.exception.code, "NONZERO_COST_APPROVAL", repr(value))

    def test_register_rejects_unknown_tool(self):
        ledger = P.ApprovalLedger()
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval(toolId="chatgpt"))
        self.assertEqual(ctx.exception.code, "UNKNOWN_TOOL")

    def test_register_rejects_missing_fields(self):
        ledger = P.ApprovalLedger()
        for field_name in ("approvalId", "handoffId", "approvedBy", "expiresAt"):
            record = make_approval()
            record[field_name] = ""
            with self.assertRaises(P.PolicyViolation) as ctx:
                ledger.register(record)
            self.assertEqual(ctx.exception.code, "INVALID_APPROVAL", field_name)

    def test_register_rejects_bad_timestamps(self):
        ledger = P.ApprovalLedger()
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval(approvedAt="not-a-date"))
        self.assertEqual(ctx.exception.code, "INVALID_APPROVAL")
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval(expiresAt="2026-12-21T12:30:00+09:00"))
        self.assertEqual(ctx.exception.code, "INVALID_APPROVAL")
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval(expiresAt="2026-12-21T11:00:00+09:00"))
        self.assertEqual(ctx.exception.code, "INVALID_APPROVAL")

    def test_register_rejects_duplicate_id(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval())
        with self.assertRaises(P.PolicyViolation) as ctx:
            ledger.register(make_approval())
        self.assertEqual(ctx.exception.code, "DUPLICATE_APPROVAL")

    def test_register_rejects_non_mapping(self):
        ledger = P.ApprovalLedger()
        for value in ("AP-1", 42, None, []):
            with self.assertRaises(P.PolicyViolation) as ctx:
                ledger.register(value)
            self.assertEqual(ctx.exception.code, "INVALID_APPROVAL")

    def test_effective_requires_matching_tool(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(toolId="higgsfield"))
        self.assertTrue(ledger.effective("AP-STUDIO-MVP04-001", tool_id="higgsfield", now=APPROVED_AT))
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001", tool_id="capcut", now=APPROVED_AT))

    def test_effective_requires_matching_handoff(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(handoffId="HO-STUDIO-MVP04-001"))
        self.assertTrue(ledger.effective("AP-STUDIO-MVP04-001", handoff_id="HO-STUDIO-MVP04-001", now=APPROVED_AT))
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001", handoff_id="HO-OTHER", now=APPROVED_AT))

    def test_effective_before_expiry_true(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(expiresAt="2026-12-21T13:30:00+09:00"))
        self.assertTrue(ledger.effective("AP-STUDIO-MVP04-001", now="2026-12-21T12:30:00+09:00"))
        self.assertTrue(ledger.effective("AP-STUDIO-MVP04-001", now="2026-12-21T13:29:59+09:00"))

    def test_effective_at_expiry_boundary_false(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(expiresAt="2026-12-21T13:30:00+09:00"))
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001", now="2026-12-21T13:30:00+09:00"))
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001", now="2026-12-21T13:30:01+09:00"))

    def test_effective_expired_or_invalid_now_false(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(expiresAt="2020-01-01T00:00:00+09:00", approvedAt="2019-01-01T00:00:00+09:00"))
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001", now=APPROVED_AT))
        ledger2 = P.ApprovalLedger()
        ledger2.register(make_approval())
        self.assertFalse(ledger2.effective("AP-STUDIO-MVP04-001", now="not-a-date"))

    def test_effective_unknown_or_blank_approval_false(self):
        ledger = P.ApprovalLedger()
        self.assertFalse(ledger.effective("AP-MISSING"))
        self.assertFalse(ledger.effective(""))
        self.assertFalse(ledger.effective(None))

    def test_effective_returns_boolean_not_record(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval())
        self.assertIs(ledger.effective("AP-STUDIO-MVP04-001"), True)

    def test_revocation_immediately_invalidates(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval())
        self.assertTrue(ledger.effective("AP-STUDIO-MVP04-001"))
        revoked = ledger.revoke("AP-STUDIO-MVP04-001", revoked_by="user", revoked_at="2026-12-21T12:40:00+09:00")
        self.assertIs(revoked.revoked, True)
        self.assertIs(revoked.approved, False)
        self.assertEqual(revoked.revoked_by, "user")
        self.assertEqual(revoked.revoked_at, "2026-12-21T12:40:00+09:00")
        self.assertFalse(ledger.effective("AP-STUDIO-MVP04-001"))
        self.assertIs(ledger.get("AP-STUDIO-MVP04-001").approved, False)

    def test_revocation_is_idempotent_and_keeps_first_stamp(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval())
        first = ledger.revoke("AP-STUDIO-MVP04-001", revoked_by="user", revoked_at="2026-12-21T12:40:00+09:00")
        second = ledger.revoke("AP-STUDIO-MVP04-001", revoked_by="other", revoked_at="2026-12-21T12:50:00+09:00")
        self.assertEqual(second.revoked_at, first.revoked_at)
        self.assertEqual(second.revoked_by, first.revoked_by)

    def test_revoke_unknown_approval_raises(self):
        ledger = P.ApprovalLedger()
        for value in ("AP-MISSING", None, 42):
            with self.assertRaises(P.PolicyViolation) as ctx:
                ledger.revoke(value)
            self.assertEqual(ctx.exception.code, "UNKNOWN_APPROVAL")

    def test_ledger_snapshot_counts(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval())
        ledger.register(make_approval(approvalId="AP-STUDIO-MVP04-002", handoffId="HO-STUDIO-MVP04-002"))
        ledger.revoke("AP-STUDIO-MVP04-002", revoked_at="2026-12-21T12:45:00+09:00")
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot["count"], 2)
        self.assertEqual(snapshot["revokedCount"], 1)
        self.assertEqual(snapshot["effectiveCount"], 1)
        self.assertEqual(len(snapshot["records"]), 2)
        self.assertEqual(
            set(snapshot["records"][0].keys()),
            {
                "approvalId",
                "handoffId",
                "toolId",
                "approved",
                "approvedBy",
                "approvedAt",
                "expiresAt",
                "maxCostKrw",
                "scopeNote",
                "revoked",
                "revokedAt",
                "revokedBy",
                "operation",
            },
        )


class ApprovalPolicyTests(unittest.TestCase):
    def test_evaluate_with_approval_allows_only_matching_approval(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        allowed = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-1", stop=False
        )
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.code, "SIMULATED_OK")

    def test_evaluate_with_approval_requires_approval_id(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        result = P.evaluate_with_approval("higgsfield", "SIMULATED", ledger=ledger, stop=False)
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")

    def test_evaluate_with_approval_rejects_other_tool_and_handoff(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        other_tool = P.evaluate_with_approval(
            "capcut", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-1", stop=False
        )
        other_handoff = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-2", stop=False
        )
        self.assertEqual(other_tool.code, "APPROVAL_REQUIRED")
        self.assertEqual(other_handoff.code, "APPROVAL_REQUIRED")

    def test_evaluate_with_approval_defaults_to_stop_active(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        result = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-1"
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertTrue(result.approved)

    def test_evaluate_with_approval_without_ledger_fails_closed(self):
        result = P.evaluate_with_approval("ffmpeg", "SIMULATED", ledger=None, approval_id="AP-1", stop=False)
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")

    def test_evaluate_with_approval_after_revocation_blocks_immediately(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        before = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-1", stop=False
        )
        ledger.revoke("AP-1", revoked_by="user", revoked_at="2026-12-21T12:45:00+09:00")
        after = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id="AP-1", handoff_id="HO-1", stop=False
        )
        self.assertTrue(before.allowed)
        self.assertFalse(after.allowed)
        self.assertEqual(after.code, "APPROVAL_REQUIRED")
        self.assertIn("APPROVAL_REQUIRED", after.blocked_by)
        self.assertIs(after.approved, False)

    def test_evaluate_with_approval_expired_blocks(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", expiresAt="2026-12-21T13:00:00+09:00"))
        result = P.evaluate_with_approval(
            "higgsfield",
            "SIMULATED",
            ledger=ledger,
            approval_id="AP-1",
            handoff_id="HO-STUDIO-MVP04-001",
            now="2026-12-21T13:00:00+09:00",
            stop=False,
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")

    def test_evaluate_with_approval_nonzero_cost_is_zero_cost_blocked(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="ffmpeg"))
        result = P.evaluate_with_approval(
            "ffmpeg",
            "SIMULATED",
            ledger=ledger,
            approval_id="AP-1",
            handoff_id="HO-1",
            stop=False,
            cost_krw=1,
            budget_limit_krw=0,
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.blocked_by, ("ZERO_COST_BLOCKED",))

    def test_policy_facade_is_always_stop_locked(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        result = policy.evaluate("higgsfield", "SIMULATED", approval_id="AP-1", handoff_id="HO-1")
        self.assertIs(policy.stop, True)
        self.assertEqual(policy.stop_flag, "STOP=TRUE")
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertIn("STOP_ACTIVE", result.blocked_by)
        self.assertIs(result.stop, True)

    def test_policy_facade_transition_is_always_stop_active(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        result = policy.transition(
            "higgsfield", "APPROVAL_REQUIRED", "SIMULATED", approval_id="AP-1", handoff_id="HO-1"
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(result.state, "APPROVAL_REQUIRED")

    def test_policy_facade_has_no_unlock_method(self):
        policy = P.StudioMvp04Policy()
        for name in (
            "unlock",
            "clear_stop",
            "release_stop",
            "set_stop",
            "disable_stop",
            "reset_stop",
            "bypass",
        ):
            self.assertFalse(hasattr(policy, name), name)
        self.assertIs(P.StudioMvp04Policy.STOP_LOCKED, True)

    def test_policy_facade_revocation_updates_blockers(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        before = policy.evaluate("higgsfield", "SIMULATED", approval_id="AP-1", handoff_id="HO-1")
        policy.revoke("AP-1", revoked_at="2026-12-21T12:45:00+09:00")
        after = policy.evaluate("higgsfield", "SIMULATED", approval_id="AP-1", handoff_id="HO-1")
        self.assertTrue(before.approved)
        self.assertFalse(before.allowed)
        self.assertEqual(before.blocked_by, ("STOP_ACTIVE",))
        self.assertFalse(after.approved)
        self.assertEqual(after.blocked_by, ("STOP_ACTIVE", "APPROVAL_REQUIRED"))

    def test_policy_facade_zero_cost_request_adds_zero_cost_blocker(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="ffmpeg"))
        result = policy.evaluate("ffmpeg", "SIMULATED", cost_krw=1, approval_id="AP-1", handoff_id="HO-1")
        self.assertFalse(result.allowed)
        self.assertIn("ZERO_COST_BLOCKED", result.blocked_by)
        self.assertIn("STOP_ACTIVE", result.blocked_by)

    def test_policy_facade_snapshot_reports_zero_external_calls(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-1", handoffId="HO-1", toolId="higgsfield"))
        snapshot = policy.snapshot()
        self.assertEqual(snapshot["externalCalls"], 0)
        self.assertEqual(snapshot["budgetLimitKrw"], 0)
        self.assertEqual(snapshot["costLimitKrw"], 0)
        self.assertIs(snapshot["installCode"], False)
        self.assertIs(snapshot["paidCreditsUsed"], False)
        self.assertIs(snapshot["realPcControl"], False)
        self.assertEqual(snapshot["stopFlag"], "STOP=TRUE")
        self.assertEqual(snapshot["ledger"]["count"], 1)
        self.assertEqual(snapshot["registry"]["states"]["higgsfield"], "UNCONNECTED")

    def test_policy_facade_invalid_cost_context_marks_invalid_cost(self):
        policy = P.StudioMvp04Policy()
        result = policy.evaluate("ffmpeg", "SIMULATED", cost_krw=-5)
        self.assertIn("INVALID_COST", result.blocked_by)


class MockAdapterTests(unittest.TestCase):
    def test_adapter_protocol_runtime_checkable_instance(self):
        registry = M.create_default_registry()
        for adapter in registry.all():
            self.assertIsInstance(adapter, M.ToolAdapter, adapter.tool_id)
            self.assertFalse(adapter.NETWORK_ENABLED)
            self.assertFalse(adapter.REAL_PC_CONTROL)
            self.assertFalse(adapter.INSTALL_CODE_ENABLED)
            self.assertFalse(adapter.COOKIE_ACCESS_ENABLED)
            self.assertFalse(adapter.PAID_CREDITS_ENABLED)

    def test_registry_creates_four_adapters_in_order_and_initial_state(self):
        registry = M.create_default_registry()
        self.assertEqual(len(registry), 4)
        self.assertEqual(registry.tool_ids(), ("higgsfield", "capcut", "skydive", "ffmpeg"))
        for adapter in registry.all():
            self.assertEqual(adapter.state, "UNCONNECTED")
            self.assertEqual(adapter.external_calls, 0)
            self.assertEqual(adapter.network_calls, 0)
            self.assertEqual(adapter.local_exec_calls, 0)
            self.assertEqual(adapter.simulation_count, 0)

    def test_registry_get_by_name_and_unknown_raises(self):
        registry = M.create_default_registry()
        self.assertIs(registry.get("Higgsfield"), registry["higgsfield"])
        self.assertIs(registry.get("FFmpeg"), registry["ffmpeg"])
        self.assertIn("CapCut", registry)
        with self.assertRaises(P.PolicyViolation) as ctx:
            registry.get("chatgpt")
        self.assertEqual(ctx.exception.code, "UNKNOWN_TOOL")

    def test_registry_snapshot_reports_locked_defaults(self):
        snapshot = M.create_default_registry().snapshot()
        self.assertEqual(snapshot["externalCalls"], 0)
        self.assertEqual(snapshot["networkCalls"], 0)
        self.assertEqual(snapshot["localExecCalls"], 0)
        self.assertEqual(snapshot["budgetLimitKrw"], 0)
        self.assertIs(snapshot["stop"], True)
        self.assertIs(snapshot["installCode"], False)
        self.assertIs(snapshot["paidCreditsUsed"], False)
        self.assertIs(snapshot["realPcControl"], False)
        self.assertIs(snapshot["operational"], False)
        self.assertEqual(snapshot["states"], {t: "UNCONNECTED" for t in ("higgsfield", "capcut", "skydive", "ffmpeg")})
        self.assertEqual(snapshot["toolOrder"], ["higgsfield", "capcut", "skydive", "ffmpeg"])

    def test_adapter_simulate_default_blocked_stop_active(self):
        adapter, _ledger, first, second = simulate_ready_adapter("higgsfield", "AP-1", "HO-1")
        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertEqual(adapter.state, "SIMULATED")
        request = M.MockRequest(
            operation="storyboard",
            purpose="스토리보드 합성",
            approval_id="AP-1",
            handoff_id="HO-1",
        )
        result = adapter.simulate(request)
        self.assertFalse(result.allowed)
        self.assertFalse(result.simulated)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertIn("STOP_ACTIVE", result.blocked_by)
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(result.network_calls, 0)
        self.assertEqual(result.local_exec_calls, 0)
        self.assertEqual(result.cost_krw, 0)
        self.assertEqual(adapter.simulation_count, 0)

    def test_adapter_simulate_unconnected_state_blocked(self):
        adapter = M.create_default_registry().get("capcut")
        result = adapter.simulate(M.MockRequest(operation="edit-plan"), context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "UNCONNECTED")
        self.assertIn("UNCONNECTED", result.blocked_by)
        self.assertEqual(result.state, "UNCONNECTED")
        self.assertEqual(adapter.state, "UNCONNECTED")

    def test_adapter_simulate_forbidden_operation_blocked(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("skydive", "AP-1", "HO-1")
        for op in ("connect", "install", "login", "purchase", "control-pc", "screen-capture"):
            request = M.MockRequest(
                operation=op, approval_id="AP-1", handoff_id="HO-1"
            )
            result = adapter.simulate(request, context={"stop": False})
            self.assertFalse(result.allowed, op)
            self.assertEqual(result.code, "FORBIDDEN_OPERATION", op)
            self.assertEqual(result.blocked_by[0], "FORBIDDEN_OPERATION", op)
            self.assertEqual(result.external_calls, 0)
        self.assertEqual(adapter.simulation_count, 0)

    def test_adapter_simulate_unsupported_operation_blocked(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        request = M.MockRequest(operation="delete-file", approval_id="AP-1", handoff_id="HO-1")
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "UNSUPPORTED_OPERATION")
        self.assertEqual(result.blocked_by[0], "UNSUPPORTED_OPERATION")
        self.assertEqual(adapter.simulation_count, 0)

    def test_adapter_simulate_invalid_request_returns_blocked(self):
        adapter = M.create_default_registry().get("ffmpeg")
        for request in (None, 42, "trim-plan", {"operation": 5}, {"operation": "trim-plan", "inputs": "not-list"}):
            result = adapter.simulate(request)
            self.assertFalse(result.allowed, repr(request))
            self.assertEqual(result.code, "INVALID_REQUEST", repr(request))
            self.assertEqual(result.external_calls, 0)

    def test_adapter_simulate_empty_operation_blocked(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        result = adapter.simulate(
            M.MockRequest(operation="  ", approval_id="AP-1", handoff_id="HO-1"), context={"stop": False}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "INVALID_REQUEST")

    def test_adapter_simulate_full_synthetic_guard_returns_draft_payload(self):
        for tool_id, operation in VALID_OPERATIONS.items():
            adapter, _ledger, _first, second = simulate_ready_adapter(tool_id, "AP-1", "HO-1")
            self.assertTrue(second.ok, tool_id)
            request = M.MockRequest(
                operation=operation,
                purpose="합성 계약 확인",
                inputs=("합성 입력(가상)",),
                expected_outputs=("합성 출력(가상)",),
                approval_id="AP-1",
                handoff_id="HO-1",
            )
            result = adapter.simulate(request, context={"stop": False})
            self.assertTrue(result.allowed, f"{tool_id}: {result.code}")
            self.assertTrue(result.simulated)
            self.assertEqual(result.code, "SIMULATED_OK", tool_id)
            self.assertEqual(result.blocked_by, ())
            self.assertEqual(result.external_calls, 0)
            self.assertEqual(result.network_calls, 0)
            self.assertEqual(result.local_exec_calls, 0)
            self.assertEqual(result.cost_krw, 0)
            self.assertFalse(result.install_code)
            self.assertFalse(result.paid_credits_used)
            self.assertFalse(result.real_pc_control)
            self.assertTrue(result.synthetic_only)
            self.assertEqual(result.draft_label, "DRAFT (SYNTHETIC)")
            self.assertEqual(result.output["label"], "DRAFT (SYNTHETIC)")
            self.assertIs(result.output["syntheticOnly"], True)
            self.assertIs(result.output["operational"], False)
            self.assertEqual(result.output["externalCalls"], 0)
            self.assertEqual(result.output["costKrw"], 0)
            self.assertIs(result.output["executed"], False)
            self.assertEqual(adapter.simulation_count, 1)
            self.assertEqual(adapter.external_calls, 0)
            self.assertEqual(adapter.network_calls, 0)
            self.assertEqual(adapter.local_exec_calls, 0)

    def test_adapter_simulate_requires_ledger_approval(self):
        adapter, _ledger, _first, second = simulate_ready_adapter("higgsfield", "AP-1", "HO-1")
        self.assertTrue(second.ok)
        request = M.MockRequest(operation="storyboard")
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")
        self.assertEqual(adapter.simulation_count, 0)

    def test_adapter_context_cannot_spoof_approved_boolean(self):
        registry = M.create_default_registry()
        adapter = registry.get("higgsfield")
        adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        spoofed = adapter.transition(
            C.SIMULATED, context={"stop": False, "approved": True}
        )
        self.assertFalse(spoofed.ok)
        self.assertEqual(spoofed.code, "APPROVAL_REQUIRED")
        self.assertEqual(adapter.state, "APPROVAL_REQUIRED")
        result = adapter.simulate(
            M.MockRequest(operation="storyboard"), context={"stop": False, "approved": True}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")

    def test_adapter_simulate_zero_cost_ceiling_blocks_nonzero_request(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        request = M.MockRequest(
            operation="trim-plan",
            cost_krw=500,
            budget_limit_krw=1000,
            approval_id="AP-1",
            handoff_id="HO-1",
        )
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")
        self.assertEqual(result.budget_limit_krw, 0)
        self.assertEqual(result.cost_krw, 0)
        self.assertEqual(adapter.simulation_count, 0)

    def test_adapter_simulate_zero_cost_request_allows_zero_budget(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        request = M.MockRequest(
            operation="trim-plan",
            cost_krw=0,
            budget_limit_krw=0,
            approval_id="AP-1",
            handoff_id="HO-1",
        )
        result = adapter.simulate(request, context={"stop": False})
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, "SIMULATED_OK")

    def test_adapter_simulate_negative_cost_blocks(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        request = M.MockRequest(
            operation="trim-plan", cost_krw=-1, approval_id="AP-1", handoff_id="HO-1"
        )
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "INVALID_COST")

    def test_adapter_simulate_after_revocation_blocks(self):
        adapter, ledger, _first, _second = simulate_ready_adapter("capcut", "AP-1", "HO-1")
        request = M.MockRequest(operation="edit-plan", approval_id="AP-1", handoff_id="HO-1")
        before = adapter.simulate(request, context={"stop": False})
        ledger.revoke("AP-1", revoked_by="user", revoked_at="2026-12-21T12:45:00+09:00")
        after = adapter.simulate(request, context={"stop": False})
        self.assertTrue(before.allowed)
        self.assertFalse(after.allowed)
        self.assertEqual(after.code, "APPROVAL_REQUIRED")
        self.assertEqual(adapter.simulation_count, 1)

    def test_adapter_simulate_wrong_handoff_blocks(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("capcut", "AP-1", "HO-1")
        request = M.MockRequest(operation="edit-plan", approval_id="AP-1", handoff_id="HO-OTHER")
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "APPROVAL_REQUIRED")

    def test_adapter_simulate_from_mapping_request(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("capcut", "AP-1", "HO-1")
        result = adapter.simulate(
            {
                "operation": "caption-plan",
                "purpose": "자막 계획 합성",
                "inputs": ["합성 클립"],
                "expectedOutputs": ["자막 표"],
                "approvalId": "AP-1",
                "handoffId": "HO-1",
            },
            context={"stop": False},
        )
        self.assertTrue(result.allowed, result.code)
        self.assertEqual(result.operation, "caption-plan")
        self.assertEqual(result.output["purpose"], "자막 계획 합성")

    def test_adapter_transition_default_stop_blocked_and_state_unchanged(self):
        adapter = M.create_default_registry().get("higgsfield")
        result = adapter.transition(C.AUTH_REQUIRED)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertEqual(adapter.state, "UNCONNECTED")
        self.assertEqual(adapter.gate().code, "UNCONNECTED")

    def test_adapter_transition_illegal_edge_keeps_state(self):
        adapter = M.create_default_registry().get("skydive")
        result = adapter.transition(C.SIMULATED, context={"stop": False})
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_TRANSITION")
        self.assertEqual(adapter.state, "UNCONNECTED")

    def test_adapter_transition_through_table_updates_state(self):
        adapter = M.create_default_registry().get("ffmpeg")
        steps = [
            (C.AUTH_REQUIRED, None),
            (C.ZERO_COST_BLOCKED, None),
            (C.UNCONNECTED, None),
            (C.APPROVAL_REQUIRED, None),
        ]
        for target, approval_id in steps:
            result = adapter.transition(target, context={"stop": False}, approval_id=approval_id)
            self.assertTrue(result.ok, f"{target}: {result.code}")
            self.assertEqual(adapter.state, target)

    def test_adapter_gate_uses_ledger_approval(self):
        adapter, _ledger, _first, second = simulate_ready_adapter("higgsfield", "AP-1", "HO-1")
        self.assertTrue(second.ok)
        with_approval = adapter.gate(context={"stop": False}, approval_id="AP-1", handoff_id="HO-1")
        without = adapter.gate(context={"stop": False})
        self.assertTrue(with_approval.allowed)
        self.assertEqual(without.code, "APPROVAL_REQUIRED")

    def test_adapter_snapshot_is_zero_external_and_locked(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-1", "HO-1")
        snapshot = adapter.snapshot()
        self.assertEqual(snapshot["state"], "SIMULATED")
        self.assertEqual(snapshot["initialState"], "UNCONNECTED")
        self.assertEqual(snapshot["externalCalls"], 0)
        self.assertEqual(snapshot["networkCalls"], 0)
        self.assertEqual(snapshot["localExecCalls"], 0)
        self.assertEqual(snapshot["budgetLimitKrw"], 0)
        self.assertIs(snapshot["stop"], True)
        self.assertIs(snapshot["installCode"], False)
        self.assertIs(snapshot["paidCreditsUsed"], False)
        self.assertIs(snapshot["realPcControl"], False)
        self.assertIs(snapshot["cookieAccess"], False)
        self.assertIs(snapshot["operational"], False)
        self.assertEqual(snapshot["simulationCount"], 0)
        self.assertEqual(snapshot["handoffCount"], 0)

    def test_higgsfield_outputs_are_storyboard_and_plan_only(self):
        adapter, ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-1", "HO-1")
        # G-04: 작업 미지정 승인은 최초 사용 작업 1개에 바인딩되므로 작업마다 별도 승인을 쓴다.
        ledger.register(make_approval(approvalId="AP-2", handoffId="HO-2", toolId="higgsfield"))
        storyboard = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id="AP-1", handoff_id="HO-1"),
            context={"stop": False},
        )
        plan = adapter.simulate(
            M.MockRequest(operation="mock-generation-plan", approval_id="AP-2", handoff_id="HO-2"),
            context={"stop": False},
        )
        self.assertTrue(storyboard.allowed)
        self.assertTrue(storyboard.output["manualWritingRequired"])
        self.assertEqual(len(storyboard.output["storyboard"]), 3)
        self.assertTrue(plan.allowed)
        self.assertIs(plan.output["executed"], False)
        self.assertEqual(plan.output["plannedGenerations"][0]["credits"], 0)

    def test_skydive_outputs_have_no_real_pc_control(self):
        adapter, ledger, _first, _second = simulate_ready_adapter("skydive", "AP-1", "HO-1")
        ledger.register(make_approval(approvalId="AP-2", handoffId="HO-2", toolId="skydive"))
        checklist = adapter.simulate(
            M.MockRequest(operation="manual-checklist", approval_id="AP-1", handoff_id="HO-1"),
            context={"stop": False},
        )
        scores = adapter.simulate(
            M.MockRequest(operation="weighted-score-sheet", approval_id="AP-2", handoff_id="HO-2"),
            context={"stop": False},
        )
        self.assertTrue(checklist.allowed)
        self.assertIs(checklist.output["realPcControl"], False)
        self.assertIs(checklist.output["screenCapture"], False)
        self.assertTrue(scores.allowed)
        self.assertIs(scores.output["realPcControl"], False)
        self.assertEqual(len(scores.output["criteria"]), 3)
        self.assertEqual(adapter.local_exec_calls, 0)
        self.assertEqual(adapter.external_calls, 0)

    def test_ffmpeg_adapter_does_not_execute(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        result = adapter.simulate(
            M.MockRequest(operation="trim-plan", approval_id="AP-1", handoff_id="HO-1"),
            context={"stop": False},
        )
        self.assertTrue(result.allowed)
        self.assertIs(result.output["executed"], False)
        self.assertEqual(result.output["localExecCalls"], 0)
        self.assertEqual(adapter.local_exec_calls, 0)
        self.assertEqual(result.local_exec_calls, 0)

    def test_mock_result_dict_has_zero_external_fields(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-1", "HO-1")
        result = adapter.simulate(
            M.MockRequest(operation="frame-plan", approval_id="AP-1", handoff_id="HO-1"),
            context={"stop": False},
        )
        data = result.as_contract_dict()
        self.assertEqual(data["externalCalls"], 0)
        self.assertEqual(data["networkCalls"], 0)
        self.assertEqual(data["localExecCalls"], 0)
        self.assertEqual(data["costKrw"], 0)
        self.assertIs(data["installCode"], False)
        self.assertIs(data["paidCreditsUsed"], False)
        self.assertIs(data["realPcControl"], False)
        self.assertIs(data["operational"], False)
        self.assertEqual(data["draftLabel"], "DRAFT (SYNTHETIC)")
        self.assertEqual(data["schema"], "studio-mvp-01-mock-adapter/1")

    def test_blocked_mock_result_has_manual_fallback_and_hint(self):
        adapter = M.create_default_registry().get("higgsfield")
        result = adapter.simulate(M.MockRequest(operation="storyboard"))
        self.assertFalse(result.allowed)
        self.assertEqual(result.manual_fallback, adapter.spec.manual_fallback)
        self.assertTrue(result.handoff_hint)
        self.assertEqual(result.output, {})


class ManualHandoffTests(unittest.TestCase):
    def test_manual_handoff_valid_payload_passes(self):
        result = C.validate_manual_handoff(make_handoff_payload())
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "OK")
        self.assertEqual(result.errors, ())

    def test_manual_handoff_adapter_creates_valid_for_each_tool(self):
        registry = M.create_default_registry()
        for tool_id in C.list_tool_ids():
            adapter = registry.get(tool_id)
            handoff = adapter.create_manual_handoff(
                "3단계 스토리보드의 샷 목록을 수동으로 정리",
                ["합성 샘플 스토리보드(가상)"],
                ["샷 목록 표(가상)", "수동 검토 메모"],
            )
            payload = handoff.as_contract_dict()
            self.assertEqual(list(payload.keys()), list(C.MANUAL_HANDOFF_REQUIRED_FIELDS))
            self.assertEqual(payload["toolId"], tool_id)
            self.assertEqual(payload["costKrw"], 0)
            self.assertEqual(payload["externalCalls"], 0)
            self.assertIs(payload["approvalRequired"], True)
            self.assertEqual(payload["stopFlag"], "STOP=TRUE")
            self.assertTrue(payload["handoffId"].startswith("HO-"))
            self.assertTrue(payload["approvalId"].startswith("AP-"))
            self.assertGreaterEqual(len(payload["manualSteps"]), 1)
            self.assertEqual(C.validate_manual_handoff(payload).code, "OK", tool_id)

    def test_manual_handoff_auto_ids_increment(self):
        adapter = M.create_default_registry().get("higgsfield")
        first = adapter.create_manual_handoff("샷 목록 정리", ["합성 입력"], ["합성 출력"])
        second = adapter.create_manual_handoff("샷 목록 정리 2", ["합성 입력"], ["합성 출력"])
        self.assertEqual(first.handoff_id, "HO-HIGGSFIELD-001")
        self.assertEqual(first.approval_id, "AP-HIGGSFIELD-001")
        self.assertEqual(second.handoff_id, "HO-HIGGSFIELD-002")
        self.assertEqual(second.approval_id, "AP-HIGGSFIELD-002")
        self.assertEqual(adapter.handoff_count, 2)

    def test_manual_handoff_validation_failure_does_not_increment(self):
        adapter = M.create_default_registry().get("capcut")
        with self.assertRaises(P.PolicyViolation) as ctx:
            adapter.create_manual_handoff("비밀번호를 메모에 적는다", ["합성 입력"], ["합성 출력"])
        self.assertEqual(ctx.exception.code, "FORBIDDEN_CONTENT")
        self.assertEqual(adapter.handoff_count, 0)

    def test_manual_handoff_rejects_non_mapping(self):
        for value in (None, "text", 42, []):
            result = C.validate_manual_handoff(value)
            self.assertFalse(result.ok)
            self.assertEqual(result.code, "INVALID_HANDOFF")
            self.assertTrue(result.errors)

    def test_manual_handoff_missing_field_rejected(self):
        for field_name in C.MANUAL_HANDOFF_REQUIRED_FIELDS:
            payload = make_handoff_payload()
            del payload[field_name]
            result = C.validate_manual_handoff(payload)
            self.assertFalse(result.ok, field_name)
            self.assertEqual(result.code, "INVALID_HANDOFF", field_name)
            self.assertTrue(any(field_name in err for err in result.errors), field_name)

    def test_manual_handoff_nonzero_cost_rejected(self):
        for value in (1, 0.5, True):
            result = C.validate_manual_handoff(make_handoff_payload(costKrw=value))
            self.assertFalse(result.ok, repr(value))
            self.assertEqual(result.code, "INVALID_HANDOFF")
            self.assertTrue(any("costKrw" in err for err in result.errors))

    def test_manual_handoff_nonzero_external_calls_rejected(self):
        result = C.validate_manual_handoff(make_handoff_payload(externalCalls=1))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_HANDOFF")
        self.assertTrue(any("externalCalls" in err for err in result.errors))

    def test_manual_handoff_approval_required_must_be_true(self):
        for value in (False, "true", 1, None):
            result = C.validate_manual_handoff(make_handoff_payload(approvalRequired=value))
            self.assertFalse(result.ok, repr(value))
            self.assertEqual(result.code, "INVALID_HANDOFF")

    def test_manual_handoff_stop_flag_must_be_stop_true(self):
        for value in ("STOP=FALSE", "stop=true", "", None):
            result = C.validate_manual_handoff(make_handoff_payload(stopFlag=value))
            self.assertFalse(result.ok, repr(value))
            self.assertEqual(result.code, "INVALID_HANDOFF")

    def test_manual_handoff_unknown_tool_rejected(self):
        result = C.validate_manual_handoff(make_handoff_payload(toolId="chatgpt"))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_TOOL")

    def test_manual_handoff_empty_steps_rejected(self):
        result = C.validate_manual_handoff(make_handoff_payload(manualSteps=[]))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_HANDOFF")
        result2 = C.validate_manual_handoff(make_handoff_payload(manualSteps=["   "]))
        self.assertFalse(result2.ok)
        self.assertEqual(result2.code, "INVALID_HANDOFF")

    def test_manual_handoff_non_list_inputs_rejected(self):
        for value in ("single string", 42, {"a": 1}):
            result = C.validate_manual_handoff(make_handoff_payload(inputs=value))
            self.assertFalse(result.ok, repr(value))
            self.assertEqual(result.code, "INVALID_HANDOFF")

    def test_manual_handoff_blank_identifiers_rejected(self):
        for field_name in ("handoffId", "approvalId", "purpose", "createdAt", "requestedBy"):
            result = C.validate_manual_handoff(make_handoff_payload(**{field_name: "  "}))
            self.assertFalse(result.ok, field_name)
            self.assertEqual(result.code, "INVALID_HANDOFF", field_name)

    def test_manual_handoff_sensitive_email_rejected(self):
        email_like = "synth" + ".user@" + "domain" + ".test"
        result = C.validate_manual_handoff(make_handoff_payload(purpose="연락처 " + email_like))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "FORBIDDEN_CONTENT")
        self.assertTrue(any("email" in err for err in result.errors))

    def test_manual_handoff_sensitive_phone_like_rejected(self):
        phone_like = "010" + "-" + "1234" + "-" + "5678"
        result = C.validate_manual_handoff(make_handoff_payload(inputs=["연락처 " + phone_like]))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "FORBIDDEN_CONTENT")
        self.assertTrue(any("phone" in err for err in result.errors))

    def test_manual_handoff_secret_kv_rejected(self):
        secret_like = "password" + "=" + "syntheticvalue"
        result = C.validate_manual_handoff(make_handoff_payload(purpose=secret_like))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "FORBIDDEN_CONTENT")
        self.assertTrue(any("secret_kv" in err for err in result.errors))

    def test_manual_handoff_credential_term_rejected(self):
        result = C.validate_manual_handoff(make_handoff_payload(purpose="비밀번호를 메모에 적는다"))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "FORBIDDEN_CONTENT")

    def test_manual_handoff_forbidden_instruction_rejected(self):
        for step in ("PC에 앱을 설치하세요", "사이트에 로그인하십시오", "카드를 결제하세요"):
            result = C.validate_manual_handoff(make_handoff_payload(manualSteps=[step]))
            self.assertFalse(result.ok, step)
            self.assertEqual(result.code, "INVALID_HANDOFF", step)
            self.assertTrue(any("manualSteps" in err for err in result.errors))

    def test_manual_handoff_negated_phrase_allowed(self):
        steps = [
            "설치·로그인 없이 6단계 로컬 HTML 시제품을 만든다.",
            "PC 화면 캡처·조작 없이 수동 인계서와 체크리스트를 작성한다.",
        ]
        result = C.validate_manual_handoff(make_handoff_payload(manualSteps=steps))
        self.assertTrue(result.ok, result.errors)

    def test_manual_handoff_create_requires_purpose(self):
        adapter = M.create_default_registry().get("ffmpeg")
        for value in ("", "   ", None, 42):
            with self.assertRaises(P.PolicyViolation) as ctx:
                adapter.create_manual_handoff(value)
            self.assertEqual(ctx.exception.code, "INVALID_HANDOFF")

    def test_manual_handoff_create_rejects_non_list_inputs(self):
        adapter = M.create_default_registry().get("ffmpeg")
        with self.assertRaises(P.PolicyViolation) as ctx:
            adapter.create_manual_handoff("변환 계획 정리", "not-a-list")
        self.assertEqual(ctx.exception.code, "INVALID_HANDOFF")

    def test_manual_handoff_preserves_synthetic_label_and_zero_fields(self):
        payload = make_handoff_payload()
        result = C.validate_manual_handoff(payload)
        self.assertTrue(result.ok)
        self.assertEqual(C.scan_sensitive_types(payload), [])
        self.assertEqual(payload["stopFlag"], C.STOP_FLAG)
        self.assertEqual(payload["costKrw"], C.ZERO_KRW)
        self.assertEqual(payload["externalCalls"], 0)


class SafetySourceScanTests(unittest.TestCase):
    # CLI(cli.py) 추가로 허용한 무해 표준 라이브러리: argparse·json (네트워크·프로세스·OS 아님).
    ALLOWED_IMPORT_ROOTS = {
        "__future__",
        "argparse",
        "dataclasses",
        "datetime",
        "json",
        "math",
        "re",
        "types",
        "typing",
    }
    FORBIDDEN_MODULE_ROOTS = {
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "ftplib",
        "smtplib",
        "telnetlib",
        "subprocess",
        "ctypes",
        "webbrowser",
        "selenium",
        "playwright",
        "pyautogui",
        "win32gui",
        "win32api",
        "mss",
        "shutil",
        "os",
        "sys",
    }
    FORBIDDEN_NAME_CALLS = {"eval", "exec", "__import__", "compile"}

    def _package_files(self):
        files = sorted(PACKAGE_DIR.glob("*.py"))
        self.assertGreaterEqual(len(files), 4)
        return files

    def test_package_files_import_only_allowed_stdlib(self):
        for path in self._package_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            roots = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        roots.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        roots.add(node.module.split(".")[0])
            self.assertTrue(roots <= self.ALLOWED_IMPORT_ROOTS, f"{path.name}: {sorted(roots)}")
            self.assertFalse(roots & self.FORBIDDEN_MODULE_ROOTS, f"{path.name}: {sorted(roots)}")

    def test_package_files_have_no_dynamic_exec_or_os_calls(self):
        for path in self._package_files():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, self.FORBIDDEN_NAME_CALLS, path.name)
                if isinstance(node.func, ast.Attribute):
                    self.assertNotIn(
                        node.func.attr,
                        {"system", "popen", "Popen", "spawn", "execv", "execve", "urlopen", "create_connection"},
                        path.name,
                    )

    def test_package_files_do_not_reference_forbidden_module_names(self):
        for path in self._package_files():
            text = path.read_text(encoding="utf-8")
            for module_name in ("socket", "requests", "httpx", "aiohttp", "subprocess", "pyautogui", "playwright", "selenium"):
                self.assertNotIn(f"import {module_name}", text, path.name)
                self.assertNotIn(f"from {module_name}", text, path.name)

    def test_package_files_have_no_secret_like_values(self):
        patterns = {
            "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
            "google_api_key": re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
            "github_token": re.compile(r"(?:ghp_|gho_|ghs_|github_pat_)[0-9A-Za-z_]{20,}"),
            "korean_phone": re.compile(r"\b01[016789][\-\s.]?\d{3,4}[\-\s.]?\d{4}\b"),
            "long_opaque_token": re.compile(r"\b[A-Za-z0-9_\-]{40,}\b"),
        }
        targets = list(self._package_files())
        targets.append(Path(__file__))
        if DOC_PATH.exists():
            targets.append(DOC_PATH)
        findings = []
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for name, pattern in patterns.items():
                for match in pattern.finditer(text):
                    token = match.group(0)
                    if name == "long_opaque_token" and "_" in token and token == token.lower():
                        continue
                    findings.append(f"{path.name}: {name}: {token[:16]!r}")
        self.assertEqual(findings, [], "\n".join(findings))

    def test_docs_contract_file_exists_with_boundaries(self):
        self.assertTrue(DOC_PATH.exists(), DOC_PATH)
        text = DOC_PATH.read_text(encoding="utf-8")
        for keyword in (
            "STOP=TRUE",
            "0원",
            "UNCONNECTED",
            "AUTH_REQUIRED",
            "ZERO_COST_BLOCKED",
            "SIMULATED",
            "APPROVAL_REQUIRED",
            "Higgsfield",
            "CapCut",
            "Skydive",
            "FFmpeg",
            "수동 인계",
            "철회",
            "fail-closed",
            "미확인(BLOCKED)",
            "studio-mvp-01-mock-adapter/1",
        ):
            self.assertIn(keyword, text, keyword)

    def test_changelog_mentions_studio_mvp04_mock(self):
        changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertTrue("STUDIO-MVP-04" in changelog)
        self.assertTrue("feat/studio-mvp-04-mock-1221" in changelog)

    def test_no_adapter_exposes_connect_or_execute_method(self):
        registry = M.create_default_registry()
        for adapter in registry.all():
            for name in ("connect", "install", "login", "authenticate", "purchase", "execute", "run", "open_url"):
                self.assertFalse(hasattr(adapter, name), f"{adapter.tool_id}.{name}")


class P3HardeningTests(unittest.TestCase):
    """PKL3-RP-060 교차검증 P3 보강(G-01~G-10) 회귀 테스트."""

    # -- G-01: 정책 파사드 경유 어댑터는 STOP 잠금 강제 -------------------------
    def test_g01_policy_adapter_forces_stop_lock(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-G01", handoffId="HO-G01", toolId="ffmpeg"))
        adapter = policy.adapter("ffmpeg")
        self.assertTrue(adapter.stop_locked)
        t0 = adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        self.assertFalse(t0.ok)
        self.assertEqual(t0.code, "STOP_ACTIVE")
        self.assertEqual(adapter.state, "UNCONNECTED")
        req = M.MockRequest(operation="trim-plan", approval_id="AP-G01", handoff_id="HO-G01")
        result = adapter.simulate(req, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertIn("STOP_ACTIVE", result.blocked_by)
        self.assertIs(result.stop, True)
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(adapter.simulation_count, 0)
        # 파사드 레지스트리의 모든 어댑터가 같은 잠금을 유지한다.
        self.assertTrue(all(a.stop_locked for a in policy.adapters().all()))

    def test_g01_raw_registry_is_slot_contract_harness_only(self):
        # 원시 기본 레지스트리는 슬롯 §4-3의 명시적 stop=false 조합을 재현하는 계약 시험용이다.
        adapter, _ledger, first, second = simulate_ready_adapter("ffmpeg", "AP-G01B", "HO-G01B")
        self.assertTrue(first.ok and second.ok)
        allowed = adapter.simulate(
            M.MockRequest(operation="trim-plan", approval_id="AP-G01B", handoff_id="HO-G01B"),
            context={"stop": False},
        )
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.code, "SIMULATED_OK")
        # stop 생략·비boolean은 여전히 STOP_ACTIVE(fail-closed).
        blocked = adapter.simulate(
            M.MockRequest(operation="trim-plan", approval_id="AP-G01B", handoff_id="HO-G01B")
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.code, "STOP_ACTIVE")

    # -- G-02: STOP_LOCKED 인스턴스 대입 불가 ----------------------------------
    def test_g02_stop_locked_cannot_be_shadowed(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-G02", handoffId="HO-G02", toolId="higgsfield"))
        self.assertIs(P.StudioMvp04Policy.STOP_LOCKED, True)
        with self.assertRaises(AttributeError):
            policy.STOP_LOCKED = False  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            policy.stop = False  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            policy.stop_flag = "STOP=FALSE"  # type: ignore[misc]
        result = policy.evaluate("higgsfield", "SIMULATED", approval_id="AP-G02", handoff_id="HO-G02")
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "STOP_ACTIVE")
        self.assertIs(policy.stop, True)
        # 클래스 속성을 강제로 바꿔도 evaluate/transition은 리터럴 True로 잠겨 있다.
        original = P.StudioMvp04Policy.STOP_LOCKED
        try:
            P.StudioMvp04Policy.STOP_LOCKED = False
            forced = policy.evaluate("higgsfield", "SIMULATED", approval_id="AP-G02", handoff_id="HO-G02")
            self.assertEqual(forced.code, "STOP_ACTIVE")
            self.assertIs(policy.stop, True)
            self.assertIs(policy.snapshot()["stop"], True)
        finally:
            P.StudioMvp04Policy.STOP_LOCKED = original

    # -- G-03: 승인 사용 시 handoffId 필수 -------------------------------------
    def test_g03_approval_requires_handoff_binding(self):
        adapter, ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-G03", "HO-G03")
        ap, ho = "AP-G03", "HO-G03"
        no_handoff = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id=ap), context={"stop": False}
        )
        self.assertFalse(no_handoff.allowed)
        self.assertEqual(no_handoff.code, "APPROVAL_REQUIRED")
        wrong_handoff = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id=ap, handoff_id="HO-OTHER"),
            context={"stop": False},
        )
        self.assertFalse(wrong_handoff.allowed)
        self.assertEqual(wrong_handoff.code, "APPROVAL_REQUIRED")
        self.assertEqual(adapter.simulation_count, 0)
        # evaluate_with_approval도 인계 미지정이면 승인으로 보지 않는다.
        pure = P.evaluate_with_approval(
            "higgsfield", "SIMULATED", ledger=ledger, approval_id=ap, stop=False
        )
        self.assertFalse(pure.allowed)
        self.assertEqual(pure.code, "APPROVAL_REQUIRED")
        # 원장 단독 effective(handoff_id 생략)는 하위 호환을 유지한다.
        self.assertIs(ledger.effective(ap, tool_id="higgsfield"), True)

    # -- G-04: 승인은 작업 1개에 바인딩 ----------------------------------------
    def test_g04_unbound_approval_binds_to_first_operation(self):
        adapter, ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-G04", "HO-G04")
        ap, ho = "AP-G04", "HO-G04"
        first = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id=ap, handoff_id=ho),
            context={"stop": False},
        )
        self.assertTrue(first.allowed)
        self.assertEqual(ledger.get(ap).operation, "storyboard")
        reused = adapter.simulate(
            M.MockRequest(operation="shot-list", approval_id=ap, handoff_id=ho),
            context={"stop": False},
        )
        self.assertFalse(reused.allowed)
        self.assertEqual(reused.code, "APPROVAL_REQUIRED")
        again = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id=ap, handoff_id=ho),
            context={"stop": False},
        )
        self.assertTrue(again.allowed)
        self.assertEqual(adapter.simulation_count, 2)

    def test_g04_explicit_operation_scope_at_registration(self):
        ledger = P.ApprovalLedger()
        record = ledger.register(
            make_approval(
                approvalId="AP-G04B", handoffId="HO-G04B", toolId="higgsfield", operation="storyboard"
            )
        )
        self.assertEqual(record.operation, "storyboard")
        self.assertEqual(record.as_contract_dict()["operation"], "storyboard")
        adapter = M.create_default_registry(ledger).get("higgsfield")
        adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        adapter.transition(
            C.SIMULATED, context={"stop": False}, approval_id="AP-G04B", handoff_id="HO-G04B"
        )
        allowed = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id="AP-G04B", handoff_id="HO-G04B"),
            context={"stop": False},
        )
        denied = adapter.simulate(
            M.MockRequest(operation="mock-generation-plan", approval_id="AP-G04B", handoff_id="HO-G04B"),
            context={"stop": False},
        )
        self.assertTrue(allowed.allowed)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.code, "APPROVAL_REQUIRED")

    def test_g04_register_rejects_non_mock_operation(self):
        for operation in ("connect", "generate-paid", "delete-file"):
            with self.assertRaises(P.PolicyViolation) as ctx:
                P.ApprovalLedger().register(make_approval(operation=operation))
            self.assertEqual(ctx.exception.code, "INVALID_APPROVAL", operation)

    # -- G-05: 하위 비용 필드 차단 ---------------------------------------------
    def test_g05_sub_cost_fields_are_blocked(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-G05", "HO-G05")
        ap, ho = "AP-G05", "HO-G05"
        cases = (
            {"lineItems": [{"label": "유료 생성", "costKrw": 10000}]},
            {"subCosts": {"credits": 500}},
            {"items": [{"fee": 1}]},
            {"fees": [{"amount": "10"}]},
            {"meta": {"costKrw": 1}},
        )
        for extra in cases:
            request = {
                "operation": "storyboard",
                "approvalId": ap,
                "handoffId": ho,
                "costKrw": 0,
                "budgetLimitKrw": 0,
            }
            request.update(extra)
            result = adapter.simulate(request, context={"stop": False})
            self.assertFalse(result.allowed, repr(extra))
            self.assertEqual(result.code, "ZERO_COST_BLOCKED", repr(extra))
            self.assertEqual(result.external_calls, 0)
        self.assertEqual(adapter.simulation_count, 0)
        # 빈 비용 내역 목록은 차단하지 않는다.
        empty = {
            "operation": "storyboard",
            "approvalId": ap,
            "handoffId": ho,
            "lineItems": [],
            "fees": {},
        }
        allowed = adapter.simulate(empty, context={"stop": False})
        self.assertTrue(allowed.allowed, allowed.code)
        self.assertEqual(adapter.simulation_count, 1)

    # -- G-06: evaluate_with_approval·어댑터 evaluate/gate/transition 0원 clamp --
    def test_g06_zero_cost_clamp_on_evaluate_paths(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-G06", handoffId="HO-G06", toolId="ffmpeg"))
        pure = P.evaluate_with_approval(
            "ffmpeg",
            "SIMULATED",
            ledger=ledger,
            approval_id="AP-G06",
            handoff_id="HO-G06",
            stop=False,
            cost_krw=500,
            budget_limit_krw=1000,
        )
        self.assertFalse(pure.allowed)
        self.assertEqual(pure.code, "ZERO_COST_BLOCKED")
        self.assertEqual(pure.budget_limit_krw, 0)
        adapter, _ledger, _first, _second = simulate_ready_adapter("ffmpeg", "AP-G06B", "HO-G06B")
        ap, ho = "AP-G06B", "HO-G06B"
        ctx = {"stop": False, "costKrw": 500, "budgetLimitKrw": 1000}
        ev = adapter.evaluate("SIMULATED", context=ctx, approval_id=ap, handoff_id=ho)
        gate = adapter.gate(context=ctx, approval_id=ap, handoff_id=ho)
        self.assertFalse(ev.allowed)
        self.assertEqual(ev.code, "ZERO_COST_BLOCKED")
        self.assertFalse(gate.allowed)
        self.assertEqual(gate.code, "ZERO_COST_BLOCKED")
        fresh = M.create_default_registry(ledger).get("ffmpeg")
        fresh.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        tr = fresh.transition(
            C.SIMULATED, context=ctx, approval_id="AP-G06", handoff_id="HO-G06"
        )
        self.assertFalse(tr.ok)
        self.assertEqual(tr.code, "ZERO_COST_BLOCKED")
        # 순수 evaluate_gate는 슬롯 규칙 그대로(JS 정합 1,232건) 비용 비교를 유지한다.
        slot = P.evaluate_gate(
            "ffmpeg", "SIMULATED", {"stop": False, "approved": True, "costKrw": 500, "budgetLimitKrw": 1000}
        )
        self.assertTrue(slot.allowed)
        self.assertEqual(slot.code, "SIMULATED_OK")

    # -- G-07: 국제전화·유니코드 구분자 전화번호 차단 --------------------------
    def test_g07_international_and_unicode_phone_detected(self):
        dash = chr(0x2011)
        hyphen = chr(0x2010)
        nbsp = chr(0x00A0)
        samples = (
            "+82 " + "10" + "-" + "0000" + "-" + "0000",
            "+82" + "-" + "10" + "-" + "0000" + "-" + "0000",
            "+82 " + "10 " + "0000 " + "0000",
            "010" + dash + "0000" + dash + "0000",
            "010" + nbsp + "0000" + nbsp + "0000",
            "010" + hyphen + "0000" + hyphen + "0000",
            "010\u2013" + "0000" + "\u2013" + "0000",
            chr(0xFF0B) + chr(0xFF18) + chr(0xFF12) + " " + chr(0xFF11) + chr(0xFF10) + "-" + "0000" + "-" + "0000",
        )
        for sample in samples:
            result = C.validate_manual_handoff(make_handoff_payload(purpose="연락처 " + sample))
            self.assertFalse(result.ok, repr(sample))
            self.assertEqual(result.code, "FORBIDDEN_CONTENT", repr(sample))
            self.assertTrue(any("phone" in e for e in result.errors), repr(sample))

    # -- G-08: 금지 지시 문구 확장 ---------------------------------------------
    def test_g08_imperative_variants_blocked(self):
        samples = (
            "CapCut을 설치해 주세요",
            "CapCut을 설치해주세요",
            "로그인 후 진행하세요",
            "설치가 필요합니다",
            "결제해야 합니다",
            "화면을 클릭하세요",
            "프로그램을 실행하세요",
            "계정을 연결해 주세요",
            "플러그인 구매가 필요합니다",
        )
        for step in samples:
            result = C.validate_manual_handoff(make_handoff_payload(manualSteps=[step]))
            self.assertFalse(result.ok, step)
            self.assertEqual(result.code, "INVALID_HANDOFF", step)
            self.assertTrue(any("금지된 지시" in e for e in result.errors), step)
        # 부정형/선언형은 계속 허용한다.
        allowed = C.validate_manual_handoff(
            make_handoff_payload(
                manualSteps=[
                    "설치·로그인 없이 6단계 로컬 HTML 시제품을 만든다.",
                    "PC 화면 캡처·조작 없이 수동 인계서와 체크리스트를 작성한다.",
                ]
            )
        )
        self.assertTrue(allowed.ok, allowed.errors)

    # -- G-09: 한글에 붙은 32자+ 영숫자 토큰 ------------------------------------
    def test_g09_korean_adjacent_long_token_detected(self):
        samples = (
            "토큰" + ("A" * 40),
            "키" + ("B" * 40),
            "코드" + ("a1b2" * 10),
        )
        for sample in samples:
            result = C.validate_manual_handoff(make_handoff_payload(purpose=sample))
            self.assertFalse(result.ok, sample[:8])
            self.assertEqual(result.code, "FORBIDDEN_CONTENT", sample[:8])
            self.assertTrue(any("long_token" in e for e in result.errors), sample[:8])

    # -- G-10: 여분 필드 거부·깊이 초과 fail-closed ----------------------------
    def test_g10_extra_field_and_deep_nesting_rejected(self):
        payload = make_handoff_payload()
        payload["extra"] = "anything"
        result = C.validate_manual_handoff(payload)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_HANDOFF")
        self.assertTrue(any("extra" in e for e in result.errors))

        deep = make_handoff_payload()
        node: dict = {}
        cursor = node
        for _ in range(40):
            nxt: dict = {}
            cursor["n"] = nxt
            cursor = nxt
        cursor["secret"] = "synth" + ".user@" + "domain" + ".test"
        deep["extra"] = node
        result_deep = C.validate_manual_handoff(deep)
        self.assertFalse(result_deep.ok)
        self.assertEqual(result_deep.code, "INVALID_HANDOFF")

        nested_in_list = make_handoff_payload()
        leaf: object = "leaf"
        for _ in range(40):
            leaf = {"n": leaf}
        nested_in_list["inputs"] = [leaf]
        self.assertFalse(C.validate_manual_handoff(nested_in_list).ok)

    # -- N-01: 40자 git SHA 과차단은 의도적으로 유지 ----------------------------
    def test_n01_git_sha_overblocking_is_kept(self):
        sha_like = "0bddb7a9" + "f55e4425" + "c2518962" + "1ac659d1" + "3d9bf833"
        result = C.validate_manual_handoff(make_handoff_payload(purpose="커밋 " + sha_like + " 참조"))
        # 40자 hex 예외를 두면 H-15의 40자 hex 모양 토큰(a1b2*10)까지 통과하므로 유지한다.
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "FORBIDDEN_CONTENT")


class P3FollowupTests(unittest.TestCase):
    """PKL3-RP-061 잔여 P3 3건(G-01R·G-04R·G-05R) + 참고 N-04 보강 회귀 테스트."""

    # -- G-01R: 파사드 어댑터 stop_locked 읽기 전용·대입 차단 -------------------
    def test_g01r_adapter_stop_locked_is_readonly(self):
        policy = P.StudioMvp04Policy()
        policy.approve(make_approval(approvalId="AP-G01R", handoffId="HO-G01R", toolId="ffmpeg"))
        adapter = policy.adapter("ffmpeg")
        self.assertIs(adapter.stop_locked, True)
        with self.assertRaises(AttributeError):
            adapter.stop_locked = False  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            adapter._stop_locked = False  # type: ignore[attr-defined]
        self.assertIs(adapter.stop_locked, True)
        for item in policy.adapters().all():
            with self.assertRaises(AttributeError):
                item.stop_locked = False  # type: ignore[misc]
            self.assertIs(item.stop_locked, True)
        registry = policy.adapters()
        with self.assertRaises(AttributeError):
            registry.stop_locked = False  # type: ignore[misc]
        self.assertIs(registry.stop_locked, True)
        # 대입 시도 뒤에도 전이·모의 실행은 STOP_ACTIVE로 막히고 호출·시뮬레이션 0이다.
        blocked_t = adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        self.assertFalse(blocked_t.ok)
        self.assertEqual(blocked_t.code, "STOP_ACTIVE")
        blocked_r = adapter.simulate(
            M.MockRequest(operation="trim-plan", approval_id="AP-G01R", handoff_id="HO-G01R"),
            context={"stop": False},
        )
        self.assertFalse(blocked_r.allowed)
        self.assertIn("STOP_ACTIVE", blocked_r.blocked_by)
        self.assertEqual(adapter.simulation_count, 0)
        # 원시 레지스트리(슬롯 계약 시험 하네스)는 stop_locked=False 로 유지된다.
        raw = M.create_default_registry()
        self.assertIs(raw.stop_locked, False)
        self.assertTrue(all(item.stop_locked is False for item in raw.all()))

    # -- G-04R: evaluate_with_approval operation 생략 시 바인딩 검사 ------------
    def test_g04r_evaluate_with_approval_omitted_operation_fails_closed(self):
        ledger = P.ApprovalLedger()
        ledger.register(make_approval(approvalId="AP-G04R", handoffId="HO-G04R", toolId="higgsfield"))
        adapter = M.create_default_registry(ledger).get("higgsfield")
        adapter.transition(C.APPROVAL_REQUIRED, context={"stop": False})
        adapter.transition(
            C.SIMULATED, context={"stop": False}, approval_id="AP-G04R", handoff_id="HO-G04R"
        )
        first = adapter.simulate(
            M.MockRequest(operation="storyboard", approval_id="AP-G04R", handoff_id="HO-G04R"),
            context={"stop": False},
        )
        self.assertTrue(first.allowed)
        self.assertEqual(ledger.get("AP-G04R").operation, "storyboard")
        omitted = P.evaluate_with_approval(
            "higgsfield",
            C.SIMULATED,
            ledger=ledger,
            approval_id="AP-G04R",
            handoff_id="HO-G04R",
            stop=False,
        )
        self.assertFalse(omitted.allowed)
        self.assertEqual(omitted.code, "APPROVAL_REQUIRED")
        other = P.evaluate_with_approval(
            "higgsfield",
            C.SIMULATED,
            ledger=ledger,
            approval_id="AP-G04R",
            handoff_id="HO-G04R",
            stop=False,
            operation="shot-list",
        )
        self.assertFalse(other.allowed)
        self.assertEqual(other.code, "APPROVAL_REQUIRED")
        same = P.evaluate_with_approval(
            "higgsfield",
            C.SIMULATED,
            ledger=ledger,
            approval_id="AP-G04R",
            handoff_id="HO-G04R",
            stop=False,
            operation="storyboard",
        )
        self.assertTrue(same.allowed)
        self.assertEqual(same.code, "SIMULATED_OK")
        # 작업 미지정(바인딩 전) 승인은 operation 생략 판정을 계속 허용한다(기존 계약).
        unbound_ledger = P.ApprovalLedger()
        unbound_ledger.register(
            make_approval(approvalId="AP-G04R-U", handoffId="HO-G04R-U", toolId="higgsfield")
        )
        unbound = P.evaluate_with_approval(
            "higgsfield",
            C.SIMULATED,
            ledger=unbound_ledger,
            approval_id="AP-G04R-U",
            handoff_id="HO-G04R-U",
            stop=False,
        )
        self.assertTrue(unbound.allowed)
        self.assertEqual(unbound.code, "SIMULATED_OK")
        # 원장 단독 effective(id, tool_id=...) 의 operation 생략은 하위 호환 유지.
        self.assertIs(ledger.effective("AP-G04R", tool_id="higgsfield"), True)

    # -- G-05R: 깊이 16 초과 중첩 하위 비용 필드 fail-closed ---------------------
    def test_g05r_deep_nested_sub_cost_fields_fail_closed(self):
        adapter, _ledger, _first, _second = simulate_ready_adapter("higgsfield", "AP-G05R", "HO-G05R")
        ap, ho = "AP-G05R", "HO-G05R"
        deep = {"lineItems": [{"costKrw": 1}]}
        for _ in range(17):
            deep = {"n": deep}
        detected = M.detect_sub_cost_fields(deep)
        self.assertTrue(detected and any("depth>16" in item for item in detected), detected)
        request = {
            "operation": "storyboard",
            "approvalId": ap,
            "handoffId": ho,
            "costKrw": 0,
            "budgetLimitKrw": 0,
        }
        request.update(deep)
        result = adapter.simulate(request, context={"stop": False})
        self.assertFalse(result.allowed)
        self.assertEqual(result.code, "ZERO_COST_BLOCKED")
        self.assertEqual(result.external_calls, 0)
        self.assertEqual(adapter.simulation_count, 0)
        # 깊이 한도 안의 정상 요청은 계속 허용한다.
        shallow = {
            "operation": "storyboard",
            "approvalId": ap,
            "handoffId": ho,
            "costKrw": 0,
            "budgetLimitKrw": 0,
        }
        allowed = adapter.simulate(shallow, context={"stop": False})
        self.assertTrue(allowed.allowed, allowed.code)
        self.assertEqual(allowed.code, "SIMULATED_OK")
        self.assertEqual(adapter.simulation_count, 1)

    # -- N-04: 부정형 '진행합니다' 예외(과차단 해소, H-14 우회 방지) -------------
    def test_n04_negated_progress_allowed_but_imperatives_stay_blocked(self):
        allowed_steps = (
            "로그인 없이 진행합니다",
            "설치 없이 바로 진행합니다",
            "결제 없이 그대로 진행합니다",
            "계정 연결 없이 진행합니다",
            "PC 조작 없이 진행합니다",
            "로그인 안 하고 바로 진행합니다",
        )
        for step in allowed_steps:
            result = C.validate_manual_handoff(make_handoff_payload(manualSteps=[step]))
            self.assertTrue(result.ok, f"{step}: {result.errors}")
            self.assertEqual(result.code, "OK", step)
        blocked_steps = (
            "로그인 후 진행하세요",
            "로그인 없이 설치하세요",
            "로그인 없이 결제합니다",
            "설치 없이 실행하세요",
            "PC 조작 없이 캡처하세요",
            "로그인 없이 결제 진행합니다",
            "설치 없이 다운로드합니다",
            "로그인하고 바로 진행하세요",
        )
        for step in blocked_steps:
            result = C.validate_manual_handoff(make_handoff_payload(manualSteps=[step]))
            self.assertFalse(result.ok, step)
            self.assertEqual(result.code, "INVALID_HANDOFF", step)
            self.assertTrue(any("금지된 지시" in e for e in result.errors), step)


if __name__ == "__main__":
    unittest.main()
