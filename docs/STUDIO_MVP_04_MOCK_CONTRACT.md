# STUDIO-MVP-04 MOCK adapter 계약 — Higgsfield · CapCut · Skydive · FFmpeg

- 문서 ID: `STUDIO-MVP-04-MOCK-CONTRACT`
- 계약 스키마: `studio-mvp-01-mock-adapter/1` (슬롯 `studio_integrations.js` 호환), 모듈 계약 `studio-mvp-04-mock/1`, 버전 `1.0.0`
- P3 보강(0.7.12): `PKL3-RP-060` 교차검증 지적 `G-01`~`G-10` 보완 패치 반영(§14)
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

- 순수 `evaluate_gate`·`transition_state`는 슬롯(`studio_integrations.js`)과 1:1 정합을 위해 이 규칙을 그대로 쓴다
  (게이트 1,232케이스·전이 1,728케이스 완전 일치).
- 반면 **정책 계층 강제 경로**(`evaluate_with_approval`·어댑터 `evaluate`/`gate`/`transition`/`simulate`·`StudioMvp04Policy`)는
  `budgetLimitKrw`를 0원 상한으로 clamp하고(G-06), 승인 사용 시 `handoffId`와 작업 바인딩을 강제하며(G-03·G-04),
  `StudioMvp04Policy.adapter()`/`adapters()` 경유 실행은 `context.stop=false`를 무시하고 STOP=TRUE로 잠근다(G-01).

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
- `StudioMvp04Policy.STOP_LOCKED = True` 는 클래스 상수이며, 인스턴스 대입(`p.STOP_LOCKED = False`)은
  `__setattr__` 가 `AttributeError` 로 거부한다(G-02). `stop`·`stop_flag` 는 읽기 전용 property다.
- `StudioMvp04Policy.evaluate`·`transition`·`snapshot` 은 리터럴 `True` 로 잠그므로 클래스 속성을
  강제로 바꿔도 STOP이 풀리지 않는다. STOP을 해제하는 메서드(`unlock`, `clear_stop`, `release_stop`, `set_stop` 등)는 없다.
- `StudioMvp04Policy.evaluate`·`transition`은 항상 `STOP_ACTIVE`를 포함해 차단한다.
- 순수 함수 `evaluate_gate`·`evaluate_with_approval`의 `stop=False` 입력은 슬롯 예시와 같은
  **계약 시험 전용**이며 운영 파사드에 연결되지 않는다.
- **실행 계층 잠금(G-01)**: 운영 파사드는 `policy.adapter(tool_id)` · `policy.adapters()` 로 어댑터를 얻는다.
  이 어댑터들은 `stop_locked=True` 로, 호출자가 `context={"stop": False}` 를 넘겨도 `stop=True` 로 고정해
  `simulate`/`transition`/`evaluate`/`gate` 모두 `STOP_ACTIVE` 로 막는다. `create_default_registry(ledger)` 의
  기본값(`stop_locked=False`)은 슬롯 §4-3의 명시적 `stop=false` 조합을 재현하는 **계약 시험 하네스 전용**이다.

### 6-2. 예산 확인 — 0원 기본 차단

- 통화 KRW, 기본 `budgetLimitKrw=0`, `costLimitKrw=0`, `costKrw=0`.
- `costKrw`가 유한한 0 이상 숫자가 아니면 `INVALID_COST`, `costKrw > budgetLimitKrw`이면 `ZERO_COST_BLOCKED`.
- **정책 계층 강제(G-06)**: `policy.clamp_budget_to_zero`(구 `mock_adapters.clamp_budget_to_zero`)가 유효한 요청 예산을
  `ZERO_COST_CEILING_KRW = 0`으로 고정한다. `simulate` 뿐 아니라 `evaluate_with_approval`·어댑터 `evaluate`/`gate`/
  `transition`·`StudioMvp04Policy.evaluate`/`transition` 모두 같은 clamp를 적용해 `costKrw=500, budgetLimitKrw=1000`
  요청을 `ZERO_COST_BLOCKED`로 차단한다. (순수 `evaluate_gate`/`transition_state`는 슬롯 규칙 그대로 `costKrw <= budgetLimitKrw`를 판정한다.)
