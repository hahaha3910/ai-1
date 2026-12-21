"""STUDIO-MVP-04 오프라인 진단·모의 실행 CLI — 외부 호출 0 · STOP=TRUE 고정.

실행 예::

    python3 -m lab.studio_mvp04.cli --matrix
    python3 -m lab.studio_mvp04.cli --matrix --format text
    python3 -m lab.studio_mvp04.cli --simulate --tool ffmpeg --op trim-plan
    python3 -m lab.studio_mvp04.cli --handoff --tool higgsfield --op storyboard
    python3 -m lab.studio_mvp04.cli --verify-contract
    python3 -m lab.studio_mvp04.cli --slot-sync [--js <studio_integrations.js 경로>]

경계(불변):
* ``NETWORK_ENABLED = False``, ``REAL_PC_CONTROL = False`` — 외부 연결/호출·실PC 조작 0.
* 모든 판정은 ``STOP=TRUE`` · 0원 · 미승인 컨텍스트로만 실행한다(CLI 플래그로 해제 불가).
  ``--simulate`` 의 ``ok=true`` 는 "입력 오류 없이 계약 판정을 마쳤다"는 뜻이며
  실행 허용(``allowed``)은 항상 ``false`` 다.
* ``--handoff`` 는 13필드 수동 인계 초안을 만들고 ``validate_manual_handoff`` 로 검증한다.
* 잘못된 입력은 traceback 없이 fail-closed JSON 오류로 끝난다.

종료 코드: ``0`` 정상 평가(차단 판정 포함) · ``1`` 자체 점검 실패 · ``2`` 사용법/입력 오류.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Mapping, Sequence

from . import contracts as C
from . import mock_adapters as M
from . import policy as P
from . import slot_sync as S

CLI_SCHEMA = "studio-mvp-04-cli/1"
CLI_VERSION = "0.7.11"
NETWORK_ENABLED = False
REAL_PC_CONTROL = False

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

COMMANDS: tuple[str, ...] = (
    "--matrix",
    "--simulate",
    "--handoff",
    "--verify-contract",
    "--slot-sync",
)

HANDOFF_INPUT_NOTE = "합성(가상) 입력 메모 — 실제 개인정보·계정 정보 없음"
HANDOFF_OUTPUT_NOTE = "수동 검토 메모(가상)"
STOP_CONTEXT: Mapping[str, Any] = {"stop": True, "approved": False, "costKrw": 0, "budgetLimitKrw": 0}

_EXPECTED_STATES: tuple[str, ...] = (
    "UNCONNECTED",
    "AUTH_REQUIRED",
    "ZERO_COST_BLOCKED",
    "SIMULATED",
    "APPROVAL_REQUIRED",
)
_EXPECTED_TOOLS: tuple[str, ...] = ("higgsfield", "capcut", "skydive", "ffmpeg")
_EXPECTED_HANDOFF_FIELDS: tuple[str, ...] = (
    "handoffId",
    "toolId",
    "createdAt",
    "requestedBy",
    "purpose",
    "inputs",
    "expectedOutputs",
    "manualSteps",
    "costKrw",
    "externalCalls",
    "approvalRequired",
    "approvalId",
    "stopFlag",
)
_FORBIDDEN_POLICY_METHODS: tuple[str, ...] = (
    "unlock",
    "set_stop",
    "enable_network",
    "clear_stop",
    "resume",
    "approve_all",
)


class CliUsageError(ValueError):
    """CLI 사용법·입력 오류. ``code`` 로 기계 판독한다(fail-closed)."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code

    def as_dict(self) -> dict[str, str]:
        return {"ok": False, "code": self.code, "message": self.message}


# ---------------------------------------------------------------------------
# 인자 파서 (오류는 SystemExit 대신 CliUsageError로 바꿔 fail-closed JSON 출력)
# ---------------------------------------------------------------------------


class _CliParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise CliUsageError("INVALID_ARGS", message)


