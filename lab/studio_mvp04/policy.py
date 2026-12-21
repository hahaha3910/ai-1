"""STUDIO-MVP-04 MOCK 정책 계층 — STOP=TRUE 잠금·0원 차단·명시 승인·철회.

``studio-mvp-01-mock-adapter/1`` 슬롯의 ``evaluateAdapterGate`` /
``transitionAdapterState`` / ``normalizeAdapterContext`` / ``createAdapterRegistry``
규칙을 파이썬으로 그대로 옮기고, 그 위에 명시 승인 원장(``ApprovalLedger``)과
철회, 전역 ``STOP=TRUE`` 잠금 정책을 얹는다.

경계(불변):
* ``stop`` 기본값은 항상 ``True``(fail-closed). 생략·비boolean·
  잘못된 컨텍스트는 모두 STOP으로 간주한다.
* 기본 예산 한도 0원. ``costKrw > budgetLimitKrw`` 이면 ``ZERO_COST_BLOCKED``.
* 승인은 정확히 ``approved is True`` 이고, 원장에 등록된 유효 레코드만 인정한다.
* 철회는 즉시 ``revoked=True, approved=False`` 로 만들어 다음 게이트 판정부터
  차단한다(외부 효과 0건이라 되돌릴 외부 상태도 없다).
* ``StudioMvp04Policy`` 는 전역 STOP을 해제하는 메서드를 제공하지 않는다.

표준 라이브러리만 사용한다(네트워크·설치·실행 코드 0).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Mapping

from . import contracts as C

STOP_ACTIVE = "STOP_ACTIVE"
INVALID_COST = "INVALID_COST"
UNKNOWN_TOOL = "UNKNOWN_TOOL"
INVALID_STATE = "INVALID_STATE"
INVALID_TRANSITION = "INVALID_TRANSITION"
APPROVAL_REQUIRED = C.APPROVAL_REQUIRED
ZERO_COST_BLOCKED = C.ZERO_COST_BLOCKED
SIMULATED_OK = "SIMULATED_OK"

REASON_BY_CODE: Mapping[str, str] = {
    C.UNCONNECTED: "미연결 상태입니다. 수동 대체 안내를 사용하세요.",
    C.AUTH_REQUIRED: "인증이 필요한 상태입니다. 오프라인에서는 인증할 수 없습니다.",
    C.ZERO_COST_BLOCKED: "0원 한도를 넘는 경로라 차단합니다.",
    C.APPROVAL_REQUIRED: "명시 승인이 없어 차단합니다.",
    STOP_ACTIVE: "STOP=TRUE — 연구소 전역 중단 상태에서는 실행이 차단됩니다.",
    INVALID_COST: "비용·한도 값이 올바르지 않아 차단합니다.",
    UNKNOWN_TOOL: "등록되지 않은 도구입니다(4종: Higgsfield, CapCut, Skydive, FFmpeg).",
    INVALID_STATE: "MOCK adapter 계약에 없는 상태입니다.",
    INVALID_TRANSITION: "계약 전이 표에 없는 상태 전이입니다.",
}

UNKNOWN_TOOL_FALLBACK = "알 수 없는 도구는 실행·대체 안내를 제공하지 않습니다."
UNKNOWN_TOOL_NAME = "(알 수 없음)"
UNKNOWN_STATE_LABEL = "(알 수 없는 상태)"
SIMULATED_OK_REASON = "승인된 모의 표시만 허용됩니다. 외부 호출 0건 · 비용 0원."


class PolicyViolation(ValueError):
    """정책·승인 계약 위반. ``code`` 로 기계 판독한다."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code

    def as_dict(self) -> dict[str, str]:
        return {"ok": False, "code": self.code, "message": self.message}


# ---------------------------------------------------------------------------
# 컨텍스트 정규화
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NormalizedContext:
    stop: bool
    approved: bool
    cost_krw: Any
    budget_limit_krw: Any
    invalid_cost: bool
    invalid_budget: bool

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "stop": self.stop,
            "approved": self.approved,
            "costKrw": self.cost_krw,
            "budgetLimitKrw": self.budget_limit_krw,
            "invalidCost": self.invalid_cost,
            "invalidBudget": self.invalid_budget,
        }


