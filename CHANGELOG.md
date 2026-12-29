# Changelog

> **버전 번호 통합 메모 (2026-12-22, 5대 격리 트랙 main 병합 리허설)**: 각 격리 브랜치가 독립적으로 매긴 0.7.10~0.7.20 번호가 겹쳐(0.7.10·0.7.11·0.7.12·0.7.14 각 2회) 병합 순서대로 고유 번호를 다시 매겼다 — bridge `0.7.10`~`0.7.12`(변동 없음) · QUALITY-04 구 `0.7.14`→`0.7.13`, 구 `0.7.16`~`0.7.20`→`0.7.14`~`0.7.18` · Studio 구 `0.7.10`~`0.7.14`→`0.7.19`~`0.7.23`. 코드 상수(`CLI_VERSION` `0.7.12`·`0.7.13`)와 기존 설계 문서의 구 번호 표기는 원문 유지다.

## Unreleased
- 관제센터 활동 증거·경계 보강(GPT-LAB-1229-EDGEFIX): 배정과 실제 발신 분리, 경과 기준 통일(`>=`, 설정값 반영), 이름·업무 ID 중복 표시, 미래·미확인 시각 제외, 승인 요청은 사용자만 닫음, 못 읽은 비용은 미확인, 한 파일 화면 생성기 추가. 상세: `docs/CMD_CENTER_EXPORTER_1222.md`. main 병합·배포는 별도 승인.

## 0.7.23
- STUDIO-MVP-01×04 격리 통합(`feat/studio-mvp-int-1221`, `4e3874e` 기준에 `2fdab09`를 `--no-ff` 병합 `26c21a3`·충돌 0) — `lab/studio_mvp04`(MOCK adapter·policy·CLI·slot_sync)와 `projects/ai-rd-lab/studio-mvp-01`(연동 슬롯) 통합 정렬, MUSE1-RP-031 `skill_cards_v2_slot.json` 통합 픽스처 편입, 비차단 메모 3건 보완, 누락 동적 수용 검증 실측. **0원 · `STOP=TRUE` 불변 · `origin/main@0bddb7a` 무변경 · 실PC/외부 전송/배포 0 · TASK 상태 무수정.**
  - **통합**: `2fdab09`(STUDIO-MVP-04 4커밋 708b51f→769b2dc→4da6deb→2fdab09, 10파일 +7,864줄)를 `4e3874e` 기반 브랜치에 병합. `lab/studio_mvp04/{contracts,policy,mock_adapters,cli,slot_sync}.py`·`tests/test_studio_mvp04_{mock,cli}.py`·`docs/STUDIO_MVP_04_MOCK_CONTRACT.md`·CHANGELOG 0.7.19~0.7.22 유입. 기존 `studio_integrations.js` 슬롯 계약 상수·게이트/전이 의미론 무변경(`slot_sync` 30/30).
  - **슬롯 픽스처**: `js_tests/fixtures/muse1_skill_cards_v2_slot_1221.raw.json`(MUSE1-RP-031 추출 원본 22,269B·sha256 `c6014a8d…` 무수정) + 통합본 `muse1_skill_cards_v2_slot_1221.json`(22,468B·sha256 `938d0af9…`, 원본 필드 전부 유지 + `syntheticOnly:true`·`effectVerified:false`·`bundleId`·`title` 추가).
  - **memo (a) bundleId/title 메타 보강**: 통합본에 `bundleId:'muse1-skill-cards-v2-slot-1221-0.2.0-draft'`·`title:'STUDIO-MVP-03 스킬 카드 6종 v0.2.0-draft (뮤즈 1 · MUSE1-RP-031)'`·`syntheticOnly:true`·`effectVerified:false` 추가 → 슬롯 UI 번들 제목에 실제 제목 표시. raw는 종전 기본값 정규화 유지(대조).
  - **memo (b) 화이트리스트 메타 정규화**: `validateSkillCardBundle` 정규화 카드 10→18키(`version`·`source`·`license`·`dependencies`·`overlapNote`·`status:'DRAFT'`·`operational:false`·`effectVerified` 추가) + 번들 메타(`version`·`effectVerified`·`note`·`evidenceRound2`·`slotCompat`, 허용 키만 타입 검증 후 복사). `status`/`operational`/`sourceLabel`은 항상 DRAFT·false·DRAFT (SYNTHETIC)로 고정, 운영 승격·민감값 차단 불변.
  - **memo (c) 필드명 브리지**: 정본 필드가 없으면 muse-1 원본 별칭에서 정규화(`questions←min_input|minInput`, `checklist←acceptance|acceptanceCriteria`, `outputFormat←output_format`, `guardrails←failure_example|failureExamples`→`실패 예: …`). 정본 필드가 있으면 정본 우선.
  - **테스트**: `run_integrations.js` 53→64항목(공통 2·skill 44·adapter 18). `tests/test_studio_mvp.py` 37→38건(`test_muse1_skill_cards_v2_slot_fixture_integrated_metadata`). `tests/test_security.py`는 SHA-1/SHA-256 순수 16진 다이제스트(40/64자)를 `long_opaque_token` 오탐에서 제외(앱 `isBenignHexDigest` 규칙과 동일 — 슬롯 `slot_compat.derived_from` 해시 수록용). `outputs/verification/*`는 `studio_check.py` 재실행으로 갱신(연동 53→64, `studio_integrations.js` 39,090B→43,420B).
  - **동적 수용 검증 실측(Deno 2.9.8·Chromium 159)**: `studio_check.py` PASS(연동 64/64·P2 39/39·패리티 8/8·합성 3종·192 subsets·산출물 `[0,50,100]`×3) · `run_integrations` 64/64 · `run_p2_security` 39/39 · `run_parity` 8/8 · `run_synthetic` 3문제 OK · 슬롯 로더 Deno 27/27 · 슬롯 UI 왕복 39/39 · 공식 `e2e_browser.py` 234/234(로컬 요청 28·외부 0) · PKL3 동적 하네스 65/65(원본 무수정) · JS↔Python 게이트·전이 전수 3,360/3,360(게이트 480·전이 2,880) · CLI `--slot-sync --js` 30/30·`--verify-contract` 27/27 · `unittest discover -s tests` 894/894 · `pytest tests` 894 passed+6 subtests · `tests.test_security` 2/2 · studio unittest 38/38(skip 0) · `tests.test_studio_mvp04_{cli,mock}` 78/78·171/171.
  - **BLOCKED(미해소·GO 아님)**: 실제 Windows PC UIA/OCR/캡처·실PC 실행(별도 승인 전 NO-GO)·Firefox/Safari/모바일(Chromium 159만 실측)·실제 LLM/외부 도구 연결(범위 밖 0). PKL2 원본 preint 스크립트(`verify_bcfe289_preint.py`)는 본 워크스페이스에 없어 재실행 불가 — 동일 목적의 동적 하네스(PKL3 65항목·E2E 234·자체 UI 39)로 대체 실측(원본 스크립트 PASS 주장 아님).
  - 상세: `docs/STUDIO_MVP_INT_1221.md`. main 병합·운영 반영·배포는 별도 승인.

## 0.7.22
- STUDIO-MVP-04 잔여 P3 3건 보완 (`PKL3-RP-061` 독립 재검증 보고 `G-01R`·`G-04R`·`G-05R` + 참고 `N-04`, `feat/studio-mvp-04-mock-1221`, `4da6deb` 위 새 커밋). **0원 · `STOP=TRUE` 불변 · 외부 연결/호출/인증/설치/결제/실PC 0**, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/d-collector-prep-1221@7136664` 무수정, `TASK 205`(OPEN·`vooy-1`)·`QUALITY-04` 원본 무수정. 슬롯(`studio-mvp-01-mock-adapter/1`) 문자열·5상태 라벨·`manualFallback`·핵심 6필드·순수 `evaluate_gate`/`transition_state`(게이트 1,232·전이 1,728 정합) 무변경.
  - **`G-01R` 어댑터 `stop_locked` 읽기 전용 고정**: `BaseMockAdapter`·`MockAdapterRegistry` 의 `stop_locked` 를 `_stop_locked` 저장 + 읽기 전용 property + `__setattr__` `AttributeError` 차단으로 바꿔, `StudioMvp04Policy.adapter()/adapters()` 가 돌려준 `stop_locked=True` 어댑터에 `stop_locked=False`(또는 `_stop_locked=False`)를 대입해 잠금을 풀 수 없다. 원시 `create_default_registry(ledger)`(`stop_locked=False`)는 슬롯 계약 시험 하네스로 유지.
  - **`G-04R` `evaluate_with_approval` operation 생략 fail-closed**: `operation` 이 생략(`None`)됐는데 원장 레코드에 이미 작업이 바인딩(`record.operation`)되어 있으면 불일치로 보고 승인을 인정하지 않는다(`APPROVAL_REQUIRED`). 작업 미지정(`operation=""`) 승인의 생략 판정과 원장 단독 `effective(id, tool_id=...)` 하위 호환은 유지.
  - **`G-05R` 깊이 초과 하위 비용 필드 fail-closed**: `detect_sub_cost_fields` 가 `SUB_COST_MAX_DEPTH(16)` 초과 시 빈 목록 대신 fail-closed 마커(`…(depth>16:fail-closed)`)를 돌려주어 `simulate` 가 `ZERO_COST_BLOCKED` 로 차단한다.
  - **`N-04` 부정형 `진행합니다` 과차단 완화(H-14 우회 방지 포함)**: `contracts.find_forbidden_instruction` 를 추가해 지시 어근 중 `진행` 이 부정 부사(`없이`·`않고`·`안 하고`·`필요 없이` 등) **바로 뒤에** 온 경우만 예외한다(`"로그인 없이 진행합니다"` 허용). 다른 어근(`설치`·`로그인`·`결제`·`실행`·`캡처`·`연결` 등)은 부정형 문맥이라도 계속 차단하고 `"로그인 없이 결제 진행합니다"`·`"로그인 후 진행하세요"` 처럼 어근 바로 앞이 부정 부사가 아닌 경우도 계속 차단한다.
  - **테스트·문서**: `tests/test_studio_mvp04_mock.py` 에 `P3FollowupTests` 4건 추가(`G-01R`·`G-04R`·`G-05R`·`N-04`). `docs/STUDIO_MVP_04_MOCK_CONTRACT.md` §9·§10 갱신 + §15 추가, `cli.py` `CLI_VERSION` `0.7.13`.
  - Tests: **+4** → `python3 -m unittest discover -s tests` **894/894 OK**, `tests.test_studio_mvp04_mock` **171/171 OK**, `tests.test_studio_mvp04_cli` **78/78 OK**, `tests.test_security` **2/2 OK**, `cli --slot-sync --js studio_integrations.js` **30/30 OK**, `cli --verify-contract` **27/27 OK**. 독립 프로브(`probe_mvp04_4da6deb.py`, 원본 무수정 sha256 `96224196…2fb6f`) 재실측: 보완 전 `4da6deb` **62항목 59 PASS·0 FAIL·3 GAP** → 보완 후 **62항목 62 PASS·0 FAIL·0 GAP**.
  - 미실행/유지: `main` 병합·운영 반영·실제 Windows PC·실연결·로그인·설치·결제·외부 전송·로컬 변환 실행 0, `STOP=TRUE`·0원 유지.

## 0.7.21
- STUDIO-MVP-04 P3 10건 보완 패치 (`PKL3-RP-060` 교차검증 지적 `G-01`~`G-10`, `feat/studio-mvp-04-mock-1221`, `769b2dc` 위 새 커밋). **0원 · `STOP=TRUE` 불변 · 외부 연결/호출/인증/쿠키/설치/결제/실PC 조작/로컬 실행 0**, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/d-collector-prep-1221@7136664` 무수정, `TASK 205`(OPEN·vooy-1)·`QUALITY-04` 원본 무수정. 슬롯(`studio-mvp-01-mock-adapter/1`) 문자열·상태 라벨·`manualFallback`·핵심 6필드·순수 게이트/전이 함수(1,232+1,728케이스 정합) 무변경.
  - **`G-01`/`G-01b` 실행 계층 STOP 잠금**: `MockAdapterRegistry`/`create_default_registry(..., stop_locked=)` 추가. `StudioMvp04Policy.adapter()`/`adapters()` 가 `stop_locked=True` 어댑터를 돌려주어 호출자 `context={"stop": False}` 를 무시하고 `STOP_ACTIVE` 로 막는다. 기본 레지스트리(`stop_locked=False`)는 슬롯 §4-3의 명시적 `stop=false` 조합을 재현하는 계약 시험 하네스 전용임을 계약·문서에 명시.
  - **`G-02` 파사드 속성 우회 차단**: `StudioMvp04Policy.__setattr__` 가 `STOP_LOCKED`·`stop`·`stop_flag` 대입을 `AttributeError` 로 거부, `stop`·`stop_flag` 읽기 전용 property, `evaluate`·`transition`·`snapshot` 은 리터럴 `True` 로 잠금.
  - **`G-03` 승인 인계 바인딩 필수화**: 어댑터 `simulate`·`evaluate_with_approval`·`StudioMvp04Policy` 는 승인 사용 시 `handoffId` 필수(생략·빈값·불일치는 미승인 → `APPROVAL_REQUIRED`). 원장 단독 `effective(id, tool_id=...)` 의 `handoff_id=None` 생략은 하위 호환 유지.
  - **`G-04` 승인 작업 바인딩**: `ApprovalRecord.operation` 추가(등록 시 명시 가능, 도구 모의 작업 목록 밖이면 `INVALID_APPROVAL`), 미지정 승인은 최초 성공 모의 실행 작업 1개에 자동 바인딩(`ledger.bind_operation`)되어 다른 작업 재사용 시 `APPROVAL_REQUIRED` 차단(같은 작업 반복은 허용).
  - **`G-05` 하위 비용 필드 차단**: `simulate` 요청 매핑의 `lineItems`·`items`·`fees`·`subCosts`·`costItems`·`charges`·`expenses`·`breakdown` 등 비어 있지 않은 비용 내역과 중첩 비용 값을 `detect_sub_cost_fields` 로 탐지해 `ZERO_COST_BLOCKED` 차단(빈 목록은 허용).
  - **`G-06` 0원 clamp 일관성**: `policy.clamp_budget_to_zero` 를 `evaluate_with_approval`·어댑터 `evaluate`/`gate`/`transition` 에도 적용. 순수 `evaluate_gate`/`transition_state` 는 슬롯 정합 그대로 유지.
  - **`G-07`~`G-09` 인계서 스캐너 강화(`contracts.py`)**: `normalize_scan_text` 로 전각 ASCII·유니코드 대시(U+2010~U+2015)·NBSP/전각 공백·제로폭을 ASCII로 정규화해 스캔(국제 `+82` 형식 전화 정규식 추가), `FORBIDDEN_INSTRUCTION_PATTERN` 을 `해 주세요`/`해주세요`/`해야 합니다`/`필요합니다`/`하세요`/`하십시오`/`하시오`/`하시기 바랍니다`/`합니다` 등으로 확장(부정형 `설치·로그인 없이 …` 는 허용 유지), `long_token` 을 ASCII 영숫자 전용 경계(`(?<![A-Za-z0-9])…(?![A-Za-z0-9])`)로 변경해 한글에 붙은 32자+ 토큰 탐지.
  - **`G-10` 여분 필드·깊이 fail-closed**: `validate_manual_handoff` 가 13필드 밖 여분 필드를 거부하고 중첩 깊이 32 초과를 거부. 참고 `N-01`(40자 hex git SHA 과차단)은 40자 hex 모양 토큰 우회가 되살아나므로 예외를 두지 않고 유지.
  - **테스트·문서**: `tests/test_studio_mvp04_mock.py` 에 `P3HardeningTests` 14건 추가(기존 다중 작업 재사용 테스트 2건은 작업별 승인으로 갱신, 원장 스냅샷 키에 `operation` 반영). `docs/STUDIO_MVP_04_MOCK_CONTRACT.md` §4·§6·§7·§8·§9·§10 갱신 + §14 P3 보강 표 추가. `cli.py` `CLI_VERSION` `0.7.12`.
  - Tests: **+14** → `python3 -m unittest discover -s tests` **890/890 OK**, `tests.test_studio_mvp04_mock` **167/167 OK**, `tests.test_studio_mvp04_cli` **78/78 OK**, `tests.test_security` **2/2 OK**, `cli --slot-sync --js studio_integrations.js` **30/30 OK**, `cli --verify-contract` **27/27 OK**. 독립 프로브(`1-probe_mvp04_708b51f.py`, 원본 무수정, 시계 고정 환경): 보완 전 **85 PASS·2 FAIL·11 GAP** → 보완 후 **94 PASS·2 FAIL·2 GAP**(잔여 GAP `S-16`/`S-17`=G-01/01b, FAIL `E-01`/`E-02` 는 708b51f 기준 프로브의 769b2dc 사전 존재 편차로 보완 전후 동일).
  - 미실행/유지: `main` 병합·운영 반영·실제 Windows PC·실연결·로그인·설치·결제·외부 전송·로컬 변환 실행 0, `STOP=TRUE`·0원 유지.