def build_parser() -> argparse.ArgumentParser:
    parser = _CliParser(
        prog="python3 -m lab.studio_mvp04.cli",
        description="STUDIO-MVP-04 오프라인 진단·모의 실행 CLI (STOP=TRUE · 0원 · 외부 호출 0)",
        add_help=True,
        allow_abbrev=False,
    )
    parser.add_argument("--matrix", action="store_true", help="4종 도구 공식 지원표·상태 요약 출력")
    parser.add_argument("--simulate", action="store_true", help="STOP=TRUE 모의 실행(항상 차단 결과 JSON)")
    parser.add_argument("--handoff", action="store_true", help="수동 인계 초안(13필드) 생성·계약 검증")
    parser.add_argument("--verify-contract", action="store_true", help="내부 계약·전이·STOP=TRUE 잠금 자체 점검")
    parser.add_argument("--slot-sync", action="store_true", help="studio-mvp-01 슬롯 계약 정합 대조")
    parser.add_argument("--tool", default=None, help="도구 id 또는 이름(higgsfield|capcut|skydive|ffmpeg)")
    parser.add_argument("--op", default=None, help="작업 이름(예: storyboard, trim-plan)")
    parser.add_argument("--purpose", default=None, help="수동 인계서 purpose 문구(선택)")
    parser.add_argument("--requested-by", default="pickle-1", help="요청 주체 표시(선택)")
    parser.add_argument("--handoff-id", default=None, help="수동 인계서 handoffId 지정(선택)")
    parser.add_argument("--approval-id", default=None, help="수동 인계서 approvalId 지정(선택)")
    parser.add_argument(
        "--format",
        default="json",
        choices=("json", "text"),
        help="출력 형식(--matrix·--slot-sync 에서 사용)",
    )
    parser.add_argument("--js", default=None, help="slot-sync 대조용 studio_integrations.js 경로(선택)")
    return parser


def _error_payload(code: str, message: str) -> dict[str, Any]:
    return {
        "schema": CLI_SCHEMA,
        "ok": False,
        "code": code,
        "message": message,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costKrw": 0,
        "budgetLimitKrw": 0,
        "externalCalls": 0,
        "approvalRequired": True,
        "syntheticOnly": True,
        "operational": False,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControl": REAL_PC_CONTROL,
    }


def _resolve_tool(tool_arg: Any) -> C.ToolSpec:
    tool = C.get_tool(tool_arg)
    if tool is None:
        raise CliUsageError(
            "UNKNOWN_TOOL",
            f"등록되지 않은 도구입니다: {tool_arg!r} (가능: {', '.join(C.list_tool_ids())})",
        )
    return tool


# ---------------------------------------------------------------------------
# --matrix
# ---------------------------------------------------------------------------


def build_matrix_report() -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
    for tool in C.TOOLS:
        tools.append(
            {
                "id": tool.tool_id,
                "name": tool.name,
                "category": tool.category,
                "purpose": tool.purpose,
                "initialState": tool.initial_state,
                "manualFallback": tool.manual_fallback,
                "supportStatus": tool.support_status,
                "supportSummary": tool.support_summary,
                "costPlanSummary": tool.cost_plan_summary,
                "zeroCostDecision": tool.zero_cost_decision,
                "expectedBlockedBy": list(tool.expected_blocked_by),
                "mockOperations": list(tool.mock_operations),
                "forbiddenOperations": list(tool.forbidden_operations),
                "unconfirmed": list(tool.unconfirmed),
                "sources": list(tool.sources),
                "supportRow": tool.support_row(),
            }
        )
    return {
        "schema": CLI_SCHEMA,
        "command": "matrix",
        "ok": True,
        "cliVersion": CLI_VERSION,
        "slotContractVersion": C.SLOT_CONTRACT_VERSION,
        "contractVersion": C.CONTRACT_VERSION,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costLimitKrw": 0,
        "budgetLimitKrw": 0,
        "externalCalls": 0,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControl": REAL_PC_CONTROL,
        "syntheticOnly": True,
        "operational": False,
        "draftLabel": C.DRAFT_LABEL,
        "toolCount": len(tools),
        "tools": tools,
        "supportMatrix": C.support_matrix(),
        "stateOrder": list(C.STATE_ORDER),
        "stateSummary": {
            code: {
                "label": spec.label,
                "blocked": spec.blocked,
                "requiresAuth": spec.requires_auth,
                "description": spec.description,
            }
            for code, spec in C.STATES.items()
        },
        "invariants": dict(C.INVARIANTS),
    }


