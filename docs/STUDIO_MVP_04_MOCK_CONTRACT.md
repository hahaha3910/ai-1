# STUDIO-MVP-04 MOCK adapter 계약 — Higgsfield · CapCut · Skydive · FFmpeg

- 문서 ID: `STUDIO-MVP-04-MOCK-CONTRACT`
- 계약 스키마: `studio-mvp-01-mock-adapter/1` (슬롯 `studio_integrations.js` 호환), 모듈 계약 `studio-mvp-04-mock/1`, 버전 `1.0.0`
- 과제: `GPT-LAB-1220-STUDIO-MVP-04` 선행 구현 (`vooy-1` 담당 `OPEN` 지속 → `pickle-1` 격리 브랜치 선행 구현)
- 브랜치: `feat/studio-mvp-04-mock-1221` (`origin/main@0bddb7a` 분기, `main`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/d-collector-prep-1221@7136664` 무수정)
- 상태: `DRAFT (SYNTHETIC)` · `operational=false` · `syntheticOnly=true`
- 경계: **0원 · `STOP=TRUE` 불변 · 외부 연결/호출/인증/설치/결제/실PC 조작 0 · 외부 전송 0 · 로컬 실행 0**
- 준비 초안: `work/studio-mvp-04-prep/` (공식 지원표·MOCK 계약 초안·FFmpeg 로컬 프로브, 침묵 시트 아님·로컬 산출물)

---

## 1. 목적과 경계

4종 도구 **Higgsfield · CapCut · Skydive · FFmpeg**의 공식 지원 요약과, 실제 외부 호출 없이
화면 상태만 다루는 **MOCK adapter 계약**을 파이썬 모듈로 구현했다. 운영/외부 호출 코드는
미연결이며 허용 목록을 확대하지 않았다.

포함:
- 5종 상태(`UNCONNECTED`, `AUTH_REQUIRED`, `ZERO_COST_BLOCKED`, `SIMULATED`, `APPROVAL_REQUIRED`)
- 상태 전이 표, 게이트 판정(fail-closed), 예산 확인(0원 기본 차단)
- 명시 승인 원장·만료·철회 즉시 차단
- 수동 대체 안내·수동 인계서(Manual Handoff) 페이로드 스키마와 검증
- 4종 MOCK 어댑터(`ToolAdapter` 프로토콜) — 외부 호출 0, 로컬 실행 0

제외(코드 0건):
- 실제 외부 연결·API 호출, 설치, 로그인/OAuth, 쿠키·세션 접근
- 유료 크레딧·결제, Windows 실PC(화면 캡처·마우스·키보드 조작, 공식 Skydive 포함)
- 외부 전송·실발송, 운영 반영, `main` 병합

표준 라이브러리만 사용한다(`dataclasses`, `datetime`, `math`, `re`, `types`, `typing`).
네트워크·프로세스 실행·동적 실행(`eval`/`exec`) import·호출은 없다.

---

## 2. 5종 상태

| 상태 코드 | 라벨 | `blocked` | `requiresAuth` | 설명 |
|---|---|---:|---:|---|
| `UNCONNECTED` | 미연결 | true | false | 외부 도구가 연결되지 않은 초기 상태입니다. 실제 연결 코드는 없습니다. |
| `AUTH_REQUIRED` | 인증 필요 | true | true | 실제 연결에는 인증이 필요하지만 오프라인·0원 원칙상 인증 호출을 하지 않습니다. |
| `ZERO_COST_BLOCKED` | 0원 원칙 차단 | true | false | 과금·유료 호출이 필요한 경로는 0원 한도(0원)로 차단합니다. |
| `SIMULATED` | 모의 실행 | false | false | 외부 호출 없이 화면 상태만 모의로 보여 주는 상태입니다. STOP 해제·명시 승인 전에는 실행이 차단됩니다. |
| `APPROVAL_REQUIRED` | 승인 대기 | true | false | 모의 결과를 실제 반영처럼 쓰려면 사용자 명시 승인이 필요합니다. |

초기 레지스트리(`policy.create_registry()`): 4종 모두 `UNCONNECTED`, `stop=true`,
`approved=false`, `budgetLimitKrw=0`, `externalCalls=0`, `installCode=false`.

---

## 3. 상태 전이

```text
UNCONNECTED ──▶ AUTH_REQUIRED | ZERO_COST_BLOCKED | APPROVAL_REQUIRED
AUTH_REQUIRED ──▶ UNCONNECTED | ZERO_COST_BLOCKED
ZERO_COST_BLOCKED ──▶ UNCONNECTED | APPROVAL_REQUIRED
APPROVAL_REQUIRED ──▶ SIMULATED | UNCONNECTED
SIMULATED ──▶ APPROVAL_REQUIRED | UNCONNECTED
```

`policy.transition_state(tool_id, from_state, to_state, context)` 규칙:
1. 미등록 도구 → `UNKNOWN_TOOL`(상태 유지)
2. 미등록 상태·비문자열 상태 → `INVALID_STATE`
3. `stop === true`(생략·비boolean 기본값 true) → 모든 전이를 `STOP_ACTIVE`로 거부
4. 같은 상태 또는 표에 없는 전이 → `INVALID_TRANSITION`
5. `to_state == SIMULATED`일 때만: 비용·예산이 잘못되었거나 `costKrw > budgetLimitKrw` → `ZERO_COST_BLOCKED`,
   `approved !== true` → `APPROVAL_REQUIRED`
6. 통과 시 `ok=true`, `code='OK'`, `state=to_state`, `allowed=(to_state == SIMULATED)`, `externalCalls=0`

`STOP=TRUE`이면 `APPROVAL_REQUIRED → SIMULATED`도 막힌다. `SIMULATED`로 들어가는 문은
**STOP 해제(별도 결정) + 명시 승인 + 0원** 세 가지를 동시에 만족할 때만 열린다.

---

## 4. 게이트 판정 (fail-closed)

### 4-1. 컨텍스트 정규화 (`policy.normalize_context`)

| 필드 | 기본값 | 규칙 |
|---|---|---|
| `stop` | `true` | boolean이 아니거나 생략되면 `true`(fail-closed) |
| `approved` | `false` | 정확히 `true`일 때만 승인(1, "true", truthy 불인정) |
| `costKrw` | `0` | 유한한 0 이상 숫자가 아니면(음수·bool·NaN·Inf·문자열) `invalidCost=true`, 값 0 |
| `budgetLimitKrw` | `0` | 유한한 0 이상 숫자가 아니면 `invalidBudget=true`, 값 0 |

`cost_krw` / `budget_limit_krw` snake_case 키도 받는다. 컨텍스트가 객체가 아니면 빈 객체로 보고 STOP.

### 4-2. 차단 사유 수집 순서 (`blockedBy`)

1. 도구 미등록 → `UNKNOWN_TOOL`
2. 상태 미등록 → `INVALID_STATE`
3. `state != SIMULATED` 이면 그 상태 코드 추가
4. `stop === true` 이면 `STOP_ACTIVE` 추가
5. `invalidCost || invalidBudget` 이면 `INVALID_COST`, 아니면 `costKrw > budgetLimitKrw` 이면 `ZERO_COST_BLOCKED`
6. `approved !== true` 이고 상태가 `SIMULATED` 또는 `APPROVAL_REQUIRED` 이면 `APPROVAL_REQUIRED`
7. 중복 제거(순서 유지). 비어 있을 때만 `allowed=true`, `code='SIMULATED_OK'`, `simulated=true`

`code`는 `blockedBy`의 첫 항목이다. 결과의 `costKrw`는 항상 0, `externalCalls`는 항상 0,
`installCode`는 항상 false다. 차단 시 `manualFallback`·`reason`을 함께 돌려준다.

### 4-3. 허용 조건(모의 표시 한정)

`allowed=true` 조합은 하나뿐이다: 등록 도구 4종 중 하나, 상태 `SIMULATED`,
`stop === false`(별도 명시), `approved === true`(원장의 유효 승인), `0 <= costKrw <= budgetLimitKrw`.
통과해도 **화면 표시용 모의 결과만** 허용되며 실제 호출·설치·외부 전송·과금은 어떤 조합에서도 허용되지 않는다.

---

## 5. 4종 도구 공식 지원표 (2026-12-21 03:22~03:24 KST 확인 기준)

| 도구 | 분류 | 공식 연동 상태 | 비용·플랜 조건 | 국내·계정 제약 | 수동 대체 |
|---|---|---|---|---|---|
| **Higgsfield** | AI 영상 생성(외부 서비스) | 공식 플러그인 존재(OpenAI Plugins, v2.2.5, MCP `openai-mcp.higgsfield.ai/mcp`). 계정 연결 필요 | 플러그인·MCP 경유 생성은 항상 표준 요율 크레딧 차감. Free는 월 크레딧 0·동시 1회·웹 전용. Starter $19/mo billed yearly, Plus $30~59/mo, Ultra $45~129/mo(기간 한정가, VAT 별도) | 대한민국 지원 명시 없음 → 미확인(BLOCKED). ChatGPT 내 오디오/voiceover 가능 여부는 공식 문서 상충 → 미확인(BLOCKED). 실제 계정·잔여 크레딧 미확인(BLOCKED) | 외부 호출 없이 스토리보드·샷 목록 수동 작성, 영상 클립은 합성 예시 자료로 대체 |
| **CapCut** | 영상 편집(설치형·앱) | 공식 ChatGPT 플러그인 존재(v0.3.9, MCP `capcut.com/api/external_mcp`). 공식 페이지 "ChatGPT plugin store (US only)", 미국 외에는 PC ChatGPT 데스크톱 앱 Codex 모드 설치 프롬프트 경로 | 러프컷 무료. 자막·이미지/영상 생성은 제한 무료 후 CapCut 구독+크레딧. Free $0, Pro $19.99/mo(월 1,200 AI 크레딧), Ultra $79/mo(월 8,645 크레딧) | 한국 지원·Codex 접근·한국어 자막 명시 없음 → 미확인(BLOCKED). 실제 무료 한도·잔여 크레딧 미확인(BLOCKED) | 설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체 |
| **Skydive** (OpenAI) | 외부 연동 도구(모의) | OpenAI 공식 ChatGPT 데스크톱 기능(2026-12-14 공개, 2026-12-18 Windows 지원). macOS 26+ / Windows 10 2004(빌드 19041)+·Windows 11 | 일반 유료는 플랜 사용량/크레딧 차감(Default 속도 분당 50 크레딧). 홀리데이 프로모: 2027-01-02 10:00 PT까지 주 60분 무료(Plus EEA·영국·스위스 외, eligible users/regions 순차 롤아웃) | 실제 계정 활성화 여부·대한민국 롤아웃 미확인(BLOCKED). 실PC 조작 금지 | PC 화면 캡처·조작 없이 수동 인계서·체크리스트 작성, 결과 점수는 3단계 가중 평가 표에 수동 기록 |
| **FFmpeg** | 로컬 영상 변환(설치 필요) | 공식 ChatGPT 플러그인·계정 연동 없음(로컬 CLI/라이브러리). 최신 안정 9.1 "Gauss"(2026-11-20) | 무료 오픈소스(LGPL 2.1+, 일부 GPL 2+). 로컬 비용 0원·계정 없음 | Linux 컨테이너에서 합성 3초 영상 생성·편집·트림·프레임 추출 실측 성공. Windows 실PC는 미검증(BLOCKED) | 설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체 |

- `contracts.TOOLS`의 `manual_fallback` 문자열은 `studio_integrations.js` 슬롯의 `MOCK_TOOLS`와 정확히 같다.
- `expected_blocked_by` — Higgsfield·CapCut·Skydive: `AUTH_REQUIRED`, `ZERO_COST_BLOCKED`, `APPROVAL_REQUIRED`, `STOP_ACTIVE`.
  FFmpeg: `UNCONNECTED`, `STOP_ACTIVE`, `APPROVAL_REQUIRED`.
- 공식 문서에 없거나 계정·지역·실환경 조건을 직접 확인하지 못한 것은 모두 `미확인(BLOCKED)`로 두고 추정하지 않았다.
- 출처 URL은 `contracts.TOOLS[*].sources`와 `work/studio-mvp-04-prep/OFFICIAL_SUPPORT_MATRIX.md`에 있다.

---

## 6. 정책 계층 (`lab/studio_mvp04/policy.py`)

### 6-1. STOP=TRUE 기본 잠금

- `stop` 기본값은 항상 `true`. 생략·비boolean·잘못된 컨텍스트는 모두 STOP.
- `StudioMvp04Policy.STOP_LOCKED = True` 이며 STOP을 해제하는 메서드(`unlock`, `clear_stop`,
  `release_stop`, `set_stop` 등)는 제공하지 않는다.
- `StudioMvp04Policy.evaluate`·`transition`은 항상 `STOP_ACTIVE`를 포함해 차단한다.
- 순수 함수 `evaluate_gate`·`evaluate_with_approval`의 `stop=False` 입력은 슬롯 예시와 같은
  **계약 시험 전용**이며 운영 파사드에 연결되지 않는다.

### 6-2. 예산 확인 — 0원 기본 차단

- 통화 KRW, 기본 `budgetLimitKrw=0`, `costLimitKrw=0`, `costKrw=0`.
- `costKrw`가 유한한 0 이상 숫자가 아니면 `INVALID_COST`, `costKrw > budgetLimitKrw`이면 `ZERO_COST_BLOCKED`.
- **정책 계층 강제**: `mock_adapters.clamp_budget_to_zero`가 유효한 요청 예산을 `ZERO_COST_CEILING_KRW = 0`으로
  고정한다. 요청이 `costKrw=500, budgetLimitKrw=1000`을 보내도 어댑터 게이트에서는 `ZERO_COST_BLOCKED`다.
  (순수 `evaluate_gate`는 슬롯 규칙 그대로 `costKrw <= budgetLimitKrw`를 판정한다.)
- 무료 체험·프로모·무료 플랜도 자격·약관 확인 전에는 0원 보장이 아니므로 `ZERO_COST_BLOCKED`로 둔다.

### 6-3. 명시 승인 (`ApprovalRecord`, `ApprovalLedger`)

- 승인은 `approved === true`이면서 원장에 등록된 레코드만 인정한다. 침묵·무응답·이전 승인·다른 도구/인계 승인은 승인이 아니다.
- 승인 범위: `approvalId` 1건 + `handoffId` 1건 + `toolId` 1개 + 명시된 작업 1개.
- 등록 시 검증(실패 시 `PolicyViolation` 코드):
  - `approved !== true` 또는 철회됨 → `APPROVAL_NOT_GRANTED`
  - `maxCostKrw != 0` 또는 boolean → `NONZERO_COST_APPROVAL`
  - 미등록 도구 → `UNKNOWN_TOOL`
  - 필수 문자열 누락·ISO-8601 오류·`expiresAt <= approvedAt` → `INVALID_APPROVAL`
  - 중복 `approvalId` → `DUPLICATE_APPROVAL`
- `effective(approval_id, tool_id=..., handoff_id=..., now=...)`는 비철회·`approved=true`·`maxCostKrw=0`·
  도구/인계 일치·현재 시각 `< expiresAt`을 모두 만족할 때만 `True`다. 만료 경계(`now == expiresAt`)는 차단한다.
- 어댑터·`evaluate_with_approval`은 호출자가 넘긴 `approved=True` boolean을 버리고 원장의 유효 승인만 반영한다.

### 6-4. 철회

- `ledger.revoke(approval_id, revoked_by=..., revoked_at=...)`는 즉시 `revoked=true, approved=false`로 전환한다(멱등, 최초 철회 시각 유지).
- 미등록 승인 철회 → `UNKNOWN_APPROVAL`.
- 철회 다음 판정부터 곧바로 `APPROVAL_REQUIRED`로 차단된다(같은 시각·같은 호출 안에서도).
- 이 계약의 모든 경로는 `externalCalls=0`이라 철회로 되돌릴 외부 효과가 없다.
- 철회는 `STOP=TRUE`를 해제하지 않는다.

### 6-5. fail-closed

- 어떤 예외·누락·형식 오류에서도 `allowed=false`, `externalCalls=0`, `installCode=false`, `operational=false` 유지.
- 자동으로 STOP을 푸는 코드 경로 없음. 알 수 없는 도구·상태·작업은 모두 차단한다.

---

## 7. 수동 인계(Manual Handoff) 계약

`contracts.ManualHandoff` / `contracts.validate_manual_handoff(payload)` — 어댑터의
`create_manual_handoff(...)`는 검증을 통과할 때만 인계서를 돌려주고 실패 시 `PolicyViolation`.

필수 필드(13): `handoffId`, `toolId`, `createdAt`, `requestedBy`, `purpose`, `inputs`,
`expectedOutputs`, `manualSteps`, `costKrw`, `externalCalls`, `approvalRequired`, `approvalId`, `stopFlag`.

고정 규칙:
- `costKrw` 항상 0, `externalCalls` 항상 0, `approvalRequired` 항상 `true`, `stopFlag` 항상 `"STOP=TRUE"`
- `inputs`·`expectedOutputs`·`manualSteps`는 비어 있지 않은 문자열 목록(`manualSteps` 최소 1개)
- `toolId`는 4종 중 하나
- 민감값 감지 시 `FORBIDDEN_CONTENT`: 이메일 모양, 전화번호 모양, 주민번호 모양, 카드번호 모양,
  API 키 모양 토큰, 32자 이상 연속 영숫자 토큰, `password=`/`token=` 같은 비밀값 표기,
  `비밀번호`·`인증번호`·`쿠키`·`세션 토큰`·`API 키`·`액세스 키`·`결제 카드`·`카드 번호` 단어
- 사람에게 설치·로그인·결제·구매·다운로드·캡처·조작·입력을 지시하는 명령형 문구는 `INVALID_HANDOFF`
  ("설치·로그인 없이 …" 같은 부정형 문구는 허용)
- 미등록 도구는 `INVALID_TOOL`

예시 페이로드:

```json
{
  "handoffId": "HO-HIGGSFIELD-001",
  "toolId": "higgsfield",
  "createdAt": "2026-12-21 12:00 KST",
  "requestedBy": "pickle-1",
  "purpose": "3단계 스토리보드의 샷 목록을 수동으로 정리",
  "inputs": ["합성 샘플 스토리보드(가상)"],
  "expectedOutputs": ["샷 목록 표(가상)", "수동 검토 메모"],
  "manualSteps": [
    "외부 호출 없이 스토리보드·샷 목록을 수동으로 작성한다.",
    "영상 클립은 합성 예시 자료(로컬 테스트 패턴 등)로 대체한다.",
    "결과물에는 'DRAFT (SYNTHETIC)'와 출처·가상 표시를 붙인다."
  ],
  "costKrw": 0,
  "externalCalls": 0,
  "approvalRequired": true,
  "approvalId": "AP-HIGGSFIELD-001",
  "stopFlag": "STOP=TRUE"
}
```

---

## 8. 4종 MOCK 어댑터 (`lab/studio_mvp04/mock_adapters.py`)

- `ToolAdapter` — `@runtime_checkable` 프로토콜: `tool_id`, `spec`, `NETWORK_ENABLED`, `REAL_PC_CONTROL`,
  `state`, `external_calls`, `evaluate`, `gate`, `transition`, `simulate`, `create_manual_handoff`, `snapshot`.
  연결·설치·로그인·실행 메서드는 없다.
- `BaseMockAdapter` + `HiggsfieldMockAdapter`, `CapCutMockAdapter`, `SkydiveMockAdapter`, `FfmpegMockAdapter`.
  클래스 불변식: `NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False`, `INSTALL_CODE_ENABLED=False`,
  `COOKIE_ACCESS_ENABLED=False`, `PAID_CREDITS_ENABLED=False`.
- `MockAdapterRegistry` / `create_default_registry(ledger=None)`: 4종 어댑터가 같은 `ApprovalLedger`를 공유한다.
- `simulate(request, context=None, now=None)` 처리 순서:
  1. 요청 형식 검증 실패 → `INVALID_REQUEST`
  2. 금지 작업(`connect`, `install`, `login`, `auth`, `purchase`, `pay`, `execute-local`, `run-binary`,
     `capture-screen`, `control-pc`, `click`, `type-text`, `send-external`, `upload-external`, `download-external`,
     도구별 금지 작업) → `FORBIDDEN_OPERATION`
  3. 도구별 허용 모의 작업이 아니면 → `UNSUPPORTED_OPERATION`
  4. 게이트 판정 실패 → 게이트 `code`/`blockedBy` 그대로 차단(기본 `STOP_ACTIVE`)
  5. 통과 시 → `SIMULATED_OK`, 합성(가상) 화면 JSON만 반환. `executed=false`, `externalCalls=0`,
     `networkCalls=0`, `localExecCalls=0`, `costKrw=0`, `installCode=false`, `paidCreditsUsed=false`,
     `realPcControl=false`, `label='DRAFT (SYNTHETIC)'`, `syntheticOnly=true`, `operational=false`
- 도구별 모의 작업(허용):
  - Higgsfield: `storyboard`, `shot-list`, `mock-generation-plan` (금지: `generate-paid`, `use-credits`)
  - CapCut: `edit-plan`, `caption-plan`, `rough-cut-plan` (금지: `export-video`, `use-credits`)
  - Skydive: `manual-checklist`, `weighted-score-sheet` (금지: `screen-capture`, `control-mouse`, `control-keyboard`)
  - FFmpeg: `trim-plan`, `frame-plan`, `edit-plan` (금지: `exec-transcode`, `install-binary`)
- FFmpeg 어댑터는 계획 JSON만 만들고 로컬 변환을 실행하지 않는다(`executed=false`, `localExecCalls=0`).
  Skydive 어댑터는 수동 체크리스트·평가 표만 만들고 화면 캡처·PC 조작을 하지 않는다(`realPcControl=false`).

---

## 9. 모듈 API 요약

| 파일 | 주요 공개 객체 |
|---|---|
| `lab/studio_mvp04/contracts.py` | `ADAPTER_SCHEMA`, `STATE_ORDER`, `STATES`, `TRANSITIONS`, `TOOLS`, `INVARIANTS`, `ManualHandoff`, `validate_manual_handoff`, `support_matrix`, `contract_summary`, `get_tool`, `scan_sensitive_types`, `SLOT_CONTRACT_VERSION`, `SUPPORT_MATRIX`, `STATE_LABELS`, `MANUAL_FALLBACKS`, `TOOL_CORE_FIELDS`, `tool_core_rows` |
| `lab/studio_mvp04/policy.py` | `normalize_context`, `evaluate_gate`, `transition_state`, `create_registry`, `ApprovalRecord`, `ApprovalLedger`, `evaluate_with_approval`, `StudioMvp04Policy`, `PolicyViolation` |
| `lab/studio_mvp04/mock_adapters.py` | `ToolAdapter`, `MockRequest`, `MockResult`, `BaseMockAdapter`, 4종 MOCK 어댑터, `MockAdapterRegistry`, `create_default_registry` |
| `lab/studio_mvp04/slot_sync.py` | `BUILTIN_SLOT_SNAPSHOT`, `builtin_slot_snapshot`, `extract_js_literal`, `parse_slot_js_literals`, `read_js_text`, `verify_slot_contract`, `verify_slot_contract_from_file`, `summarize_report`, `render_report_text`, `SlotSyncError` |
| `lab/studio_mvp04/cli.py` | `main`, `build_parser`, `build_matrix_report`, `render_matrix_text`, `run_simulate`, `run_handoff`, `verify_contract`, `run_slot_sync`, `CliUsageError`, `NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False` |
| `tests/test_studio_mvp04_mock.py` | 계약·컨텍스트·게이트·전이·승인/철회·어댑터·수동 인계·소스 안전 스캔 단위 테스트 |
| `tests/test_studio_mvp04_cli.py` | CLI 서브커맨드·fail-closed·`STOP=TRUE` 잠금·수동 인계·`slot_sync` 단위 테스트 |

---

## 10. 검증 실측

- 신규 테스트: `python3 -m unittest tests.test_studio_mvp04_mock -v` → **153/153 OK**
- CLI·슬롯 대조 테스트: `python3 -m unittest tests.test_studio_mvp04_cli -v` → **78/78 OK**
- 전체 테스트: `python3 -m unittest discover -s tests` → **876/876 OK** (기존 645 + mock 153 + cli 78)
- 비밀 스캔: `python3 -m unittest tests.test_security -v` → **2/2 OK**
- 소스 안전 스캔(테스트 내): 패키지 5개 모듈의 import는 허용 표준 라이브러리뿐이며
  (`argparse`·`json`은 CLI 용도로만 허용, `socket`·`urllib`·`subprocess`·`os`·`sys`·`ctypes`·`shutil`
  및 동적 실행 금지 목록 무변경) 네트워크·프로세스·동적 실행 호출 0건, 비밀값 모양 0건을 AST·정규식으로 확인.
- 슬롯 호환: `work/studio-mvp-04-prep/mock_adapter_contract.json` 예시 15건과 같은 판정 결과를
  단위 테스트(`GatePolicyTests`, `TransitionTests`)로 재현. `slot_sync` 내장 스냅샷 **23/23 OK**,
  `origin/feat/studio-mvp-01-ext-1220`의 `studio_integrations.js` 정적 대조 **30/30 OK**,
  `cli.py --verify-contract` **27/27 OK**.

---

## 11. 미확인(BLOCKED) · 남은 것

- Higgsfield: 대한민국 지원, ChatGPT 내 오디오/voiceover 가능 여부(공식 문서 상충), 실제 계정·잔여 크레딧.
- CapCut: 대한민국 설치·계정 연결 허용, ChatGPT 플랜별 Codex 접근, 한국어 자막, 실제 무료 한도.
- Skydive: 실제 계정 활성화 여부, 대한민국 롤아웃, 이 환경에서의 실행.
- FFmpeg: Windows 실PC 실행·빌드 구성, 한국어 자막 렌더링.
- 실제 연결·로그인·설치·결제·실PC 조작·외부 전송·로컬 변환 실행은 하지 않았다.
- `TASK 205`(`GPT-LAB-1220-STUDIO-MVP-04`, 담당 `vooy-1`)의 상태·원본 기록은 수정하지 않았다.
  이 구현은 격리 브랜치의 선행 구현이며 `main` 병합·운영 반영은 별도 승인 사안이다.

---

## 12. 오프라인 진단·모의 실행 CLI (`lab/studio_mvp04/cli.py`)

`python3 -m lab.studio_mvp04.cli <명령>` — 외부 호출 0 · `STOP=TRUE` 고정 · 0원.
`NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False` 불변. CLI 플래그로 STOP·승인·비용을
바꾸는 옵션은 없다(모든 판정은 `STOP=TRUE`·미승인·`costKrw=0`·`budgetLimitKrw=0` 컨텍스트로만 실행).

| 명령 | 하는 일 |
|---|---|
| `--matrix [--format json\|text]` | 4종 도구 공식 지원표·`supportMatrix`·5종 상태 요약·`invariants` 출력 |
| `--simulate --tool <id> --op <op> [--purpose ...] [--requested-by ...]` | `STOP=TRUE` 모의 실행 평가. 항상 `allowed=false`, `stop=true`, `stopActive=true`, `costKrw=0`, `externalCalls=0`. 금지 작업은 `FORBIDDEN_OPERATION`, 도구별 모의 작업 밖은 `UNSUPPORTED_OPERATION`, 빈 작업은 `INVALID_REQUEST`를 반환 |
| `--handoff --tool <id> --op <op> [--purpose ...] [--handoff-id ...] [--approval-id ...] [--requested-by ...]` | 필수 13필드 `ManualHandoff` 초안 생성 → `validate_manual_handoff` 통과 검증(`validation.ok=true`, `missingFields=[]`). 금지 작업은 `FORBIDDEN_OPERATION`, 민감값·금지 문구는 `FORBIDDEN_CONTENT`로 차단 |
| `--verify-contract` | 스키마·5종 상태·전이 표·도구 4종·불변식·수동 인계 13필드·`StudioMvp04Policy` STOP 잠금(해제 메서드 없음)·게이트 기본 차단·레지스트리·어댑터 기본/금지 차단·`slot_sync` 내장 스냅샷 정합 자체 점검 |
| `--slot-sync [--js <경로>] [--format json\|text]` | `slot_sync.verify_slot_contract_from_file` 실행(JS 파일 없으면 내장 스냅샷 검증만) |

- 출력: 기본 JSON(UTF-8, `ensure_ascii=False`). `--format text`는 `--matrix`·`--slot-sync`에서 사람이 읽는 요약.
- 오류: 잘못된 옵션·명령 중복/누락·알 수 없는 도구·필수 옵션 누락·민감한 인계 문구는
traceback 없이 `{"ok": false, "code": ..., "stop": true, "stopFlag": "STOP=TRUE", "costKrw": 0, "externalCalls": 0}` JSON.
- 종료 코드: `0` 정상 평가(차단 판정 포함 — `--simulate`의 `ok=true`는 입력 오류 없이 계약 판정을
  마쳤다는 뜻이며 실행 허용이 아니다) · `1` 자체 점검/대조 실패 또는 인계 검증 실패 · `2` 사용법·입력 오류(fail-closed).
- 테스트에서는 `cli.main(argv, out=buffer)`로 프로세스 없이 같은 진입점을 호출한다.

---

## 13. 슬롯 계약 대조 (`lab/studio_mvp04/slot_sync.py`)

`studio-mvp-01`의 `studio-mvp-01-mock-adapter/1` 슬롯 계약과 `lab/studio_mvp04`가
100% 정합한지 검증하고 요약 리포트(`studio-mvp-04-slot-sync/1`)를 만든다.

정본 상수(`contracts.py`):
- `SLOT_CONTRACT_VERSION` = `studio-mvp-01-mock-adapter/1` (= `ADAPTER_SCHEMA`)
- `SUPPORT_MATRIX` — 4종 도구 공식 지원표 행(불변 `MappingProxyType` 튜플)
- `STATE_LABELS` — 5종 상태 코드 → 한글 라벨
- `MANUAL_FALLBACKS` — 도구 id → 수동 대체 문구
- 핵심 6필드(`TOOL_CORE_FIELDS` = `id`, `name`, `category`, `purpose`, `initialState`, `manualFallback`)
  — `tool_core_rows()` / `ToolSpec.core_dict()`

검증 방식:
1. **내장 스냅샷 검증(항상)** — `BUILTIN_SLOT_SNAPSHOT`(슬롯 확정값 발췌)과 `contracts`·
   `policy.create_registry()`·`create_default_registry()` 4종 어댑터(초기 상태·`NETWORK_ENABLED=False`·
   `REAL_PC_CONTROL=False`·기본 차단·금지 작업 차단·수동 인계 검증)를 대조한다.
2. **JS 정적 문자열 대조(선택)** — `js_text` 또는 `--js <경로>`가 있으면 순수 문자열 파서
   `extract_js_literal`/`parse_slot_js_literals`로 `ADAPTER_SCHEMA`, `DRAFT_LABEL`,
   `MOCK_ADAPTER_STATES`, `MOCK_ADAPTER_STATE_ORDER`, `MOCK_TOOLS`, `MOCK_TRANSITIONS` 리터럴만
   읽어 내장 스냅샷과 비교한다(`mode="js-static-compare"`, `jsCompared=true`).
   파일이 없거나 읽을 수 없으면 FAIL 없이 내장 스냅샷 검증만 한다(`mode="builtin-snapshot"`, `jsCompared=false`).
3. `subprocess`·`eval` 없음 — JS 원문 추출(`git show origin/feat/studio-mvp-01-ext-1220:<경로>`)은
   호출자가 파일로 넘긴다. 모듈은 선택한 경로 하나만 내장 `open()`으로 읽는다.

리포트 필드: `ok`, `mode`, `slotContractVersion`, `jsCompared`, `jsSource`, `checkCount`,
`passedCount`, `failedCount`, `checks[]`, `mismatches[]`, `summary{mode, jsCompared, states, tools,
transitions, supportRows, checkCount, passedCount, failedCount}`. 불일치·파싱 오류는 예외 대신
`mismatches[]`에 `{check, detail}`로 기록하고 `ok=false`로 끝난다.

- 실측: 로컬 `origin/feat/studio-mvp-01-ext-1220`의 `studio_integrations.js`(780줄) 정적 대조 →
  **30/30 OK** (`mode=js-static-compare`, `jsCompared=true`), 내장 스냅샷만 **23/23 OK**.
- 경계: `STOP=TRUE` · 0원 · 외부 호출 0 · 읽기 전용(아무것도 바꾸지 않음).
