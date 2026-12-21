"""STUDIO-MVP-04 MOCK adapter 계약 — 오프라인·합성(가상) 전용.

이 모듈은 4종 도구(Higgsfield, CapCut, Skydive, FFmpeg)의 공식 지원 요약과
MOCK adapter 상태 계약(5종 상태·전이 표·수동 대체/인계 스키마)을 상수와
검증 함수로 고정한다. ``studio-mvp-01-mock-adapter/1`` 슬롯
(``studio_integrations.js``)의 상수·문자열과 정확히 맞춘다.

경계:
* 외부 연결/호출/설치/로그인/결제/실PC 조작 코드 없음(표준 라이브러리만).
* ``STOP=TRUE`` 기본 잠금, 추가 비용 0원, 외부 호출 0건 불변.
* 공식 문서에서 직접 확인하지 못한 항목은 ``미확인(BLOCKED)``으로만 표기하고
  추정하지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

ADAPTER_SCHEMA = "studio-mvp-01-mock-adapter/1"
CONTRACT_SCHEMA = "studio-mvp-04-mock/1"
CONTRACT_ID = "STUDIO-MVP-04-MOCK-ADAPTER"
CONTRACT_VERSION = "1.0.0"
DRAFT_LABEL = "DRAFT (SYNTHETIC)"
STOP_FLAG = "STOP=TRUE"
CURRENCY = "KRW"
ZERO_KRW = 0
ZERO_COST_CEILING_KRW = 0
DEFAULT_BUDGET_LIMIT_KRW = 0
DEFAULT_COST_KRW = 0
UNCONFIRMED_MARKER = "미확인(BLOCKED)"
SYNTHETIC_CREATED_AT = "2026-12-21 12:00 KST"

UNCONNECTED = "UNCONNECTED"
AUTH_REQUIRED = "AUTH_REQUIRED"
ZERO_COST_BLOCKED = "ZERO_COST_BLOCKED"
SIMULATED = "SIMULATED"
APPROVAL_REQUIRED = "APPROVAL_REQUIRED"

STATE_ORDER: tuple[str, ...] = (
    UNCONNECTED,
    AUTH_REQUIRED,
    ZERO_COST_BLOCKED,
    SIMULATED,
    APPROVAL_REQUIRED,
)


@dataclass(frozen=True)
class StateSpec:
    code: str
    label: str
    blocked: bool
    requires_auth: bool
    description: str

    def as_contract_dict(self) -> dict[str, Any]:
        """``studio_integrations.js``의 MOCK_ADAPTER_STATES 항목과 같은 키."""
        return {
            "code": self.code,
            "label": self.label,
            "blocked": self.blocked,
            "requiresAuth": self.requires_auth,
            "description": self.description,
        }


STATES: Mapping[str, StateSpec] = MappingProxyType(
    {
        UNCONNECTED: StateSpec(
            code=UNCONNECTED,
            label="미연결",
            blocked=True,
            requires_auth=False,
            description="외부 도구가 연결되지 않은 초기 상태입니다. 실제 연결 코드는 없습니다.",
        ),
        AUTH_REQUIRED: StateSpec(
            code=AUTH_REQUIRED,
            label="인증 필요",
            blocked=True,
            requires_auth=True,
            description="실제 연결에는 인증이 필요하지만 오프라인·0원 원칙상 인증 호출을 하지 않습니다.",
        ),
        ZERO_COST_BLOCKED: StateSpec(
            code=ZERO_COST_BLOCKED,
            label="0원 원칙 차단",
            blocked=True,
            requires_auth=False,
            description="과금·유료 호출이 필요한 경로는 0원 한도(0원)로 차단합니다.",
        ),
        SIMULATED: StateSpec(
            code=SIMULATED,
            label="모의 실행",
            blocked=False,
            requires_auth=False,
            description="외부 호출 없이 화면 상태만 모의로 보여 주는 상태입니다. STOP 해제·명시 승인 전에는 실행이 차단됩니다.",
        ),
        APPROVAL_REQUIRED: StateSpec(
            code=APPROVAL_REQUIRED,
            label="승인 대기",
            blocked=True,
            requires_auth=False,
            description="모의 결과를 실제 반영처럼 쓰려면 사용자 명시 승인이 필요합니다.",
        ),
    }
)

TRANSITIONS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        UNCONNECTED: (AUTH_REQUIRED, ZERO_COST_BLOCKED, APPROVAL_REQUIRED),
        AUTH_REQUIRED: (UNCONNECTED, ZERO_COST_BLOCKED),
        ZERO_COST_BLOCKED: (UNCONNECTED, APPROVAL_REQUIRED),
        APPROVAL_REQUIRED: (SIMULATED, UNCONNECTED),
        SIMULATED: (APPROVAL_REQUIRED, UNCONNECTED),
    }
)

# 공통 금지 작업: 하나라도 요청되면 게이트 통과 여부와 무관하게 차단한다.
FORBIDDEN_OPERATIONS_COMMON: tuple[str, ...] = (
    "connect",
    "install",
    "login",
    "auth",
    "purchase",
    "pay",
    "execute-local",
    "run-binary",
    "capture-screen",
    "control-pc",
    "click",
    "type-text",
    "send-external",
    "upload-external",
    "download-external",
)


@dataclass(frozen=True)
class ToolSpec:
    tool_id: str
    name: str
    category: str
    purpose: str
    initial_state: str
    manual_fallback: str
    support_status: str
    support_summary: str
    zero_cost_decision: str
    expected_blocked_by: tuple[str, ...]
    constraints: tuple[str, ...]
    manual_steps: tuple[str, ...]
    unconfirmed: tuple[str, ...]
    sources: tuple[str, ...]
    mock_operations: tuple[str, ...]
    forbidden_operations: tuple[str, ...]
    cost_plan_summary: str

    def core_dict(self) -> dict[str, str]:
        """슬롯 MOCK_TOOLS의 핵심 6필드와 같은 키·문자열."""
        return {
            "id": self.tool_id,
            "name": self.name,
            "category": self.category,
            "purpose": self.purpose,
            "initialState": self.initial_state,
            "manualFallback": self.manual_fallback,
        }

    def support_row(self) -> dict[str, str]:
        """공식 지원표 한 행."""
        return {
            "tool": self.name,
            "category": self.category,
            "officialStatus": self.support_status,
            "supportSummary": self.support_summary,
            "costPlan": self.cost_plan_summary,
            "zeroCostDecision": self.zero_cost_decision,
            "domesticAccountLimits": "; ".join(self.unconfirmed),
            "manualFallback": self.manual_fallback,
            "sources": " ".join(self.sources),
        }

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "id": self.tool_id,
            "name": self.name,
            "category": self.category,
            "purpose": self.purpose,
            "initialState": self.initial_state,
            "manualFallback": self.manual_fallback,
            "officialSupport": {
                "status": self.support_status,
                "summary": self.support_summary,
                "verifiedAt": "2026-12-21 03:22 KST",
                "sources": list(self.sources),
                "unconfirmed": list(self.unconfirmed),
            },
            "zeroCostDecision": self.zero_cost_decision,
            "expectedBlockedBy": list(self.expected_blocked_by),
            "constraints": list(self.constraints),
            "manualHandoff": {
                "steps": list(self.manual_steps),
                "costKrw": 0,
                "externalCalls": 0,
                "approvalRequired": True,
            },
            "mockOperations": list(self.mock_operations),
            "forbiddenOperations": list(self.forbidden_operations),
        }


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        tool_id="higgsfield",
        name="Higgsfield",
        category="AI 영상 생성(외부 서비스)",
        purpose="AI 영상 생성 도구 — 이 슬롯은 모의 상태 계약만 다룹니다.",
        initial_state=UNCONNECTED,
        manual_fallback="외부 호출 없이 스토리보드·샷 목록을 수동 작성하고, 영상 클립은 합성 예시 자료로 대체합니다.",
        support_status="OFFICIAL_PLUGIN_PAID_CREDITS",
        support_summary=(
            "OpenAI 공식 플러그인 디렉터리에 Higgsfield 플러그인 등재(공식). 계정 연결이 필요하고, "
            "플러그인·MCP 경유 생성은 플랜과 무관하게 표준 요율 크레딧이 차감된다. 무료 플랜은 웹 전용 "
            "제한 사용이며 플러그인 경유에는 적용되지 않는다. 대한민국 지원 여부는 공식 문서에 명시가 없어 "
            "미확인(BLOCKED)."
        ),
        cost_plan_summary=(
            "플러그인·MCP 경유 생성은 항상 표준 요율 크레딧 차감. Free는 월 크레딧 0·동시 1회·웹 전용. "
            "Starter $19/mo billed yearly, Plus $30~59/mo, Ultra $45~129/mo(기간 한정가, VAT 별도)."
        ),
        zero_cost_decision=ZERO_COST_BLOCKED,
        expected_blocked_by=(AUTH_REQUIRED, ZERO_COST_BLOCKED, APPROVAL_REQUIRED, "STOP_ACTIVE"),
        constraints=(
            "실제 연결·로그인·인증·쿠키 접근 금지(작업 제약)",
            "유료 크레딧·결제 금지(0원)",
            "플러그인 경유 생성은 항상 크레딧 차감 → 0원 한도에서 차단",
            "수동 대체: 스토리보드·샷 목록 수동 작성 + 합성 예시 자료 사용",
        ),
        manual_steps=(
            "외부 호출 없이 스토리보드·샷 목록을 수동으로 작성한다.",
            "영상 클립은 합성 예시 자료(로컬 테스트 패턴 등)로 대체한다.",
            "결과물에는 'DRAFT (SYNTHETIC)'와 출처·가상 표시를 붙인다.",
        ),
        unconfirmed=(
            "대한민국 계정/지역에서 플러그인 설치·생성이 허용되는지 — 공식 문서에 한국 명시 없음 → 미확인(BLOCKED).",
            "ChatGPT 내 voiceover/오디오 생성 가능 여부 — OpenAI 플러그인 페이지와 Higgsfield Help Center가 상충 → 미확인(BLOCKED).",
            "실제 계정 구독 상태·잔여 크레딧·플러그인 설치 여부 — 연결·로그인하지 않아 미확인(BLOCKED).",
            "플러그인 경유 특정 생성의 정확한 크레딧 견적 — 실연결 없이는 확정 불가 → 미확인(BLOCKED).",
        ),
        sources=(
            "https://openai.com/business/plugins/higgsfield/",
            "https://chatgpt.com/plugins/plugin_asdk_app_6a3293e129088191abf0875820e839da",
            "https://higgsfield.ai/creator-hub/help-center/integrations/how-do-i-connect-higgsfield-to-ai-agent",
            "https://higgsfield.ai/creator-hub/help-center/integrations/what-is-higgsfield-mcp",
            "https://higgsfield.ai/pricing",
        ),
        mock_operations=("storyboard", "shot-list", "mock-generation-plan"),
        forbidden_operations=("generate-paid", "use-credits"),
        ),
    ToolSpec(
        tool_id="capcut",
        name="CapCut",
        category="영상 편집(설치형·앱)",
        purpose="영상 편집 도구 — 설치·로그인 없이 모의 상태만 표시합니다.",
        initial_state=UNCONNECTED,
        manual_fallback="설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체합니다.",
        support_status="OFFICIAL_PLUGIN_US_STORE_ONLY",
        support_summary=(
            "CapCut 공식 ChatGPT 플러그인 존재(OpenAI Plugins 등재). 공식 페이지는 'ChatGPT plugin store "
            "(US only)'라고 명시하고, 미국 외에는 PC ChatGPT 데스크톱 앱 Codex 모드에서 설치 프롬프트를 "
            "붙여넣는 경로만 안내한다. 대한민국에서의 실제 설치·계정 연결·지원 범위는 공식 문서에 한국 "
            "명시가 없어 미확인(BLOCKED)."
        ),
        cost_plan_summary=(
            "러프컷 무료. 자막·이미지/영상 생성은 제한 무료 후 CapCut 구독+크레딧 필요. "
            "CapCut Free $0, Pro $19.99/mo(월 1,200 AI 크레딧), Ultra $79/mo(월 8,645 크레딧). ChatGPT와 별도 요금제."
        ),
        zero_cost_decision=ZERO_COST_BLOCKED,
        expected_blocked_by=(AUTH_REQUIRED, ZERO_COST_BLOCKED, APPROVAL_REQUIRED, "STOP_ACTIVE"),
        constraints=(
            "설치·로그인·인증 금지(작업 제약)",
            "자막·이미지/영상 생성은 제한 무료 후 구독·크레딧 필요 → 0원 한도에서 차단",
            "Codex 모드·데스크톱 앱 필요(PC 전용). 모바일·웹은 러프컷·템플릿만",
            "수동 대체: 설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체",
        ),
        manual_steps=(
            "CapCut 설치·로그인·프롬프트 설치 없이 진행한다.",
            "6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체 산출물을 만든다.",
            "편집이 꼭 필요하면 합성 클립(테스트 패턴)과 수동 편집 계획 표로 대체한다.",
        ),
        unconfirmed=(
            "대한민국에서의 플러그인 스토어 노출·프롬프트 설치·CapCut 계정 연결 허용 여부 — 공식 문서는 US only/Outside US 경로만 명시 → 미확인(BLOCKED).",
            "대상 ChatGPT 계정의 플랜·Codex 모드 접근 권한 — 로그인하지 않아 미확인(BLOCKED).",
            "한국어 자동 자막 지원 여부·품질 — 공식 문서에 한국어 명시 없음 → 미확인(BLOCKED).",
            "실제 무료 사용 한도·잔여 CapCut 크레딧·구독 상태 → 미확인(BLOCKED).",
        ),
        sources=(
            "https://www.capcut.com/mcp/chatgpt",
            "https://chatgpt.com/plugins/plugin_asdk_app_6af426e55dd48191a33a7827d92c12dd",
            "https://www.capcut.com/resource/how-to-use-capcut-in-chatgpt",
            "https://www.capcut.com/pricing",
        ),
        mock_operations=("edit-plan", "caption-plan", "rough-cut-plan"),
        forbidden_operations=("export-video", "use-credits"),
    ),
    ToolSpec(
        tool_id="skydive",
        name="Skydive",
        category="외부 연동 도구(모의)",
        purpose="외부 연동 도구 — 실제 호출 0건.",
        initial_state=UNCONNECTED,
        manual_fallback="수동 인계서와 체크리스트로 대체하고, 결과 점수는 3단계 가중 평가 표에 기록합니다.",
        support_status="OPENAI_DESKTOP_PROMO_UNCONFIRMED",
        support_summary=(
            "OpenAI Skydive는 ChatGPT 데스크톱 앱에서 음성·텍스트로 PC를 조작·안내하는 공식 computer-use "
            "기능이다(2026-12-14 공개, 2026-12-18 Windows 지원). Windows 10 2004(빌드 19041)+/Windows 11, "
            "macOS 26+에서 동작. ChatGPT Plus 홀리데이 프로모(2027-01-02 10:00 PT까지 주 60분, Default 속도)는 "
            "EEA·영국·스위스 외 Plus 대상이며 eligible users/regions에 순차 롤아웃 중. 실제 계정 활성화 "
            "여부·대한민국 롤아웃 도달 여부는 확인하지 않아 미확인(BLOCKED)."
        ),
        cost_plan_summary=(
            "일반 유료 사용은 플랜 포함 사용량/크레딧 차감(Default 속도 분당 50 크레딧). "
            "홀리데이 프로모 무료 주 60분은 자격·지역·롤아웃 미확인."
        ),
        zero_cost_decision=ZERO_COST_BLOCKED,
        expected_blocked_by=(AUTH_REQUIRED, ZERO_COST_BLOCKED, APPROVAL_REQUIRED, "STOP_ACTIVE"),
        constraints=(
            "실제 Windows PC 접근·캡처·조작 금지(공식 Skydive 포함) — 작업 제약",
            "실제 계정 로그인·활성화 확인 금지",
            "프로모 무료 시간도 자격·지역·롤아웃 미확인이며 실PC 조작을 수반하므로 차단",
            "수동 대체: 수동 인계서·체크리스트로 대체하고 결과 점수는 3단계 가중 평가 표에 기록",
        ),
        manual_steps=(
            "PC 화면 캡처·조작 없이 수동 인계서와 체크리스트를 작성한다.",
            "평가가 필요하면 결과 점수를 3단계 가중 평가 표에 수동으로 기록한다.",
            "실제 계정 활성화·프로모 자격은 사용자가 별도로 확인할 때까지 미확인(BLOCKED)으로 둔다.",
        ),
        unconfirmed=(
            "실제 계정 활성화 여부 — 플랜, 사이드바 Skydive 노출, 홀리데이 프로모 자격을 로그인·앱 설치 없이 확인하지 않음 → 미확인(BLOCKED).",
            "대한민국이 'supported ChatGPT regions'·프로모 롤아웃 대상인지 — 공식 문서에 한국 명시 없음 → 미확인(BLOCKED).",
            "이 작업 환경(Linux 컨테이너)에서 실행 가능 여부 — 미지원·실행 금지(Windows 실PC 조작 금지) → 미검증(BLOCKED).",
        ),
        sources=(
            "https://openai.com/index/meet-skydive/",
            "https://learn.chatgpt.com/docs/features/skydive",
            "https://help.openai.com/en/articles/20001753-skydive-holiday-promo",
            "https://help.openai.com/en/articles/20001745",
        ),
        mock_operations=("manual-checklist", "weighted-score-sheet"),
        forbidden_operations=("screen-capture", "control-mouse", "control-keyboard"),
    ),
    ToolSpec(
        tool_id="ffmpeg",
        name="FFmpeg",
        category="로컬 영상 변환(설치 필요)",
        purpose="로컬 영상 변환 도구 — 설치·실행 코드 0줄.",
        initial_state=UNCONNECTED,
        manual_fallback="설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체합니다.",
        support_status="LOCAL_OPEN_SOURCE_LOCAL_PROBE_OK",
        support_summary=(
            "FFmpeg는 공식 ChatGPT 플러그인·계정 연동이 없는 로컬 오픈소스 CLI/라이브러리다(LGPL 2.1+, "
            "일부 GPL 2+). 이 작업 환경(Linux 컨테이너)에서 ffmpeg n9.0.2-17로 합성 3초 테스트 영상 "
            "생성·편집·트림·프레임 추출을 실측 성공했다. Windows 실PC는 미검증(BLOCKED)."
        ),
        cost_plan_summary=(
            "로컬 CLI, 계정·요금 없음(costKrw=0). 최신 안정 9.1 'Gauss'(2026-11-20). "
            "이 모듈에는 설치·실행 코드 0줄이며 로컬 실측은 별도 증거로만 둔다."
        ),
        zero_cost_decision="COST_ZERO_LOCAL_ONLY",
        expected_blocked_by=(UNCONNECTED, "STOP_ACTIVE", APPROVAL_REQUIRED),
        constraints=(
            "이 슬롯에는 설치·실행 코드 0줄 — 실측은 별도 ffmpeg_probe 증거로만 보관",
            "로컬 비용 0원·외부 네트워크 호출 없음",
            "로컬 빌드가 GPL 구성(--enable-gpl, libx264 포함)이므로 배포·상용 제품 편입 시 라이선스 검토 필요",
            "수동 대체: 설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드",
        ),
        manual_steps=(
            "설치·변환이 허용되지 않은 환경에서는 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체한다.",
            "이 작업 환경에서 실측한 명령·해시·ffprobe 결과는 ffmpeg_probe 증거로 보존하며, Windows 실PC 결과와 혼동하지 않는다.",
        ),
        unconfirmed=(
            "Windows 실PC에서의 FFmpeg 실행·빌드 구성·경로 — 이번 실측은 Linux 컨테이너만 수행 → 미확인(BLOCKED).",
            "ChatGPT 격리 환경의 기존 '합성 MP4 3초 편집 성공'은 이전 증거이며 이 모듈에서 재검증한 것은 아님.",
            "한국어 자막 렌더링 등 폰트 의존 기능 — 실측 범위 밖.",
        ),
        sources=(
            "https://ffmpeg.org/",
            "https://ffmpeg.org/download.html",
            "https://ffmpeg.org/legal.html",
        ),
        mock_operations=("trim-plan", "frame-plan", "edit-plan"),
        forbidden_operations=("exec-transcode", "install-binary"),
    ),
)

TOOLS_BY_ID: Mapping[str, ToolSpec] = MappingProxyType({t.tool_id: t for t in TOOLS})
_TOOLS_BY_NAME: Mapping[str, ToolSpec] = MappingProxyType({t.name.lower(): t for t in TOOLS})

# ---------------------------------------------------------------------------
# studio-mvp-01 슬롯 계약 대조용 상수(slot_sync.py가 studio_integrations.js와
# 정적 대조할 때 쓰는 정본 값). 모두 아래 STATES/TOOLS에서 파생한다.
# ---------------------------------------------------------------------------

SLOT_CONTRACT_VERSION = ADAPTER_SCHEMA
TOOL_CORE_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "category",
    "purpose",
    "initialState",
    "manualFallback",
)
STATE_LABELS: Mapping[str, str] = MappingProxyType(
    {code: spec.label for code, spec in STATES.items()}
)
MANUAL_FALLBACKS: Mapping[str, str] = MappingProxyType(
    {tool.tool_id: tool.manual_fallback for tool in TOOLS}
)
SUPPORT_MATRIX: tuple[Mapping[str, str], ...] = tuple(
    MappingProxyType(tool.support_row()) for tool in TOOLS
)


def tool_core_rows() -> list[dict[str, str]]:
    """4종 도구 슬롯 핵심 6필드 목록(``MOCK_TOOLS`` 와 같은 키)."""
    return [tool.core_dict() for tool in TOOLS]

INVARIANTS: Mapping[str, Any] = MappingProxyType(
    {
        "stop": True,
        "stopFlag": STOP_FLAG,
        "costLimitKrw": 0,
        "budgetLimitKrw": 0,
        "externalCalls": 0,
        "authCalls": 0,
        "installCode": False,
        "cookieAccess": False,
        "realPcControl": False,
        "paidCreditsUsed": False,
        "externalTransmission": 0,
        "approvalDefault": False,
        "failClosed": True,
    }
)

# ---------------------------------------------------------------------------
# 수동 인계 계약
# ---------------------------------------------------------------------------

MANUAL_HANDOFF_REQUIRED_FIELDS: tuple[str, ...] = (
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

MANUAL_HANDOFF_FIELD_RULES: Mapping[str, str] = MappingProxyType(
    {
        "handoffId": "고유 문자열(예: HO-HIGGSFIELD-001)",
        "toolId": "higgsfield | capcut | skydive | ffmpeg",
        "createdAt": "작성 시각 표시 문자열",
        "requestedBy": "요청 주체(예: pickle-1)",
        "purpose": "사람이 수행할 작업 설명",
        "inputs": "합성(가상) 자료 목록. 실제 개인정보·비밀값·계정 자격증명 금지",
        "expectedOutputs": "사람이 만들 산출물 목록",
        "manualSteps": "사람이 직접 수행할 수 있는 단계 목록. 도구 설치·로그인·유료 결제를 지시하지 않는다",
        "costKrw": "항상 0 (추가 비용 0원)",
        "externalCalls": "항상 0 (외부 전송 없음)",
        "approvalRequired": "항상 true",
        "approvalId": "승인 레코드 식별자(예: AP-HIGGSFIELD-001)",
        "stopFlag": "항상 'STOP=TRUE'",
    }
)

FORBIDDEN_HANDOFF_CONTENT: tuple[str, ...] = (
    "비밀번호",
    "인증번호",
    "쿠키·세션 토큰",
    "API 키",
    "결제 카드 정보",
    "실제 개인정보(이름·연락처·주소 등)",
    "확인되지 않은 스펙·가격·국내 지원 여부 단정",
)

# 민감값 감지(값은 저장하지 않고 유형만 검사한다).
#
# G-07: 유니코드 구분자(U+2010~U+2015 대시·NBSP/전각 공백·전각 숫자·제로폭)를
# ASCII로 정규화한 사본을 함께 검사한다(``normalize_scan_text``).
# G-09: ``long_token``은 한글(\w)과 영숫자 사이에서 ``\b``가 성립하지 않으므로
# ASCII 영숫자 전용 경계(``(?<![A-Za-z0-9])`` / ``(?![A-Za-z0-9])``)를 쓴다.
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("rrn", re.compile(r"(?<!\d)\d{6}[- .]?\d{7}(?!\d)")),
    ("card", re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\d+])\+\d{1,3}[\s.\-]?\(?\d{1,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\d+])(?:\+?82)[\s.\-]?\(?0?\d{1,2}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{4}(?!\d)")),
    (
        "api_key",
        re.compile(
            r"(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_\-]{10,}"
            r"|AIza[0-9A-Za-z_\-]{10,}|AKIA[0-9A-Z]{16})"
        ),
    ),
    ("long_token", re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{32,}(?![A-Za-z0-9])")),
    ("secret_kv", re.compile(r"(?:password|passwd|token|secret|api[_ -]?key)\s*[:=]\s*\S{3,}", re.IGNORECASE)),
)

# 자격증명 단어 자체가 인계서에 들어오면 금지 내용으로 본다.
CREDENTIAL_TERMS: tuple[str, ...] = (
    "비밀번호",
    "패스워드",
    "인증번호",
    "쿠키",
    "세션 토큰",
    "API 키",
    "액세스 키",
    "결제 카드",
    "카드 번호",
)

# 사람에게 설치·로그인·결제·실PC 조작을 지시하는 명령형 문구.
# G-08: 해요체(해 주세요/해주세요)·해야 합니다·필요합니다·클릭/실행/연결/진행 변형까지
# 같은 어근 + 명령형 종결 조합으로 확장한다(부정형 "설치·로그인 없이 …"는 통과).
_INSTRUCTION_ROOT = r"(?:설치|로그인|결제|구매|다운로드|캡처|조작|입력|실행|클릭|연결|진행|접속)"
FORBIDDEN_INSTRUCTION_PATTERN = re.compile(
    _INSTRUCTION_ROOT
    + r"(?:"
    + r"\s*(?:해\s*주세요|해주세요|하세요|하십시오|하시오|하시기\s*바랍니다|하시기\s*바람"
    + r"|하기\s*바랍니다|기\s*바랍니다|하라|해라|합니다|할\s*것)"
    + r"|\s*해야\s*합니다?"
    + r"|\s*(?:이|가)?\s*필요합니다"
    + r")"
)

# N-04: '진행' 어근 바로 앞에 부정 부사가 붙은 문장(예: "로그인 없이 진행합니다")은
# 지시가 아니라 부정형 선언으로 보고 예외한다. 다른 어근(설치·로그인·결제·실행·캡처·연결 등)은
# 부정형 문맥이라도 계속 차단해 H-14 금지 지시 탐지 우회를 막는다.
_NEGATED_PROGRESS_PREFIX = re.compile(
    r"(?:없이|없는\s*(?:상태로|채로)|않고|안\s*하고|하지\s*않고|필요\s*없이|필요없이|불필요하게)"
    r"(?:\s*,?\s*(?:바로|그대로|즉시|먼저|계속|그냥|곧))?"
    r"\s*,?\s*$"
)
_SENTENCE_BOUNDARY = re.compile(r"[\n.!?。…;]")


def find_forbidden_instruction(text: str) -> str | None:
    """manualSteps 문장에서 금지된 지시 문구를 찾는다(H-14). 없으면 ``None``.

    N-04: 지시 어근 중 ``진행`` 이 부정 부사(``없이``·``않고``·``안 하고`` 등) **바로 뒤에**
    온 경우만 예외로 둔다(예: "로그인 없이 진행합니다"). 문장 앞쪽에 부정 표현이 있지만
    어근 바로 앞은 아닌 경우(예: "로그인 없이 결제 진행합니다")는 예외하지 않는다.
    """
    if not isinstance(text, str):
        return None
    for match in FORBIDDEN_INSTRUCTION_PATTERN.finditer(text):
        matched = match.group(0)
        if matched.startswith("진행"):
            prefix = _SENTENCE_BOUNDARY.split(text[: match.start()])[-1]
            if _NEGATED_PROGRESS_PREFIX.search(prefix):
                continue
        return matched
    return None


def _build_scan_translation() -> dict[int, str]:
    """유니코드 구분자·전각 문자를 ASCII로 접는 표(표준 라이브러리만 사용)."""
    table: dict[int, str] = {}
    for code in range(0xFF01, 0xFF5F):  # 전각 ASCII(＋, ０~９, Ａ~Ｚ, ａ~ｚ 등)
        table[code] = chr(code - 0xFEE0)
    for code in (
        0x00A0, 0x1680, 0x202F, 0x205F, 0x3000,
        0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200A,
    ):
        table[code] = " "
    for code in (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212, 0xFE58, 0xFE63, 0x2043):
        table[code] = "-"
    for code in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF):
        table[code] = ""
    return table


_SCAN_TRANSLATION: Mapping[int, str] = MappingProxyType(_build_scan_translation())


def normalize_scan_text(text: str) -> str:
    """민감값 스캔용 정규화: 전각→ASCII, 유니코드 대시/공백→ASCII, 제로폭 제거."""
    if not isinstance(text, str):
        return ""
    return text.translate(_SCAN_TRANSLATION)


@dataclass(frozen=True)
class ManualHandoff:
    handoff_id: str
    tool_id: str
    created_at: str
    requested_by: str
    purpose: str
    inputs: tuple[str, ...]
    expected_outputs: tuple[str, ...]
    manual_steps: tuple[str, ...]
    cost_krw: Any = 0
    external_calls: Any = 0
    approval_required: Any = True
    approval_id: str = ""
    stop_flag: str = STOP_FLAG

    def as_contract_dict(self) -> dict[str, Any]:
        return {
            "handoffId": self.handoff_id,
            "toolId": self.tool_id,
            "createdAt": self.created_at,
            "requestedBy": self.requested_by,
            "purpose": self.purpose,
            "inputs": list(self.inputs),
            "expectedOutputs": list(self.expected_outputs),
            "manualSteps": list(self.manual_steps),
            "costKrw": self.cost_krw,
            "externalCalls": self.external_calls,
            "approvalRequired": self.approval_required,
            "approvalId": self.approval_id,
            "stopFlag": self.stop_flag,
        }


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    code: str
    errors: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "code": self.code, "errors": list(self.errors)}


def _is_zero(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0


def _depth_exceeded(value: Any, depth: int = 0, limit: int = 32) -> bool:
    if depth > limit:
        return True
    if isinstance(value, Mapping):
        return any(_depth_exceeded(item, depth + 1, limit) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_depth_exceeded(item, depth + 1, limit) for item in value)
    return False


def _walk_strings(value: Any, depth: int = 0) -> list[str]:
    if depth > 32:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        out: list[str] = []
        for key, item in value.items():
            if isinstance(key, str):
                out.append(key)
            out.extend(_walk_strings(item, depth + 1))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_walk_strings(item, depth + 1))
        return out
    return []


def scan_sensitive_types(payload: Any) -> list[str]:
    """합성 필드에 민감해 보이는 값이 있으면 유형 이름만 돌려준다."""
    found: set[str] = set()
    for text in _walk_strings(payload):
        normalized = normalize_scan_text(text)
        for name, pattern in SENSITIVE_PATTERNS:
            if pattern.search(text) or (normalized != text and pattern.search(normalized)):
                found.add(name)
        for term in CREDENTIAL_TERMS:
            if term in text or term in normalized:
                found.add("credential_term")
    return sorted(found)


def validate_manual_handoff(payload: Any) -> ValidationResult:
    """수동 인계서 페이로드를 계약대로 검증한다(fail-closed)."""
    if not isinstance(payload, Mapping):
        return ValidationResult(False, "INVALID_HANDOFF", ("수동 인계서는 JSON 객체여야 합니다.",))

    errors: list[str] = []
    for field_name in MANUAL_HANDOFF_REQUIRED_FIELDS:
        if field_name not in payload:
            errors.append(f"필수 필드가 없습니다: {field_name}")

    # G-10: 계약 13필드 외 여분 필드는 거부한다(깊게 숨긴 민감값 스캔 우회 차단).
    allowed_fields = set(MANUAL_HANDOFF_REQUIRED_FIELDS)
    for key in payload.keys():
        if key not in allowed_fields:
            errors.append(f"허용되지 않은 필드입니다: {key}")
    if not errors and _depth_exceeded(payload):
        errors.append("중첩 깊이가 허용 한도(32)를 초과했습니다.")

    if errors:
        return ValidationResult(False, "INVALID_HANDOFF", tuple(errors))

    text_fields = ("handoffId", "toolId", "createdAt", "requestedBy", "purpose", "approvalId", "stopFlag")
    for field_name in text_fields:
        value = payload.get(field_name)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field_name}는 비어 있지 않은 문자열이어야 합니다.")

    for field_name in ("inputs", "expectedOutputs", "manualSteps"):
        value = payload.get(field_name)
        if not isinstance(value, (list, tuple)):
            errors.append(f"{field_name}는 문자열 목록이어야 합니다.")
            continue
        for index, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                errors.append(f"{field_name}[{index}]는 비어 있지 않은 문자열이어야 합니다.")
        if field_name == "manualSteps" and len(value) == 0:
            errors.append("manualSteps는 최소 1개 이상이어야 합니다.")

    tool_id = payload.get("toolId")
    tool_ok = isinstance(tool_id, str) and tool_id in TOOLS_BY_ID

    if not _is_zero(payload.get("costKrw")):
        errors.append("costKrw는 항상 0이어야 합니다(추가 비용 0원).")
    if not _is_zero(payload.get("externalCalls")):
        errors.append("externalCalls는 항상 0이어야 합니다(외부 전송 없음).")
    if payload.get("approvalRequired") is not True:
        errors.append("approvalRequired는 항상 true여야 합니다.")
    if payload.get("stopFlag") != STOP_FLAG:
        errors.append(f"stopFlag는 항상 '{STOP_FLAG}'여야 합니다.")

    sensitive_types = scan_sensitive_types(payload)
    if sensitive_types:
        errors.append("민감해 보이는 값이 감지되었습니다: " + ", ".join(sensitive_types))

    steps = payload.get("manualSteps")
    if isinstance(steps, (list, tuple)):
        for index, step in enumerate(steps):
            if find_forbidden_instruction(step) is not None:
                errors.append(f"manualSteps[{index}]에 금지된 지시 문구가 있습니다(설치·로그인·결제·조작 지시 금지).")

    if errors:
        if sensitive_types:
            return ValidationResult(False, "FORBIDDEN_CONTENT", tuple(errors))
        if not tool_ok and isinstance(tool_id, str):
            return ValidationResult(False, "INVALID_TOOL", tuple(errors))
        return ValidationResult(False, "INVALID_HANDOFF", tuple(errors))

    if not tool_ok:
        return ValidationResult(False, "INVALID_TOOL", (f"등록되지 않은 toolId입니다: {tool_id}",))
    return ValidationResult(True, "OK", ())


# ---------------------------------------------------------------------------
# 조회 도우미
# ---------------------------------------------------------------------------


def get_tool(tool_id_or_name: Any) -> ToolSpec | None:
    """도구 id('higgsfield') 또는 이름('Higgsfield', 대소문자 무시)으로 스펙을 찾는다."""
    if not isinstance(tool_id_or_name, str):
        return None
    key = tool_id_or_name.strip()
    if key in TOOLS_BY_ID:
        return TOOLS_BY_ID[key]
    return _TOOLS_BY_NAME.get(key.lower())


def list_tool_ids() -> tuple[str, ...]:
    return tuple(t.tool_id for t in TOOLS)


def support_matrix() -> list[dict[str, str]]:
    """4종 도구 공식 지원표(문서·시트 보고용)."""
    return [dict(row) for row in SUPPORT_MATRIX]


def contract_summary() -> dict[str, Any]:
    """기계 판독용 계약 요약(직렬화 가능)."""
    return {
        "schema": ADAPTER_SCHEMA,
        "contractSchema": CONTRACT_SCHEMA,
        "contractId": CONTRACT_ID,
        "version": CONTRACT_VERSION,
        "label": DRAFT_LABEL,
        "syntheticOnly": True,
        "operational": False,
        "stopFlag": STOP_FLAG,
        "invariants": dict(INVARIANTS),
        "stateOrder": list(STATE_ORDER),
        "states": {code: spec.as_contract_dict() for code, spec in STATES.items()},
        "transitions": {code: list(targets) for code, targets in TRANSITIONS.items()},
        "tools": [tool.as_contract_dict() for tool in TOOLS],
        "manualHandoff": {
            "requiredFields": list(MANUAL_HANDOFF_REQUIRED_FIELDS),
            "fieldRules": dict(MANUAL_HANDOFF_FIELD_RULES),
            "forbiddenContent": list(FORBIDDEN_HANDOFF_CONTENT),
        },
    }


__all__ = [
    "ADAPTER_SCHEMA",
    "CONTRACT_SCHEMA",
    "CONTRACT_ID",
    "CONTRACT_VERSION",
    "DRAFT_LABEL",
    "STOP_FLAG",
    "CURRENCY",
    "ZERO_KRW",
    "ZERO_COST_CEILING_KRW",
    "DEFAULT_BUDGET_LIMIT_KRW",
    "DEFAULT_COST_KRW",
    "UNCONFIRMED_MARKER",
    "SYNTHETIC_CREATED_AT",
    "UNCONNECTED",
    "AUTH_REQUIRED",
    "ZERO_COST_BLOCKED",
    "SIMULATED",
    "APPROVAL_REQUIRED",
    "STATE_ORDER",
    "STATES",
    "TRANSITIONS",
    "FORBIDDEN_OPERATIONS_COMMON",
    "StateSpec",
    "ToolSpec",
    "TOOLS",
    "TOOLS_BY_ID",
    "SLOT_CONTRACT_VERSION",
    "TOOL_CORE_FIELDS",
    "STATE_LABELS",
    "MANUAL_FALLBACKS",
    "SUPPORT_MATRIX",
    "tool_core_rows",
    "INVARIANTS",
    "MANUAL_HANDOFF_REQUIRED_FIELDS",
    "MANUAL_HANDOFF_FIELD_RULES",
    "FORBIDDEN_HANDOFF_CONTENT",
    "SENSITIVE_PATTERNS",
    "CREDENTIAL_TERMS",
    "FORBIDDEN_INSTRUCTION_PATTERN",
    "find_forbidden_instruction",
    "normalize_scan_text",
    "ManualHandoff",
    "ValidationResult",
    "scan_sensitive_types",
    "validate_manual_handoff",
    "get_tool",
    "list_tool_ids",
    "support_matrix",
    "contract_summary",
]
