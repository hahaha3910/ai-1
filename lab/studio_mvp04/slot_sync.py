"""studio-mvp-01 슬롯 계약 정합 대조 — 오프라인 스냅샷 + JS 정적 문자열 대조.

``studio-mvp-01`` 격리 브랜치의 ``studio_integrations.js`` 가 고정한
``studio-mvp-01-mock-adapter/1`` 슬롯 계약(5종 상태·라벨·전이 표·4종 도구 핵심 6필드·
수동 대체 문구·지원표 상태값)과 ``lab/studio_mvp04`` 의
``contracts`` / ``policy`` / ``mock_adapters`` 레지스트리가 100% 정합한지 검증한다.

두 가지 모드:
1. **내장 스냅샷 검증(항상)** — 이 모듈에 박아 둔 오프라인 스냅샷(``BUILTIN_SLOT_SNAPSHOT``,
   slot 계약 원문 발췌)과 ``contracts``·어댑터 레지스트리를 대조한다. JS 파일이 없어도 FAIL 없이 동작한다.
2. **JS 정적 대조(선택)** — ``js_text`` 를 넘기면 순수 문자열 파서로 ``ADAPTER_SCHEMA`` ·
   ``DRAFT_LABEL`` · ``MOCK_ADAPTER_STATES`` · ``MOCK_ADAPTER_STATE_ORDER`` · ``MOCK_TOOLS`` ·
   ``MOCK_TRANSITIONS`` 리터럴만 읽어 내장 스냅샷과 비교한다. 파일이 없거나 읽을 수 없으면
   내장 스냅샷 검증만 수행하고 ``jsCompared=false`` 로 표시한다.

경계(불변):
* 표준 라이브러리(``re``·``typing``)만 사용한다. 네트워크·프로세스 실행·OS 호출·동적 실행 0건.
  (``git show`` 같은 추출은 호출자 몫이며 이 모듈에는 ``subprocess`` 가 없다.)
* ``STOP=TRUE`` · 0원 · 외부 호출 0. 이 모듈은 읽기 전용 대조만 하고 아무것도 바꾸지 않는다.
* 파일 읽기는 선택된 ``studio_integrations.js`` 경로 하나만, 내장 ``open()`` 으로 수행한다.
"""
from __future__ import annotations

import re
from types import MappingProxyType
from typing import Any, Mapping

from . import contracts as C
from . import mock_adapters as M