## 0.7.20
- STUDIO-MVP-04 후속 개발 — 오프라인 진단·모의 실행 CLI · 슬롯 계약 대조 모듈 추가 (`feat/studio-mvp-04-mock-1221`, `708b51f` 위 새 커밋). **0원 · `STOP=TRUE` 불변 · 외부 연결/호출/인증/쿠키/설치/결제/실제 Windows PC(공식 Skydive 포함)/외부 전송/로컬 FFmpeg 실행 0**, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/d-collector-prep-1221@7136664` 무수정, `TASK 205`(OPEN·vooy-1)·`QUALITY-04` 원본 무수정.
  - **신규 `lab/studio_mvp04/cli.py`**: `python3 -m lab.studio_mvp04.cli` 오프라인 CLI. `--matrix [--format json|text]`(4종 공식 지원표·`supportMatrix`·5종 상태 요약·`invariants`), `--simulate --tool <id> --op <op>`(항상 `STOP=TRUE`·`costKrw=0`·`externalCalls=0`·`allowed=false`, 금지 작업 `FORBIDDEN_OPERATION`·미지원 `UNSUPPORTED_OPERATION`·빈 작업 `INVALID_REQUEST`), `--handoff --tool <id> --op <op>`(필수 13필드 `ManualHandoff` 초안 → `validate_manual_handoff` 통과 검증, 민감값·금지 지시 차단), `--verify-contract`(스키마·상태·전이·도구·불변식·13필드·`StudioMvp04Policy` STOP 잠금·게이트·레지스트리·어댑터·`slot_sync` 자체 점검 27체크), `--slot-sync [--js <경로>]`. `NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False`. 잘못된 입력은 traceback 없이 fail-closed JSON(종료 코드 0 정상 평가·1 점검 실패·2 입력 오류).
  - **신규 `lab/studio_mvp04/slot_sync.py`**: `studio-mvp-01-mock-adapter/1` 슬롯 계약(`SLOT_CONTRACT_VERSION`·`SUPPORT_MATRIX`·`STATE_LABELS`·`MANUAL_FALLBACKS`·핵심 6필드)과 `contracts`·`policy.create_registry()`·`create_default_registry()` 4종 어댑터 정합 검증. 오프라인 내장 스냅샷(`BUILTIN_SLOT_SNAPSHOT`)만으로 23/23 체크, `js_text`/`--js`가 있으면 순수 문자열 파서(`extract_js_literal`·`parse_slot_js_literals`, `subprocess`·`eval` 없음)로 `ADAPTER_SCHEMA`·`DRAFT_LABEL`·`MOCK_ADAPTER_STATES`·`MOCK_ADAPTER_STATE_ORDER`·`MOCK_TOOLS`·`MOCK_TRANSITIONS` 정적 대조(실브랜치 JS 30/30 OK). 파일이 없어도 FAIL 없이 오프라인 스냅샷 검증만 수행(`jsCompared=false`).
  - **`lab/studio_mvp04/contracts.py`**: 슬롯 계약 상수 `SLOT_CONTRACT_VERSION`, `SUPPORT_MATRIX`, `STATE_LABELS`, `MANUAL_FALLBACKS`, `TOOL_CORE_FIELDS`, `tool_core_rows()` 추가(기존 `STATES`/`TOOLS`/`support_matrix` 파생, 기존 계약 값 무변경).
  - **`lab/studio_mvp04/__init__.py`**: `slot_sync` export, `cli` 지연 export(`__getattr__`, `-m` 실행 경고 방지).
  - **신규 `tests/test_studio_mvp04_cli.py`**: 78개 `unittest` 케이스(CLI 전 서브커맨드, fail-closed 입력 오류, `STOP=TRUE` 잠금·0원·금지 작업 차단, 13필드 수동 인계, 민감값 차단, `slot_sync` 내장 스냅샷·JS 대조·불일치·파싱 오류·실브랜치 JS, 모듈 진입점 subprocess 실행, 소스 안전 경계, 문서·체인지로그). **기존 `tests/test_studio_mvp04_mock.py` AST 안전 스캔의 허용 import 목록에 CLI용 무해 표준 라이브러리 `argparse`·`json` 2종만 추가**(금지 목록 `socket`·`urllib`·`subprocess`·`os`·`sys`·`ctypes`·`shutil`·동적 실행은 무변경).
  - **문서**: `docs/STUDIO_MVP_04_MOCK_CONTRACT.md` §9 API 표 갱신 + §12 CLI 사용법 + §13 `slot_sync` 대조 설명.
  - Tests: **+78** → `python3 -m unittest discover -s tests` **876/876 OK** (798 + 78), `tests.test_studio_mvp04_mock` **153/153 OK**, `tests.test_security` **2/2 OK**. 실측 로그 `work/studio-mvp-04-cli-1221-unittest.txt`, `work/studio-mvp-04-cli-1221-secret.txt`.
  - 미실행/유지: `main` 병합·운영 반영·실제 Windows PC·실연결·로그인·설치·결제·외부 전송·로컬 변환 실행 0, `STOP=TRUE`·0원 유지.

## 0.7.19
- STUDIO-MVP-04 MOCK adapter 격리 선행 구현 (`GPT-LAB-1220-STUDIO-MVP-04`, 담당 `vooy-1` `OPEN` 지속 → `pickle-1` 선행) — 격리 브랜치 `feat/studio-mvp-04-mock-1221` (`origin/main@0bddb7a` 분기). **0원 · `STOP=TRUE` 불변 · 외부 연결/호출/인증/설치/결제/실PC 조작 0 · 외부 전송 0 · 로컬 실행 0**, `main`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/d-collector-prep-1221@7136664` 무수정, `TASK 205`·`QUALITY-04` 원본 기록 무수정.
  - **신규 `lab/studio_mvp04/contracts.py`**: 4종 도구(Higgsfield·CapCut·Skydive·FFmpeg) 메타·공식 지원표(`support_matrix`·`contract_summary`), 5종 상태(`UNCONNECTED`·`AUTH_REQUIRED`·`ZERO_COST_BLOCKED`·`SIMULATED`·`APPROVAL_REQUIRED`)·전이 표(`TRANSITIONS`)·불변식(`INVARIANTS`), 수동 대체/수동 인계(`ManualHandoff`, `validate_manual_handoff`) 스키마. `manualFallback`·상태 라벨·핵심 6필드는 슬롯 `studio_integrations.js`(`studio-mvp-01-mock-adapter/1`)와 동일 문자열. 미확인 항목은 전부 `미확인(BLOCKED)` 표기.
  - **신규 `lab/studio_mvp04/policy.py`**: 슬롯 규칙의 `normalize_context`·`evaluate_gate`·`transition_state`·`create_registry` 이식 + 정책 계층 `ApprovalLedger`·`ApprovalRecord`·`evaluate_with_approval`·`StudioMvp04Policy`. `stop` 기본값 `true`(fail-closed), `costKrw > budgetLimitKrw` → `ZERO_COST_BLOCKED`, 미승인 `SIMULATED`/`APPROVAL_REQUIRED` → `APPROVAL_REQUIRED`, 원장 유효 승인(도구·인계 일치·비만료·`maxCostKrw=0`·비철회)만 인정, `revoke()` 즉시 `revoked=true, approved=false`로 다음 판정부터 차단. `StudioMvp04Policy.STOP_LOCKED=True`이며 STOP 해제 메서드 없음(항상 `STOP_ACTIVE`).
  - **신규 `lab/studio_mvp04/mock_adapters.py`**: `@runtime_checkable ToolAdapter` 프로토콜과 4종 MOCK 어댑터(`HiggsfieldMockAdapter`·`CapCutMockAdapter`·`SkydiveMockAdapter`·`FfmpegMockAdapter`), `MockAdapterRegistry`·`create_default_registry`. `NETWORK_ENABLED=False`, `REAL_PC_CONTROL=False`, `external_calls`·`network_calls`·`local_exec_calls` 항상 0. 호출자의 `approved=True` boolean은 무시하고 원장 승인만 반영, 유효 요청 예산은 0원 상한(`ZERO_COST_CEILING_KRW=0`)으로 고정. `simulate`는 금지 작업(`connect`·`install`·`login`·`purchase`·`control-pc` 등) → `FORBIDDEN_OPERATION`, 도구별 허용 모의 작업 외 → `UNSUPPORTED_OPERATION`, 게이트 차단 → 게이트 코드, 통과 시에도 `DRAFT (SYNTHETIC)` 합성 화면 JSON만 반환(`executed=false`, 과금·설치·실PC 조작 0). `create_manual_handoff`는 계약 검증 통과 시에만 인계서 생성.
  - **신규 `tests/test_studio_mvp04_mock.py`**: 153개 `unittest` 케이스(계약 상수·슬롯 문자열 일치, 컨텍스트 정규화, 슬롯 예시 15건 판정, 전이 20쌍 전수, 승인 등록·만료 경계·철회 즉시 차단, 4종 어댑터 합성 경로, 수동 인계 민감값·금지 지시 검증, AST 안전 스캔·비밀값 모양 스캔).
  - **문서**: `docs/STUDIO_MVP_04_MOCK_CONTRACT.md` — 4종 공식 지원표 요약, 5종 상태·전이·게이트·0원·승인/철회·수동 인계·어댑터·미확인(BLOCKED) 목록.
  - Tests: **+153** → `python3 -m unittest discover -s tests` **798/798 OK** (645 + 153), `tests.test_security` **2/2 OK**. 실측 로그 `work/studio-mvp-04-mock-1221-unittest.txt`, `work/studio-mvp-04-mock-1221-secret.txt`.
  - 미실행/유지: `main` 병합·운영 반영·실제 Windows PC·실연결·로그인·설치·결제·외부 전송·로컬 변환 실행 0, `STOP=TRUE`·0원 유지.

## 0.7.18
- QUALITY-04 **잔여 P3 3건 마감 패치** (`PKL3-RP-072` PASS 후속 · 비차단 P3 3건 + 관찰 O5-03) — 브랜치 `feat/quality-04-pref-1221`, `b07da4c` 후속 커밋. 0원·`STOP=TRUE`·네트워크/파일/프로세스 호출 0·`main@0bddb7a` 미변경·`TASK 198` 무수정. 변경 파일: `lab/quality04/schema.py`, `lab/quality04/evaluation.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`, `CHANGELOG.md`.
  - **A5-05(P3) 도로명 오탐 — 공백 단위·범위 하이픈**: 단독 도로명+번지 판정의 뒤쪽 경계에 공백·탭 뒤 한글 단위(`개`·`장`·`분`·`초`·`도`·`배`·`단계`·`가지`·`번`·`회`·`등분`·`차선`·`시간`·`코스` 등, 조사가 붙은 `개를` 꼴 포함)와 범위 연산자(`2-3`·`2 - 3`·`2~3`)를 추가해 `무작위로 2 개 배치`·`도구로 3 가지 비교`·`도로 2 차선`·`무작위로 2-3개 배치` 등 11종 오탐을 해소했다. `무작위로`·`도구로`·`재료로`·`회로`·`도로`·`먼길`·`산길`·`등굣길`·`별개로`·`단위로`는 도로명 제외 목록에 추가했다. 진짜 도로명 22종 검출력과 정상 문맥 오탐 0 유지.
  - **B5-04(P3) 레코드·승인 이력 없는 프로젝트의 `evaluated_at` 하한**: 서비스 기준 시각 상수 `MIN_EVALUATED_AT = 2026-01-01T00:00:00+09:00`을 두고 모든 결과의 `evaluated_at`이 이보다 앞서면 `RESULT_INVALID`로 차단한다. 레코드도 승인 이력도 없는 새 저장소의 `AWAITING_APPROVAL`·`BASELINE` 결과도 2019·2020 같은 과거 시각 변조가 차단된다. 기존 프로젝트 고유 하한(레코드 `created_at`·승인 `decided_at`)과 미래 300초 상한은 유지.
  - **E5-03(P3) 요청형 자리표시 — 복합 어미 조합**: 자리표시 어간 뒤 요청형 꼬리의 접두를 단어 분할로 판정해 `대충+추천`·`좀+정`·`맘대로+정`·`마음대로+추천`·`아무렇게나+추천`·`대강+정` 같은 조합도 요청 필러로 인정한다. `아무거나 대충 추천해주세요`·`아무거나 좀 정해줘`·`아무거나 대충 선택해주세요`·`아무거나 맘대로 정해줘`·`아무거나 좀 추천해줘`·`아무거나 마음대로 추천해줘`·`아무거나 아무렇게나 추천해줘`·`아무거나 대강 정해줘` 8종이 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부된다(구체값 26종 오탐 0 유지).
  - **O5-03(관찰·선택) 빈 문자열 `at=""`**: 기준 시각 `at`은 `None`(생략)일 때만 저장소 시계로 대체하고, 명시적으로 전달된 빈 문자열·비문자열 거짓값(`0`·`False`·`[]`·`{}`)은 `RESULT_INVALID`로 fail-closed 처리한다. 만료 레코드가 있어도 주된 코드는 `RESULT_INVALID`다.
  - Tests: `tests/test_quality04_preference.py`에 `ResidualP3ZeroTests` 5건 추가(총 156건) → 실측 `tests.test_quality04_preference` **156/156 OK**, 전체 `unittest discover -s tests` **801/801 OK**, `pytest` **801 passed, 369 subtests passed**, `tests.test_security` **2/2 OK**, `cli --verify` **6/6 OK**, `--synthetic-report` **3/3·28/28**. 피클 3 프로브 5종 무수정 재실행: `probe_quality04_b07da4c_check.py` **25/25 PASS**(보강 전 22/25), `probe_quality04_ae66b38.py` **59/59 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS**, `probe_quality04_ff693d0_final.py` **53/53 PASS**, `probe_quality04_ab1e1ff_extras.py` **37/37 PASS**.
  - 미검증/유지: `origin/main@0bddb7a` 무변경, `TASK 198` 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지, 실제 사용자 취향 데이터·실배포·시트 UI 연동 없음. 남은 관찰(O5-01·O5-02·O5-03)과 키 없는 재검증 한계(O-01·O-02·O-03)는 설계 한계로 기록.