def _is_valid_amount(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def clamp_budget_to_zero(value: Any) -> Any:
    """정책 계층의 0원 상한 강제(G-06). 잘못된 값은 그대로 두어 게이트가 INVALID_COST로 막는다."""
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    ):
        return min(value, C.ZERO_COST_CEILING_KRW)
    return value


def normalize_operation(operation: Any) -> str:
    """작업 이름 정규화(대소문자 무시·앞뒤 공백 제거·_/공백 → -)."""
    if not isinstance(operation, str):
        return ""
    return operation.strip().lower().replace("_", "-").replace(" ", "-")


def _first_present(mapping: Mapping[str, Any], keys: tuple[str, ...]) -> tuple[bool, Any]:
    for key in keys:
        if key in mapping:
            return True, mapping[key]
    return False, None


def normalize_context(context: Any = None) -> NormalizedContext:
    """슬롯 ``normalizeAdapterContext`` 와 같은 규칙으로 컨텍스트를 정규화한다.

    * ``stop``: boolean이 아니거나 생략되면 기본값 ``True`` (fail-closed).
    * ``approved``: 정확히 ``True`` 일 때만 승인으로 본다.
    * ``costKrw`` / ``budgetLimitKrw``: 유한한 0 이상 숫자가 아니면 각각
      ``invalidCost`` / ``invalidBudget`` 을 세우고 값을 0으로 처리한다.
    """
    data: Mapping[str, Any] = context if isinstance(context, Mapping) else {}
    raw_stop = data.get("stop")
    stop = raw_stop if isinstance(raw_stop, bool) else True
    approved = data.get("approved") is True

    has_cost, raw_cost = _first_present(data, ("costKrw", "cost_krw", "cost"))
    cost = 0 if not has_cost else raw_cost
    invalid_cost = not _is_valid_amount(cost)

    has_budget, raw_budget = _first_present(data, ("budgetLimitKrw", "budget_limit_krw", "budget_limit"))
    budget = 0 if not has_budget else raw_budget
    invalid_budget = not _is_valid_amount(budget)

    return NormalizedContext(
        stop=stop,
        approved=approved,
        cost_krw=0 if invalid_cost else cost,
        budget_limit_krw=0 if invalid_budget else budget,
        invalid_cost=invalid_cost,
        invalid_budget=invalid_budget,
    )


# ---------------------------------------------------------------------------
# 게이트 판정 / 상태 전이
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GateResult:
    schema: str
    tool_id: str
    tool_name: str
    state: Any
    state_label: str
    allowed: bool
    code: str
    blocked_by: tuple[str, ...]
    simulated: bool
    external_calls: int
    cost_krw: Any
    budget_limit_krw: Any
    stop: bool
    approved: bool
    install_code: bool
    manual_fallback: str
    reason: str

    def has_blocker(self, code: str) -> bool:
        return code in self.blocked_by

    @property
    def zero_cost_blocked(self) -> bool:
        return ZERO_COST_BLOCKED in self.blocked_by

    @property
    def approval_required(self) -> bool:
        return APPROVAL_REQUIRED in self.blocked_by

    @property
    def stop_active(self) -> bool:
        return STOP_ACTIVE in self.blocked_by

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "toolId": self.tool_id,
            "toolName": self.tool_name,
            "state": self.state,
            "stateLabel": self.state_label,
            "allowed": self.allowed,
            "code": self.code,
            "blockedBy": list(self.blocked_by),
            "simulated": self.simulated,
            "externalCalls": self.external_calls,
            "costKrw": self.cost_krw,
            "budgetLimitKrw": self.budget_limit_krw,
            "stop": self.stop,
            "approved": self.approved,
            "installCode": self.install_code,
            "manualFallback": self.manual_fallback,
            "reason": self.reason,
        }