SLOT_SYNC_SCHEMA = "studio-mvp-04-slot-sync/1"
SLOT_JS_RELPATH = "projects/ai-rd-lab/studio-mvp-01/assets/studio_integrations.js"
SLOT_JS_BRANCH = "origin/feat/studio-mvp-01-ext-1220"
SLOT_JS_VARIABLES: tuple[str, ...] = (
    "ADAPTER_SCHEMA",
    "DRAFT_LABEL",
    "MOCK_ADAPTER_STATES",
    "MOCK_ADAPTER_STATE_ORDER",
    "MOCK_TOOLS",
    "MOCK_TRANSITIONS",
)
SUPPORT_ROW_REQUIRED_KEYS: tuple[str, ...] = (
    "tool",
    "category",
    "officialStatus",
    "supportSummary",
    "costPlan",
    "zeroCostDecision",
    "domesticAccountLimits",
    "manualFallback",
    "sources",
)
EXPECTED_HANDOFF_FIELDS: tuple[str, ...] = (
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


class SlotSyncError(ValueError):
    """슬롯 JS 리터럴 추출·파싱 오류. ``code`` 로 기계 판독한다."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# ---------------------------------------------------------------------------
# 오프라인 내장 스냅샷 — studio-mvp-01 studio_integrations.js 확정값 발췌
# ---------------------------------------------------------------------------

_BUILTIN_STATES: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "UNCONNECTED": MappingProxyType(
            {
                "code": "UNCONNECTED",
                "label": "미연결",
                "blocked": True,
                "requiresAuth": False,
                "description": "외부 도구가 연결되지 않은 초기 상태입니다. 실제 연결 코드는 없습니다.",
            }
        ),
        "AUTH_REQUIRED": MappingProxyType(
            {
                "code": "AUTH_REQUIRED",
                "label": "인증 필요",
                "blocked": True,
                "requiresAuth": True,
                "description": "실제 연결에는 인증이 필요하지만 오프라인·0원 원칙상 인증 호출을 하지 않습니다.",
            }
        ),
        "ZERO_COST_BLOCKED": MappingProxyType(
            {
                "code": "ZERO_COST_BLOCKED",
                "label": "0원 원칙 차단",
                "blocked": True,
                "requiresAuth": False,
                "description": "과금·유료 호출이 필요한 경로는 0원 한도(0원)로 차단합니다.",
            }
        ),
        "SIMULATED": MappingProxyType(
            {
                "code": "SIMULATED",
                "label": "모의 실행",
                "blocked": False,
                "requiresAuth": False,
                "description": "외부 호출 없이 화면 상태만 모의로 보여 주는 상태입니다. STOP 해제·명시 승인 전에는 실행이 차단됩니다.",
            }
        ),
        "APPROVAL_REQUIRED": MappingProxyType(
            {
                "code": "APPROVAL_REQUIRED",
                "label": "승인 대기",
                "blocked": True,
                "requiresAuth": False,
                "description": "모의 결과를 실제 반영처럼 쓰려면 사용자 명시 승인이 필요합니다.",
            }
        ),
    }
)

_BUILTIN_TRANSITIONS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "UNCONNECTED": ("AUTH_REQUIRED", "ZERO_COST_BLOCKED", "APPROVAL_REQUIRED"),
        "AUTH_REQUIRED": ("UNCONNECTED", "ZERO_COST_BLOCKED"),
        "ZERO_COST_BLOCKED": ("UNCONNECTED", "APPROVAL_REQUIRED"),
        "APPROVAL_REQUIRED": ("SIMULATED", "UNCONNECTED"),
        "SIMULATED": ("APPROVAL_REQUIRED", "UNCONNECTED"),
    }
)

_BUILTIN_TOOLS: tuple[Mapping[str, str], ...] = (
    MappingProxyType(
        {
            "id": "higgsfield",
            "name": "Higgsfield",
            "category": "AI 영상 생성(외부 서비스)",
            "purpose": "AI 영상 생성 도구 — 이 슬롯은 모의 상태 계약만 다룹니다.",
            "initialState": "UNCONNECTED",
            "manualFallback": "외부 호출 없이 스토리보드·샷 목록을 수동 작성하고, 영상 클립은 합성 예시 자료로 대체합니다.",
        }
    ),
    MappingProxyType(
        {
            "id": "capcut",
            "name": "CapCut",
            "category": "영상 편집(설치형·앱)",
            "purpose": "영상 편집 도구 — 설치·로그인 없이 모의 상태만 표시합니다.",
            "initialState": "UNCONNECTED",
            "manualFallback": "설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체합니다.",
        }
    ),
    MappingProxyType(
        {
            "id": "skydive",
            "name": "Skydive",
            "category": "외부 연동 도구(모의)",
            "purpose": "외부 연동 도구 — 실제 호출 0건.",
            "initialState": "UNCONNECTED",
            "manualFallback": "수동 인계서와 체크리스트로 대체하고, 결과 점수는 3단계 가중 평가 표에 기록합니다.",
        }
    ),
    MappingProxyType(
        {
            "id": "ffmpeg",
            "name": "FFmpeg",
            "category": "로컬 영상 변환(설치 필요)",
            "purpose": "로컬 영상 변환 도구 — 설치·실행 코드 0줄.",
            "initialState": "UNCONNECTED",
            "manualFallback": "설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체합니다.",
        }
    ),
)

_BUILTIN_SUPPORT: tuple[Mapping[str, str], ...] = (
    MappingProxyType(
        {
            "tool": "Higgsfield",
            "category": "AI 영상 생성(외부 서비스)",
            "officialStatus": "OFFICIAL_PLUGIN_PAID_CREDITS",
            "zeroCostDecision": "ZERO_COST_BLOCKED",
            "manualFallback": "외부 호출 없이 스토리보드·샷 목록을 수동 작성하고, 영상 클립은 합성 예시 자료로 대체합니다.",
        }
    ),
    MappingProxyType(
        {
            "tool": "CapCut",
            "category": "영상 편집(설치형·앱)",
            "officialStatus": "OFFICIAL_PLUGIN_US_STORE_ONLY",
            "zeroCostDecision": "ZERO_COST_BLOCKED",
            "manualFallback": "설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체합니다.",
        }
    ),
    MappingProxyType(
        {
            "tool": "Skydive",
            "category": "외부 연동 도구(모의)",
            "officialStatus": "OPENAI_DESKTOP_PROMO_UNCONFIRMED",
            "zeroCostDecision": "ZERO_COST_BLOCKED",
            "manualFallback": "수동 인계서와 체크리스트로 대체하고, 결과 점수는 3단계 가중 평가 표에 기록합니다.",
        }
    ),
    MappingProxyType(
        {
            "tool": "FFmpeg",
            "category": "로컬 영상 변환(설치 필요)",
            "officialStatus": "LOCAL_OPEN_SOURCE_LOCAL_PROBE_OK",
            "zeroCostDecision": "COST_ZERO_LOCAL_ONLY",
            "manualFallback": "설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체합니다.",
        }
    ),
)

BUILTIN_SLOT_SNAPSHOT: Mapping[str, Any] = MappingProxyType(
    {
        "schema": "studio-mvp-01-mock-adapter/1",
        "draftLabel": "DRAFT (SYNTHETIC)",
        "stateOrder": tuple(_BUILTIN_STATES.keys()),
        "states": _BUILTIN_STATES,
        "transitions": _BUILTIN_TRANSITIONS,
        "tools": _BUILTIN_TOOLS,
        "supportMatrix": _BUILTIN_SUPPORT,
        "handoffRequiredFields": EXPECTED_HANDOFF_FIELDS,
    }
)


def _plain(value: Any) -> Any:
    """MappingProxy·tuple을 JSON 직렬화 가능한 평범한 dict/list로 바꾼다."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def builtin_slot_snapshot() -> dict[str, Any]:
    """내장 슬롯 스냅샷 사본(평범한 dict/list)."""
    return _plain(BUILTIN_SLOT_SNAPSHOT)


# ---------------------------------------------------------------------------
# 순수 JS 리터럴 파서(subprocess·eval 없음)
# ---------------------------------------------------------------------------

_JS_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_JS_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_JS_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
    "'": "'",
    '"': '"',
    "\\": "\\",
    "/": "/",
}
_JS_WHITESPACE = " \t\r\n\ufeff\u00a0"