## 0.7.17
- QUALITY-04 **비차단 P3 6건 마감 패치** (`PKL3-RP-071` PASS 후속) — 브랜치 `feat/quality-04-pref-1221`, `ab1e1ff` 후속 커밋. 0원·`STOP=TRUE`·네트워크/파일/프로세스 호출 0·`main@0bddb7a` 미변경·`TASK 198` 무수정. 변경 파일: `lab/quality04/schema.py`, `lab/quality04/evaluation.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`, `CHANGELOG.md`.
  - **E4-04(P3·우선) 도로명 주소 오탐 회귀**: 단독 도로명 패턴을 "도로명 + 독립 번지 숫자"로 재설계했다. 번지 숫자가 한글 단위·조사(`개`·`장`·`분`·`도`·`배`·`단계`·`가지`·`번`·`등분`)나 영문·숫자에 바로 붙으면 주소에서 제외하고, `…으로` 조사·`가로`·`세로`·`바로`·`그대로`·`차례로`·`결과로` 같은 부사/조사 단어는 도로명 후보에서 제외해 조사 `로`+숫자 정상 한국어 문장 12종 오탐을 해소했다(0↔0).
  - **E4-03(P3) 2글자 도로명·가번지**: 2글자 도로명(`종로` 등)·가번지 형식(`종로3가` 등)·하이픈 번지(`123-4`)를 도로명 주소로 검출하도록 보강했다(E4-04 오탐 0과 균형).
  - **C4-03(P3) 적용 레코드 없는 결과의 하한**: `EMPTY`·`BASELINE`·`AWAITING_APPROVAL` 결과도 해당 프로젝트의 최초 레코드 `created_at`과 최초 승인 결정 `decided_at` 중 가장 이른 시각을 `evaluated_at` 과거 하한으로 적용해 2019·2020 등 과거 시각을 `RESULT_INVALID`로 차단한다.
  - **C4-04(P3·회귀) naive `at` TypeError**: 검증 기준 시각(`at`)이 시간대 없는 naive 값이거나 해석 불가하면 offset-aware `evaluated_at`과 비교하기 전에 `RESULT_INVALID`로 fail-closed 처리한다(`validate_evaluation_result`·`apply_evaluation_result`).
  - **E4-07(P3) 공백 포함 `~`·`:` 구분자**: 구분자 정규화 뷰에서 물결(`~`)·콜론(`:`) 둘레의 공백·탭도 축약해 공백 포함 물결·콜론 구분 휴대전화를 차단한다(시간 범위·타임스탬프·비율 오탐 0 유지).
  - **F4-03(P3) 요청형 자리표시 추가 변형**: 요청 어미 집합에 `골라요`·`골라줘`·`해줄래요` 등을, 접두·단독 허용 목록에 `맘대로`·`마음대로`·`대충`·`적당히`·`좀`·`추천좀`·`아무렇게나` 등을 추가해 `아무거나 맘대로 해`·`아무거나 추천 좀 해주세요`·`아무거나 골라요`·`아무거나 맘대로`·`아무거나 좀 해`·`아무거나 대충 해`를 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부한다(구체값 오탐 0).
  - Tests: `tests/test_quality04_preference.py`에 `ResidualP3E404RoadBoundsTests` 5건 추가(총 151건) → 실측 `tests.test_quality04_preference` **151/151 OK**, 전체 `unittest discover` **796/796 OK**, `pytest` **796 passed(203 subtests)**, `tests.test_security` **2/2 OK**, `cli --verify` **6/6 OK**, `--synthetic-report` **3/3·28/28**. 피클 3 프로브 4종 무수정 재실행: `probe_quality04_ab1e1ff_extras.py` **37/37 PASS**(보강 전 31/37, 실패 6항목 전부 해소), `probe_quality04_ff693d0_final.py` **53/53 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS**, `probe_quality04_ae66b38.py` **59/59 PASS**.
  - 미검증/유지: `origin/main@0bddb7a` 무변경, `TASK 198` 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지, 실제 사용자 취향 데이터·실배포·시트 UI 연동 없음. O-04M·O-05·O-06 관찰과 키 없는 재검증 한계(O-01·O-02·O-03)는 설계 한계로 기록한다.

## 0.7.16
- QUALITY-04 **비차단 P3 8건·스키마 버전 메모 마감 패치** (`PKL3-RP-070` PASS 후속) — 브랜치 `feat/quality-04-pref-1221`, `ff693d0` 후속 커밋. 0원·`STOP=TRUE`·네트워크/파일/프로세스 호출 0·`main@0bddb7a` 미변경·`TASK 198` 무수정. 변경 파일: `lab/quality04/schema.py`, `lab/quality04/profile.py`, `lab/quality04/evaluation.py`, `lab/quality04/__init__.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`, `CHANGELOG.md`.
  - **B3-16·B3-17·B3-18(P3) 결과 메타데이터 대조**: `data_origins`를 실제 적용 레코드의 `data_origin` 집합과 대조하고, `excluded`를 `evaluated_at` 시점 저장소의 제외 목록·사유와 순서까지 대조한다. `evaluated_at`이 적용 레코드의 `created_at`·`updated_at`보다 앞서거나 검증 기준 시각보다 300초(`MAX_EVAL_FUTURE_SKEW_SECONDS`)를 넘어 미래면 `RESULT_INVALID`로 차단한다(승인 재승인 재허용 계약 C-08 유지).
  - **B3-19(P3) `include_shared` 자기신고 차단**: `evaluate_candidates`가 발급한 결과 다이제스트를 저장소의 임시 영수증 원장(`_issued_results`, 직렬화 제외)에 `include_shared` 옵트인과 함께 묶고, `include_shared=True` 결과는 같은 옵트인으로 발급된 다이제스트일 때만 수용한다. `validate_evaluation_result`/`apply_evaluation_result`에 `include_shared` 명시 인자(외부 바인딩)를 추가했다.
  - **C3-09·C3-10·C3-11(P3) 개인정보 패턴**: 시/군/구 없이 오는 도로명+번지 주소(≥2 한글 + 로/길 + 번지, `…으로`·바로·가로·세로 제외), 공백 포함 점 구분 휴대전화·주민등록번호·계좌, 물결(~)·콜론(:) 구분 휴대전화를 추가로 차단하고 정상 문맥 오탐 0을 유지했다.
  - **D3-04(P3) 요청형 자리표시 확장**: `아무거나 해`·`아무거나 추천해주세요`·`아무거나 좋아요`·`적당히 해주면 돼요`·`아무거나 괜찮아요`·`아무거나 선택해주세요`를 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부하고 `아무거나 해도 되는 디자인` 같은 구체값은 수용 유지.
  - **O-04 스키마 버전·마이그레이션**: `SCHEMA_VERSION`·`RECORD_SCHEMA`를 `/2`로 상향하고, `from_json`이 `/1`(6a105e6 형식) 페이로드를 `_migrate_legacy_payload`로 업그레이드한 뒤 동일한 `/2` 엄격 검증을 적용한다. `/2` 페이로드의 키 누락은 계속 거부한다.
  - Tests: `tests/test_quality04_preference.py`에 `ResidualP3FinalTests` 7건 추가(총 146건) → 실측 `tests.test_quality04_preference` **146/146 OK**, 전체 `unittest discover` **791/791 OK**, `pytest` **791 passed(203 subtests)**, `tests.test_security` **2/2 OK**, `cli --verify` **6/6 OK**, `--synthetic-report` **3/3·28/28**. 피클 3 최종 프로브 `probe_quality04_ff693d0_final.py` 무수정 **53/53 PASS**(보강 전 45/53), `probe_quality04_ae66b38.py` **59/59 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS** 유지.
  - 미검증/유지: `origin/main@0bddb7a` 무변경, `TASK 198` 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지, 실제 사용자 취향 데이터·실배포·시트 UI 연동 없음. 키 없는 재검증의 한계(O-01·O-02·O-03)와 영수증 원장 미직렬화는 설계 한계로 기록.

## 0.7.15
- QUALITY-04 **잔여 P2·P3 최종 보강 패치** (`PKL3-RP-069` CONDITIONAL 대응) — 브랜치 `feat/quality-04-pref-1221`, `6a105e6` 후속 커밋. 0원·`STOP=TRUE`·네트워크/파일/프로세스 호출 0·`main@0bddb7a` 미변경·`TASK 198` 무수정. 변경 파일: `lab/quality04/schema.py`, `lab/quality04/profile.py`, `lab/quality04/evaluation.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`, `CHANGELOG.md`.
  - **F-01-R1·R3(P2·P3) 이력 스냅샷 메타 바인딩**: `history[].snapshot`에 불변 메타데이터 `record_id`·`project_id`·`data_origin`·`synthetic`을 포함하고 스냅샷 형식·불변성·최종 스냅샷=현재 레코드 검사를 확장했다. `project_id` 단일 필드 이동, `record_id` 변경, `data_origin`/`synthetic` 뒤바꿈을 `ValidationError`(`STORE_PAYLOAD_INVALID`)로 차단.
  - **F-01-R2(P2) 승인 결정 이력**: 프로젝트 승인 레코드에 append-only `history`(`seq`·`approved`·`decided_at`·`note`)를 추가하고 `approve_project`/`revoke_project_approval`마다 결정을 누적한다. `from_json`은 `seq` 연속·시각 비역행·note 정규화와 현재 `approved`/`approved_at`/`decided_at`/`note`↔마지막 결정 일치를 검증해 철회된 승인의 2필드 재활성화(`approved`+`approved_at`)를 차단.
  - **F-03-R1·R2·R3·R4(P2·P3) 결과 무결성**: `validate_evaluation_result`가 `applied_preferences` 각 항목의 `domain`·`option_id`·`polarity`를 저장소의 실제 레코드와 대조한다. 결과에 후보 스냅샷 `candidates`(`candidate_id`·`base_score`·`attributes`)와 `include_shared`를 기록하고, `matched_prefer`/`matched_avoid`의 `record_id` 중복을 금지하며, 후보 스냅샷+적용 항목으로 `rows`·`ranking`·`recommendation` 전체를 재계산 대조한다. `APPLICABLE` 결과의 적용 목록이 `evaluated_at` 시점 저장소 적용 가능 목록과 같은지도 확인한다. 편극/선택지 반전, 중복 일치 복제, 일치 항목 삭제(과소 적용), `base_score` 변조, 적용 항목 누락(다이제스트 재계산 동반 포함)을 모두 `RESULT_INVALID`로 차단.
  - **F-04-R1~R5(P3) 개인정보 패턴 변형**: 검사 전 구분자 정규화 뷰(유니코드 대시·가운뎃점·슬래시→하이픈, 하이픈 둘레 공백 제거)를 추가해 공백 포함 하이픈 휴대전화와 비ASCII 구분자 휴대전화, 점 구분 주민등록번호·계좌를 차단. 괄호 지역번호 국제전화, 은행/계좌 키워드 뒤 공백 묶음 계좌, 시 표기 없는 군/구+읍/면 주소, 쉼표·동 없는 도로명+번길 번호 주소까지 확장. 정상 문맥·버전 표기 오탐 0건 회귀 확인.
  - **F-08-R1(P3) 요청형 자리표시**: `아무거나 해주세요`·`적당히 해줘`·`상관없어요`·`아무거나 입력`·`기타 등등` 같은 요청 어미·입력 표현 변형을 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부하고, `테스트 화면을 처음 보는 사용자` 같은 구체값은 계속 수용.
  - Tests: `tests/test_quality04_preference.py`에 `ResidualP2P3HardeningTests` 15건 추가(총 139건) → 실측 `tests.test_quality04_preference` **139/139 OK**, 전체 `unittest discover` **784/784 OK**, `pytest` **784 passed(172 subtests)**, `tests.test_security` **2/2 OK**, `cli --verify` **6/6 OK**, `--synthetic-report` **3/3·28/28**. 피클 3 원본 프로브 `probe_quality04_ae66b38.py` 무수정 **59/59 PASS** 유지, 신규 적대적 프로브 `probe_quality04_6a105e6_extras.py` **52/52 PASS**(보강 전 39/52).
  - 미검증/유지: `origin/main@0bddb7a` 무변경, `TASK 198` 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지, 실제 사용자 취향 데이터·실배포·시트 UI 연동 없음. 키 없는 재검증·`result_digest`의 한계(O-01·O-02)는 설계 한계로 유지.