- **하위 비용 내역(g-05)**: `simulate` 요청(매핑)에 계약에 없는 비용 내역 필드(`lineItems`, `items`, `fees`, `subCosts`,
  `costItems`, `charges`, `expenses`, `breakdown` 등)이 비어 있지 않으면, 최상위 `costKrw=0`이어도
  `ZERO_COST_BLOCKED`로 차단한다. 빈 목록(`lineItems: []`)은 차단하지 않는다.
- 무료 체험·프로모·무료 플랜도 자격·약관 확인 전에는 0원 보장이 아니므로 `ZERO_COST_BLOCKED`로 둔다.

### 6-3. 명시 승인 (`ApprovalRecord`, `ApprovalLedger`)

- 승인은 `approved === true`이면서 원장에 등록된 레코드만 인정한다. 침묵·무응답·이전 승인·다른 도구/인계 승인은 승인이 아니다.
- 승인 범위: `approvalId` 1건 + `handoffId` 1건 + `toolId` 1개 + 명시된 작업 1개.
  - `ApprovalRecord.operation` 이 비어 있으면 "작업 미지정"으로 등록되고, **최초 성공한 모의 실행 작업 1개에 자동 바인딩**된다
    (`ledger.bind_operation`, G-04). 이후 같은 승인으로 다른 작업을 요청하면 `APPROVAL_REQUIRED`로 차단되고,
    같은 작업 반복은 허용된다.
  - 등록 시 `operation`(작업 id)을 명시할 수 있으며, 도구의 모의 작업 목록에 없는 작업(`connect`·`generate-paid` 등)이면
    `INVALID_APPROVAL`로 거부한다.
  - 어댑터 `simulate`·`evaluate_with_approval`·`StudioMvp04Policy` 는 승인을 쓸 때 **`handoffId`를 반드시 요청에 넘겨야 한다**(G-03).
    `handoffId` 생략·빈 문자열·불일치는 미승인으로 처리한다. (원장 단독 `ledger.effective(id, tool_id=...)` 의 `handoff_id=None`
    생략은 하위 호환으로 유지.)
- 등록 시 검증(실패 시 `PolicyViolation` 코드):
  - `approved !== true` 또는 철회됨 → `APPROVAL_NOT_GRANTED`
  - `maxCostKrw != 0` 또는 boolean → `NONZERO_COST_APPROVAL`
  - 미등록 도구 → `UNKNOWN_TOOL`
  - 필수 문자열 누락·ISO-8601 오류·`expiresAt <= approvedAt`·모의 작업 목록 밖 `operation` → `INVALID_APPROVAL`
  - 중복 `approvalId` → `DUPLICATE_APPROVAL`
- `effective(approval_id, tool_id=..., handoff_id=..., now=..., operation=...)`는 비철회·`approved=true`·`maxCostKrw=0`·
  도구/인계 일치(·작업 바인딩 일치)·현재 시각 `< expiresAt`을 모두 만족할 때만 `True`다. 만료 경계(`now == expiresAt`)는 차단한다.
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
- 민감값 감지 시 `FORBIDDEN_CONTENT`: 이메일 모양, 전화번호 모양(국내 `0` 시작 형식 + 국제 `+82`/`+82-10…` 형식),
  주민번호 모양, 카드번호 모양, API 키 모양 토큰, 32자 이상 연속 영숫자 토큰(한글에 바로 붙은 토큰 포함 — ASCII 영숫자 경계),
  `password=`/`token=` 같은 비밀값 표기, `비밀번호`·`인증번호`·`쿠키`·`세션 토큰`·`API 키`·`액세스 키`·`결제 카드`·`카드 번호` 단어
  - G-07: 스캔 시 전각 ASCII·유니코드 대시(U+2010~U+2015)·NBSP/전각 공백·제로폭을 ASCII로 정규화한 사본을 함께 검사한다.
  - 참고(N-01): 40자 hex(git SHA 모양)도 32자 이상 토큰 규칙에 계속 걸린다(과차단 유지). 예외를 두면 40자 hex 모양 토큰
    (`a1b2` 반복 등)이 우회 경로가 되므로 의도적으로 두지 않는다.
- 사람에게 설치·로그인·결제·구매·다운로드·캡처·조작·입력·실행·클릭·연결·진행·접속을 지시하는 명령형 문구는 `INVALID_HANDOFF`
  ("설치·로그인 없이 …" 같은 부정형 문구는 허용). G-08: `해 주세요`/`해주세요`/`해야 합니다`/`필요합니다`/`하세요`/`하십시오`/
  `하시오`/`하시기 바랍니다`/`합니다` 등을 같은 어근 + 명령형 종결 조합으로 검사한다.
