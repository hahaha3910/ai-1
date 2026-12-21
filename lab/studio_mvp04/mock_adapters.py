"""STUDIO-MVP-04 MOCK adapter 4종 — 실제 네트워크/PC 호출 없는 상태·게이트 어댑터.

* ``ToolAdapter`` 프로토콜과 Higgsfield·CapCut·Skydive·FFmpeg MOCK 어댑터.
* 모든 어댑터는 외부 연결·설치·로그인·결제·실PC 조작·로컬 실행을 하지 않는다
  (``NETWORK_ENABLED = False``, ``external_calls``·``local_exec_calls`` 항상 0).
* 게이트는 fail-closed: 컨텍스트의 ``stop`` 생략 시 ``True``, 승인은
  ``ApprovalLedger`` 에 등록된 유효 레코드에서만 나온다(호출자의 ``approved``
  boolean은 무시). 예산은 정책 계층에서 0원 상한으로 고정한다.
* ``simulate`` 는 게이트를 통과한 경우에도 화면 표시용 합성(가상) JSON만
  돌려준다. 실행·부작용은 없다.

표준 라이브러리만 사용한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from . import contracts as C
from . import policy as P

FORBIDDEN_OPERATION = "FORBIDDEN_OPERATION"
UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
INVALID_REQUEST = "INVALID_REQUEST"


def normalize_operation(operation: Any) -> str:
    return P.normalize_operation(operation)


def clamp_budget_to_zero(value: Any) -> Any:
    """정책 계층의 0원 상한 강제. 잘못된 값은 그대로 두어 게이트가 INVALID_COST로 막는다."""
    return P.clamp_budget_to_zero(value)


# G-05: 계약에 없는 하위 비용 내역 필드. 하나라도 비어 있지 않으면 0원 게이트가 차단한다.
SUB_COST_CONTAINER_KEYS = frozenset(
    {
        "lineitems",
        "items",
        "fees",
        "subcosts",
        "costitems",
        "costbreakdown",
        "breakdown",
        "components",
        "charges",
        "expenses",
        "priceitems",
        "billingitems",
        "nestedcosts",
        "itemcosts",
        "unitcosts",
    }
)
SUB_COST_AMOUNT_KEYS = frozenset(
    {"costkrw", "cost", "amount", "amountkrw", "price", "fee", "credits", "credit", "krw"}
)


def _norm_key(key: str) -> str:
    return key.strip().lower().replace("_", "").replace("-", "").replace(" ", "")


# G-05R: 이 깊이를 넘어가면 탐지를 생략하지 않고 fail-closed 마커를 돌려주어 차단한다.
SUB_COST_MAX_DEPTH = 16
SUB_COST_DEPTH_MARKER = ".(depth>16:fail-closed)"


def detect_sub_cost_fields(payload: Any, depth: int = 0, path: str = "") -> list[str]:
    """요청에 숨어 있는 하위 비용 필드(``lineItems``·``items``·``fees``·``subCosts`` 등)를 찾는다.

    G-05R: 중첩 깊이가 ``SUB_COST_MAX_DEPTH`` 를 넘으면 빈 목록으로 넘기지 않고
    fail-closed 마커를 돌려주어 ``simulate`` 가 ``ZERO_COST_BLOCKED`` 로 차단하게 한다.
    """
    found: list[str] = []
    if depth > SUB_COST_MAX_DEPTH:
        return [f"{path or 'request'}{SUB_COST_DEPTH_MARKER}"]
    if isinstance(payload, Mapping):
        for key, value in payload.items():
            if not isinstance(key, str):
                continue
            norm = _norm_key(key)
            child = f"{path}.{key}" if path else key
            if norm in SUB_COST_CONTAINER_KEYS:
                if isinstance(value, (list, tuple, Mapping)):
                    if len(value) > 0:
                        found.append(child)
                elif value is not None and value != "":
                    found.append(child)
                continue
            if depth >= 1 and norm in SUB_COST_AMOUNT_KEYS:
                if isinstance(value, bool):
                    found.append(child)
                elif isinstance(value, (int, float)) and value != 0:
                    found.append(child)
                elif isinstance(value, str) and value.strip() not in ("", "0"):
                    found.append(child)
            if isinstance(value, (Mapping, list, tuple)):
                found.extend(detect_sub_cost_fields(value, depth + 1, child))
    elif isinstance(payload, (list, tuple)):
        for index, item in enumerate(payload):
            found.extend(detect_sub_cost_fields(item, depth + 1, f"{path}[{index}]"))
    return found


@dataclass(frozen=True)
class MockRequest:
    operation: str
    purpose: str = ""
    inputs: Sequence[str] = ()
    expected_outputs: Sequence[str] = ()
    cost_krw: Any = C.DEFAULT_COST_KRW
    budget_limit_krw: Any = C.DEFAULT_BUDGET_LIMIT_KRW
    approval_id: str | None = None
    handoff_id: str | None = None
    created_at: str = C.SYNTHETIC_CREATED_AT
    requested_by: str = "pickle-1"

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "MockRequest":
        return cls(
            operation=data.get("operation", ""),
            purpose=data.get("purpose", ""),
            inputs=data.get("inputs", ()),
            expected_outputs=data.get("expectedOutputs", data.get("expected_outputs", ())),
            cost_krw=data.get("costKrw", data.get("cost_krw", C.DEFAULT_COST_KRW)),
            budget_limit_krw=data.get(
                "budgetLimitKrw", data.get("budget_limit_krw", C.DEFAULT_BUDGET_LIMIT_KRW)
            ),
            approval_id=data.get("approvalId", data.get("approval_id")),
            handoff_id=data.get("handoffId", data.get("handoff_id")),
            created_at=data.get("createdAt", data.get("created_at", C.SYNTHETIC_CREATED_AT)),
            requested_by=data.get("requestedBy", data.get("requested_by", "pickle-1")),
        )


@dataclass(frozen=True)
class MockResult:
    schema: str
    contract_schema: str
    tool_id: str
    tool_name: str
    operation: str
    state: Any
    code: str
    allowed: bool
    simulated: bool
    blocked_by: tuple[str, ...]
    external_calls: int
    network_calls: int
    local_exec_calls: int
    cost_krw: Any
    budget_limit_krw: Any
    install_code: bool
    paid_credits_used: bool
    real_pc_control: bool
    stop: bool
    approved: bool
    synthetic_only: bool
    draft_label: str
    output: dict[str, Any]
    manual_fallback: str
    reason: str
    handoff_hint: str

    def has_blocker(self, code: str) -> bool:
        return code in self.blocked_by

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "contractSchema": self.contract_schema,
            "toolId": self.tool_id,
            "toolName": self.tool_name,
            "operation": self.operation,
            "state": self.state,
            "code": self.code,
            "allowed": self.allowed,
            "simulated": self.simulated,
            "blockedBy": list(self.blocked_by),
            "externalCalls": self.external_calls,
            "networkCalls": self.network_calls,
            "localExecCalls": self.local_exec_calls,
            "costKrw": self.cost_krw,
            "budgetLimitKrw": self.budget_limit_krw,
            "installCode": self.install_code,
            "paidCreditsUsed": self.paid_credits_used,
            "realPcControl": self.real_pc_control,
            "stop": self.stop,
            "approved": self.approved,
            "syntheticOnly": self.synthetic_only,
            "operational": False,
            "draftLabel": self.draft_label,
            "output": self.output,
            "manualFallback": self.manual_fallback,
            "reason": self.reason,
            "handoffHint": self.handoff_hint,
        }


@runtime_checkable
class ToolAdapter(Protocol):
    """4종 MOCK 어댑터 공통 인터페이스(실제 호출 메서드는 없다)."""

    tool_id: str
    spec: C.ToolSpec
    NETWORK_ENABLED: bool
    REAL_PC_CONTROL: bool

    @property
    def state(self) -> str: ...

    @property
    def external_calls(self) -> int: ...

    def evaluate(
        self,
        state: str | None = None,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.GateResult: ...

    def gate(
        self,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.GateResult: ...

    def transition(
        self,
        to_state: str,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.TransitionResult: ...

    def simulate(
        self,
        request: Any,
        *,
        context: Mapping[str, Any] | None = None,
        now: Any = None,
    ) -> MockResult: ...

    def create_manual_handoff(
        self,
        purpose: str,
        inputs: Sequence[str] = (),
        expected_outputs: Sequence[str] = (),
        *,
        handoff_id: str | None = None,
        approval_id: str | None = None,
        created_at: str | None = None,
        requested_by: str = "pickle-1",
    ) -> C.ManualHandoff: ...

    def snapshot(self) -> dict[str, Any]: ...


class BaseMockAdapter:
    """공통 MOCK 어댑터 구현. 하위 클래스는 ``TOOL_ID`` 와 ``_tool_output`` 만 바꾼다."""

    TOOL_ID: str = ""
    NETWORK_ENABLED: bool = False
    REAL_PC_CONTROL: bool = False
    INSTALL_CODE_ENABLED: bool = False
    COOKIE_ACCESS_ENABLED: bool = False
    PAID_CREDITS_ENABLED: bool = False

    def __init__(self, ledger: P.ApprovalLedger | None = None, *, stop_locked: bool = False) -> None:
        spec = C.get_tool(self.TOOL_ID)
        if spec is None:
            raise ValueError(f"등록되지 않은 MOCK 어댑터 도구입니다: {self.TOOL_ID!r}")
        self.spec = spec
        self.ledger = ledger
        # G-01: True면 호출자가 context.stop=False를 넘겨도 어댑터가 STOP=TRUE를 강제한다
        # (StudioMvp04Policy.adapter()/adapters() 경유 실행). 기본 레지스트리는 슬롯
        # 계약 시험용(§4-3 명시적 stop=false 조합 재현)이라 False다.
        # G-01R: 잠금 플래그는 _stop_locked 에만 저장하고 읽기 전용 property + __setattr__
        # 차단으로 만든다(생성 후 stop_locked 대입으로 잠금을 풀 수 없다).
        object.__setattr__(self, "_stop_locked", bool(stop_locked))
        self._state = spec.initial_state
        self._handoff_seq = 0
        self._simulation_count = 0
        self._blocked_count = 0
        self._network_calls = 0
        self._local_exec_calls = 0
        self._external_calls = 0

    # -- 식별/상태 ---------------------------------------------------------
    def __setattr__(self, name: str, value: Any) -> None:
        # G-01R: stop_locked 는 생성 후 변경할 수 없다(잠금 해제 대입 차단, fail-closed).
        if name in ("stop_locked", "_stop_locked"):
            raise AttributeError(f"{name}는 읽기 전용입니다(STOP=TRUE 잠금).")
        object.__setattr__(self, name, value)

    @property
    def stop_locked(self) -> bool:
        """G-01R: 읽기 전용 STOP 잠금 플래그(생성자에서만 설정)."""
        return self._stop_locked

    @property
    def tool_id(self) -> str:
        return self.spec.tool_id

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def state(self) -> str:
        return self._state

    @property
    def external_calls(self) -> int:
        return self._external_calls

    @property
    def network_calls(self) -> int:
        return self._network_calls

    @property
    def local_exec_calls(self) -> int:
        return self._local_exec_calls

    @property
    def simulation_count(self) -> int:
        return self._simulation_count

    @property
    def handoff_count(self) -> int:
        return self._handoff_seq

    def _forbidden_operations(self) -> tuple[str, ...]:
        return C.FORBIDDEN_OPERATIONS_COMMON + self.spec.forbidden_operations

    def _context(
        self,
        context: Mapping[str, Any] | None,
        *,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
        operation: str | None = None,
    ) -> dict[str, Any]:
        """호출자가 넘긴 ``approved`` boolean은 버리고 원장의 유효 승인만 반영한다.

        * G-01: ``stop_locked`` 어댑터는 ``context.stop`` 을 무시하고 ``True`` 로 고정한다.
        * G-03: 승인을 쓰려면 ``handoff_id`` 를 반드시 넘겨야 한다(생략 시 미승인).
        * G-04: ``operation`` 이 있으면 그 작업에 바인딩된/미지정 승인만 반영한다.
        * G-06: 예산 키는 0원 상한으로 clamp 한 뒤 게이트로 넘긴다(evaluate/gate/transition 포함).
        """
        merged: dict[str, Any] = dict(context) if isinstance(context, Mapping) else {}
        if self.stop_locked:
            merged["stop"] = True
        for key in ("budgetLimitKrw", "budget_limit_krw", "budget_limit"):
            if key in merged:
                merged[key] = clamp_budget_to_zero(merged[key])
        approved = bool(
            self.ledger is not None
            and isinstance(handoff_id, str)
            and handoff_id.strip()
            and self.ledger.effective(
                approval_id,
                tool_id=self.tool_id,
                handoff_id=handoff_id,
                now=now,
                operation=operation,
            )
        )
        merged["approved"] = approved
        return merged

    # -- 게이트/전이 -------------------------------------------------------
    def evaluate(
        self,
        state: str | None = None,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.GateResult:
        target_state = self._state if state is None else state
        merged = self._context(context, approval_id=approval_id, handoff_id=handoff_id, now=now)
        return P.evaluate_gate(self.tool_id, target_state, merged)

    def gate(
        self,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.GateResult:
        return self.evaluate(
            self._state, context=context, approval_id=approval_id, handoff_id=handoff_id, now=now
        )

    def transition(
        self,
        to_state: str,
        *,
        context: Mapping[str, Any] | None = None,
        approval_id: str | None = None,
        handoff_id: str | None = None,
        now: Any = None,
    ) -> P.TransitionResult:
        merged = self._context(context, approval_id=approval_id, handoff_id=handoff_id, now=now)
        result = P.transition_state(self.tool_id, self._state, to_state, merged)
        if result.ok:
            self._state = result.state
        return result

    # -- 모의 실행 ---------------------------------------------------------
    def _coerce_request(self, request: Any) -> MockRequest:
        if isinstance(request, MockRequest):
            req = request
        elif isinstance(request, Mapping):
            req = MockRequest.from_mapping(request)
        else:
            raise P.PolicyViolation(INVALID_REQUEST, "요청은 MockRequest 또는 객체여야 합니다.")
        if not isinstance(req.operation, str):
            raise P.PolicyViolation(INVALID_REQUEST, "operation은 문자열이어야 합니다.")
        if not isinstance(req.purpose, str):
            raise P.PolicyViolation(INVALID_REQUEST, "purpose는 문자열이어야 합니다.")
        for name, value in (("inputs", req.inputs), ("expectedOutputs", req.expected_outputs)):
            if not isinstance(value, (list, tuple)) or any(not isinstance(v, str) for v in value):
                raise P.PolicyViolation(INVALID_REQUEST, f"{name}는 문자열 목록이어야 합니다.")
        if req.approval_id is not None and not isinstance(req.approval_id, str):
            raise P.PolicyViolation(INVALID_REQUEST, "approvalId는 문자열이어야 합니다.")
        if req.handoff_id is not None and not isinstance(req.handoff_id, str):
            raise P.PolicyViolation(INVALID_REQUEST, "handoffId는 문자열이어야 합니다.")
        if not isinstance(req.created_at, str) or not isinstance(req.requested_by, str):
            raise P.PolicyViolation(INVALID_REQUEST, "createdAt·requestedBy는 문자열이어야 합니다.")
        return req

    def _result(
        self,
        *,
        operation: str,
        code: str,
        blocked_by: Sequence[str],
        gate: P.GateResult | None,
        state: Any,
        stop: bool,
        approved: bool,
        budget_limit_krw: Any,
        reason: str,
        output: dict[str, Any] | None = None,
        allowed: bool = False,
        simulated: bool = False,
    ) -> MockResult:
        unique: list[str] = []
        for item in blocked_by:
            if item not in unique:
                unique.append(item)
        return MockResult(
            schema=C.ADAPTER_SCHEMA,
            contract_schema=C.CONTRACT_SCHEMA,
            tool_id=self.tool_id,
            tool_name=self.name,
            operation=operation,
            state=state,
            code=code,
            allowed=allowed,
            simulated=simulated,
            blocked_by=tuple(unique),
            external_calls=0,
            network_calls=0,
            local_exec_calls=0,
            cost_krw=0,
            budget_limit_krw=budget_limit_krw,
            install_code=False,
            paid_credits_used=False,
            real_pc_control=False,
            stop=stop,
            approved=approved,
            synthetic_only=True,
            draft_label=C.DRAFT_LABEL,
            output=output if output is not None else {},
            manual_fallback=self.spec.manual_fallback,
            reason=reason,
            handoff_hint=(
                ""
                if allowed
                else "수동 대체: create_manual_handoff(...)로 인계서를 만들 수 있습니다."
            ),
        )

    def simulate(
        self,
        request: Any,
        *,
        context: Mapping[str, Any] | None = None,
        now: Any = None,
    ) -> MockResult:
        """MOCK 실행. 실제 호출 없이 게이트 판정과 합성(가상) 화면 JSON만 돌려준다."""
        try:
            req = self._coerce_request(request)
        except P.PolicyViolation as exc:
            self._blocked_count += 1
            return self._result(
                operation="",
                code=exc.code if exc.code == INVALID_REQUEST else INVALID_REQUEST,
                blocked_by=(INVALID_REQUEST,),
                gate=None,
                state=self._state,
                stop=True,
                approved=False,
                budget_limit_krw=0,
                reason=exc.message,
            )

        op = normalize_operation(req.operation)
        sub_cost_fields = detect_sub_cost_fields(
            request if isinstance(request, Mapping) else None
        )
        merged: dict[str, Any] = dict(context) if isinstance(context, Mapping) else {}
        merged["costKrw"] = req.cost_krw
        merged["budgetLimitKrw"] = clamp_budget_to_zero(req.budget_limit_krw)
        gate_context = self._context(
            merged,
            approval_id=req.approval_id,
            handoff_id=req.handoff_id,
            now=now,
            operation=op,
        )
        gate = P.evaluate_gate(self.tool_id, self._state, gate_context)

        # 1) 금지 작업은 게이트 결과와 무관하게 차단한다.
        if not op:
            self._blocked_count += 1
            return self._result(
                operation="",
                code=INVALID_REQUEST,
                blocked_by=(INVALID_REQUEST,),
                gate=gate,
                state=self._state,
                stop=gate.stop,
                approved=gate.approved,
                budget_limit_krw=gate.budget_limit_krw,
                reason="operation이 비어 있어 차단합니다.",
            )
        if op in self._forbidden_operations():
            self._blocked_count += 1
            return self._result(
                operation=op,
                code=FORBIDDEN_OPERATION,
                blocked_by=(FORBIDDEN_OPERATION, *gate.blocked_by),
                gate=gate,
                state=self._state,
                stop=gate.stop,
                approved=gate.approved,
                budget_limit_krw=gate.budget_limit_krw,
                reason="금지된 작업입니다: 연결·설치·로그인·결제·실PC 조작·외부 전송은 모의 계약에서도 차단합니다.",
            )
        # 2) 도구별로 허용된 모의 작업만 진행한다.
        if op not in self.spec.mock_operations:
            self._blocked_count += 1
            return self._result(
                operation=op,
                code=UNSUPPORTED_OPERATION,
                blocked_by=(UNSUPPORTED_OPERATION, *gate.blocked_by),
                gate=gate,
                state=self._state,
                stop=gate.stop,
                approved=gate.approved,
                budget_limit_krw=gate.budget_limit_krw,
                reason="이 도구의 모의 작업 목록에 없는 작업입니다: " + ", ".join(self.spec.mock_operations),
            )
        # 3) 게이트(fail-closed) 판정.
        if not gate.allowed:
            self._blocked_count += 1
            return self._result(
                operation=op,
                code=gate.code,
                blocked_by=gate.blocked_by,
                gate=gate,
                state=self._state,
                stop=gate.stop,
                approved=gate.approved,
                budget_limit_krw=gate.budget_limit_krw,
                reason=gate.reason,
            )

        # 3-b) G-05: 하위 비용 내역 필드(lineItems·items·fees·subCosts 등)가 있으면 0원 게이트가 차단한다.
        if sub_cost_fields:
            self._blocked_count += 1
            return self._result(
                operation=op,
                code=C.ZERO_COST_BLOCKED,
                blocked_by=(C.ZERO_COST_BLOCKED,),
                gate=gate,
                state=self._state,
                stop=gate.stop,
                approved=gate.approved,
                budget_limit_krw=gate.budget_limit_krw,
                reason="0원 한도를 넘는 하위 비용 항목이 감지되어 차단합니다: "
                + ", ".join(sub_cost_fields),
            )

        # 4) 게이트 통과 시에도 합성(가상) 화면 JSON만 돌려준다. 외부 호출·실행 0.
        #    G-04: 작업 미지정 승인은 최초 성공 사용 작업 1개에 바인딩한다.
        if self.ledger is not None and req.approval_id is not None:
            self.ledger.bind_operation(req.approval_id, op)
        self._simulation_count += 1
        output = self._render_output(op, req)
        return self._result(
            operation=op,
            code=P.SIMULATED_OK,
            blocked_by=(),
            gate=gate,
            state=self._state,
            stop=gate.stop,
            approved=gate.approved,
            budget_limit_krw=gate.budget_limit_krw,
            reason=P.SIMULATED_OK_REASON,
            output=output,
            allowed=True,
            simulated=True,
        )

    # -- 수동 인계 ---------------------------------------------------------
    @staticmethod
    def _string_tuple(value: Any, name: str) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, (list, tuple)):
            return tuple(value)
        raise P.PolicyViolation("INVALID_HANDOFF", f"{name}는 문자열 목록이어야 합니다.")

    def create_manual_handoff(
        self,
        purpose: str,
        inputs: Sequence[str] = (),
        expected_outputs: Sequence[str] = (),
        *,
        handoff_id: str | None = None,
        approval_id: str | None = None,
        created_at: str | None = None,
        requested_by: str = "pickle-1",
    ) -> C.ManualHandoff:
        """실제 호출 없이 사람이 수행할 수동 인계서를 만든다(계약 검증 통과 시에만)."""
        if not isinstance(purpose, str) or not purpose.strip():
            raise P.PolicyViolation("INVALID_HANDOFF", "purpose는 비어 있지 않은 문자열이어야 합니다.")
        in_items = self._string_tuple(inputs, "inputs")
        out_items = self._string_tuple(expected_outputs, "expectedOutputs")
        seq = self._handoff_seq + 1
        hid = handoff_id.strip() if isinstance(handoff_id, str) and handoff_id.strip() else ""
        aid = approval_id.strip() if isinstance(approval_id, str) and approval_id.strip() else ""
        if not hid:
            hid = f"HO-{self.tool_id.upper()}-{seq:03d}"
        if not aid:
            aid = f"AP-{self.tool_id.upper()}-{seq:03d}"
        handoff = C.ManualHandoff(
            handoff_id=hid,
            tool_id=self.tool_id,
            created_at=created_at.strip() if isinstance(created_at, str) and created_at.strip() else C.SYNTHETIC_CREATED_AT,
            requested_by=requested_by.strip() if isinstance(requested_by, str) and requested_by.strip() else "pickle-1",
            purpose=purpose.strip(),
            inputs=in_items,
            expected_outputs=out_items,
            manual_steps=tuple(self.spec.manual_steps),
            cost_krw=0,
            external_calls=0,
            approval_required=True,
            approval_id=aid,
            stop_flag=C.STOP_FLAG,
        )
        validation = C.validate_manual_handoff(handoff.as_contract_dict())
        if not validation.ok:
            raise P.PolicyViolation(validation.code, "; ".join(validation.errors))
        self._handoff_seq = seq
        return handoff

    # -- 보고 --------------------------------------------------------------
    def _render_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        out: dict[str, Any] = {
            "label": C.DRAFT_LABEL,
            "syntheticOnly": True,
            "operational": False,
            "toolId": self.tool_id,
            "operation": operation,
            "purpose": request.purpose if isinstance(request.purpose, str) else "",
            "inputs": list(request.inputs) if isinstance(request.inputs, (list, tuple)) else [],
            "expectedOutputs": (
                list(request.expected_outputs)
                if isinstance(request.expected_outputs, (list, tuple))
                else []
            ),
            "executed": False,
            "externalCalls": 0,
            "networkCalls": 0,
            "localExecCalls": 0,
            "costKrw": 0,
            "installCode": False,
            "paidCreditsUsed": False,
            "note": "외부 호출·설치·실행 없이 화면 표시용으로만 만든 합성(가상) 결과입니다.",
        }
        out.update(self._tool_output(operation, request))
        return out

    def _tool_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        return {}

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema": C.ADAPTER_SCHEMA,
            "contractSchema": C.CONTRACT_SCHEMA,
            "toolId": self.tool_id,
            "name": self.name,
            "category": self.spec.category,
            "state": self._state,
            "initialState": self.spec.initial_state,
            "supportStatus": self.spec.support_status,
            "zeroCostDecision": self.spec.zero_cost_decision,
            "stop": True,
            "stopFlag": C.STOP_FLAG,
            "approved": False,
            "budgetLimitKrw": 0,
            "externalCalls": 0,
            "networkCalls": 0,
            "localExecCalls": 0,
            "installCode": False,
            "paidCreditsUsed": False,
            "realPcControl": False,
            "cookieAccess": False,
            "simulationCount": self._simulation_count,
            "blockedCount": self._blocked_count,
            "handoffCount": self._handoff_seq,
            "manualFallback": self.spec.manual_fallback,
            "operational": False,
            "syntheticOnly": True,
        }


class HiggsfieldMockAdapter(BaseMockAdapter):
    """Higgsfield MOCK 어댑터 — 영상 생성 호출 없음, 스토리보드·샷 목록 합성만."""

    TOOL_ID = "higgsfield"

    def _tool_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        if operation == "storyboard":
            return {
                "storyboard": [
                    {"shot": 1, "scene": "(합성) 오프닝 훅", "durationSec": 2, "status": C.DRAFT_LABEL},
                    {"shot": 2, "scene": "(합성) 문제 제시", "durationSec": 5, "status": C.DRAFT_LABEL},
                    {"shot": 3, "scene": "(합성) 해결 예시", "durationSec": 5, "status": C.DRAFT_LABEL},
                ],
                "manualWritingRequired": True,
            }
        if operation == "shot-list":
            return {
                "shots": [
                    {"shot": 1, "description": "(합성) 샷 설명 예시", "status": C.DRAFT_LABEL},
                    {"shot": 2, "description": "(합성) 샷 설명 예시", "status": C.DRAFT_LABEL},
                ],
                "manualWritingRequired": True,
            }
        return {
            "plannedGenerations": [
                {"model": "(합성) 웹 전용 Free 생성 예시", "credits": 0, "executed": False}
            ],
            "executed": False,
            "note": "플러그인 경유 생성은 크레딧 차감 대상이므로 계획만 표시하고 실행하지 않습니다.",
        }


class CapCutMockAdapter(BaseMockAdapter):
    """CapCut MOCK 어댑터 — 설치·로그인 없음, 편집 계획 합성만."""

    TOOL_ID = "capcut"

    def _tool_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        if operation == "edit-plan":
            return {
                "timeline": [
                    {"step": 1, "action": "(합성) 컷 배치", "status": C.DRAFT_LABEL},
                    {"step": 2, "action": "(합성) 자막 자리 표시", "status": C.DRAFT_LABEL},
                ],
                "localPrototypeSteps": 6,
            }
        if operation == "caption-plan":
            return {
                "captions": [
                    {"time": "00:00.0", "text": "(합성) 자막 예시", "language": "ko (미확인)"}
                ],
                "manualWritingRequired": True,
            }
        return {
            "roughCut": [
                {"clip": "clip-01 (합성)", "in": "00:00.0", "out": "00:02.0", "status": C.DRAFT_LABEL}
            ],
            "executed": False,
        }


class SkydiveMockAdapter(BaseMockAdapter):
    """Skydive MOCK 어댑터 — 실제 PC 화면 캡처·조작 없음, 수동 체크리스트 합성만."""

    TOOL_ID = "skydive"
    REAL_PC_CONTROL = False

    def _tool_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        if operation == "manual-checklist":
            return {
                "checklist": [
                    {"item": "(합성) PC 조작 없이 수동 확인", "done": False},
                    {"item": "(합성) 계정 활성화 여부는 사용자가 직접 확인", "done": False},
                ],
                "realPcControl": False,
                "screenCapture": False,
            }
        return {
            "criteria": [
                {"name": "기능 적합성", "weight": 3, "score": None},
                {"name": "안전·경계", "weight": 2, "score": None},
                {"name": "설명·재현성", "weight": 1, "score": None},
            ],
            "note": "3단계 가중 평가 표에 수동 기록용(합성) 값입니다.",
            "realPcControl": False,
        }


class FfmpegMockAdapter(BaseMockAdapter):
    """FFmpeg MOCK 어댑터 — 바이너리 실행 없음, 계획 JSON만 표시."""

    TOOL_ID = "ffmpeg"

    def _tool_output(self, operation: str, request: MockRequest) -> dict[str, Any]:
        if operation == "trim-plan":
            plan = ["00:01.0 에서 1.5초 구간 자르기(계획만)"]
        elif operation == "frame-plan":
            plan = ["1.5초 지점 프레임 1장 추출(계획만)"]
        else:
            plan = ["좌우반전·320x180 축소·박스·페이드(계획만)"]
        return {
            "plan": [{"step": index + 1, "intent": item, "status": C.DRAFT_LABEL} for index, item in enumerate(plan)],
            "executed": False,
            "localExecCalls": 0,
            "note": "이 모듈은 로컬 변환을 실행하지 않습니다. 계획만 표시합니다.",
        }


ADAPTER_CLASSES: tuple[type[BaseMockAdapter], ...] = (
    HiggsfieldMockAdapter,
    CapCutMockAdapter,
    SkydiveMockAdapter,
    FfmpegMockAdapter,
)


class MockAdapterRegistry:
    """4종 MOCK 어댑터 묶음. 모든 어댑터가 같은 승인 원장을 공유한다."""

    def __init__(self, ledger: P.ApprovalLedger | None = None, *, stop_locked: bool = False) -> None:
        object.__setattr__(self, "_stop_locked", bool(stop_locked))
        self.ledger = ledger if ledger is not None else P.ApprovalLedger()
        self._adapters: dict[str, BaseMockAdapter] = {
            cls.TOOL_ID: cls(ledger=self.ledger, stop_locked=self._stop_locked) for cls in ADAPTER_CLASSES
        }

    def __setattr__(self, name: str, value: Any) -> None:
        # G-01R: 레지스트리의 stop_locked 도 생성 후 변경할 수 없다.
        if name in ("stop_locked", "_stop_locked"):
            raise AttributeError(f"{name}는 읽기 전용입니다(STOP=TRUE 잠금).")
        object.__setattr__(self, name, value)

    @property
    def stop_locked(self) -> bool:
        return self._stop_locked

    def __len__(self) -> int:
        return len(self._adapters)

    def __contains__(self, tool_id: object) -> bool:
        return C.get_tool(tool_id) is not None

    def __iter__(self):
        return iter(self.all())

    def get(self, tool_id: Any) -> BaseMockAdapter:
        tool = C.get_tool(tool_id)
        if tool is None:
            raise P.PolicyViolation(P.UNKNOWN_TOOL, f"등록되지 않은 도구입니다: {tool_id!r}")
        return self._adapters[tool.tool_id]

    def __getitem__(self, tool_id: Any) -> BaseMockAdapter:
        return self.get(tool_id)

    def tool_ids(self) -> tuple[str, ...]:
        return tuple(self._adapters.keys())

    def all(self) -> tuple[BaseMockAdapter, ...]:
        return tuple(self._adapters[tool.tool_id] for tool in C.TOOLS)

    def snapshot(self) -> dict[str, Any]:
        adapters = self.all()
        return {
            "schema": C.ADAPTER_SCHEMA,
            "contractSchema": C.CONTRACT_SCHEMA,
            "stop": True,
            "stopFlag": C.STOP_FLAG,
            "approved": False,
            "budgetLimitKrw": 0,
            "externalCalls": 0,
            "networkCalls": 0,
            "localExecCalls": 0,
            "installCode": False,
            "paidCreditsUsed": False,
            "realPcControl": False,
            "toolOrder": [adapter.tool_id for adapter in adapters],
            "states": {adapter.tool_id: adapter.state for adapter in adapters},
            "simulationCount": sum(adapter.simulation_count for adapter in adapters),
            "handoffCount": sum(adapter.handoff_count for adapter in adapters),
            "ledger": self.ledger.snapshot(),
            "operational": False,
            "syntheticOnly": True,
        }


def create_default_registry(
    ledger: P.ApprovalLedger | None = None, *, stop_locked: bool = False
) -> MockAdapterRegistry:
    """기본 레지스트리.

    ``stop_locked=False`` 는 슬롯 계약 시험용(``context.stop=false`` 명시 조합 재현)이다.
    운영 파사드는 ``StudioMvp04Policy.adapter()/adapters()`` (``stop_locked=True``)를 쓴다.
    """
    return MockAdapterRegistry(ledger=ledger, stop_locked=stop_locked)


__all__ = [
    "FORBIDDEN_OPERATION",
    "UNSUPPORTED_OPERATION",
    "INVALID_REQUEST",
    "normalize_operation",
    "clamp_budget_to_zero",
    "SUB_COST_CONTAINER_KEYS",
    "SUB_COST_MAX_DEPTH",
    "SUB_COST_DEPTH_MARKER",
    "detect_sub_cost_fields",
    "MockRequest",
    "MockResult",
    "ToolAdapter",
    "BaseMockAdapter",
    "HiggsfieldMockAdapter",
    "CapCutMockAdapter",
    "SkydiveMockAdapter",
    "FfmpegMockAdapter",
    "ADAPTER_CLASSES",
    "MockAdapterRegistry",
    "create_default_registry",
]