def evaluate_gate(tool_id: Any, state: Any, context: Any = None) -> GateResult:
    """게이트 판정. 차단 사유를 모두 모아 ``blocked_by`` 에 넣고 하나라도 있으면 차단한다."""
    tool = C.get_tool(tool_id)
    ctx = normalize_context(context)
    tool_id_out = tool.tool_id if tool else str(tool_id)

    base = dict(
        schema=C.ADAPTER_SCHEMA,
        tool_id=tool_id_out,
        tool_name=tool.name if tool else UNKNOWN_TOOL_NAME,
        state=state,
        state_label="",
        allowed=False,
        code="",
        blocked_by=(),
        simulated=False,
        external_calls=0,
        cost_krw=0,
        budget_limit_krw=ctx.budget_limit_krw,
        stop=ctx.stop,
        approved=ctx.approved,
        install_code=False,
        manual_fallback=tool.manual_fallback if tool else UNKNOWN_TOOL_FALLBACK,
        reason="",
    )

    if tool is None:
        return GateResult(**{**base, "code": UNKNOWN_TOOL, "blocked_by": (UNKNOWN_TOOL,), "reason": REASON_BY_CODE[UNKNOWN_TOOL]})

    if not isinstance(state, str) or state not in C.STATES:
        return GateResult(
            **{
                **base,
                "code": INVALID_STATE,
                "blocked_by": (INVALID_STATE,),
                "state_label": UNKNOWN_STATE_LABEL,
                "reason": REASON_BY_CODE[INVALID_STATE],
            }
        )

    meta = C.STATES[state]
    base["state_label"] = meta.label

    blocked: list[str] = []
    if state != C.SIMULATED:
        blocked.append(state)
    if ctx.stop:
        blocked.append(STOP_ACTIVE)
    if ctx.invalid_cost or ctx.invalid_budget:
        blocked.append(INVALID_COST)
    elif ctx.cost_krw > ctx.budget_limit_krw:
        blocked.append(ZERO_COST_BLOCKED)
    if not ctx.approved and state in (C.SIMULATED, C.APPROVAL_REQUIRED):
        blocked.append(APPROVAL_REQUIRED)

    unique: list[str] = []
    for item in blocked:
        if item not in unique:
            unique.append(item)

    if not unique:
        return GateResult(
            **{
                **base,
                "allowed": True,
                "code": SIMULATED_OK,
                "blocked_by": (),
                "simulated": True,
                "reason": SIMULATED_OK_REASON,
            }
        )

    code = unique[0]
    return GateResult(
        **{
            **base,
            "code": code,
            "blocked_by": tuple(unique),
            "reason": REASON_BY_CODE.get(code, "차단되었습니다."),
        }
    )


@dataclass(frozen=True)
class TransitionResult:
    ok: bool
    code: str
    tool_id: str
    from_state: Any
    to_state: Any
    state: Any
    allowed: bool
    stop: bool
    approved: bool
    external_calls: int

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "toolId": self.tool_id,
            "from": self.from_state,
            "to": self.to_state,
            "state": self.state,
            "allowed": self.allowed,
            "stop": self.stop,
            "approved": self.approved,
            "externalCalls": self.external_calls,
        }


def transition_state(tool_id: Any, from_state: Any, to_state: Any, context: Any = None) -> TransitionResult:
    """상태 전이. STOP=TRUE이면 모든 전이를 거부하고 상태를 바꾸지 않는다."""
    tool = C.get_tool(tool_id)
    ctx = normalize_context(context)
    tool_id_out = tool.tool_id if tool else str(tool_id)

    def _out(**overrides: Any) -> TransitionResult:
        values: dict[str, Any] = {
            "ok": False,
            "code": "",
            "tool_id": tool_id_out,
            "from_state": from_state,
            "to_state": to_state,
            "state": from_state,
            "allowed": False,
            "stop": ctx.stop,
            "approved": ctx.approved,
            "external_calls": 0,
        }
        values.update(overrides)
        return TransitionResult(**values)

    if tool is None:
        return _out(code=UNKNOWN_TOOL)
    if (
        not isinstance(from_state, str)
        or not isinstance(to_state, str)
        or from_state not in C.STATES
        or to_state not in C.STATES
    ):
        return _out(code=INVALID_STATE)
    if ctx.stop:
        return _out(code=STOP_ACTIVE)

    allowed_next = C.TRANSITIONS.get(from_state, ())
    if from_state == to_state or to_state not in allowed_next:
        return _out(code=INVALID_TRANSITION)

    if to_state == C.SIMULATED:
        if ctx.invalid_cost or ctx.invalid_budget or ctx.cost_krw > ctx.budget_limit_krw:
            return _out(code=ZERO_COST_BLOCKED)
        if not ctx.approved:
            return _out(code=APPROVAL_REQUIRED)

    return _out(ok=True, code="OK", state=to_state, allowed=(to_state == C.SIMULATED))