## 0.7.14
- QUALITY-04 **P2·P3 보강 패치** (`PKL3-RP-067` CONDITIONAL 대응) — 브랜치 `feat/quality-04-pref-1221`, `ae66b38` 후속 커밋. 0원·`STOP=TRUE`·네트워크/파일/프로세스 호출 0·`main@0bddb7a` 미변경·`TASK 198` 무수정. 변경 파일: `lab/quality04/schema.py`, `lab/quality04/profile.py`, `lab/quality04/evaluation.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`, `CHANGELOG.md`.
  - **F-01(P2) `from_json` 상태·스냅샷 재검증**: 레코드 필수 키·타입·선택지, `confirmation`↔`user_confirmed`↔`confirmed_at`, `withdrawn`↔`active`↔`withdrawn_at`, `version`≥1·이력 버전 연속(1..version), `create`/`confirm`/`revise`/`withdraw` 전이와 `changed_fields`, 최종 스냅샷=현재 레코드, `synthetic`/`shared`/`expires_at`, 승인 레코드 `approved` 불리언·시각·note, tombstone을 재검증한다. 불일치·키 누락·손상된 `expires_at`은 `ValidationError`. 유효하지 않은 `confirmation` 문자열의 레코드는 적재하지 않아 평가에서 제외한다(fail-closed). 미확인(HYPOTHESIS)→CONFIRMED 승격, 철회 해제, 버전 롤백·스냅샷 변조를 모두 차단.
  - **F-02(P2) TTL 기본 기준**: `validate_evaluation_result`/`apply_evaluation_result`에서 `at` 생략 시 결과의 `evaluated_at`이 아니라 저장소 현재 시각(`store._at(None)`, `clock` 주입 지원)으로 만료를 판정해 만료 취향을 `PREFERENCE_EXPIRED`로 차단.
  - **F-03(P2) 평가 결과 무결성**: `evaluate_candidates` 결과에 `result_digest`(정렬 JSON SHA-256)를 추가하고 `validate_evaluation_result`가 다이제스트, `mode`/`status`/`approved`/`applied_preferences`/`preference_versions` 정합, `rows` 점수·보정·일치 목록, `ranking`/`recommendation` 재계산을 검사한다. `applied_preferences`를 비워 철회를 우회하는 변조 등은 `RESULT_INVALID`로 차단.
  - **F-04(P2) 개인정보 패턴 확장**: 유선전화(`02`·지역번호·`070`), 국제전화(`+`·`00`·`+82`), 괄호·5자리 꼬리 휴대전화, 외국인 포함 RRN 뒷자리 5~8, 계좌 모양(하이픈 묶음 10~16자리·연속 10~16자리·은행 키워드), 주소 모양(행정구역·도로명+동·호), `www.`·`hxxp`·`fxp` URL, 숫자가 섞인 32자 이상 소문자 snake_case 토큰을 차단하도록 확장하고 정규화에서 제로폭/형식 문자(`Cf`)를 제거한다. 합성 보고서 점검 이름 같은 소문자 영문·밑줄 식별자와 정상 문맥 오탐 0건 회귀 테스트 추가.
  - **F-05~F-08(P3)**: 필수 키 누락 시 `KeyError` 대신 `ValidationError`; `approve_project` 비불리언 `approved`는 승인하지 않고(`approved is True`만 승인) `from_json` 비불리언 `approved`는 거부; `record_id`/`candidate_id`/`project_id`/`task_id` 정규식을 `\A...\Z` + `fullmatch`로 엄격화(후행 개행·공백·제어문자 차단); 구두점·조사/어미·반복·`테스트용`·`TBD!` 같은 자리표시 변형을 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부.
  - Tests: `tests/test_quality04_preference.py`에 `P2P3HardeningRegressionTests` 17건 추가 → 실측 `tests.test_quality04_preference` **124/124 OK**, 전체 `unittest discover` **769/769 OK**, `pytest` **769 passed(147 subtests)**, `tests.test_security` **2/2 OK**, `cli --verify` **6/6 OK**. 피클 3 원본 `probe_quality04_ae66b38.py` 무수정 실행 **59/59 PASS**(보강 전 47/59).
  - 미검증/유지: `origin/main@0bddb7a` 무변경, `TASK 198` 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지, 실제 사용자 취향 데이터·실배포·시트 UI 연동 없음.

## 0.7.13
- QUALITY-04 (`GPT-LAB-1220-QUALITY-04`, TASK 198) 사용자 명시 선호 기반 취향 프로필 **격리 선행 개발** — 브랜치 `feat/quality-04-pref-1221` (`origin/main@0bddb7a` 분기), 0원·`STOP=TRUE`·외부 연결/파일 실행 0건·`main` 미변경. `TASK 198` 담당(`vooy-1`) 상태·원본 미수정. 병렬 격리 브랜치(`feat/studio-mvp-04-mock-1221`, 0.7.10~0.7.13)와 번호 충돌을 피해 0.7.14로 매김(통합 시 0.7.13으로 재부여). 신규 파일: `lab/quality04/__init__.py`, `schema.py`, `profile.py`, `evaluation.py`, `synthetic.py`, `cli.py`, `tests/test_quality04_preference.py`, `docs/QUALITY_04_PREFERENCE_PROFILE.md`.
  - **명시 선택만 기반**: 선택형 입력 양식(`build_input_form`, 5영역 — 디자인 스타일·가독성·기능 완성도·영상 연출·영상 일관성), 선택지 카탈로그, `user_confirmed` 필수. 미확인 선택은 `HYPOTHESIS`로 분리 저장되고 평가·추천에서 제외(`HYPOTHESIS_NOT_CONFIRMED`). 개인정보 패턴(이메일·전화·주민번호 모양·URL·긴 토큰·@멘션)은 자유 텍스트 저장 전 차단.
  - **영상·글·이미지·UI 예시 요청 구체화**: `build_example_request`가 `상황(situation)`·`대상(subject)`·`사용처(usage)`·`목적(purpose)`·`활용법(application)` 5필드를 모두 2~120자 구체값으로 요구하고 자리표시 값(아무거나·적당히 등)과 개인정보를 거부.
  - **수정/철회/삭제와 버전 이력**: `revise`(버전+1, 이전 스냅샷 `history` 보존, 미확인 수정 시 HYPOTHESIS로 강등), `confirm_hypothesis`, `withdraw`(즉시 비활성·`withdrawn_at`), `delete`(내용 없는 tombstone). `validate_evaluation_result`/`apply_evaluation_result`가 철회(`PREFERENCE_WITHDRAWN`)·삭제(`PREFERENCE_DELETED`)·수정(`PREFERENCE_REVISED`)·만료(`PREFERENCE_EXPIRED`)·미확인·승인 철회(`PROJECT_APPROVAL_REVOKED`)를 즉시 차단(fail-closed).
  - **프로젝트/작업별 기본 격리**: 모든 API에 `project_id` 필수, 교차 프로젝트 접근은 `NotFoundError`, `task_id` 스코프 격리(`TASK_SCOPE_MISMATCH`), 공유 항목은 `include_shared=True` 없이는 제외. 프로젝트별 사용자 승인(`approve_project`, 기본 미승인 → `AWAITING_APPROVAL`) 후에만 적용.
  - **합성 평가 3회 비교 + 격리 점검**: `run_synthetic_evaluation()` — ① 기록→승인→반영(기준선 `cand-clean-story` 74 → 반영 후 `cand-grid-guide` 90), ② 수정→이전 결과 차단→재평가(v1 `cand-fast-cuts` 76 → v2 `cand-measured` 82), ③ 철회·삭제→즉시 차단→기준선 복귀. 실측 결과 케이스 3/3·점검 28/28·격리 통과, 비용 0원·외부 호출 0. 실제 개인 취향 데이터는 코드·테스트·문서에 포함하지 않음(전부 `synthetic_fixture`).
  - **오프라인 CLI**: `python3 -m lab.quality04.cli --form|--example|--synthetic-report|--verify`. 표준 라이브러리(argparse·json 등)만 사용, 네트워크·파일·프로세스 호출 없음(AST 안전 스캔 테스트로 고정).
  - Tests: `tests/test_quality04_preference.py` 추가. 실측: `tests.test_quality04_preference` 107/107 OK, 전체 `unittest discover` 752/752 OK, `pytest` 752 passed(93 subtests), `tests.test_security` 2/2 OK, `cli --verify` 6/6 OK.
  - 미검증/유지: 실제 사용자 취향 입력·수집·시트/미니앱 UI 연동 미실시, mem0는 설계 참고만(설치 0), `TASK 198` OPEN·담당 `vooy-1` 유지, `main` 미변경.

## 0.7.12
- 브리지 v1.4.2 **F-07·E-30(X-14) 보강**(`PKL3-RP-074` · `PKL2-RP-050`) — 격리 브랜치 `feat/bridge-p2-hardening-1221`(기반 `58304f4`), 0원·유료/외부 API 0건·실제 Apps Script 배포/실행 0건·`origin/main@0bddb7a` 무변경·`TASK` 무수정. 변경: `bridge/Code.gs`, `bridge/README.md`, `tests/test_bridge_p2_hardening.py`, `docs/BRIDGE_P2_HARDENING_1221.md`.
  - **F-07 (P3) 원장 맵 순환 참조 fail-closed**: `saveWorkerPropMaps_` 가 `trimWorkerLedgerMap_` 을 `serializeWorkerState_` 보다 먼저 호출해 `DONE`·`HANDOFFS`·`CHECKPOINTS` 맵의 순환 참조가 `JSON.stringify` `TypeError` 로 새고 `STOP=FALSE`·로그 없음이 되던 문제. `trimWorkerLedgerMap_` 의 직렬화를 `try/catch` 로 감싸 `workerStateUnserializable_` 로 `serializeWorkerState_` 와 동일한 `WORKER_STATE_UNSERIALIZABLE` + `LAB_WORKER_STOP=TRUE` fail-closed(로그 `WORKER_STATE_UNSERIALIZABLE prop=... reason=...`)로 처리한다. 여러 맵 중 뒤쪽 맵이 순환 참조여도 아무 속성도 쓰지 않는 all-or-nothing + STOP 유지.
  - **E-30 / X-14 (P3) CHECKPOINTS 엔트리 수 트림 seq 기준**: 엔트리 수 상한(20) 트림이 `seq` 정렬 전 `Object.keys` 순서로 지워 정수형 `task_id` 가 새 `seq` 여도 먼저 지워질 수 있던 문제. `bySeq` 맵(CHECKPOINTS)은 `seq` 오름차순 정렬을 먼저 한 뒤 엔트리 수 상한과 바이트 예산 트림을 같은 순서로 수행하고, `workerCheckpoint_` 인라인 트림도 `trimWorkerLedgerMap_` 로 통일했다.
  - Tests: `tests/test_bridge_p2_hardening.py` **31→37건**(정적 11→14, 런타임 20→23; 신규 6 = 정적 3 + 런타임 3). `unittest discover` **682/682 OK**, `pytest` **682 passed + 6 subtests**, `tests.test_security` 2/2 OK.

## 0.7.11
- 브리지 v1.4.2 **F-01(P2)·P3 보강**(`PKL3-RP-073` · `PKL2-RP-049`) — 격리 브랜치 `feat/bridge-p2-hardening-1221`(기반 `497c994`), 0원·유료/외부 API 0건·실제 Apps Script 배포/실행 0건·`origin/main@0bddb7a` 무변경·`TASK` 무수정. 변경: `bridge/Code.gs`(v1.4.2-fix), `bridge/README.md`, `tests/test_bridge_p2_hardening.py`, `docs/BRIDGE_P2_HARDENING_1221.md`.
  - **F-01 (P2) `DONE` 원장 8KB 조기 발동 해소**: 정상 완료 40건째쯤에 `MAX_DONE_ENTRIES`(60)보다 8KB 가드가 먼저 걸려 `WORKER_STATE_TOO_LARGE` + `LAB_WORKER_STOP=TRUE` 로 큐가 멈추던 문제. `trimWorkerLedgerMap_` 이 `saveWorkerPropMaps_` 의 직렬화 전에 `DONE`·`HANDOFFS`·`CHECKPOINTS` 맵을 엔트리 수 상한(60/20/20)과 UTF-8 바이트 예산 `MAX_STATE_PROP_TRIM_BYTES = 7200` 안으로 오래된 엔트리부터 정리한다(`WORKER_STATE_TRIMMED prop=... removed=... bytes=... budget=...`). `CHECKPOINTS` 는 `seq` 기준으로 오래된 것부터(갱신 시 삭제 후 재삽입으로 최신 유지). 마지막 1건은 지우지 않으므로 단일 엔트리가 한도를 넘거나 `LEASES`·`ATTEMPTS` 처럼 트림 불가한 맵은 기존처럼 `WORKER_STATE_TOO_LARGE` fail-closed. 완료 65건 연속 저장에서 `STOP=FALSE`·`DONE` ≤ 7,200B·최근 완료 `DUPLICATE` 유지 확인.
  - **F-02 (P3) 입력 단계 UTF-8 바이트 상한**: `checkpoint` 16,000자(문자 수)·`handoff.checkpoint` 무제한을 각각 `MAX_CHECKPOINT_BYTES`(4,096B)·원장 단일 엔트리 `MAX_LEDGER_ENTRY_BYTES`(6,144B) 검사로 바꿔, 저장 단계의 `WORKER_STATE_TOO_LARGE`+STOP 대신 상태·시트·lease 무변경으로 `FIELD_TOO_LONG`(`field`·`bytes`·`limit`) 사전 거부한다.
  - **F-03 (P3) 프로토타입 키 안전**: `workerPropMap_` 가 `Object.create(null)` + `toNullProtoMap_` 로 프로토타입 없는 맵을 돌려주고 `rowById` 도 `Object.create(null)`. `ownGet_` 로 `WORKER_ROUTES`·`TASK_TRANSITIONS`·`DEBATE_TRANSITIONS`·`ZERO_COST_FIELDS`·필터 조회를 own property 만 보게 하고, 요청 본문은 null-prototype 객체에 머지한다. `action=constructor/__proto__/toString` 은 `UNKNOWN_ACTION`, 상태 맵의 프로토타입 키가 `INTERNAL_ERROR`를 내지 않는다.
  - **P3-05**: `retry_after_seconds` 와 실패 카운터 Cache TTL 을 `Math.min(WINDOW_SECONDS, Math.max(1, ...))` 로 1~600초 클램프.
  - **P3-02·P3-04·P3-08**: `WORKER_STATE_UNSERIALIZABLE` 를 README 응답 코드 표에 추가하고 직렬화 불가 시에도 `LAB_WORKER_STOP=TRUE` 로 fail-closed(로그 `WORKER_STATE_UNSERIALIZABLE prop=...`). `cache.put` 장애 시 인증 실패가 누적되지 않아 레이트 리밋이 fail-open 이라는 한계를 README·문서에 명시. 0.7.10 의 `정적 5 + quickjs 16` 오기를 `정적 6 + 런타임 15` 로 정정.
  - **한계(범위 밖으로 구분)**: F-04(`cache.put` 장애 시 인증 실패 미누적)·F-05(손상 인증 카운터 리셋)·F-06(실패 카운터 get→put 비원자)는 단일 Apps Script 프로젝트의 CacheService 제약으로 남는다.
  - Tests: `tests/test_bridge_p2_hardening.py` **21→31건**(정적 6→11, 런타임 15→20; 신규 10건 = 정적 5 + 런타임 5: 65건 연속 완료, 단일 초과·트림 불가 fail-closed, 체크포인트/핸드오프 입력 상한, 프로토타입 키, retry_after 클램프). `unittest discover` **676/676 OK**, `pytest` **676 passed + 6 subtests**, `tests.test_security` 2/2 OK.