- 계약 13필드 밖의 여분 필드는 거부하고(`허용되지 않은 필드입니다: <key>`), 중첩 깊이 32 초과는 fail-closed로 거부한다(G-10).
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
- `MockAdapterRegistry` / `create_default_registry(ledger=None, *, stop_locked=False)`: 4종 어댑터가 같은 `ApprovalLedger`를 공유한다.
  `stop_locked=True` 어댑터는 호출자가 `context.stop=false`를 넘겨도 STOP=TRUE를 강제한다(`StudioMvp04Policy.adapter()/adapters()`가 사용).
  기본값 `stop_locked=False` 는 슬롯 §4-3 계약 시험 하네스 전용이다(G-01).
- `simulate(request, context=None, now=None)` 처리 순서:
  1. 요청 형식 검증 실패 → `INVALID_REQUEST`
  2. 금지 작업(`connect`, `install`, `login`, `auth`, `purchase`, `pay`, `execute-local`, `run-binary`,
     `capture-screen`, `control-pc`, `click`, `type-text`, `send-external`, `upload-external`, `download-external`,
     도구별 금지 작업) → `FORBIDDEN_OPERATION`
  3. 도구별 허용 모의 작업이 아니면 → `UNSUPPORTED_OPERATION`
  4. 게이트 판정 실패 → 게이트 `code`/`blockedBy` 그대로 차단(기본 `STOP_ACTIVE`)
  4-b. 하위 비용 내역 필드가 비어 있지 않으면 → `ZERO_COST_BLOCKED`(G-05)
  5. 통과 시 → `SIMULATED_OK`, 합성(가상) 화면 JSON만 반환. `executed=false`, `externalCalls=0`,
     `networkCalls=0`, `localExecCalls=0`, `costKrw=0`, `installCode=false`, `paidCreditsUsed=false`,
     `realPcControl=false`, `label='DRAFT (SYNTHETIC)'`, `syntheticOnly=true`, `operational=false`.
     이때 승인이 작업 미지정이면 해당 작업에 바인딩된다(G-04).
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
| `lab/studio_mvp04/contracts.py` | `ADAPTER_SCHEMA`, `STATE_ORDER`, `STATES`, `TRANSITIONS`, `TOOLS`, `INVARIANTS`, `ManualHandoff`, `validate_manual_handoff`, `support_matrix`, `contract_summary`, `get_tool`, `scan_sensitive_types`, `normalize_scan_text`, `find_forbidden_instruction`, `SLOT_CONTRACT_VERSION`, `SUPPORT_MATRIX`, `STATE_LABELS`, `MANUAL_FALLBACKS`, `TOOL_CORE_FIELDS`, `tool_core_rows` |
| `lab/studio_mvp04/policy.py` | `normalize_context`, `evaluate_gate`, `transition_state`, `create_registry`, `clamp_budget_to_zero`, `normalize_operation`, `ApprovalRecord`, `ApprovalLedger`, `evaluate_with_approval`, `StudioMvp04Policy`, `PolicyViolation` |
| `lab/studio_mvp04/mock_adapters.py` | `ToolAdapter`, `MockRequest`, `MockResult`, `BaseMockAdapter`, 4종 MOCK 어댑터, `MockAdapterRegistry`, `create_default_registry`, `detect_sub_cost_fields`, `SUB_COST_MAX_DEPTH` |
| `lab/studio_mvp04/slot_sync.py` | `BUILTIN_SLOT_SNAPSHOT`, `builtin_slot_snapshot`, `extract_js_literal`, `parse_slot_js_literals`, `read_js_text`, `verify_slot_contract`, `verify_slot_contract_from_file`, `summarize_report`, `render_report_text`, `SlotSyncError` |
| `lab/studio_mvp04/cli.py` | `main`, `build_parser`, `build_matrix_report`, `render_matrix_text`, `run_simulate`, `run_handoff`, `verify_contract`, `run_slot_sync`, `CliUsageError`, `NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False` |
| `tests/test_studio_mvp04_mock.py` | 계약·컨텍스트·게이트·전이·승인/철회·어댑터·수동 인계·소스 안전 스캔 단위 테스트 |
| `tests/test_studio_mvp04_cli.py` | CLI 서브커맨드·fail-closed·`STOP=TRUE` 잠금·수동 인계·`slot_sync` 단위 테스트 |