def create_registry() -> dict[str, Any]:
    """슬롯 ``createAdapterRegistry`` 와 같은 초기 레지스트리."""
    return {
        "schema": C.ADAPTER_SCHEMA,
        "stop": True,
        "approved": False,
        "budgetLimitKrw": 0,
        "externalCalls": 0,
        "installCode": False,
        "states": {tool.tool_id: tool.initial_state for tool in C.TOOLS},
    }


# ---------------------------------------------------------------------------
# 명시 승인 / 철회
# ---------------------------------------------------------------------------


def _parse_datetime(value: Any) -> datetime | None:
    """ISO-8601 문자열·datetime을 시간대 있는 datetime으로 바꾼다. 실패하면 None."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


@dataclass
class ApprovalRecord:
    """명시 승인 레코드. ``approved_id`` 1건 + ``handoff_id`` 1건 + ``tool_id`` 1개 + 작업 1개 한정.

    ``operation`` 이 비어 있으면 "작업 미지정"으로 등록되고, 첫 모의 실행이 성공할 때
    그 작업에 자동 바인딩된다(G-04). 등록 시 ``operation`` 을 명시하면 그 작업에만 유효하다.
    """

    approval_id: str
    handoff_id: str
    tool_id: str
    approved: bool = False
    approved_by: str = ""
    approved_at: str = ""
    expires_at: str = ""
    max_cost_krw: Any = 0
    scope_note: str = ""
    revoked: bool = False
    revoked_at: str | None = None
    revoked_by: str | None = None
    operation: str = ""

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "approvalId": self.approval_id,
            "handoffId": self.handoff_id,
            "toolId": self.tool_id,
            "approved": self.approved,
            "approvedBy": self.approved_by,
            "approvedAt": self.approved_at,
            "expiresAt": self.expires_at,
            "maxCostKrw": self.max_cost_krw,
            "scopeNote": self.scope_note,
            "revoked": self.revoked,
            "revokedAt": self.revoked_at,
            "revokedBy": self.revoked_by,
            "operation": self.operation,
        }

    @classmethod
    def from_mapping(cls, data: Any) -> "ApprovalRecord":
        if isinstance(data, cls):
            return replace(data)
        if not isinstance(data, Mapping):
            raise PolicyViolation("INVALID_APPROVAL", "승인 레코드는 객체여야 합니다.")
        return cls(
            approval_id=_text(data.get("approvalId", data.get("approval_id", ""))),
            handoff_id=_text(data.get("handoffId", data.get("handoff_id", ""))),
            tool_id=_text(data.get("toolId", data.get("tool_id", ""))),
            approved=data.get("approved") is True,
            approved_by=_text(data.get("approvedBy", data.get("approved_by", ""))),
            approved_at=_text(data.get("approvedAt", data.get("approved_at", ""))),
            expires_at=_text(data.get("expiresAt", data.get("expires_at", ""))),
            max_cost_krw=data.get("maxCostKrw", data.get("max_cost_krw", 0)),
            scope_note=_text(data.get("scopeNote", data.get("scope_note", ""))),
            revoked=data.get("revoked") is True,
            revoked_at=data.get("revokedAt", data.get("revoked_at")),
            revoked_by=data.get("revokedBy", data.get("revoked_by")),
            operation=normalize_operation(
                data.get("operation", data.get("operationId", data.get("operation_id", "")))
            ),
        )


class ApprovalLedger:
    """명시 승인 원장. 침묵·무응답·이전 승인·다른 도구/인계 승인은 승인이 아니다."""

    def __init__(self) -> None:
        self._records: dict[str, ApprovalRecord] = {}

    def __len__(self) -> int:
        return len(self._records)

    def __contains__(self, approval_id: object) -> bool:
        return approval_id in self._records

    def register(self, record: Any) -> ApprovalRecord:
        rec = ApprovalRecord.from_mapping(record)
        tool = C.get_tool(rec.tool_id)
        if tool is None:
            raise PolicyViolation(UNKNOWN_TOOL, f"등록되지 않은 도구 승인입니다: {rec.tool_id!r}")
        if rec.approved is not True or rec.revoked:
            raise PolicyViolation("APPROVAL_NOT_GRANTED", "approved=true 이고 철회되지 않은 승인만 등록할 수 있습니다.")
        if (
            isinstance(rec.max_cost_krw, bool)
            or not isinstance(rec.max_cost_krw, (int, float))
            or rec.max_cost_krw != 0
        ):
            raise PolicyViolation("NONZERO_COST_APPROVAL", "maxCostKrw는 0이어야 합니다(추가 비용 0원).")
        for name in ("approval_id", "handoff_id", "approved_by", "approved_at", "expires_at"):
            if not getattr(rec, name):
                raise PolicyViolation("INVALID_APPROVAL", f"{name}는 비어 있지 않은 문자열이어야 합니다.")
        if rec.approval_id in self._records:
            raise PolicyViolation("DUPLICATE_APPROVAL", f"이미 등록된 승인입니다: {rec.approval_id}")
        if rec.operation and rec.operation not in tool.mock_operations:
            raise PolicyViolation(
                "INVALID_APPROVAL",
                f"승인 작업이 도구의 모의 작업 목록에 없습니다: {rec.operation!r}",
            )
        approved_dt = _parse_datetime(rec.approved_at)
        expires_dt = _parse_datetime(rec.expires_at)
        if approved_dt is None or expires_dt is None:
            raise PolicyViolation("INVALID_APPROVAL", "approvedAt·expiresAt는 ISO-8601 시각이어야 합니다.")
        if expires_dt <= approved_dt:
            raise PolicyViolation("INVALID_APPROVAL", "expiresAt는 approvedAt보다 뒤여야 합니다.")
        stored = replace(rec, tool_id=tool.tool_id, revoked=False, revoked_at=None, revoked_by=None)
        self._records[stored.approval_id] = stored
        return replace(stored)

    def get(self, approval_id: Any) -> ApprovalRecord | None:
        if not isinstance(approval_id, str):
            return None
        rec = self._records.get(approval_id)
        return replace(rec) if rec is not None else None

    def revoke(self, approval_id: Any, *, revoked_by: str = "user", revoked_at: Any = None) -> ApprovalRecord:
        """철회는 즉시 ``revoked=True, approved=False`` 로 전환한다(멱등)."""
        if not isinstance(approval_id, str) or approval_id not in self._records:
            raise PolicyViolation("UNKNOWN_APPROVAL", f"등록되지 않은 승인입니다: {approval_id!r}")
        rec = self._records[approval_id]
        if rec.revoked:
            return replace(rec)
        stamp = revoked_at.strip() if isinstance(revoked_at, str) and revoked_at.strip() else None
        if stamp is None:
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        updated = replace(
            rec,
            approved=False,
            revoked=True,
            revoked_at=stamp,
            revoked_by=_text(revoked_by) or "user",
        )
        self._records[approval_id] = updated
        return replace(updated)

    def effective(
        self,
        approval_id: Any,
        *,
        tool_id: Any = None,
        handoff_id: Any = None,
        now: Any = None,
        operation: Any = None,
    ) -> bool:
        """지금 이 도구·인계·작업에 유효한 승인인지 판정한다(fail-closed)."""
        if not isinstance(approval_id, str) or not approval_id:
            return False
        rec = self._records.get(approval_id)
        if rec is None:
            return False
        if rec.revoked or rec.approved is not True:
            return False
        if isinstance(rec.max_cost_krw, bool) or rec.max_cost_krw != 0:
            return False
        if tool_id is not None:
            tool = C.get_tool(tool_id)
            canonical = tool.tool_id if tool else str(tool_id)
            if rec.tool_id != canonical:
                return False
        if handoff_id is not None and rec.handoff_id != handoff_id:
            return False
        if operation is not None:
            op_norm = normalize_operation(operation)
            if not op_norm:
                return False
            if rec.operation and rec.operation != op_norm:
                return False
        expires_dt = _parse_datetime(rec.expires_at)
        current = _parse_datetime(now) if now is not None else datetime.now(timezone.utc)
        if expires_dt is None or current is None:
            return False
        return current < expires_dt

    def bind_operation(self, approval_id: Any, operation: Any) -> ApprovalRecord | None:
        """작업 미지정 승인을 최초 사용 작업 1개에 바인딩한다(G-04).

        이미 다른 작업에 바인딩된 승인이면 ``None`` 을 돌려주고 바꾸지 않는다.
        """
        if not isinstance(approval_id, str) or approval_id not in self._records:
            return None
        op_norm = normalize_operation(operation)
        if not op_norm:
            return None
        rec = self._records[approval_id]
        if rec.operation:
            return replace(rec) if rec.operation == op_norm else None
        updated = replace(rec, operation=op_norm)
        self._records[approval_id] = updated
        return replace(updated)

    def snapshot(self) -> dict[str, Any]:
        records = [replace(rec).as_contract_dict() for rec in self._records.values()]
        return {
            "count": len(records),
            "revokedCount": sum(1 for rec in self._records.values() if rec.revoked),
            "effectiveCount": sum(1 for rec in self._records.values() if rec.approved and not rec.revoked),
            "records": records,
        }


def evaluate_with_approval(
    tool_id: Any,
    state: Any,
    *,
    ledger: ApprovalLedger | None,
    approval_id: Any = None,
    handoff_id: Any = None,
    now: Any = None,
    stop: Any = True,
    cost_krw: Any = 0,
    budget_limit_krw: Any = 0,
    operation: Any = None,
) -> GateResult:
    """원장의 유효 승인으로만 ``approved`` 를 만든 뒤 게이트를 판정한다.

    ``stop`` 기본값은 ``True`` 다. 호출자가 넘긴 승인 boolean은 받지 않으며,
    원장에 등록·비철회·비만료된 일치 승인이 있을 때만 승인으로 본다.
    G-03: 승인을 쓰려면 ``handoff_id`` 를 반드시 넘겨야 한다(생략 시 미승인).
    G-04R: ``operation`` 을 생략했는데 원장 레코드에 이미 작업이 바인딩되어 있으면
    작업 불일치로 보고 미승인 처리한다(fail-closed). 작업 미지정 레코드(operation="")는
    기존처럼 ``operation`` 생략 판정을 허용한다.
    G-06: ``budget_limit_krw`` 는 0원 상한으로 clamp 한 뒤 판정한다.
    ``stop=False`` 는 슬롯 예시와 같은 순수 계약 시험 입력 전용이며, 운영
    파사드(``StudioMvp04Policy``)는 항상 ``True`` 로 고정한다.
    """
    tool = C.get_tool(tool_id)
    canonical = tool.tool_id if tool else str(tool_id)
    record = ledger.get(approval_id) if ledger is not None else None
    operation_bound = bool(record is not None and record.operation)
    approved = bool(
        ledger is not None
        and isinstance(handoff_id, str)
        and handoff_id.strip()
        and not (operation is None and operation_bound)
        and ledger.effective(
            approval_id,
            tool_id=canonical,
            handoff_id=handoff_id,
            now=now,
            operation=operation,
        )
    )
    context = {
        "stop": stop,
        "approved": approved,
        "costKrw": cost_krw,
        "budgetLimitKrw": clamp_budget_to_zero(budget_limit_krw),
    }
    return evaluate_gate(tool_id if tool is None else canonical, state, context)


class StudioMvp04Policy:
    """전역 STOP=TRUE 잠금을 절대 해제하지 않는 정책 파사드.

    G-02: ``STOP_LOCKED`` 는 클래스 상수(``True``)이며 인스턴스 대입을
    ``__setattr__`` 에서 거부한다. ``stop``/``stop_flag`` 는 읽기 전용이다.
    ``evaluate``/``transition``/``snapshot`` 은 리터럴 ``True`` 로 잠근다.
    G-01: ``adapter()``/``adapters()`` 가 돌려주는 어댑터는 호출자의
    ``context.stop`` 값을 무시하고 항상 ``STOP_ACTIVE`` 로 막는다(운영 파사드
    경유 실행). 슬롯 계약 시험용 원시 레지스트리(``create_default_registry``)
    와 구분된다.
    """

    STOP_LOCKED = True

    def __init__(self, ledger: ApprovalLedger | None = None) -> None:
        self.ledger = ledger if ledger is not None else ApprovalLedger()
        self._initial_registry = create_registry()

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("STOP_LOCKED", "stop", "stop_flag"):
            raise AttributeError(f"{name}는 읽기 전용입니다(STOP=TRUE 잠금).")
        object.__setattr__(self, name, value)

    @property
    def stop(self) -> bool:
        return True

    @property
    def stop_flag(self) -> str:
        return C.STOP_FLAG

    def registry(self) -> dict[str, Any]:
        snapshot = dict(self._initial_registry)
        snapshot["states"] = dict(self._initial_registry["states"])
        return snapshot

    def adapters(self) -> Any:
        """STOP 잠금이 강제된 어댑터 레지스트리(운영 파사드 경유 실행)."""
        from . import mock_adapters as _M

        return _M.create_default_registry(self.ledger, stop_locked=True)

    def adapter(self, tool_id: Any) -> Any:
        """STOP 잠금이 강제된 단일 어댑터. ``context.stop=False`` 를 무시한다."""
        return self.adapters().get(tool_id)

    def approve(self, record: Any) -> ApprovalRecord:
        return self.ledger.register(record)

    def revoke(self, approval_id: Any, *, revoked_by: str = "user", revoked_at: Any = None) -> ApprovalRecord:
        return self.ledger.revoke(approval_id, revoked_by=revoked_by, revoked_at=revoked_at)

    def evaluate(
        self,
        tool_id: Any,
        state: Any,
        *,
        cost_krw: Any = 0,
        budget_limit_krw: Any = 0,
        approval_id: Any = None,
        handoff_id: Any = None,
        now: Any = None,
        operation: Any = None,
    ) -> GateResult:
        return evaluate_with_approval(
            tool_id,
            state,
            ledger=self.ledger,
            approval_id=approval_id,
            handoff_id=handoff_id,
            now=now,
            stop=True,
            cost_krw=cost_krw,
            budget_limit_krw=budget_limit_krw,
            operation=operation,
        )

    def transition(
        self,
        tool_id: Any,
        from_state: Any,
        to_state: Any,
        *,
        cost_krw: Any = 0,
        budget_limit_krw: Any = 0,
        approval_id: Any = None,
        handoff_id: Any = None,
        now: Any = None,
    ) -> TransitionResult:
        tool = C.get_tool(tool_id)
        canonical = tool.tool_id if tool else str(tool_id)
        approved = bool(
            isinstance(handoff_id, str)
            and handoff_id.strip()
            and self.ledger.effective(approval_id, tool_id=canonical, handoff_id=handoff_id, now=now)
        )
        context = {
            "stop": True,
            "approved": approved,
            "costKrw": cost_krw,
            "budgetLimitKrw": clamp_budget_to_zero(budget_limit_krw),
        }
        return transition_state(tool_id if tool is None else canonical, from_state, to_state, context)

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema": C.ADAPTER_SCHEMA,
            "contractSchema": C.CONTRACT_SCHEMA,
            "stop": True,
            "stopFlag": C.STOP_FLAG,
            "budgetLimitKrw": 0,
            "costLimitKrw": 0,
            "externalCalls": 0,
            "installCode": False,
            "paidCreditsUsed": False,
            "realPcControl": False,
            "registry": self.registry(),
            "ledger": self.ledger.snapshot(),
        }


__all__ = [
    "STOP_ACTIVE",
    "INVALID_COST",
    "UNKNOWN_TOOL",
    "INVALID_STATE",
    "INVALID_TRANSITION",
    "APPROVAL_REQUIRED",
    "ZERO_COST_BLOCKED",
    "SIMULATED_OK",
    "REASON_BY_CODE",
    "UNKNOWN_TOOL_FALLBACK",
    "SIMULATED_OK_REASON",
    "PolicyViolation",
    "NormalizedContext",
    "normalize_context",
    "clamp_budget_to_zero",
    "normalize_operation",
    "GateResult",
    "evaluate_gate",
    "TransitionResult",
    "transition_state",
    "create_registry",
    "ApprovalRecord",
    "ApprovalLedger",
    "evaluate_with_approval",
    "StudioMvp04Policy",
]