## 0.7.10
- 브리지 P2 보강(`CLAUDE1-MSG-1221-01` / `PKL2-CLAUDE-001`) — 격리 브랜치 `feat/bridge-p2-hardening-1221`, 기반 `main@0bddb7a`. 0원·유료/외부 API 0건·실제 Apps Script 배포/실행 0건·`main` 미변경·실사용자 데이터 0. 변경: `bridge/Code.gs`(v1.4.1→v1.4.2), `bridge/README.md`, `tests/bridge_gas_mocks.js`(신규), `tests/test_bridge_p2_hardening.py`(신규), `tests/test_bridge_repo.py`, `docs/BRIDGE_P2_HARDENING_1221.md`(신규).
  - **(a) `workerPropMap_` fail-closed**: `LEASES`/`DONE`/`ATTEMPTS` 등 작업자 상태 JSON 파싱 실패·비객체(배열·문자열·null·숫자) 값을 `{}` 로 대체하던 fail-open을 제거. `workerStateCorrupt_` 가 `LAB_WORKER_STOP=TRUE` 로 전환하고 `STATE_CORRUPT` 오류를 반환한다(빈/미설정 속성만 정상 `{}`). 활성 lease·완료 원장 소실로 인한 중복 실행을 차단.
  - **(b) `saveWorkerPropMaps_` 원자적 저장 + 8KB 가드**: `MAX_STATE_PROP_BYTES = 8 * 1024`(UTF-8 바이트). 모든 맵을 먼저 직렬화·크기 검사해 하나라도 넘거나 직렬화 불가면 아무 속성도 쓰지 않는다(`WORKER_STATE_TOO_LARGE`). 순차 저장 뒤 되읽기 검증, 중간 실패·불일치 시 이전 값으로 롤백(없던 값은 삭제) 후 `WORKER_STATE_SAVE_FAILED`. 크기 초과·저장 실패 시 `LAB_WORKER_STOP=TRUE`. 다중 상태 저장 7곳을 `saveWorkerPropMaps_` 로 통합, `saveWorkerPropMap_` 은 단일 래퍼로 유지.
  - **(c) `bumpWriteBudget_` 잠금 내부 이동 + Cache 장애 fail-closed**: `mutate_` 가 `withScriptLock_` 안에서 `bumpWriteBudget_()` 를 호출해 `LAB_WRITE_COUNT` get→put 을 원자화. `CacheService` 장애·카운터 손상(`^\d+$` 아님) 시 `WRITE_BUDGET_UNAVAILABLE`(retryable)로 거부(기존 fail-open 제거). 분당 20회 초과는 `RATE_LIMITED` 유지.
  - **(d) 인증 실패 레이트 리밋 + 감사 로그**: `authenticate_`(`LAB_AUTH_FAIL_API`)·`authenticateWorker_`(`LAB_AUTH_FAIL_WORKER`) 종류별 `CacheService` 카운터. 10분(600초) 창에서 실패 10회 도달(10회 초과 시도부터) `AUTH_RATE_LIMITED`(`retry_after_seconds`), 카운터 Cache 장애 시 `AUTH_GUARD_UNAVAILABLE` fail-closed. `AUTH_AUDIT {"outcome","key_type","reason"}` 로그는 키 종류(`shared`/`enqueue`/`ai`/`api_key`/`worker_token`)와 사유 코드만 남기고 제출 키·토큰·해시·저장 값은 기록하지 않는다.
  - **(b) 부수 수정**: `workerLeaseTasks_` 가 만료 lease 를 회수했는데 새 `picked` 가 없으면 삭제된 `LEASES` 를 저장하지 않던 버그를 고쳐 `reaped` 일 때도 `LEASES`·`ATTEMPTS` 를 함께 저장한다(재회수로 attempts 가 가중되지 않음).
  - Tests: `tests/test_bridge_p2_hardening.py` **21건**(정적 6 + 런타임 15). quickjs 미설치 환경(CI)에서는 런타임 15건 skip, 정적 6건은 항상 실행. 합성 키/토큰·가짜 시트만 사용(`tests/bridge_gas_mocks.js`, 실제 시트 ID·비밀 값 없음).
  - 한계(정직): 실패 카운터는 Apps Script가 IP를 볼 수 없어 인증 종류별 전역이고 인증 성공이 카운터를 지우지 않는다. 캐시 `get` 전체 장애 시 읽기도 `AUTH_GUARD_UNAVAILABLE` 로 fail-closed. 시트 행 갱신 뒤 속성 저장이 실패하면 시트 쓰기는 롤백하지 못하고 STOP 전환으로 운영자 점검을 요구한다. 실제 배포·실행·시트 쓰기 0.

## 0.7.9
- HARDEN-01 (`GPT-LAB-1220-HARDEN-01`) 코드 보강 — 격리 브랜치 `feat/harden-1220`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경. 변경: `lab/alert_events.py`, `lab/pc_assist/observer_poc.py`, `tests/test_pc_assist_poc.py`, `tests/test_harden_1220.py`.
  - **P3 개인정보 마스킹 — hex 예외를 검증된 해시 전용 필드로 제한**: `sanitize_alert_text(field=...)`/`validate_alert_event`가 `sha256`·`commit`(40/64 hex)·`digest`(32/40/64/96/128)·`etag`(32/40/64)·`md5`·`sha1`·`sha512` 및 ``sha256:<hex>`` 같은 라벨 문맥과 생성형 `alr-<16 hex>` `event_id`에만 hex 예외를 준다. 임의 자유 텍스트·일반 ID·비정형 해시 필드 값에 삽입된 합성 전화/RRN을 엄격 검사로 탐지하고, 40자 이상 해시 모양 토큰(커밋 SHA·sha256 등)은 `_LONG_TOKEN_RE` 과차단에서 제외해 정상 해시 과마스킹 0건을 회귀 테스트로 고정했다.
  - **중첩 인코딩 5~6겹+·공백/제어문자·형식 앵커**: 퍼센트 디코딩·이스케이프 반복 한도를 8회로 올리고 한도 후에도 인코딩 잔존 시 `[REDACTED]`/`unresolved_encoding`으로 fail-closed. 숫자 그룹 사이 공백·공백 `Cc`(탭/개행/제어문자/전각공백 등)를 제거한 변형으로 전화/RRN을 추가 검사. 이벤트 구조는 반복 순회로 바꾸고 컨테이너 깊이 4 초과·노드 5,000 초과·문자 100,000 초과·입력 100,000자 초과 시 fail-closed. `CODE_RE`·`EVENT_ID_RE`·`_DEDUPE_SUFFIX_RE`·`HEX64_RE` 앵커를 `\Z`/fullmatch로 엄격화해 후행 개행·공백을 거부.
  - **누락 37건 unittest 이식**: `tests/test_pc_assist_poc.py`의 pytest 전용 37개 함수를 `unittest.TestCase`(`PcAssistPocTests`) 기반 동등 37개 메서드로 이식(pytest import·skip·shim 없음, `tmp_path`→`tempfile`+`addCleanup`, `monkeypatch`→`os.environ`+`unittest.mock.patch`). `python3 -m unittest discover`가 실제 수집·실행.
  - **장시간 안정성**: `AlertOutbox`의 `_emitted_keys`(TTL dict)·`_emitted_today`·`_emitted_this_hour`·`_last_emit_by_code`·`_digests`에 TTL/상한 정리(`_prune_state`)를 추가하고, 활성 항목은 새 항목을 위해 버리지 않고 새 발행을 `SUPPRESSED_STATE_CAP`으로 fail-closed. `snapshot()`에 `state_sizes`·`state_caps`·`pruned`를 노출. `_EgressState`에 `threading.Lock`을 두어 발급 시퀀스와 seal 1회 소비를 원자화하고(`EgressGate` 카운터도 락), 다중 스레드에서 동일 seal 중복 `DELIVERED` 0건을 검증.
  - Tests: **+17** (`tests/test_harden_1220.py`) + 이식 37건 → `unittest discover`·`pytest` 모두 **645 passed**, `tests.test_security` 2/2 OK. 원시 로그 `work/harden-1220-unittest.txt`, `work/harden-1220-pytest.txt`, `work/harden-1220-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows PC·시트 쓰기·Google Drive 접촉 0, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.8
- B·E 알림 마스킹·유실 **2차 보강**(`PKL2-RP-039`·`PKL3-RP-045` 잔여 P2 2건 + 핵심 P3 회귀) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경. 변경: `lab/alert_events.py`, `tests/test_ops_hardening_2106.py`, `docs/OPS_HARDENING_2106.md`.
  - **B9 (P2) 무작위 `event_id` 자기 거부 0.5% 알림 유실 해소**: 16진 `event_id`(`alr-<16 hex>`)·`dedupe_key`의 숫자 창이 전화/RRN 정규식에 우연 매칭돼 정상 합성 이벤트가 `validate_alert_event`에서 자기 거부되고 `AlertOutbox.submit` `ValueError`로 유실되던 결함(실측 5,000건 중 25건). `_hex_digest_false_positive()` 가드로 전화/RRN 히트가 **순수 숫자**이면서 a-f 글자를 포함한 **연속 16자 이상 16진 런**(해시) 안에 있을 때만 오탐으로 무시한다(구분자 있는 전화·구분자 없는 순수 숫자 전화/RRN은 계속 검출). `event_id`는 `[A-Za-z0-9][A-Za-z0-9_-]{2,63}`, `dedupe_key`는 `alert:<CODE>:<YYYYMMDDTHH>`로 엄격 형식 검증을 추가해 구조 필드에 자유 텍스트가 들어갈 수 없다. 무작위 `event_id` **5,000건 자기검증 실패 0건**(같은 표본 중 34건이 원시 정규식에 히트해 가드 경로가 실제 실행됨). 40자 커밋 SHA의 13자리 숫자 오탐도 함께 줄었다(40자 이상 토큰 규칙은 유지).
  - **AMN-22 (P2) 다중 퍼센트 인코딩·전각·중첩 이스케이프**: `_decode_percent_rounds()`/`_mask_percent_tokens()`가 **NFKC → 퍼센트 디코딩 → NFC/제어문자 정리** 순서로 수렴할 때까지 **최대 4회** 반복 디코딩하고, validator `_escape_variants()`도 NFKC·퍼센트 디코딩·JSON 언이스케이프를 단독·조합으로 **최대 3회** 반복해 모든 변형을 검사한다. `%252F`(이중)·`%25252F`(삼중)·`％２Ｆ`(전각)·`C%253A%255C…`·`%5Cn`/`%255Cn`·이중 백슬래시 모두 마스킹·차단, 정상 `100%25` 표기는 그대로 유지.
  - **AMN-02 (P3 회귀) 해소**: 비공백 `Cc`(예 `chr(7)`)를 공백으로 치환하던 것을 **삭제**로 바꿨다(공백류 `Cc`만 구분자 공백). `010-12<Cc>34-5678`이 숫자 그룹이 이어진 정상 전화번호 모양이 되어 `[REDACTED]`로 마스킹되고 validator에서도 거부된다.
  - **P3 `_records` 메모리 상한**: `AlertOutbox._records`도 `max_records`를 준수하도록 `_order`에서 밀려난 오래된 레코드를 함께 제거한다.
  - Tests: **+7** (`tests/test_ops_hardening_2106.py` 57→64: `AlertMaskingRound2Tests` 7건) → 전체 **591 passed, 6 subtests passed**, `unittest discover` 591 OK, `tests.test_security` 2/2 OK. 원시 로그 `work/ai-1-ops2106-pytest.txt`, `work/ai-1-ops2106-unittest.txt`, `work/ai-1-ops2106-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows/시트 쿼터 미검증, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.7