---

## 10. 검증 실측

- 신규 테스트: `python3 -m unittest tests.test_studio_mvp04_mock -v` → **171/171 OK** (기존 167 + RP-061 잔여 P3 보강 4)
- CLI·슬롯 대조 테스트: `python3 -m unittest tests.test_studio_mvp04_cli -v` → **78/78 OK**
- 전체 테스트: `python3 -m unittest discover -s tests` → **894/894 OK** (890 + RP-061 잔여 P3 보강 4)
- 비밀 스캔: `python3 -m unittest tests.test_security -v` → **2/2 OK**
- 소스 안전 스캔(테스트 내): 패키지 6개 모듈의 import는 허용 표준 라이브러리뿐이며
  (`argparse`·`json`은 CLI 용도로만 허용, `socket`·`urllib`·`subprocess`·`os`·`sys`·`ctypes`·`shutil`
  및 동적 실행 금지 목록 무변경) 네트워크·프로세스·동적 실행 호출 0건, 비밀값 모양 0건을 AST·정규식으로 확인.
- 슬롯 호환: `work/studio-mvp-04-prep/mock_adapter_contract.json` 예시 15건과 같은 판정 결과를
  단위 테스트(`GatePolicyTests`, `TransitionTests`)로 재현. `slot_sync` 내장 스냅샷 **23/23 OK**,
  `origin/feat/studio-mvp-01-ext-1220`의 `studio_integrations.js` 정적 대조 **30/30 OK**,
  `cli.py --verify-contract` **27/27 OK**.
- 독립 프로브(`PKL3-RP-060` `probe_mvp04_708b51f.py`, 원본 무수정): 보완 전(769b2dc) **85 PASS · 2 FAIL · 11 GAP** →
  보완 후 **94 PASS · 2 FAIL · 2 GAP**. GAP 9건 해소(`G-02`~`G-10`), 잔여 GAP 2건은 `S-16`/`S-17`(`G-01`/`G-01b`)로
  슬롯 계약 시험 하네스의 명시적 `stop=false` 조합 재현과 충돌해 의도적으로 원시 레지스트리에 두고,
  운영 파사드(`StudioMvp04Policy.adapter()/adapters()`)에 실행 계층 잠금을 추가했다(§14).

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

---

## 14. PKL3-RP-060 P3 보강 (`G-01`~`G-10`, 0.7.12)

`feat/studio-mvp-04-mock-1221@708b51f` 교차검증(피클 3 `PKL3-RP-060`)의 비차단 P3 지적 10건(프로브 GAP 11항목)에 대한 보완 패치다. 계약 스키마·슬롯 문자열·상태 라벨·`manualFallback`·핵심 6필드·게이트/전이 순수 함수는 무변경이다.