class _JsLiteralParser:
    """``var X = { ... };`` 형태의 순수 리터럴(문자열·숫자·불리언·null·배열·객체)만 읽는다."""

    def __init__(self, text: str, pos: int = 0) -> None:
        self.text = text
        self.pos = pos
        self.length = len(text)

    def _skip(self) -> None:
        text, total = self.text, self.length
        while self.pos < total:
            ch = text[self.pos]
            if ch in _JS_WHITESPACE:
                self.pos += 1
                continue
            if text.startswith("//", self.pos):
                end = text.find("\n", self.pos)
                self.pos = total if end < 0 else end + 1
                continue
            if text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end < 0:
                    raise SlotSyncError("SLOT_JS_PARSE_ERROR", "닫히지 않은 JS 주석이 있습니다.")
                self.pos = end + 2
                continue
            break

    def parse_value(self) -> Any:
        self._skip()
        if self.pos >= self.length:
            raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 값이 예상보다 일찍 끝났습니다.")
        ch = self.text[self.pos]
        if ch == "{":
            return self._parse_object()
        if ch == "[":
            return self._parse_array()
        if ch in "'\"":
            return self._parse_string()
        if ch == "-" or ch.isdigit():
            return self._parse_number()
        ident = self._read_identifier()
        if ident == "true":
            return True
        if ident == "false":
            return False
        if ident == "null":
            return None
        raise SlotSyncError("SLOT_JS_PARSE_ERROR", f"지원하지 않는 JS 값 토큰입니다: {ident!r}")

    def _read_identifier(self) -> str:
        match = _JS_IDENT_RE.match(self.text, self.pos)
        if match is None:
            raise SlotSyncError(
                "SLOT_JS_PARSE_ERROR", f"JS 식별자를 읽지 못했습니다(위치 {self.pos})."
            )
        self.pos = match.end()
        return match.group(0)

    def _parse_number(self) -> Any:
        match = _JS_NUMBER_RE.match(self.text, self.pos)
        if match is None:
            raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 숫자를 읽지 못했습니다.")
        self.pos = match.end()
        raw = match.group(0)
        if any(mark in raw for mark in (".", "e", "E")):
            return float(raw)
        return int(raw)

    def _parse_string(self) -> str:
        quote = self.text[self.pos]
        self.pos += 1
        chars: list[str] = []
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == quote:
                self.pos += 1
                return "".join(chars)
            if ch == "\\":
                self.pos += 1
                if self.pos >= self.length:
                    break
                escape = self.text[self.pos]
                if escape == "u":
                    hex_text = self.text[self.pos + 1 : self.pos + 5]
                    if len(hex_text) != 4:
                        raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS \\u 이스케이프가 잘렸습니다.")
                    try:
                        chars.append(chr(int(hex_text, 16)))
                    except ValueError as exc:
                        raise SlotSyncError(
                            "SLOT_JS_PARSE_ERROR", "JS \\u 이스케이프가 올바르지 않습니다."
                        ) from exc
                    self.pos += 5
                    continue
                chars.append(_JS_ESCAPES.get(escape, escape))
                self.pos += 1
                continue
            if ch == "\n":
                raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 문자열 안에 개행이 있습니다.")
            chars.append(ch)
            self.pos += 1
        raise SlotSyncError("SLOT_JS_PARSE_ERROR", "닫히지 않은 JS 문자열이 있습니다.")

    def _parse_key(self) -> str:
        self._skip()
        if self.pos >= self.length:
            raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 객체 키가 예상보다 일찍 끝났습니다.")
        ch = self.text[self.pos]
        if ch in "'\"":
            return self._parse_string()
        if ch.isdigit() or ch == "-":
            return str(self._parse_number())
        return self._read_identifier()

    def _parse_array(self) -> list[Any]:
        self.pos += 1  # [
        items: list[Any] = []
        while True:
            self._skip()
            if self.pos >= self.length:
                raise SlotSyncError("SLOT_JS_PARSE_ERROR", "닫히지 않은 JS 배열이 있습니다.")
            if self.text[self.pos] == "]":
                self.pos += 1
                return items
            items.append(self.parse_value())
            self._skip()
            if self.pos < self.length and self.text[self.pos] == ",":
                self.pos += 1
                continue
            if self.pos < self.length and self.text[self.pos] == "]":
                self.pos += 1
                return items
            raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 배열 구분자(,)가 올바르지 않습니다.")

    def _parse_object(self) -> dict[str, Any]:
        self.pos += 1  # {
        result: dict[str, Any] = {}
        while True:
            self._skip()
            if self.pos >= self.length:
                raise SlotSyncError("SLOT_JS_PARSE_ERROR", "닫히지 않은 JS 객체가 있습니다.")
            if self.text[self.pos] == "}":
                self.pos += 1
                return result
            key = self._parse_key()
            self._skip()
            if self.pos >= self.length or self.text[self.pos] != ":":
                raise SlotSyncError("SLOT_JS_PARSE_ERROR", f"JS 객체 키 뒤에 ':'가 없습니다: {key!r}")
            self.pos += 1
            result[key] = self.parse_value()
            self._skip()
            if self.pos < self.length and self.text[self.pos] == ",":
                self.pos += 1
                continue
            if self.pos < self.length and self.text[self.pos] == "}":
                self.pos += 1
                return result
            raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 객체 구분자(,)가 올바르지 않습니다.")