- B·E 보강(원직님 승인 B/E — `PKL3-RP-044` P2 5건 + `VOOY1-MSG-GPT-LAB-21-04-SYN` 알림 정책 통일) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경.
  - **B. 알림 마스킹 정규화**(`lab/alert_events.py`): 마스킹 전 **NFKC→NFC** 정규화(전각 `０１０-…`→ASCII, NFD 분해 한글 `비밀번호` 재결합)와 제어문자 `Cc`(`\n`·`\t`·`\r` 포함) 단일 공백 접기·연속 공백 축약을 적용해 `010-\n1234-5678` 우회를 닫았다(`AMN-03/06/08`). 전화·주민번호 정규식이 공백 둘레 하이픈·점·슬래시·유니코드 대시·전각하이픈 구분자 열을 허용(`AMN-15`)하고, `%XX` 퍼센트 인코딩 토큰은 디코딩 후 재마스킹한다(`AMN-22`, 표준 라이브러리만·네트워크 import 0). 선두 `0` 없는 `1[016789]` 모바일은 구분자가 있을 때만 매칭해 `alr-1051442186…` 같은 16진 `event_id` 과마스킹을 막았다. `validate_alert_event`는 중첩 dict/list 포함 모든 문자열과 직렬화 JSON을 원문/JSON 언이스케이프(`\uXXXX`·`\n`·`\t`·`\\`)/퍼센트 디코딩 변형으로 검사한다.
  - **E. 알림 정책 통일**(`AlertOutbox`): `VOOY1-MSG-GPT-LAB-21-04-SYN`(시간당 5건 + 묶음 요약, CRITICAL 예외, 시간 경계 리셋, `dedup 3600s`)과 `VOOY1-RP-PKLVOOY002`(일별 상한·P0 예약 1·야간 P0 전용·억제 미갱신)를 2계층으로 통일했다. 순서는 ⓐ 같은 코드 1시간 dedup(3600s) → ⓑ 야간 P0만 → ⓒ **시간당 상한 `max_per_hour=5`(비P0만, P0 예외)** 초과 시 `SUPPRESSED_HOURLY_CAP` + 같은 KST 시간 버킷에 `ALERT_DIGEST` 묶음 요약 1건 생성·누적 갱신 → ⓓ **일별 외곽 상한 `max_per_day=20`·`p0_reserve=1`** → ⓔ `EMIT`. 일별 기본값 5는 비P0 4건에서 예약에 막혀 시간당 상한이 발동할 수 없어(충돌) 외곽 상한을 20으로 조정했고 `max_per_day=5` 명시 시 기존 거동을 유지한다. `ALERT_DIGEST`도 `delivery.sent=false`·`live_verified=false`·`NOT_SENT`이고 `digests()`/`get_digest()`/`snapshot()["hourly_digests"]`·`snapshot()["policy"]`로 조회한다. Orchestrator `_handle_alert`는 시간당 상한 억제 시 `logs/orchestrator.jsonl`에 `event="alert_digest"`(`sent=false`)를 남긴다.
  - Tests: **+11** (`tests/test_ops_hardening_2106.py` 46→57: 마스킹 7·정책 4) → 전체 **584 passed, 6 subtests passed**, `unittest discover` 584 OK, `tests.test_security` 2/2 OK(비밀 스캔 0건). 원시 로그 `work/ai-1-ops2106-pytest.txt`, `work/ai-1-ops2106-unittest.txt`, `work/ai-1-ops2106-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows/시트 쿼터 미검증, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.6
- ③ 운영 하드닝(`PKL1-RP-OPS-001`, `GPT-LAB-1218-21-06`) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건. 기존 P0 보강(`114b4ea`)·QUOTA-RESILIENCE 위에 남은 gap만 보강했다(상세 `docs/OPS_HARDENING_2106.md`).
  - **STOP 재시작 영속·fail-closed** (신규 `lab/stop_state.py`): 읽기전용 state_dir에서 temp 대체 STOP(`ai-lab-STOP-<hash>.json`)만 쓰고 재시작하면 잊히던 fail-open을 닫았다. `stop_present()`가 `<work_dir>/STOP`과 temp 대체 STOP을 함께 보고, `os.lstat` 오류(`PermissionError` 등)·`NotADirectoryError`는 STOP(fail-closed), 손상된 STOP 내용·디렉터리·dangling symlink도 STOP으로 센다. `clear_stop_markers()`/`QueueStore.set_stop(False)`/`worker.resume()`은 state-dir STOP·stop_dir STOP·temp 대체 STOP을 함께 지우고 제거 실패는 `STOP_CLEAR_FAILED`로 알린다. Orchestrator halt는 `stop_dir`에도 STOP을 쓴다.
  - **사용량 원장 단조 비감소**: 고수위 증인을 `total_calls`만에서 `blocked_calls`·`paid_api_blocked`·`calls_by_agent`까지 확장(schema 2, schema 1 하위 호환). `witness_regressions()`가 같은 날짜 역행 필드를 이름 붙이고 `restore_candidate_reason(..., require_no_decrease=True)`가 전체 스냅샷 복구에서 낮은 후보를 거부한다. `BudgetGuard`는 복구·역행 클램프를 **잠금 안에서 즉시 디스크에 영속화**(`_finish_reload`, `_load`도 잠금 안)하고 `LEDGER_REGRESSION` 알림 이벤트를 만든다. 증인 쓰기 실패는 `BUDGET_STATE_UNWRITABLE` fail-closed. 손상·잠금 실패·쓰기 실패도 표준 알림 이벤트 생성.
  - **시트 read 429·metrics**: `BatchReader(retry_policy=...)`로 읽기(`batch_get_values`/`get_values`)에도 `RetryPolicy`를 배선(Retry-After 우선·지수 백오프, 시도 횟수 정직 누적). 모니터링 별칭 메트릭 `coalesced_reads`·`429_retries`·`dedup_skipped_writes`를 최상위·섹션에 추가(기존 필드·schema 유지).
  - **알림 스키마 연계** (신규 `lab/alert_events.py`): `lab-alert-event/1` 빌더·검증기·직렬화기와 인메모리 `AlertOutbox`(동일 코드 1시간·KST 하루 5건/P0 1건 예약·야간 22~08 P0만·억제 미갱신·ACK·재시도/DEAD_LETTER). `VOOY1-RP-005-FIELDS` 6필드 본문·제목, `PKL3-RP-008` `dedupe_key=alert:<CODE>:<YYYYMMDDTHH>`, `MUSE1-RP-025` 상태 문구, 동의/철회 `consent` 필드, `delivery.sent=false`·`live_verified=false` 고정. 이메일·전화·토큰·키 모양 마스킹. Orchestrator STOP/회로 차단/BudgetGuard 손상·역행이 합성 이벤트를 outbox와 `logs/orchestrator.jsonl`에 남긴다(실발송 0).
  - **PKL3-RP-043 P1/P2 보강(`PKL1-RP-OPS-002`)**: ① `STOP-17` — `LocalWorker.is_stopped()`·`request_stop()`·`resume()`·`read_status()`·CLI `--stop/--resume`가 `config.stop_file`(예 `HALT`; 상대경로는 `work_dir` 기준, 절대경로 그대로) 마커도 `stop_present(extra_markers=...)`로 fail-closed 검사한다(dangling symlink·디렉터리·손상 내용·stat 오류 STOP, `FileNotFoundError`만 없음). ② 알림 마스킹 확대 — `+82` 국제번호·한글 인접·제로폭/소프트하이픈(`Cf`/`Cc` 정규화) 전화(`ALT-04`), 주민등록번호 하이픈 유무·외국인 포함(`ALT-07`), Windows/UNC/POSIX/환경변수 파일 경로(`ALT-08`), AWS `AKIA...`·Slack `xox?-`·Google `ya29.`·JWT 전체·한글 `비밀번호=`/`비번=`/`비밀번호는 ...`(`ALT-06`). `validate_alert_event`도 같은 정규화·패턴 검사를 수행한다.
  - Tests: **+37** (`tests/test_ops_hardening_2106.py`) → 전체 **564 passed, 6 subtests passed**, `tests.test_security` 2/2 OK. 미검증: 실제 Windows 재시작/ACL, 실발송·즉시 알림 수신, 부이 1 `GPT-LAB-1218-21-04` 초안 원문(시트 기록 기준 매핑), 실 Google 쿼터. (`PKL1-RP-OPS-002` 보강 후 **+9 = 46건**, 전체 **573 passed, 6 subtests passed**)

## 0.7.5
- 피클 3 독립 교차검증(`REPORT PKL3-RP-006`)의 신규 결함 N1~N7 보강(`PKL1-RP-P0-04`). 범위는 지적 7건과 그 수정에 필요한 테스트뿐이며 실제 배포·PC 실행·원격 `--once`·`STOP` 해제·유료 API는 하지 않았다(0원).
  - **N1 전체 스냅샷 복구가 예산 카운터를 되돌리던 문제(중요)**: `worker.backup.recover()`/`restore_snapshot()`과 `scripts/backup_state.py` 기본 패스가 `orchestrator_budget.json`까지 증인·스키마 검증 없이 복원해 `BudgetGuard`의 K2를 우회했다. 이제 전체 복구에서도 카운터를 별도 보호한다 — 유효한 라이브 카운터는 항상 보존하고, 없거나 손상된 경우에만 후보가 스키마·미래 날짜·고수위 증인 규칙을 모두 통과해야 복원한다(`lab/budget_state.restore_candidate_reason`). 거부되면 `protected_skipped`에 이유를 남기고 판단은 `BudgetGuard`에 넘긴다(불통과 시 복구 제외). 보호를 끄는 CLI 플래그는 두지 않았다.
  - **N2 날짜 롤오버 클램프**: 카운터가 어제 · 증인이 오늘(180회)인 상황에서 롤오버가 빈 카운터를 만들어 첫 `check()`가 상한 전액을 보고하던 문제를 닫았다. `_reload`의 롤오버와 `_roll` 모두 `_apply_high_water()`로 클램프하고(`rollover_clamped` 기록), `_reload`의 롤오버는 다음 쓰기에서 파일로 영속화된다. 실측: `remaining=200` → `20`.
  - **N3/N4 읽기전용 `state_dir`**: ① `STOP` 기록이 같은 디렉터리에 쓰려다 실패해 `stop_files=[]`이던 문제 → `tempfile.gettempdir()`의 `ai-lab-STOP-<hash>.json` 대체 경로에 `intended_path`·`state_dir`를 남기고, 중지 사실을 인스턴스 메모리에도 보존(`is_stopped()` 참조). ② `QueueStore.lease_tasks` 저장·`state_adapter.export`의 `OSError`가 `tick`/`run` 밖으로 전파되던 문제 → `stopped_state_unwritable`(`STATE_UNWRITABLE`) STOP으로 종료하고 `tick` 전체를 안전망으로 감쌈.
  - **N5 손상/미래 증인**: 유효 카운터 옆 증인이 손상·미래 날짜면 조용히 무시하지 않고 `BUDGET_STATE_CORRUPT`로 fail-closed.
  - **N6 복구 거부 추적**: `restore_file(..., skipped_sink=)`를 추가해 후보가 모두 거부되어 `None`을 돌려줄 때도 `restore_skipped[].snapshot_id`가 실제 스냅샷 폴더명을 담는다(기존에는 빈 문자열).
  - **N7 스냅샷 내성**: `_export_snapshot`이 `budget.snapshot()` 예외를 `budget.error`로 기록하고 계속 내보내며(아니면 상태 파일을 읽지 못함), 큐 status 실패도 같은 방식으로 기록한다.
  - Tests: **+20** (`tests/test_orchestrator.py` 12: N2 3·N5 2·N6 1·N7 2·읽기전용 디렉터리 1·lease·export·run 3, `tests/test_backup.py` 8: N1 5·skipped_sink·STOP 대체·CLI) → 전체 **527/527 PASS**, 비밀 스캔 0건.
  - 격리 재현: `work/pkl1-p0-04/probe_n1_n7.py` — `0074287`에서 **0/8** → 보강 후 **8/8**.
  - 문서: `docs/ORCHESTRATOR_043.md` §12 추가, README 버전·테스트 수, HANDOVER 증거 갱신. 039~043 계약·보호 목록 무변경.
  - 정리: 예산 스키마·증인·되돌림 규칙을 `lab/budget_state.py`로 옮겨 `BudgetGuard`와 `worker/backup.py`가 같은 코드를 쓴다(규칙 이중 구현 해소). `lab/orchestrator.py`의 기존 공개 이름은 그대로 유지.
  - 남은 것(정직): 실제 배포·PC 실행·원격 `--once`·`STOP` 해제·유료 API 없음(0원). `PKL3-RP-002` LOW 나머지와 `GAP-043-03`·`04`는 그대로다. 카운터와 증인을 **둘 다** 지우면 최초 실행으로 보는 한계도 그대로다.

## 0.7.4
- 피클 3 독립 교차검증(`PKL3-RP-002`)이 `0e84a6c`에서 재현한 예산 카운터 잔여 결함 K1~K4와 저장 실패 `OSError` 1건을 fail-closed로 닫았다(`PKL1-RP-P0-03`). 범위는 지적 5건 + 문서 잔재 1건이며 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API는 없음(0원).
  - **K1 카운터 파일만 삭제**: `_load()`의 missing 조기 반환이 `_apply_high_water()`를 건너뛰어 상한을 전액 다시 주고 증인까지 오염시키던 경로를 닫았다. 이제 카운터가 없어도 같은 날짜 증인이 있으면 그 값으로 클램프하고(삭제 후 추가 소비 180→10), 증인이 손상이면 fail-closed.
  - **K2 증인 파일 삭제**: 증인이 "파싱 불가"가 아니라 "없음"일 때 복구를 통과시켜 이전 날짜 스냅샷 복구 → 날짜 롤오버로 상한이 재개되던 fail-open을 닫았다. 증인 부재는 되돌림 없음을 증명할 수 없으므로 복구본으로 인정하지 않고 `BUDGET_STATE_CORRUPT` + `STOP`. 거부 사유는 `state_recovery.restore_skipped`에 남긴다.
  - **K3 날짜 검증**: 정규식만 보던 것을 `date.fromisoformat` + isoformat 왕복 + `date > today` 손상 판정으로 바꿨다(`2026-13-45`, `2026-12-20` 차단). 미래 날짜 파일은 `_roll`이 빈 카운터로 갈아 상한을 되살리지 못한다(손상 파일 보존).
  - **K4 파일 잠금**: `fcntl.flock`(POSIX)/`msvcrt.locking`(Windows) 기반 `_BudgetStateLock`을 두고 `check()`·`consume()`·`snapshot()`의 읽기→판정→증가→쓰기를 한 임계구역으로 묶었다. 소비 직전 디스크를 다시 읽어(`_sync_from_disk`) 다른 인스턴스의 증가분을 덮어쓰지 않는다. 잠금 획득은 5초 상한, 실패 시 `BUDGET_STATE_LOCKED`.
  - **저장 실패 `OSError`**: `_save()`가 `OSError`를 `BUDGET_STATE_UNWRITABLE`로 감싸고, `tick()`/`run()`이 `STOP`을 쓴 뒤 `stopped_budget_state_unwritable`로 멈춘다(기존에는 예외로 루프가 그냥 끝났다).
  - Tests: **+9** (`tests/test_orchestrator.py` 9: K1 2·K2 1·K3 2·K4 1·저장 실패 1·poll 정지 2) → 전체 **507/507 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §11 추가, `HANDOVER.md`의 `388 unittest PASS` 잔재를 최신 수치로 정리, README 버전·테스트 수 갱신. 039~043 계약·보호 목록·`restore_file` 계약 무변경.
  - 남긴 것(정직): `PKL3-RP-002`의 LOW 나머지 5건(fail-closed 스냅샷의 `remaining` 표시, 같은 시계 복구 시 pre-restore 덮임, `calls_by_agent` 합계 vs `total_calls` 불일치 허용, `DEFAULT_DAILY_CALL_LIMIT=200`의 사용자 몫 강제 없음, validator `True` 반환 수용·dangling symlink)는 이번 범위 밖이다.

## 0.7.3
- P0 잔여 위험 3건 보강 — 예산 상태 스키마·되돌림 방지·복구본 스키마 검증 (`PKL1-RP-P0-02`, ChatGPT 독립 검증 `GPT-TEST-1217-15`). 범위는 지적된 3건만이며 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원).
  - **① 빈/불완전 예산 상태**: `{}`, 필수 키 누락, 문자열·`bool`·소수 카운터가 정상 통과해 상한이 새로 발급되던 경로를 닫았다. 신규 `check_budget_state()`/`validate_budget_state()`가 필수 키 6종·`YYYY-MM-DD`·비음수 정수·`calls_by_agent` 맵·`cost_krw == 0`을 검사하고, 실패는 손상으로 판정해 백업 복구 → 실패 시 `BUDGET_STATE_CORRUPT` + `STOP`.
  - **② 카운터 되돌림**: `_merge()`의 `0` 리셋·음수 클램프를 폐기(손상 처리). `<카운터>.hw.json` 고수위 증인을 매 저장마다 단조 갱신해, 오래된 스냅샷 복구 시 같은 날짜 카운터를 증인 값으로 올리고(클램프), 이전 날짜 스냅샷은 복구본으로 쓰지 않는다. 증인이 손상되면 fail-closed.
  - **③ 복구본 검증**: `worker/backup.py::restore_file(..., validator=None)` — 파싱뿐 아니라 호출자 스키마까지 통과해야 복구본으로 인정하고, 거부된 후보는 건너뛰어 더 오래된 스냅샷을 찾는다. 하나도 통과하지 못하면 아무것도 쓰지 않는다. `validated`/`skipped`를 결과에 남기고, validator 미지정 시 기존 파싱 전용 계약 유지.
  - Tests: **+15** (`tests/test_orchestrator.py` 11, `tests/test_backup.py` 4) → 전체 **498/498 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §10 추가(3건 처리 표·검증·범위 밖). 039~043 계약·보호 목록 무변경.

## 0.7.2
- P0 보강 — 오케스트레이터 원장·예산 복구 (`GAP-043-01`·`GAP-043-02`, 피클 2 독립 검증 `PKL2-RP-013` 후속). 범위는 P0 2건만이며 `GAP-043-03`·`04`는 미착수.
  - **GAP-043-01**: `worker/backup.py` 보호 목록(`PROTECTED_ROOT_JSON`)에 오케스트레이터 원장·카운터 6종 추가
    (`ORCHESTRATOR_LEDGER_JSON` — `orchestrator_events.json`·`orchestrator_budget.json`·`orchestrator_assignments.json`·
    `manual_handoff_queue.json`·`knowledge_index.json`·`orchestrator_schedule.json`). 손상 원장이 이제 `detect_corrupt()`에 잡혀
    `recover()`가 복구한다. 신규 `restore_file(backup_dir, key, state_dir)`는 한 파일만 최신 검증 스냅샷에서 되돌리고
    손상 원본을 `pre-restore-<UTC>/`에 보존하며 보호 목록 밖 key는 `BackupError`로 거부한다.
  - **GAP-043-02**: `BudgetGuard`가 상태 파일 손상 시 0으로 리셋하지 않는다. 파일 없음=최초 실행, 손상=백업 복구 시도,
    복구 실패 시 **fail-closed**(`BUDGET_STATE_CORRUPT`, `BudgetError`)로 호출을 막고 손상 파일을 덮어쓰지 않는다.
    `tick()`은 이 상태에서 `STOP`을 쓰고 `stopped_budget_state_corrupt`로 멈춘다. 음수 카운터는 0으로 클램프,
    스냅샷에 `state_recovery`(ok/restored_from_backup/corrupt_fail_closed) 추가.
  - Tests: **+13** (`tests/test_backup.py` 6, `tests/test_orchestrator.py` 7) → 전체 **483/483 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §9(P0 보강 설계·상태 표·검증·범위 밖) 추가. 039~041 계약·기존 보호 파일 무변경.
  - 미실행: 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원).

## 0.7.1
- Sheets 병목 개선 — 공용 통신 관리자·캐시·쓰기 큐 (QUOTA-RESILIENCE, `MSG-GPT-QUOTA-1216`/`MUSE1-MSG-029`).
  신규 `lab/sheets_transport.py`(표준 라이브러리만, 네트워크 코드 없음) 한 모듈로 조회를 모으고,
  기존 `lab/sheets_bridge.py`(오류·프로토콜·`parse_retry_after`·`MemorySheetsBackend`)와
  `lab/optimization.py::TTLCache`를 **무변경 재사용**했다. `orchestrator.py`·`queue_server.py`·039~043 파일 무변경.
  - **BatchReader**: 다중 범위 일괄 조회(backend가 `batch_get_values` 제공 시 chunk 단위), 없으면 순차 +
    `degraded_reasons=["backend_without_batch_get"]`로 정직하게 표시. `gog sheets`에는 batchGet 명령이 없어
    현 백엔드에서는 캐시·single-flight·넓은 범위 조회가 실제 절감 경로다.
  - **TTLCache + SingleFlight**: 동시 동일 키 요청 1회 병합, 읽기 전용 TTL 캐시(`source`/`version` 기록).
  - **안전 강제**: `CachePolicy(allow_stale_for_auth=True|allow_cache_for_claim=True)` → `CachePolicyViolation`.
    `ReadPurpose.AUTH`는 항상 live·캐시 미기록·동시 병합 없음·실패 시 `AuthReadFailed`(fail-closed),
    `ReadPurpose.CLAIM`은 캐시 완전 우회 + `claim_atomic` 플래그. `DeltaSyncTracker`는 권한 판단에 사용 불가(`auth_check()`).
  - **DeltaSyncTracker**: `version`/`modifiedTime` 커서, 변경 없으면 fetch 생략, 변경 시 추가/수정/삭제 행만 반환.
  - **RetryPolicy**: `Retry-After` 우선(지터 없음, 600초 초과 시 포기) → 지수 backoff(1s×2^n, 상한 60s, 지터 ±25%, 4회).
  - **WriteQueue**: FIFO 순서 보장(실패 시 머리 유지), `dedup_key` 중복 제거(flush 후에도 차단), 재시도,
    `max_write_attempts` 후 dead-letter, 선택적 백그라운드 flush.
  - **QuotaResilienceMetrics**: `quota-resilience/1` 스냅샷 — 조회량·캐시 적중률·병합 수·429 건수·큐 지연(p95/max)·pending.
  - Tests: **+82 `tests/test_sheets_transport.py`** (모의 in-memory, 전체 470 PASS), 비밀 스캔 0건.
  - 문서: `docs/QUOTA_RESILIENCE_DESIGN.md` — 불변식 표(S1~S8), 재시도·큐 규칙, 실측/모의 구분, 감시 연동, 한계.
  - 정리: `docs/COMMAND_CENTER_CONTRACT.md`에 있던 실제 시트 ID를 환경변수 표기로 교체(비밀 스캔 실패 원인, GPT-DEV-042 문서).

## 0.7.0
- 외부 자동 운영 엔진 통합 오케스트레이터 (GPT-DEV-043). LangGraph·CrewAI·n8n·APScheduler 공식 저장소의
  라이선스/의존성/보안/무료 범위를 검증한 뒤 **외부 프레임워크 0개 채택**, 표준 라이브러리 자체 구현
  (`lab/orchestrator.py`, v0.7.0) + APScheduler 호환 경량 인터페이스(`LightweightScheduler`)로 최소 모듈 통합.
  실제 배포·PC 실행·STOP 해제·유료 API 호출 없음(0원), 피클 2 `lwm/`·미니앱 파일 무변경.
  - **직접 재사용**: `lab/queue_server.py`(dedup_key·lease·fencing·ACK·재시도·checkpoint·STOP),
    `worker/autostart.py`(STOP 검사·백오프 이력·회로 차단·마스킹 로그), `worker/backup.py`(스냅샷·손상 복구).
  - **통합 기능**: `AdaptiveInterval`(429 시 ×2, 성공 시 회복, 상한 900초), `EventQueue`(dedup_key 멱등),
    `BudgetGuard`(0원·유료 API `PAID_API_BLOCKED`·일일 호출 상한), `AutoAssigner`(유휴 AI 감지·스킬 매칭·비중복 배정),
    `KnowledgeIndex`(RESEARCH/KNOWLEDGE 인덱스 스냅샷), 체크포인트 저장/복구(`backup.snapshot`/`recover`).
  - **AI별 어댑터**: `OfficialAPIScheduledAdapter`(공식 연결·예약), `ManualHandoffAdapter`
    (ChatGPT·Claude 소비자 웹 세션은 공식 자동 호출 **미지원** 명시, 브라우저/세션/한도 우회는 `BYPASS_FORBIDDEN`,
    MESSAGES/TASK 수동 인계 행 생성), `MiniAppStateAdapter`(읽기 전용 JSON 계약 `orchestrator-state/1`,
    추정 진행률·ETA 키는 `validate()`가 거부).
  - **문서**: `docs/ORCHESTRATOR_043.md` — 엔진 검토표(출처·조회일), 재사용 매핑, 어댑터 계약, 스냅샷 계약,
    실패 주입 F1~F15, 미실행·0원 명시.
  - Tests: **388 unittest PASS**(+55 `tests/test_orchestrator.py`), 비밀 스캔 0건.

## 0.6.6
- OPS24H 통합 계약 + 자동 시작/복구 모듈 보강 (GPT-DEV-039). 비관리자 Windows 시작·중복 방지·STOP 우선·
  로그·제거/롤백·격리 테스트를 계약으로 고정하고, 038 모듈에서 찾은 결함 3건을 고쳤다. 실제 설치·배포·PC 실행·
  STOP 해제는 하지 않았다(0원). 피클 2 의 `projects/local-worker-mvp/lwm/` 은 건드리지 않았다.
  - **중복 프로세스 방지(결함 수정)**: `worker/autostart.py::acquire_lock` 이 lock 의 나이만 보고 회수해,
    15분 넘게 사는 정상 워커의 lock 을 빼앗아 **두 번째 워커를 시작**할 수 있었다. 이제 PID 가 살아 있으면
    나이와 무관하게 `already_running`, 죽은 PID 는 즉시 회수, 판독불가 lock 은 900초 창 안에서만 보호한다.
  - **실행 시간 제한(결함 수정)**: Task Scheduler `ExecutionTimeLimit` 을 `PT10M` → **`PT0S`**(무제한)로 교정.
    `PT10M` 은 24시간 워커를 10분마다 강제 종료시킨다. `validate_task_xml` 이 유한 제한·누락을 거부한다.
    재시작 상한은 Task Scheduler `RestartOnFailure` 가 아니라 자체 Supervisor 가 담당한다.
  - **로그(신규)**: `logs/autostart.jsonl` — 이벤트 `supervisor_started`/`worker_spawn`/`worker_exit`/
    `restart_scheduled`/`circuit_open`/`supervisor_stopped`/`supervisor_exited`. `mask_fields`/`mask_text` 가
    비밀 이름 키와 토큰 모양 값(`Bearer …`, 40자 이상)을 `[REDACTED]` 로 가린다. 로그에 토큰 0건.
  - **상태 조회(신규)**: `status_report()` / `python -m worker.autostart --status` — STOP·lock(생존 PID)·창 내
    재시작 수·circuit 여부·로그 꼬리를 read-only 로 출력. exit 0 준비 / 3 STOP / 4 살아있는 lock.
  - **계약 문서**: `docs/OPS24H_INTEGRATION_CONTRACT_039.md` — 파일 소유권 분리표(ai-1 `worker/`·`scripts/` vs
    pickle-2 `lwm/`), C1~C10 계약표, XML 고정 스펙, 제거/롤백, lock 규칙, 복구·백오프·circuit, STOP 3중 방어,
    로그·마스킹 규칙, **실패 주입 인터페이스**(진입점·exit code·경로·F1~F12 기대값), P12~P14 해소 대조표.
  - **P12~P14 재확인**: `WORKER_STOPPED`(accept, STOP), `WORKER_HANDOFF_FORBIDDEN`(cancel 발신/수신/agent),
    `STATUS_REQUIRED`/`INVALID_STATUS`(results) 가 v1.4.1 · 0.6.5(커밋 `66a06b9`)에서 모두 해소됨을
    코드·부정 테스트·브리지 정적 검사로 대조했다(신규 코드 변경 없음).
  - Tests: **333 unittest PASS**(321 + 12: autostart 11→23 — lock 5, 실행제한 2, 로그/상태 5), 비밀 스캔 0건.

## 0.6.5
- MUSE1-RP-001 P0 #2~#4 보강 + STOP fail-closed + 24시간 자동 운영 모듈 (GPT-DEV-038).
  실제 배포 변경·STOP 해제·시험 행 등록·PC 실행·토큰 재발급·스케줄러 등록은 하지 않았다.
  - **[P0 #2] 워커 작업 투입 권한 분리**: TASK append 에서 `task_type ∈ ALLOWED_TASKS`
    (`status_check`/`sandbox_test_file`/`safe_compute`)이면 공용 `LAB_API_KEY`(`caller_ai null`)는
    `WORKER_ENQUEUE_FORBIDDEN`. AI 신원 고정 키(`LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`) 또는 신규
    생산자 키 `LAB_ENQUEUE_API_KEY` 만 허용한다. 일반 R&D TASK(`RESEARCH`/`BUG_FIX`/`SECURITY_HARDENING` 등)
    투입은 그대로 호환된다.
  - **[P0 #2] TASK 변조 차단**: TASK `update_row` 는 신원 고정 키만(`CALLER_IDENTITY_REQUIRED`),
    `to_ai`·`task_type`·`instruction`·`target_worker_id` 는 값이 달라지면 `TASK_CORE_FIELD_IMMUTABLE`.
  - **[P0 #3] handoff 보안**: accept 는 STOP(`WORKER_STOPPED`), 종료 TASK(`WORKER_TASK_TERMINAL`),
    활성 lease(`WORKER_ACTIVE_LEASE_EXISTS`), 만료(`HANDOFF_TTL_SECONDS`=600초, `WORKER_HANDOFF_EXPIRED`),
    `to_worker_id` 불일치(`WORKER_TARGET_MISMATCH`), attempt 상한 초과(`WORKER_ATTEMPT_EXCEEDED`)를 거부한다.
    cancel 은 발신/수신 worker 또는 해당 agent 만 가능(`WORKER_HANDOFF_FORBIDDEN`).
  - **[P0 #4] 완료 무결성**: `results` 의 `status` 필수(`STATUS_REQUIRED`, 허용 목록 외 `INVALID_STATUS`),
    `lease.task_id` 교차 검증(`LEASE_TASK_MISMATCH`), 서버 도출 `dedup_key` 강제(`DEDUP_KEY_MISMATCH`),
    `delta` 봉투도 `status`·`lease_id`·`fencing_token` 필수, `DUPLICATE` 는 동일 task 의 terminal 성공일 때만
    (`DUPLICATE_NOT_TERMINAL`). `worker/local_worker.py` 는 delta 에도 최상위 `status` 를 넣는다.
  - **[P1] STOP fail-closed**: `LAB_WORKER_STOP` 이 명시적 `FALSE` 일 때만 가동. 미설정·빈 값·오타는 정지.
  - **24시간 자동 운영 모듈(비실행)**: `worker/autostart.py`(비관리자 per-user Task Scheduler XML +
    5분 watchdog + 단일 인스턴스 lock + 상한 재시작·circuit open), `scripts/register_autostart.ps1`
    (`-DryRun`/`-Install`/`-Remove`), `worker/backup.py` + `scripts/backup_state.py`(스냅샷·해시 검증·
    손상 자동 복원·fail-closed STOP), `scripts/rotate_worker_token.py`(`--check-expiry` exit 0/3,
    `--rotate` + `setx` 로만 원문 전달).
  - `bridge/Code.gs` **v1.4.1** (byte-identical to `work/ai-lab-bridge/Code.gs`), queue server **0.6.5**,
    OpenAPI **1.4.1**.
  - Docs: `docs/SECURITY_HARDENING_038.md`(전→후 표, 오류 코드, 마이그레이션·롤백),
    `docs/AUTOSTART_24H.md`(24시간 시나리오와 남은 수동 단계), `bridge/README.md`, `HANDOVER.md`,
    `GUIDELINES.md`, `README.md`, `README_WINDOWS.md`.
  - Tests: **321 unittest PASS** (271 + 50: backup 11, autostart 11, rotate 8, queue-server P0#3/#4 13,
    worker delta 3, bridge static 4), secret scan 0 findings; Apps Script mock bridge **64/64 PASS**
    (59 + 5); OpenAPI 0 failures. 0 KRW.
  - Evidence: implementation commit `66a06b9`, GitHub Actions CI run **49779068553** success
    (secret scan + 321 unittest), https://github.com/hahaha3910/ai-1/actions/runs/49779068553.
    Rollback target (v0.6.4 / v1.4.0) is `main` `255698f`.

## 0.6.4
- Auth-gap fix and security hardening (GPT-DEV-037; follows RP-006 / GPT-DEV-036).
  No real deployment change, STOP release, trial-row registration or PC execution was done.
  - **Token binding required**: worker tokens must bind both `worker_id` and `agent_id`.
    A token without either is rejected with `TOKEN_BINDING_MISSING` (queue registry load fails
    closed). Request `worker_id`/`agent_id` differing from the token binding is rejected with
    `WORKER_ID_MISMATCH` / `WORKER_AGENT_MISMATCH` (HTTP 403 on the queue server) on every worker
    route. An omitted request `agent_id` falls back to the token binding — request values can no
    longer override the token.
  - **Target PC restriction**: optional `TASK.target_worker_id` helper column (13th column, added
    by `setupLab()`/`ensureHelperColumns_`). When set, only that `worker_id` may lease the task or
    accept its handoff (`WORKER_TARGET_MISMATCH`). Blank values keep the existing
    `to_ai == agent_id` behaviour — 10-column and 12-column TASK rows remain fully compatible.
    `lab/queue_server.py` accepts the optional `target_worker_id` on enqueue and applies the same
    lease filter.
  - **lease_id / fencing_token required**: `heartbeat`, `checkpoint`, `results` (`complete`) and
    `handoff` reject a missing `lease_id` (`LEASE_REQUIRED`; 409 on the queue server) and a
    missing, mismatched or stale `fencing_token` (`WORKER_FENCING_MISMATCH`; 409
    `FENCING_MISMATCH`). `task_id`-only lease lookup was removed. `CONFIG.WORKER.REQUIRE_FENCING`
    is now `true`; the queue server always requires fencing (`--require-fencing` kept as a no-op
    alias).
  - **Replay idempotency**: the completion ledger stores `lease_id`, `fencing_token`, `worker_id`
    and `dedup_key`. Re-sending the same completion with the same lease and fencing returns
    `DUPLICATE` and never rewrites the TASK row or the ledger; a different lease/fencing is
    rejected. Handoff resend with the same lease is idempotent as well.
  - **Workers**: `worker/local_worker.py` remembers the active lease and sends `agent_id`,
    `worker_id`, `lease_id`, `fencing_token` and `task_id` on heartbeat (lease-less heartbeats
    are skipped because servers now reject them). Results — including delta re-sends — always
    carry `agent_id`, `worker_id`, `lease_id`, `fencing_token` and `dedup_key`; cached results are
    re-stamped with the current lease and attempt instead of returning an old lease.
    `worker/queue.py` classifies `WORKER_AGENT_MISMATCH`, `AGENT_MISMATCH` and
    `TOKEN_BINDING_MISSING` as auth errors.
  - **Token issuer**: `scripts/issue_worker_token.py` requires `--worker-id` and `--agent-id` on
    issuance, validates both, and always writes them to the hash-only registry entry.
  - `bridge/Code.gs` is **v1.4.0** (byte-identical to `work/ai-lab-bridge/Code.gs`); OpenAPI spec
    updated to 1.4.0 with the `target_worker_id` column.
  - Docs: `docs/SECURITY_HARDENING_037.md` (migration, rollback to `7aa48e0`/v0.6.3 or `e33238a`
    v0.6.0, TASK schema compatibility, error codes, evidence), `bridge/README.md`, `HANDOVER.md`
    §9-3, `GUIDELINES.md` §7, `docs/WORKER_QUEUE.md`.
  - Tests: **271 unit tests PASS** (256 + 15: queue-server `Hardening037Tests` 6 + lease/fencing
    negative tests 3, worker `Hardening037WorkerTests` 4, token issuer 2, bridge static checks 1), secret scan
    0 findings; Apps Script mock bridge **59/59 PASS** (54 + 5; the pinned v1.3.0 gap test
    `test_worker_036_known_gap_agent_id_binding_not_enforced` is updated to
    `test_worker_036_known_gap_agent_id_binding_now_enforced` asserting the rejection); OpenAPI
    0 failures. 0 KRW; no token reissue, no deployment change, STOP unchanged.
  - Evidence: implementation commit `0678931`,
    GitHub Actions CI run **49775007075** success (secret scan + 271 unittest),
    https://github.com/hahaha3910/ai-1/actions/runs/49775007075.

## 0.6.3
- Remote single-trial preparation for `safe_compute mean [1,2,6] = 3.0` (GPT-DEV-036):
  - `docs/REMOTE_TEST_PLAN_036.md`: actual queue conflict check against the 2026-12-16 19:00 KST
    snapshot (10 tabs — no `WORKER_QUEUE`/`WORKER_RESULTS`/`WORKER_HANDOFFS` tab exists; the bridge
    queue is TASK rows + `LAB_WORKER_*` script properties), exact TASK row and poll/result schema,
    target restriction review, 5-step verification plan, minimal user procedure, and what was not run.
  - Corrections found from code: `safe_compute` reads `payload["numbers"]`, not `values`
    (`{"op":"mean","values":[1,2,6]}` → `REJECTED`); the bridge has no `max_attempts=1` /
    `lease_ttl_s` field (fixed `MAX_ATTEMPTS=2`, `LEASE_TTL_SECONDS=600`); `dedup_key` is derived
    server-side; results are recorded on the TASK row (`DONE` + `output_ref`) and `LAB_WORKER_DONE`
    because there is no `WORKER_RESULTS` tab.
  - Target restriction gap documented (not patched): TASK has no `worker_id`/`target_worker_id`
    column, and `workerPoll_` lets request `agent_id` override the token-bound `agent_id`. Isolation
    for the single trial relies on `workerQueueStatus()` showing only the win-pc-01/pickle-1 active
    token and keeping `LAB_WORKER_STOP=TRUE` except during the one approved `--once`.
  - Tests: 256 unit tests (251 + 5 `RemoteTrial036Tests` in `tests/test_worker.py`), secret scan
    0 findings; Apps Script mock bridge 54/54 (52 + 2 GPT-DEV-036 tests, including the pinned
    agent_id-binding gap). No queue row created, STOP unchanged, no remote execution, 0 KRW.

## 0.6.2
- Apps Script `/exec` compatibility mode (GPT-DEV-035), fixing the real Windows `--once`
  `HTTP 401`:
  - Root cause: the worker's `auth_mode="body"` poll appended `/tasks` to the configured
    `queue_url`, so an `/exec` deployment address became `.../exec/tasks`. Apps Script serves
    the deployed web app only at `/exec`; an extra path segment is answered by Google's access
    layer (`HTTP 401` + HTML, `doPost` never runs) for anonymous POSTs, and the bridge
    (`bridge/Code.gs`) has no suffix routes anyway — it takes `POST /exec` with a JSON body
    `action`.
  - `worker/queue.py`: new `api_style` (`auto` | `routes` | `exec`). `auto` picks `exec` when
    `queue_url` ends in `/exec`/`/dev`, so the Apps Script URL needs no config change;
    `exec` posts to the single endpoint with `action` (`tasks`/`heartbeat`/`results`) and the
    token in the body only. Route-style header/body modes are unchanged.
  - Redirect handling: `302`/`303` follow as `GET` (Apps Script's one-time echo URL, browser
    semantics), `307`/`308` re-send the same `POST` body, max 6 hops, non-http(s) schemes
    rejected; only the final hop's host is remembered (never the one-time query key).
  - Response validation: `ok:false` raises `QueueError` carrying the server `code` (auth codes
    raise `QueueAuthError`), non-JSON/HTML answers raise `NOT_JSON` with status and
    content-type only, and `stop:true` sets `transport.stop_signal` — `poll_once` then creates
    the STOP file and runs nothing (server emergency stop = safe stop).
  - Compatibility details for the bridge: poll sends `agent_id` (`WORKER_AGENT_REQUIRED`
    otherwise) and results return the server-issued `lease_id`/`fencing_token`; a stateless
    heartbeat rejected with `MISSING_FIELD` is logged as `heartbeat_unsupported`, not a failure.
  - `WorkerConfig.api_style` (+ `AI_LAB_WORKER_API_STYLE`), `config.example.json`, `--status`
    shows `api_style_resolved` without network.
  - Docs: `docs/LOCAL_WORKER.md` §8 (evidence, root cause, redirect, tests, user update
    commands), `docs/WORKER_QUEUE.md` client settings.
  - Tests: 251 unit tests (236 + 15 in `tests/test_apps_script_transport.py` covering
    `/exec` auto-detection, single-endpoint `action` calls, the `401` regression, 302/307
    redirects, `ok`/`code`/`stop` handling, route-style regression and the worker end-to-end),
    `tests.test_security` 0 findings.

## 0.6.1
- POST-body-only authentication (GPT-DEV-034):
  - `bridge/Code.gs` (v1.3.0, public-safe copy) + `bridge/README.md` deployment procedure:
    `doGet` returns only `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}`
    (no auth, no data); all worker routes (`tasks`, `lease`, `heartbeat`, `checkpoint`,
    `results`, `handoff`, `handoff/accept`, `handoff/cancel`) accept `POST` + JSON body
    `worker_token` only (query `worker_token` → `WORKER_TOKEN_IN_QUERY`), validating
    `expires_at`, scope and `worker_id` binding on every path; the hardcoded spreadsheet id
    was removed (property `LAB_SPREADSHEET_ID` only, fail-closed).
  - `worker/queue.py`: `auth_mode="body"` now polls with `POST /tasks` and sends the token
    only in the JSON body — never in the URL query or headers (`header` mode keeps
    `GET /tasks` + `Authorization: Bearer`).
  - `lab/queue_server.py`: URL query `worker_token` is rejected (`TOKEN_MISSING` 401),
    `POST /tasks` is supported like `GET /tasks`, and only the header or POST JSON body
    token is verified.
  - Tests: 236 unit tests (57 queue server incl. body-token scope/binding/expiry per route,
    31 worker, 6 bridge static checks), `tests.test_security` 0 findings; Apps Script mock
    bridge tests 52/52, OpenAPI 0 failures.

## 0.6.0
- Authenticated worker queue server (`lab/queue_server.py`): SHA-256 hashed bearer
  tokens with `expires_at` + least-privilege scopes (`worker:poll`, `worker:report`),
  atomic lease with monotonic `fencing_token`, `dedup_key`/`attempt` validation,
  bounded retries (2) then terminal failure, `STOP` flag that still accepts results,
  checkpoint and handoff routes (`/checkpoint`, `/handoff`, `/handoff/accept`,
  `/handoff/cancel`), `/results` extension fields (`fencing_token`, `phase`, `seq`,
  `release`, `defer_seconds`). Loopback-only binding (no public port).
- Short-lived token issuance (`scripts/issue_worker_token.py`): raw token goes only to
  the local `AI_LAB_WORKER_TOKEN` environment variable; registry files (0600, outside any
  git repository) contain hashes and metadata only; `--print-gas-json` for the Apps Script
  property `LAB_WORKER_TOKENS`; `--revoke`.
- Incident policy in `GUIDELINES.md` §6 (GPT-DEV-031): reversible errors self-heal with at
  most 2 bounded retries; user-action or severe errors stop work, notify Booy first with the
  Pickle fallback, and state that actual push delivery is unverified. Secrets exposure and
  unbounded retries forbidden.
- Apps Script bridge v1.2 (`work/ai-lab-bridge/Code.gs`, outside this repository): worker
  routes `/tasks`, `/lease`, `/heartbeat`, `/checkpoint`, `/results`, `/handoff`,
  `/handoff/accept`, `/handoff/cancel` with in-body `worker_token`, hash+expiry+scope checks,
  lease/fencing, bounded attempts, STOP property.
- Worker client: `auth_mode` (`header` default, `body` for the Apps Script web app which cannot
  read request headers) in `worker/queue.py` and `WorkerConfig`; `config.example.json` no longer
  carries an example queue URL (the operator pastes their own deployed `/exec` address).
- Docs: `docs/WORKER_QUEUE.md` (protocol, tokens, STOP, client auth mode, verification),
  `docs/LOCAL_WORKER.md` §7.
- Tests: 225 unit tests (156 + 52 queue server + 17 incl. body-auth worker tests); bridge 46/46, OpenAPI 0 failures.

## 0.5.0
- GitHub Actions CI (`.github/workflows/ci.yml` + `ci/github-actions-ci.yml` template): secret scan + full unittest on push/PR.
- Safe checkpoints (`lab/checkpoints.py`, atomic JSON + SHA-256, pre-restore copy,
  own-files-only retention) and persistent `dedup_key` ledger (`lab/dedup.py`).
- Approval gate for tasks (`lab/gates.py`): install/payment/publish/delete/push or
  explicit `requires_approval` → `PENDING_APPROVAL` (HTTP 202) until approved once.
- Resource optimization (`lab/optimization.py`): TTL cache with source/version,
  daily call budget with user headroom, delta context, role-minimal calls, early
  debate stop, bounded retries, deterministic before/after benchmark.
- Windows local worker MVP (`worker/`): resource guard (40 GB disk floor, download
  preflight, single job/GPU slot, RAM ceiling), outbound authenticated queue
  client, heartbeat, whitelist (`status_check`, `sandbox_test_file`, `safe_compute`),
  STOP file, daily budget, TTL cache, delta-only result delivery.
- Pickle-1 ↔ Pickle-2 checkpoint handoff (`worker/handoff.py`): atomic lease with
  fencing token, checksummed checkpoint, handoff/accept/resume/complete, and
  wait + report when both owners are unavailable.
- Optional `attempt` field (integer >= 1, default 1) in the queue task/result schema
  (`worker/queue.py`) and lease/checkpoint/handoff records (`worker/handoff.py`),
  agreed with Pickle-2 for retry-count tracking (GPT-DEV-027).
- Docs: `docs/REALTIME_FEASIBILITY.md`, `docs/LOCAL_WORKER.md`,
  `docs/RESOURCE_OPTIMIZATION.md`, `README_WINDOWS.md`,
  `scripts/install_worker.ps1` (non-admin), `scripts/benchmark_v05.py`.

## 0.4.0
- 30-second auto-refresh poller with 429-aware exponential backoff and a SHA-256
  fingerprint (ETag-style) per-tab cache.
- `MESSAGES` response timeline and `TASK` completion detection (change events for
  new messages, new tasks, status changes and DONE transitions).
- `AGENTS`-based agent registration with unique `agent_id` **and** alias validation
  (e.g. `pickle-2` / `피클 2` / `Pickle-2`).
- `dedup_key` idempotency and atomic `TASK` + `MESSAGES` registration that rolls
  back the TASK row if the MESSAGES append fails.
- Debate round cap (`round_count <= 3`, configurable) with an approval queue for
  anything above the cap.
- Explicit dispatch-mode badges: auto-invocable vs queue-only vs unconnected.
- Loopback-only HTTP server (`127.0.0.1`, env-overridable), optional API token
  required for non-loopback binding, `.env.example`, in-memory demo mode.

## 0.3.0 (not committed to this repository)
- TASK/MESSAGES integration was exercised in a personal Codespace session; those
  uncommitted files were not available to the v0.4 branch and are not included.

## 0.1.0
Local planning CLI, agent protocol, unit tests and folder scaffold. No remote execution.