| ID | 프로브 | 보완 내용 | 구현 위치 |
| --- | --- | --- | --- |
| `G-01`/`G-01b` | S-16/S-17 | 운영 파사드 `StudioMvp04Policy.adapter()/adapters()` 가 `stop_locked=True` 어댑터를 돌려주어 호출자 `context={"stop": False}`를 무시하고 `STOP_ACTIVE`로 막는다. 원시 `create_default_registry(ledger)`(기본 `stop_locked=False`)는 슬롯 §4-3의 명시적 `stop=false` 조합을 재현하는 계약 시험 하네스 전용이다(문서·타입 구분). | `mock_adapters.py`, `policy.py` |
| `G-02` | S-18 | `StudioMvp04Policy.STOP_LOCKED` 인스턴스 대입을 `__setattr__` 가 `AttributeError` 로 거부, `stop`·`stop_flag` 읽기 전용 property, `evaluate`·`transition`·`snapshot` 은 리터럴 `True` 로 잠금. | `policy.py` |
| `G-03` | A-15 | 승인을 쓰는 `simulate`·`evaluate_with_approval`·`StudioMvp04Policy` 는 `handoffId` 필수(생략·빈값·불일치는 미승인 → `APPROVAL_REQUIRED`). 원장 단독 `effective(id, tool_id=...)` 의 `handoff_id=None` 생략은 하위 호환 유지. | `policy.py`, `mock_adapters.py` |
| `G-04` | A-16 | `ApprovalRecord.operation` 추가. 등록 시 명시 가능(모의 작업 목록 밖은 `INVALID_APPROVAL`), 미지정 승인은 최초 성공 모의 실행 작업 1개에 자동 바인딩(`ledger.bind_operation`)되고 다른 작업 재사용은 `APPROVAL_REQUIRED`로 차단. 같은 작업 반복은 허용. | `policy.py`, `mock_adapters.py` |
| `G-05` | Z-11 | `simulate` 요청 매핑에서 하위 비용 내역 필드(`lineItems`·`items`·`fees`·`subCosts`·`costItems`·`charges`·`expenses`·`breakdown` 등)와 중첩 비용 값을 탐지(`detect_sub_cost_fields`)해 비어 있으면 `ZERO_COST_BLOCKED`로 차단. 빈 목록은 허용. | `mock_adapters.py` |
| `G-06` | Z-12 | `policy.clamp_budget_to_zero` 를 `evaluate_with_approval`·어댑터 `evaluate`/`gate`/`transition`·`StudioMvp04Policy.evaluate`/`transition` 에도 적용해 0원 상한을 강제. 순수 `evaluate_gate`/`transition_state` 는 슬롯 정합 그대로 유지. | `policy.py`, `mock_adapters.py` |
| `G-07` | H-13 | 민감값 스캔 시 전각 ASCII·유니코드 대시(U+2010~U+2015)·NBSP/전각 공백·제로폭을 ASCII로 정규화(`normalize_scan_text`)한 사본을 함께 검사하고, 국제 `+82` 형식 전화번호 정규식을 추가. | `contracts.py` |
| `G-08` | H-14 | `FORBIDDEN_INSTRUCTION_PATTERN` 을 `해 주세요`/`해주세요`/`해야 합니다`/`필요합니다`/`하세요`/`하십시오`/`하시오`/`하시기 바랍니다`/`합니다` 등 어근+명령형 종결 조합으로 확장(부정형 `설치·로그인 없이 …` 는 계속 허용). | `contracts.py` |
| `G-09` | H-15 | `long_token` 경계를 ASCII 영숫자 전용(`(?<![A-Za-z0-9])…(?![A-Za-z0-9])`)으로 바꿔 한글에 붙은 32자+ 토큰을 탐지. | `contracts.py` |
| `G-10` | H-16 | `validate_manual_handoff` 가 13필드 밖 여분 필드를 거부하고 중첩 깊이 32 초과를 fail-closed로 거부. | `contracts.py` |

- 참고 `N-01`(40자 hex git SHA 과차단): 예외를 두면 40자 hex 모양 토큰(`a1b2` 반복 10번 등)이 우회 경로가 되어 H-15가 다시 뚫리므로 예외를 두지 않는다(과차단 유지). `N-02`(Python이 JS보다 넓게 수용하는 정규화 입도)는 기존과 동일하다.
- 독립 프로브 재실측(원본 무수정): 98항목 **85 PASS · 2 FAIL · 11 GAP** → **94 PASS · 2 FAIL · 2 GAP**. 잔여 2 GAP 은 `S-16`/`S-17`(`G-01`/`G-01b`)이며, 프로브의 `F-08`/`F-09`/`A-13`/`A-14`/`Z-06`/`Z-09` 가 같은 입력에 대해 `SIMULATED_OK` 를 요구하므로 원시 레지스트리 잠금 해제는 슬롯 계약과 양립할 수 없어, 파사드 경유 잠금(`stop_locked=True`)으로 해소했다. FAIL 2건(`E-01`·`E-02`)은 708b51f 기준으로 작성된 프로브가 769b2dc의 `cli.py`(`argparse`·`json`)·`slot_sync.py`(`open` 파일 읽기)를 보수 목록 밖으로 판정하는 사전 존재 편차(보완 전후 동일)다.
- 프로브 실행 환경: 프로브 `ready()` 가 실제 시계로 `expires=2026-12-21T13:00:00+09:00` 을 검사해 13:00 KST 이후 실행 시 A-14 준비 단계에서 중단되므로, 프로브 원본은 두고 `PYTHONPATH` 의 `sitecustomize.py` 로 `datetime.now()` 만 2026-12-21 12:55 KST(03:55 UTC)에 고정해 보완 전후를 같은 조건으로 비교했다.

---