def extract_js_literal(js_text: str, name: str) -> Any:
    """JS 원문에서 ``var NAME = <리터럴>`` 하나를 읽는다. 없으면 ``SLOT_JS_LITERAL_MISSING``."""
    if not isinstance(js_text, str):
        raise SlotSyncError("SLOT_JS_PARSE_ERROR", "JS 원문은 문자열이어야 합니다.")
    pattern = re.compile(
        r"(?:^|[^\w$])(?:var|let|const)\s+" + re.escape(name) + r"\s*=\s*"
    )
    match = pattern.search(js_text)
    if match is None:
        raise SlotSyncError(
            "SLOT_JS_LITERAL_MISSING", f"JS에서 {name} 할당을 찾지 못했습니다."
        )
    return _JsLiteralParser(js_text, match.end()).parse_value()


def parse_slot_js_literals(js_text: str) -> dict[str, Any]:
    """슬롯 상수 6종 리터럴을 한꺼번에 추출한다."""
    return {name: extract_js_literal(js_text, name) for name in SLOT_JS_VARIABLES}


def read_js_text(path: Any) -> str | None:
    """선택한 JS 파일을 읽는다. 없거나 읽을 수 없으면 ``None``(예외 없음)."""
    if not isinstance(path, str) or not path.strip():
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------------------
# 대조 리포트
# ---------------------------------------------------------------------------