def render_matrix_text(report: Mapping[str, Any]) -> str:
    lines = [
        f"STUDIO-MVP-04 MOCK 지원표 — {report.get('stopFlag')} · cost={report.get('costLimitKrw')} KRW · "
        f"externalCalls={report.get('externalCalls')} · operational=false",
        f"slot={report.get('slotContractVersion')} contract={report.get('contractVersion')} "
        f"tools={report.get('toolCount')} label={report.get('draftLabel')}",
        "",
    ]
    for tool in report.get("tools", []):
        lines.append(f"[{tool['id']}] {tool['name']} — {tool['category']}")
        lines.append(
            f"  initialState: {tool['initialState']} / officialStatus: {tool['supportStatus']} / "
            f"zeroCostDecision: {tool['zeroCostDecision']}"
        )
        lines.append(f"  mockOperations: {', '.join(tool['mockOperations'])}")
        lines.append(f"  forbiddenOperations: {', '.join(tool['forbiddenOperations'])}")
        lines.append(f"  manualFallback: {tool['manualFallback']}")
        lines.append("")
    lines.append("상태 요약:")
    state_summary = report.get("stateSummary", {})
    for code in report.get("stateOrder", []):
        spec = state_summary.get(code, {})
        lines.append(
            f"  {code}: {spec.get('label')} (blocked={spec.get('blocked')}, "
            f"requiresAuth={spec.get('requiresAuth')})"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# --simulate
# ---------------------------------------------------------------------------


def run_simulate(
    tool_id: Any,
    operation: Any,
    *,
    purpose: str = "",
    requested_by: str = "pickle-1",
) -> dict[str, Any]:
    """STOP=TRUE · 0원 · 미승인 컨텍스트로 MOCK 실행을 평가한다(허용은 항상 false)."""
    tool = _resolve_tool(tool_id)
    if not isinstance(operation, str):
        raise CliUsageError("INVALID_ARGS", "operation은 문자열이어야 합니다.")
    registry = M.create_default_registry()
    adapter = registry.get(tool.tool_id)
    safe_purpose = purpose if isinstance(purpose, str) else ""
    safe_requester = (
        requested_by.strip()
        if isinstance(requested_by, str) and requested_by.strip()
        else "pickle-1"
    )
    request = M.MockRequest(
        operation=operation,
        purpose=safe_purpose,
        requested_by=safe_requester,
        cost_krw=0,
        budget_limit_krw=0,
    )
    result = adapter.simulate(request, context=dict(STOP_CONTEXT))
    return {
        "schema": CLI_SCHEMA,
        "command": "simulate",
        "ok": True,
        "cliVersion": CLI_VERSION,
        "toolId": result.tool_id,
        "toolName": result.tool_name,
        "operation": result.operation,
        "purpose": safe_purpose,
        "code": result.code,
        "allowed": result.allowed,
        "simulated": result.simulated,
        "blockedBy": list(result.blocked_by),
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "stopActive": result.has_blocker(P.STOP_ACTIVE),
        "approved": result.approved,
        "costKrw": result.cost_krw,
        "budgetLimitKrw": result.budget_limit_krw,
        "externalCalls": result.external_calls,
        "networkCalls": result.network_calls,
        "localExecCalls": result.local_exec_calls,
        "installCode": result.install_code,
        "paidCreditsUsed": result.paid_credits_used,
        "realPcControl": result.real_pc_control,
        "syntheticOnly": result.synthetic_only,
        "operational": False,
        "draftLabel": result.draft_label,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControlEnabled": REAL_PC_CONTROL,
        "manualFallback": result.manual_fallback,
        "reason": result.reason,
        "handoffHint": result.handoff_hint,
        "result": result.as_contract_dict(),
    }


# ---------------------------------------------------------------------------
# --handoff
# ---------------------------------------------------------------------------


def run_handoff(
    tool_id: Any,
    operation: Any,
    *,
    purpose: str | None = None,
    requested_by: str = "pickle-1",
    handoff_id: str | None = None,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """13필드 수동 인계 초안을 만들고 ``validate_manual_handoff`` 로 검증한다."""
    tool = _resolve_tool(tool_id)
    op = M.normalize_operation(operation)
    if not op:
        raise CliUsageError("INVALID_ARGS", "수동 인계에 필요한 작업(--op)이 비어 있습니다.")
    forbidden = C.FORBIDDEN_OPERATIONS_COMMON + tool.forbidden_operations
    if op in forbidden:
        raise CliUsageError(
            "FORBIDDEN_OPERATION",
            f"금지된 작업은 수동 인계서로 만들지 않습니다: {op}",
        )
    registry = M.create_default_registry()
    adapter = registry.get(tool.tool_id)
    chosen_purpose = (
        purpose.strip()
        if isinstance(purpose, str) and purpose.strip()
        else f"{tool.name} '{op}' 작업 수동 대체 인계 초안(합성)"
    )
    inputs = (HANDOFF_INPUT_NOTE, f"합성 요청 메모: {tool.name} / {op}")
    outputs = (
        f"{tool.name} 수동 대체 산출물 초안({C.DRAFT_LABEL})",
        HANDOFF_OUTPUT_NOTE,
    )
    safe_requester = (
        requested_by.strip()
        if isinstance(requested_by, str) and requested_by.strip()
        else "pickle-1"
    )
    try:
        handoff = adapter.create_manual_handoff(
            chosen_purpose,
            inputs,
            outputs,
            handoff_id=handoff_id,
            approval_id=approval_id,
            requested_by=safe_requester,
        )
    except P.PolicyViolation as exc:
        raise CliUsageError(exc.code, exc.message) from exc
    payload = handoff.as_contract_dict()
    validation = C.validate_manual_handoff(payload)
    missing = [name for name in C.MANUAL_HANDOFF_REQUIRED_FIELDS if name not in payload]
    ok = bool(validation.ok and not missing)
    return {
        "schema": CLI_SCHEMA,
        "command": "handoff",
        "ok": ok,
        "cliVersion": CLI_VERSION,
        "toolId": tool.tool_id,
        "operation": op,
        "code": validation.code,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costKrw": 0,
        "externalCalls": 0,
        "approvalRequired": True,
        "syntheticOnly": True,
        "operational": False,
        "draftLabel": C.DRAFT_LABEL,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControl": REAL_PC_CONTROL,
        "requiredFields": list(C.MANUAL_HANDOFF_REQUIRED_FIELDS),
        "missingFields": missing,
        "validation": validation.as_dict(),
        "handoff": payload,
    }


# ---------------------------------------------------------------------------
# --verify-contract
# ---------------------------------------------------------------------------


def verify_contract() -> dict[str, Any]:
    """내부 계약·전이 불변식·STOP=TRUE 잠금 자체 점검."""
    checks: list[dict[str, Any]] = []

    def add_check(check_id: str, ok: bool, detail: str = "") -> bool:
        passed = bool(ok)
        entry: dict[str, Any] = {"id": check_id, "ok": passed}
        if detail:
            entry["detail"] = detail
        checks.append(entry)
        return passed

    add_check("schema.adapter", C.ADAPTER_SCHEMA == "studio-mvp-01-mock-adapter/1", C.ADAPTER_SCHEMA)
    add_check("schema.contract", C.CONTRACT_SCHEMA == "studio-mvp-04-mock/1", C.CONTRACT_SCHEMA)
    add_check("stop.flag", C.STOP_FLAG == "STOP=TRUE", C.STOP_FLAG)
    add_check(
        "states.order",
        C.STATE_ORDER == _EXPECTED_STATES and tuple(C.STATES.keys()) == _EXPECTED_STATES,
        f"states={len(C.STATES)}",
    )
    states_ok = (
        all(spec.code == code for code, spec in C.STATES.items())
        and C.STATE_LABELS != {}
        and all(C.STATE_LABELS.get(code) == spec.label for code, spec in C.STATES.items())
        and all((spec.blocked is False) == (code == C.SIMULATED) for code, spec in C.STATES.items())
        and all((spec.requires_auth is True) == (code == C.AUTH_REQUIRED) for code, spec in C.STATES.items())
        and all(len(spec.description) > 5 for spec in C.STATES.values())
    )
    add_check("states.specs", states_ok)
    transitions_ok = set(C.TRANSITIONS) == set(C.STATES) and all(
        isinstance(targets, tuple)
        and all(target in C.STATES and target != source for target in targets)
        for source, targets in C.TRANSITIONS.items()
    )
    add_check("transitions.shape", transitions_ok)
    edge_count = sum(len(targets) for targets in C.TRANSITIONS.values())
    add_check("transitions.edge_count", edge_count == 11, f"edges={edge_count}")

    add_check("tools.order", C.list_tool_ids() == _EXPECTED_TOOLS, ",".join(C.list_tool_ids()))
    core_ok = all(
        set(tool.core_dict().keys()) == set(C.TOOL_CORE_FIELDS)
        and all(isinstance(value, str) and value.strip() for value in tool.core_dict().values())
        and tool.initial_state in C.STATES
        for tool in C.TOOLS
    )
    add_check("tools.core_fields", core_ok)
    ops_ok = all(
        len(tool.mock_operations) >= 1
        and len(tool.forbidden_operations) >= 1
        and not (set(tool.mock_operations) & set(C.FORBIDDEN_OPERATIONS_COMMON))
        and not (set(tool.mock_operations) & set(tool.forbidden_operations))
        for tool in C.TOOLS
    )
    add_check("tools.operations", ops_ok)
    unconfirmed_ok = all(
        "미확인" in " ".join(tool.unconfirmed) and "BLOCKED" in " ".join(tool.unconfirmed)
        for tool in C.TOOLS
    )
    add_check("tools.unconfirmed_blocked", unconfirmed_ok)
    fallbacks_ok = len(C.MANUAL_FALLBACKS) == 4 and all(
        bool(tool.manual_fallback) and C.MANUAL_FALLBACKS.get(tool.tool_id) == tool.manual_fallback
        for tool in C.TOOLS
    )
    add_check("tools.manual_fallbacks", fallbacks_ok)

    invariants = dict(C.INVARIANTS)
    invariants_ok = (
        invariants.get("stop") is True
        and invariants.get("stopFlag") == "STOP=TRUE"
        and invariants.get("costLimitKrw") == 0
        and invariants.get("budgetLimitKrw") == 0
        and invariants.get("externalCalls") == 0
        and invariants.get("authCalls") == 0
        and invariants.get("installCode") is False
        and invariants.get("cookieAccess") is False
        and invariants.get("realPcControl") is False
        and invariants.get("paidCreditsUsed") is False
        and invariants.get("externalTransmission") == 0
        and invariants.get("approvalDefault") is False
        and invariants.get("failClosed") is True
    )
    add_check("invariants.locked", invariants_ok)

    fields_ok = (
        len(C.MANUAL_HANDOFF_REQUIRED_FIELDS) == 13
        and tuple(C.MANUAL_HANDOFF_REQUIRED_FIELDS) == _EXPECTED_HANDOFF_FIELDS
    )
    add_check("manual_handoff.fields", fields_ok, f"fields={len(C.MANUAL_HANDOFF_REQUIRED_FIELDS)}")

    registry_defaults = P.create_registry()
    registry_ok = (
        registry_defaults.get("stop") is True
        and registry_defaults.get("approved") is False
        and registry_defaults.get("budgetLimitKrw") == 0
        and registry_defaults.get("externalCalls") == 0
        and registry_defaults.get("installCode") is False
        and len(registry_defaults.get("states", {})) == 4
        and all(value == "UNCONNECTED" for value in registry_defaults.get("states", {}).values())
    )
    add_check("policy.registry_defaults", registry_ok)

    policy = P.StudioMvp04Policy()
    policy_ok = (
        policy.stop is True
        and policy.stop_flag == "STOP=TRUE"
        and policy.snapshot().get("stop") is True
        and policy.snapshot().get("budgetLimitKrw") == 0
    )
    add_check("policy.stop_locked", policy_ok)
    add_check(
        "policy.no_unlock_method",
        not any(hasattr(policy, name) for name in _FORBIDDEN_POLICY_METHODS),
    )

    default_blocked_ok = True
    full_guard_ok = True
    for tool in C.TOOLS:
        for state in C.STATE_ORDER:
            gate = P.evaluate_gate(tool.tool_id, state, None)
            if gate.allowed or not gate.stop or gate.external_calls != 0 or gate.cost_krw != 0:
                default_blocked_ok = False
            guarded = P.evaluate_gate(
                tool.tool_id,
                state,
                {"stop": False, "approved": True, "costKrw": 0, "budgetLimitKrw": 0},
            )
            if state == C.SIMULATED:
                if not guarded.allowed:
                    full_guard_ok = False
            elif guarded.allowed:
                full_guard_ok = False
    add_check("policy.gate_default_blocks_all", default_blocked_ok)
    add_check("policy.gate_only_simulated_allows", full_guard_ok)

    stop_transition_ok = True
    for tool in C.TOOLS:
        transition = P.transition_state(
            tool.tool_id,
            C.APPROVAL_REQUIRED,
            C.SIMULATED,
            {"stop": True, "approved": True, "costKrw": 0, "budgetLimitKrw": 0},
        )
        if transition.ok or transition.code != P.STOP_ACTIVE:
            stop_transition_ok = False
    add_check("policy.transition_stop_blocks", stop_transition_ok)

    registry = M.create_default_registry()
    registry_snapshot = registry.snapshot()
    adapters_ok = (
        registry.tool_ids() == _EXPECTED_TOOLS
        and len(registry) == 4
        and all(
            adapter.NETWORK_ENABLED is False
            and adapter.REAL_PC_CONTROL is False
            and adapter.state == "UNCONNECTED"
            and adapter.external_calls == 0
            for adapter in registry.all()
        )
    )
    add_check("adapters.registry", adapters_ok)
    snapshot_ok = (
        registry_snapshot.get("stop") is True
        and registry_snapshot.get("stopFlag") == "STOP=TRUE"
        and registry_snapshot.get("approved") is False
        and registry_snapshot.get("budgetLimitKrw") == 0
        and registry_snapshot.get("externalCalls") == 0
        and registry_snapshot.get("networkCalls") == 0
        and registry_snapshot.get("localExecCalls") == 0
        and registry_snapshot.get("installCode") is False
        and registry_snapshot.get("paidCreditsUsed") is False
        and registry_snapshot.get("realPcControl") is False
        and registry_snapshot.get("operational") is False
        and registry_snapshot.get("syntheticOnly") is True
    )
    add_check("adapters.snapshot_locked", snapshot_ok)

    simulate_blocked_ok = True
    forbidden_ok = True
    handoff_ok = True
    for adapter in registry.all():
        result = adapter.simulate({"operation": adapter.spec.mock_operations[0]})
        if (
            result.allowed
            or result.simulated
            or result.stop is not True
            or P.STOP_ACTIVE not in result.blocked_by
            or result.cost_krw != 0
            or result.external_calls != 0
            or result.network_calls != 0
            or result.local_exec_calls != 0
            or result.install_code
            or result.paid_credits_used
            or result.real_pc_control
            or result.as_contract_dict().get("operational") is not False
            or not result.synthetic_only
        ):
            simulate_blocked_ok = False
        if adapter.simulate({"operation": "connect"}).code != M.FORBIDDEN_OPERATION:
            forbidden_ok = False
        try:
            handoff = adapter.create_manual_handoff(
                f"{adapter.name} 수동 대체 초안(합성)",
                ("합성 입력 메모",),
                ("합성 산출물 초안",),
            )
            payload = handoff.as_contract_dict()
            validation = C.validate_manual_handoff(payload)
            if not validation.ok or tuple(payload.keys()) != _EXPECTED_HANDOFF_FIELDS:
                handoff_ok = False
        except Exception:  # noqa: BLE001 - fail-closed
            handoff_ok = False
    add_check("adapters.simulate_default_blocked", simulate_blocked_ok)
    add_check("adapters.forbidden_operations_blocked", forbidden_ok)
    add_check("adapters.manual_handoff_valid", handoff_ok)
    add_check(
        "cli.flags_locked",
        NETWORK_ENABLED is False and REAL_PC_CONTROL is False,
    )

    slot_report = S.verify_slot_contract()
    add_check(
        "slot.builtin_snapshot_sync",
        slot_report["ok"],
        f"checks={slot_report['checkCount']} failed={slot_report['failedCount']}",
    )

    failed = [entry for entry in checks if not entry["ok"]]
    return {
        "schema": CLI_SCHEMA,
        "command": "verify-contract",
        "ok": not failed,
        "cliVersion": CLI_VERSION,
        "checkCount": len(checks),
        "passedCount": len(checks) - len(failed),
        "failedCount": len(failed),
        "failedChecks": [entry["id"] for entry in failed],
        "checks": checks,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costKrw": 0,
        "budgetLimitKrw": 0,
        "externalCalls": 0,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControl": REAL_PC_CONTROL,
        "syntheticOnly": True,
        "operational": False,
    }


# ---------------------------------------------------------------------------
# --slot-sync
# ---------------------------------------------------------------------------


def run_slot_sync(js_path: Any = None) -> dict[str, Any]:
    path = js_path if isinstance(js_path, str) and js_path.strip() else None
    report = S.verify_slot_contract_from_file(path)
    return {
        "schema": CLI_SCHEMA,
        "command": "slot-sync",
        "ok": report["ok"],
        "cliVersion": CLI_VERSION,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costKrw": 0,
        "externalCalls": 0,
        "networkEnabled": NETWORK_ENABLED,
        "realPcControl": REAL_PC_CONTROL,
        "syntheticOnly": True,
        "operational": False,
        "report": report,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def _emit(payload: Mapping[str, Any], *, as_text: str | None = None, out: Any = None) -> None:
    text = as_text if as_text is not None else json.dumps(payload, ensure_ascii=False, indent=2)
    if out is None:
        print(text)
    else:
        out.write(text + "\n")


def main(argv: Sequence[str] | None = None, *, out: Any = None) -> int:
    """CLI 진입점. ``argv`` 생략 시 프로세스 인자(argparse)를 읽는다."""
    try:
        parser = build_parser()
        try:
            args = parser.parse_args(list(argv) if argv is not None else None)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 0
            return code
        selected = [
            name
            for name in COMMANDS
            if getattr(args, name.lstrip("-").replace("-", "_"))
        ]
        if len(selected) != 1:
            raise CliUsageError(
                "INVALID_ARGS",
                "정확히 하나의 명령(" + " | ".join(COMMANDS) + ")이 필요합니다.",
            )
        command = selected[0]

        if command == "--matrix":
            if args.tool is not None or args.op is not None or args.js is not None:
                raise CliUsageError("INVALID_ARGS", "--matrix에는 --tool/--op/--js를 함께 쓸 수 없습니다.")
            report = build_matrix_report()
            text = render_matrix_text(report) if args.format == "text" else None
            _emit(report, as_text=text, out=out)
            return EXIT_OK

        if command == "--verify-contract":
            if args.tool is not None or args.op is not None or args.js is not None:
                raise CliUsageError(
                    "INVALID_ARGS", "--verify-contract에는 --tool/--op/--js를 함께 쓸 수 없습니다."
                )
            report = verify_contract()
            _emit(report, out=out)
            return EXIT_OK if report["ok"] else EXIT_FAILED

        if command == "--slot-sync":
            if args.tool is not None or args.op is not None:
                raise CliUsageError("INVALID_ARGS", "--slot-sync에는 --tool/--op를 함께 쓸 수 없습니다.")
            payload = run_slot_sync(args.js)
            text = S.render_report_text(payload["report"]) if args.format == "text" else None
            _emit(payload, as_text=text, out=out)
            return EXIT_OK if payload["ok"] else EXIT_FAILED

        if command == "--simulate":
            if not isinstance(args.tool, str) or not args.tool.strip():
                raise CliUsageError("INVALID_ARGS", "--simulate에는 --tool <id>가 필요합니다.")
            if args.op is None:
                raise CliUsageError("INVALID_ARGS", "--simulate에는 --op <op>가 필요합니다.")
            if args.js is not None:
                raise CliUsageError("INVALID_ARGS", "--simulate에는 --js를 쓸 수 없습니다.")
            payload = run_simulate(
                args.tool,
                args.op,
                purpose=args.purpose or "",
                requested_by=args.requested_by or "pickle-1",
            )
            _emit(payload, out=out)
            return EXIT_OK

        if command == "--handoff":
            if not isinstance(args.tool, str) or not args.tool.strip():
                raise CliUsageError("INVALID_ARGS", "--handoff에는 --tool <id>가 필요합니다.")
            if not isinstance(args.op, str) or not args.op.strip():
                raise CliUsageError("INVALID_ARGS", "--handoff에는 --op <op>가 필요합니다.")
            if args.js is not None:
                raise CliUsageError("INVALID_ARGS", "--handoff에는 --js를 쓸 수 없습니다.")
            payload = run_handoff(
                args.tool,
                args.op,
                purpose=args.purpose,
                requested_by=args.requested_by or "pickle-1",
                handoff_id=args.handoff_id,
                approval_id=args.approval_id,
            )
            _emit(payload, out=out)
            return EXIT_OK if payload["ok"] else EXIT_FAILED

        raise CliUsageError("INVALID_ARGS", "알 수 없는 명령입니다.")
    except CliUsageError as exc:
        _emit(_error_payload(exc.code, exc.message), out=out)
        return EXIT_USAGE


__all__ = [
    "CLI_SCHEMA",
    "CLI_VERSION",
    "NETWORK_ENABLED",
    "REAL_PC_CONTROL",
    "EXIT_OK",
    "EXIT_FAILED",
    "EXIT_USAGE",
    "COMMANDS",
    "STOP_CONTEXT",
    "CliUsageError",
    "build_parser",
    "build_matrix_report",
    "render_matrix_text",
    "run_simulate",
    "run_handoff",
    "verify_contract",
    "run_slot_sync",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