## 15. PKL3-RP-061 잔여 P3 3건 보강 (`G-01R`·`G-04R`·`G-05R` + `N-04`, 0.7.13)

피클 3 독립 재검증(`PKL3-RP-061`, `4da6deb` 재검증)에서 종합 `PASS` 를 받으면서 보고된 비차단 잔여 P3 3건과 참고 1건을 보완했다. 슬롯 문자열·5상태 라벨·`manualFallback`·핵심 6필드·순수 `evaluate_gate`/`transition_state`(게이트 1,232 · 전이 1,728)는 무변경이다.

| ID | 프로브 | 보완 내용 | 구현 위치 |
| --- | --- | --- | --- |
| `G-01R` | G-01R | `BaseMockAdapter`·`MockAdapterRegistry` 의 `stop_locked` 를 `_stop_locked` 저장 + 읽기 전용 property + `__setattr__` `AttributeError` 차단으로 만들었다. 파사드(`StudioMvp04Policy.adapter()/adapters()`)가 돌려준 어댑터는 생성 후 `stop_locked=False`·`_stop_locked=False` 대입이 불가능하고, 대입 시도 뒤에도 `STOP_ACTIVE`·시뮬레이션 0을 유지한다. 원시 `create_default_registry(ledger)`(`stop_locked=False`)는 계약 시험 하네스로 유지된다. | `mock_adapters.py` |
| `G-04R` | G-04R | `evaluate_with_approval` 에서 `operation` 을 생략(`None`)했는데 원장 레코드에 작업이 이미 바인딩(`record.operation != ""`)되어 있으면 불일치로 보고 승인을 인정하지 않는다(fail-closed → `APPROVAL_REQUIRED`). 작업 미지정(`operation=""`, 바인딩 전) 승인은 기존처럼 `operation` 생략 판정을 허용하고, 원장 단독 `effective(id, tool_id=...)` 하위 호환도 유지한다. | `policy.py` |
| `G-05R` | G-05R | `detect_sub_cost_fields` 가 깊이 `SUB_COST_MAX_DEPTH(16)` 를 초과하면 빈 목록 대신 fail-closed 마커(`…(depth>16:fail-closed)`)를 돌려주어 `simulate` 가 `ZERO_COST_BLOCKED` 로 차단한다. 깊이 16 이하의 정상 요청은 그대로 허용된다. | `mock_adapters.py` |
| `N-04` | 참고 | `find_forbidden_instruction` 로 `manualSteps` 검사에서 지시 어근 중 `진행` 이 부정 부사(`없이`·`않고`·`안 하고`·`필요 없이` 등) **바로 뒤에** 온 경우만 예외한다(예: `"로그인 없이 진행합니다"`, `"설치 없이 바로 진행합니다"`). 다른 어근(`설치`·`로그인`·`결제`·`실행`·`캡처`·`연결` 등)은 부정형 문맥이라도 계속 차단하고, `"로그인 없이 결제 진행합니다"`·`"로그인 후 진행하세요"` 처럼 어근 바로 앞이 부정 부사가 아닌 경우도 계속 차단해 H-14 우회를 막는다. | `contracts.py` |

- 독립 프로브(`probe_mvp04_4da6deb.py`, 원본 무수정 sha256 `96224196…2fb6f`) 재실측: 보완 전 `4da6deb` **62항목 59 PASS · 0 FAIL · 3 GAP** (`G-01R`·`G-04R`·`G-05R`) → 보완 후 **62항목 62 PASS · 0 FAIL · 0 GAP**. 참고 `N-04` 노트는 `manualSteps=['로그인 없이 진행합니다'] → ok=True code=OK` 로 해소됐다.
- `CLI_VERSION` `0.7.13`. 테스트: `tests.test_studio_mvp04_mock` **171/171 OK**, `tests.test_studio_mvp04_cli` **78/78 OK**, `discover -s tests` **894/894 OK**, `tests.test_security` **2/2 OK**, `--slot-sync --js` **30/30 OK**, `--verify-contract` **27/27 OK**.
- 경계: 0원 · `STOP=TRUE` · 외부 연결/호출/인증/설치/결제/실PC 0 · `main`·`feat/studio-mvp-01-ext-1220`·`feat/d-collector-prep-1221` 무변경 · `TASK 205`(OPEN·`vooy-1`)·`QUALITY-04` 원본 무수정.