def _short(value: Any, limit: int = 180) -> str:
    text = repr(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


class _ReportBuilder:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.mismatches: list[dict[str, str]] = []

    def check(self, check_id: str, ok: bool, detail: str = "") -> bool:
        passed = bool(ok)
        entry: dict[str, Any] = {"id": check_id, "ok": passed}
        if detail:
            entry["detail"] = detail
        self.checks.append(entry)
        if not passed:
            self.mismatches.append({"check": check_id, "detail": detail or "mismatch"})
        return passed

    def equal(self, check_id: str, expected: Any, actual: Any) -> bool:
        ok = expected == actual
        detail = "" if ok else f"expected={_short(expected)} actual={_short(actual)}"
        return self.check(check_id, ok, detail)


def _registry_checks(builder: _ReportBuilder) -> None:
    snapshot = _plain(BUILTIN_SLOT_SNAPSHOT)
    registry = M.create_default_registry()
    registry_snapshot = registry.snapshot()

    builder.equal("registry.tool_order", [tool["id"] for tool in snapshot["tools"]], list(registry.tool_ids()))
    builder.check("registry.adapter_count", len(registry) == len(snapshot["tools"]), f"count={len(registry)}")
    builder.equal(
        "registry.initial_states",
        {tool["id"]: tool["initialState"] for tool in snapshot["tools"]},
        registry_snapshot.get("states"),
    )
    locked_ok = (
        registry_snapshot.get("stop") is True
        and registry_snapshot.get("stopFlag") == C.STOP_FLAG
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
        and registry_snapshot.get("ledger", {}).get("count") == 0
    )
    builder.check("registry.locked_defaults", locked_ok, f"stop={registry_snapshot.get('stop')}")

    adapter_ok = True
    for adapter, tool in zip(registry.all(), snapshot["tools"]):
        if (
            adapter.tool_id != tool["id"]
            or adapter.state != tool["initialState"]
            or adapter.NETWORK_ENABLED is not False
            or adapter.REAL_PC_CONTROL is not False
            or adapter.external_calls != 0
            or adapter.spec.manual_fallback != tool["manualFallback"]
        ):
            adapter_ok = False
    builder.check("registry.adapter_invariants", adapter_ok)

    blocked_ok = True
    handoff_ok = True
    forbidden_ok = True
    for adapter in registry.all():
        op = adapter.spec.mock_operations[0]
        result = adapter.simulate({"operation": op})
        if (
            result.allowed
            or result.simulated
            or result.stop is not True
            or "STOP_ACTIVE" not in result.blocked_by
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
            blocked_ok = False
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
            if not validation.ok or tuple(payload.keys()) != EXPECTED_HANDOFF_FIELDS:
                handoff_ok = False
        except Exception:  # noqa: BLE001 - fail-closed: 어떤 예외도 불일치로 센다
            handoff_ok = False
    builder.check("registry.default_simulate_blocked", blocked_ok)
    builder.check("registry.forbidden_operations_blocked", forbidden_ok)
    builder.check("registry.manual_handoff_valid", handoff_ok)


def _internal_checks(builder: _ReportBuilder) -> None:
    snapshot = _plain(BUILTIN_SLOT_SNAPSHOT)

    builder.equal("slot.adapter_schema", snapshot["schema"], C.SLOT_CONTRACT_VERSION)
    builder.equal("slot.adapter_schema_contract", snapshot["schema"], C.ADAPTER_SCHEMA)
    builder.equal("slot.draft_label", snapshot["draftLabel"], C.DRAFT_LABEL)
    builder.equal("slot.state_order", snapshot["stateOrder"], list(C.STATE_ORDER))
    builder.equal("slot.state_keys_order", snapshot["stateOrder"], list(C.STATES.keys()))
    builder.equal(
        "slot.state_labels",
        {code: data["label"] for code, data in snapshot["states"].items()},
        _plain(C.STATE_LABELS),
    )
    builder.equal(
        "slot.states",
        snapshot["states"],
        {code: spec.as_contract_dict() for code, spec in C.STATES.items()},
    )
    builder.equal(
        "slot.transitions",
        snapshot["transitions"],
        {code: list(targets) for code, targets in C.TRANSITIONS.items()},
    )
    builder.equal("slot.tools_core", snapshot["tools"], C.tool_core_rows())
    builder.equal(
        "slot.tool_core_fields",
        tuple(snapshot["tools"][0].keys()),
        tuple(C.TOOL_CORE_FIELDS),
    )
    builder.equal(
        "slot.manual_fallbacks",
        {tool["id"]: tool["manualFallback"] for tool in snapshot["tools"]},
        _plain(C.MANUAL_FALLBACKS),
    )
    builder.equal(
        "slot.handoff_fields",
        snapshot["handoffRequiredFields"],
        list(C.MANUAL_HANDOFF_REQUIRED_FIELDS),
    )

    # 지원표 행: 필수 열 존재 + 스냅샷의 상태값·수동 대체 문구와 일치.
    support_rows = [dict(row) for row in C.SUPPORT_MATRIX]
    rows_ok = len(support_rows) == len(snapshot["supportMatrix"])
    if rows_ok:
        for row, expected in zip(support_rows, snapshot["supportMatrix"]):
            if any(not isinstance(row.get(key), str) or not row[key].strip() for key in SUPPORT_ROW_REQUIRED_KEYS):
                rows_ok = False
                break
            for key in ("tool", "category", "officialStatus", "zeroCostDecision", "manualFallback"):
                if row.get(key) != expected[key]:
                    rows_ok = False
    builder.equal(
        "slot.support_matrix_rows",
        snapshot["supportMatrix"],
        [
            {
                key: row.get(key)
                for key in ("tool", "category", "officialStatus", "zeroCostDecision", "manualFallback")
            }
            for row in support_rows
        ],
    )
    builder.check("slot.support_matrix_complete", rows_ok)
    builder.check(
        "slot.support_matrix_sources",
        all(str(row.get("sources", "")).startswith("https://") for row in support_rows),
    )

    _registry_checks(builder)


def _js_checks(builder: _ReportBuilder, js_text: str) -> bool:
    snapshot = _plain(BUILTIN_SLOT_SNAPSHOT)
    try:
        literals = parse_slot_js_literals(js_text)
    except SlotSyncError as exc:
        builder.check("js.parse", False, f"{exc.code}: {exc.message}")
        return False
    builder.check("js.parse", True, f"variables={len(literals)}")
    builder.equal("js.adapter_schema", snapshot["schema"], literals["ADAPTER_SCHEMA"])
    builder.equal("js.draft_label", snapshot["draftLabel"], literals["DRAFT_LABEL"])
    builder.equal("js.state_order", snapshot["stateOrder"], literals["MOCK_ADAPTER_STATE_ORDER"])
    builder.equal("js.states", snapshot["states"], literals["MOCK_ADAPTER_STATES"])
    builder.equal("js.tools", snapshot["tools"], literals["MOCK_TOOLS"])
    expected_transitions = {
        code: list(targets) for code, targets in snapshot["transitions"].items()
    }
    builder.equal("js.transitions", expected_transitions, literals["MOCK_TRANSITIONS"])
    return True


def _finish(
    builder: _ReportBuilder,
    *,
    mode: str,
    js_source: str | None,
    js_compared: bool,
    js_note: str | None = None,
) -> dict[str, Any]:
    failed = sum(1 for entry in builder.checks if not entry["ok"])
    report: dict[str, Any] = {
        "schema": SLOT_SYNC_SCHEMA,
        "ok": failed == 0,
        "mode": mode,
        "slotContractVersion": C.SLOT_CONTRACT_VERSION,
        "jsCompared": js_compared,
        "jsSource": js_source,
        "jsNote": js_note,
        "stopFlag": C.STOP_FLAG,
        "stop": True,
        "costKrw": 0,
        "externalCalls": 0,
        "networkEnabled": False,
        "realPcControl": False,
        "operational": False,
        "syntheticOnly": True,
        "checkCount": len(builder.checks),
        "passedCount": len(builder.checks) - failed,
        "failedCount": failed,
        "checks": builder.checks,
        "mismatches": builder.mismatches,
        "summary": {
            "mode": mode,
            "jsCompared": js_compared,
            "states": len(C.STATES),
            "tools": len(C.TOOLS),
            "transitions": sum(len(targets) for targets in C.TRANSITIONS.values()),
            "supportRows": len(C.SUPPORT_MATRIX),
            "checkCount": len(builder.checks),
            "passedCount": len(builder.checks) - failed,
            "failedCount": failed,
        },
    }
    return report


def verify_slot_contract(js_text: str | None = None, *, js_source: str | None = None) -> dict[str, Any]:
    """슬롯 계약 정합 리포트를 만든다.

    ``js_text`` 가 없으면 내장 스냅샷 검증만 수행한다(``mode="builtin-snapshot"``).
    있으면 JS 리터럴 정적 대조까지 수행한다(``mode="js-static-compare"``).
    """
    builder = _ReportBuilder()
    _internal_checks(builder)
    if isinstance(js_text, str) and js_text.strip():
        _js_checks(builder, js_text)
        return _finish(
            builder,
            mode="js-static-compare",
            js_source=js_source,
            js_compared=True,
        )
    return _finish(
        builder,
        mode="builtin-snapshot",
        js_source=None,
        js_compared=False,
        js_note="JS 파일이 제공되지 않아 내장 스냅샷 검증만 수행했습니다.",
    )


def verify_slot_contract_from_file(js_path: str | None = None) -> dict[str, Any]:
    """JS 파일 경로가 읽히면 정적 대조, 아니면 내장 스냅샷 검증만(FAIL 없음)."""
    if not isinstance(js_path, str) or not js_path.strip():
        return verify_slot_contract(None)
    text = read_js_text(js_path)
    if text is None or not text.strip():
        return verify_slot_contract(None)
    report = verify_slot_contract(text, js_source=js_path)
    return report


def summarize_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """요약 필드만 뽑은 짧은 딕셔너리(전체 check 목록 제외)."""
    return {
        "schema": SLOT_SYNC_SCHEMA,
        "ok": bool(report.get("ok")),
        "mode": report.get("mode"),
        "slotContractVersion": report.get("slotContractVersion"),
        "jsCompared": report.get("jsCompared"),
        "jsSource": report.get("jsSource"),
        "checkCount": report.get("checkCount"),
        "passedCount": report.get("passedCount"),
        "failedCount": report.get("failedCount"),
        "mismatches": list(report.get("mismatches", [])),
        "summary": dict(report.get("summary", {})),
    }


def render_report_text(report: Mapping[str, Any]) -> str:
    """사람이 읽는 요약 텍스트."""
    status = "OK" if report.get("ok") else "FAIL"
    lines = [
        f"slot-sync {status} — mode={report.get('mode')} jsCompared={report.get('jsCompared')} "
        f"checks={report.get('passedCount')}/{report.get('checkCount')} failed={report.get('failedCount')}",
        f"slotContractVersion={report.get('slotContractVersion')} stopFlag={report.get('stopFlag')} "
        f"costKrw={report.get('costKrw')} externalCalls={report.get('externalCalls')}",
    ]
    if report.get("jsSource"):
        lines.append(f"jsSource={report.get('jsSource')}")
    for mismatch in report.get("mismatches", []):
        lines.append(f"  MISMATCH {mismatch.get('check')}: {mismatch.get('detail')}")
    return "\n".join(lines)


__all__ = [
    "SLOT_SYNC_SCHEMA",
    "SLOT_JS_RELPATH",
    "SLOT_JS_BRANCH",
    "SLOT_JS_VARIABLES",
    "SUPPORT_ROW_REQUIRED_KEYS",
    "EXPECTED_HANDOFF_FIELDS",
    "SlotSyncError",
    "BUILTIN_SLOT_SNAPSHOT",
    "builtin_slot_snapshot",
    "extract_js_literal",
    "parse_slot_js_literals",
    "read_js_text",
    "verify_slot_contract",
    "verify_slot_contract_from_file",
    "summarize_report",
    "render_report_text",
]
