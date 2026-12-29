# AI-LAB Offline Studio — STUDIO-MVP-01 (오프라인 연수용 최소 통합 작업 흐름)

`GPT-LAB-1220-STUDIO-MVP-01`(TASK 202, pickle-1) 격리 구현물입니다.
12/22 디자인 씽킹 연수를 위해 **인터넷 없이 로컬 HTML 파일만으로** 주제 정의부터 시제품·독립 검토·반복 개선·승인·내보내기까지 9단계를 한 화면에서 실행합니다.

- **비용 0원** · **외부 요청 0건** · **합성(가상) 데이터 전용** · **`STOP=TRUE` 유지**(이 앱은 연구소의 STOP 상태를 바꾸지 않습니다)
- `main` 변경·병합 없음 — 격리 브랜치 `feat/studio-mvp-01-1220`에서만 작업
- 기존 자산 재사용: `main`(보안 경계·CI) + `feat/quality-02-1220`의 `projects/ai-rd-lab/quality-loop-poc/`(루프 엔진·가상 문제 3종·루브릭)

## 1. 바로 실행하기

**방법 A — 파일 더블클릭 (권장, 서버 불필요)**
`projects/ai-rd-lab/studio-mvp-01/index.html`을 Chromium/Edge/Chrome 브라우저로 엽니다. `file://`에서 그대로 동작합니다.

**방법 B — 로컬 정적 서버 (127.0.0.1 전용, 선택)**
```bash
cd projects/ai-rd-lab/studio-mvp-01
python3 -m http.server 8765 --bind 127.0.0.1
# 브라우저에서 http://127.0.0.1:8765/index.html
```
외부로 나가는 요청은 없습니다. 페이지 CSP가 `default-src 'none'; connect-src 'none'; form-action 'none'`으로 통신을 차단합니다.

## 2. 9단계 작업 흐름

| 단계 | 화면 | 하는 일 |
|---|---|---|
| 1 | 주제·관찰 근거 | 주제, 대상 사용자, 관찰 요약, 관찰 근거 목록(추가/삭제) |
| 2 | HMW 문제정의 | who/need/insight → "HMW 문장 만들기" → 직접 수정 |
| 3 | 아이디어 3개·가중 평가 | 평가 기준·가중치 표(추가/삭제), 아이디어 3개, 기준별 1~5점 → **가중 평가 계산**(Σ(가중치×점수) ÷ (Σ가중치×5) × 100, 순위·동점 처리·계산 내역 표시), 사용할 아이디어 선택 |
| 4 | 유사 서비스·반론 | 유사 서비스/사례 표, 예상 반론과 대응 |
| 5 | 요구사항·수용기준 | 요구사항마다 측정 가능한 수용기준 + **AI 직원별 업무 배정**(선택, 아래 참고) |
| 6 | 시제품 | 합성 예제는 문제별 로컬 HTML 시제품(iframe 미리보기), 빈 프로젝트는 "간단 시제품 만들기"로 버튼·폼이 작동하는 단일 HTML 생성. HTML/MD 다운로드 |
| 7 | 독립 검토(수동 인계) | 인계 명세 카드(역할·입력/출력·수용 테스트·승인) + 인계서 MD 다운로드, 검토 결과 입력(검토자·점수·PASS·결함 목록), 합성 문제는 **가상 검토자 실행**(QUALITY-02 루브릭 평가) |
| 8 | 결함 수정 최대 3라운드 | 다음 버전 결함 선택(우선순위 critical→major→minor, 회차당 최대 3개) → "수정 적용" → 7단계에서 새 버전 검토 등록. **PASS 조기 종료**, **품질 악화·회귀 시 직전 최고 버전으로 롤백**, 기록 표. **승인 게이트**(승인자 이름 필수, STOP 시 거부), "예제 자동 완주", 승인된 최종본 HTML 다운로드 |
| 9 | 내보내기 | 발표용 요약 MD/HTML, 편집 가능한 원본 MD, JSON 기록 내보내기(전체 상태), 백업·복구 안내 |

### AI 직원별 업무 배정 (5단계 · 수동 협업 모드)

- **AI를 자동으로 부르지 않습니다.** 행마다 담당·역할(개발/검증/연구/총괄)·할 일·연결 요구사항·상태(대기/진행/완료/실패/차단)·증거를 사람이 적고, "배정문 복사" 또는 "배정문 다운로드 (MD)"로 받은 글을 담당에게 직접 전달합니다. 최대 20행입니다.
- **증거가 비어 있으면 완료로 바꿀 수 없습니다.** 불러온 JSON·저장본에 증거 없는 완료가 있으면 대기로 되돌리고 배너와 해당 행에 알립니다. 허용되지 않는 상태·역할, 없는 요구사항 연결, 20행·글자 수 초과는 파일 전체를 거부합니다. 증거의 내용이 진짜인지는 확인하지 않습니다.
- 같은 요구사항에서 같은 담당이 개발과 검증을 모두 맡으면 경고합니다(차단하지 않음).
- 배정은 `step5.assignments`에 저장되고 요약 MD/HTML(목록)·원본 MD(표)·JSON에 들어갑니다. 0건이면 내보내기 결과가 이전과 같습니다. 이 필드가 없는 이전 JSON도 열립니다.
- 증거 링크에 32자 이상 이어진 영문·숫자(예: 문서 공유 링크)가 있으면 민감값 규칙에 걸려 저장이 막힙니다. 파일 이름이나 SHA-1(40자)·SHA-256(64자) 해시를 적으세요.

### 합성 예제 3종 (QUALITY-02 가상 문제 재사용)

| 버튼 | 문제 | 역할 |
|---|---|---|
| ① 캠퍼스 시설 신고 | 한빛대학교(가상) 시설 불편 신고 폼 | **최초 완주 예제** (v1 점수 0 → v2 50 → v3 100 PASS → 승인 대기 → 승인) |
| ② 학생 팀 일정 조율 | 4~6인 학생 팀 공통 슬롯 추천 | 회귀 테스트 1 |
| ③ 소상공인 홍보 | 해변 빵집 '파도빵'(가상) 랜딩·홍보 문구 | 회귀 테스트 2 |

예제를 불러오면 1~6단계 입력과 v1 시제품이 채워지고, 7단계의 "가상 검토자 실행"으로 QUALITY-02 루브릭(6기준) 평가를 불러와 8단계 "예제 자동 완주"까지 클릭 몇 번으로 재현할 수 있습니다.

## 3. 폴더 구성

```
projects/ai-rd-lab/studio-mvp-01/
├── index.html                     # 오프라인 앱 진입점 (CSP 메타, 로컬 자산만)
├── README.md                      # 이 문서 (실행법·백업/복구·수용 테스트)
├── assets/
│   ├── styles.css
│   ├── studio_core.js             # 순수 로직: 이스케이프·민감값·가중평가·루프 엔진·검증·문서 생성
│   ├── studio_integrations.js     # 연동 슬롯 계약: 스킬 카드 6종 검증/적용 · MOCK adapter 상태(순수 오프라인)
│   ├── studio_app.js              # DOM 배선(모든 사용자 값은 textContent로만 표시)
│   ├── studio_data.js             # (생성물) QUALITY-02 가상 문제 3종 × 기능 부분집합 64개의 시제품·평가표
│   └── synthetic_scenarios.js     # 합성 예제 3종의 1~5단계 가이드 입력(가상)
├── handoff/INDEPENDENT_REVIEW_HANDOFF.md   # 독립 검토 수동 인계 명세 템플릿
├── tools/
│   ├── build_data.py              # QUALITY-02 composer+RubricEvaluator로 studio_data.js 재생성
│   ├── parity.py                  # Python quality_loop ↔ JS StudioCore 패리티 픽스처(8 시나리오)
│   ├── studio_check.py            # 정적 오프라인·데이터 무결성·패리티·연동 슬롯 계약·P2 4건·3문제 검증
│   └── e2e_browser.py             # (선택) Playwright Chromium 동적 E2E 234항목
├── js_tests/
│   ├── run_parity.js              # Deno: 패리티 시나리오 실행
│   ├── run_synthetic.js           # Deno: 합성 문제 3종 완주/회귀 + STOP 주입·엔진 주입 검증
│   ├── run_integrations.js        # Deno: 스킬 카드 6종·MOCK adapter 계약 64항목 (공통 2 + skill 44 + adapter 18) · fixtures/ 픽스처
│   ├── run_p2_security.js         # Deno: P2 4건 회귀 + P3 보강 39항목 (L-08 필터·L-03/L-04 타입·L-05 loop 승인/정책·L-06/L-09 상한·RP-055 잔여)
│   ├── run_assignments.js         # Deno·Node 공용: 업무 배정 핵심 로직 22항목
│   ├── fixtures/muse1_skill_cards_draft_sample.json  # muse-1 스킬 카드 6종 스키마 호환 합성 픽스처(DRAFT·operational:false)
│   ├── fixtures/muse1_skill_cards_v2_slot_1221.raw.json  # MUSE1-RP-031 skill_cards_v2_slot.json 추출 원본(22,269B, sha256 c6014a8d…, 무수정 보존)
│   ├── fixtures/muse1_skill_cards_v2_slot_1221.json      # 통합 픽스처 — 원본 필드 유지 + syntheticOnly·effectVerified·bundleId·title 메타 보강
│   └── parity_fixtures.json       # (생성물) 입력 시나리오 + Python 기준 결과
├── tests/test_studio_mvp.py       # stdlib unittest (정적·무결성·패리티·3문제·문서)
└── outputs/verification/          # 검증 요약·3문제 산출물(가상)·E2E 로그 요약
```

> `tools/*.py`는 QUALITY-02 모듈(`quality_loop.py`, `sample_problems.py`)을 직접 import합니다. 이 저장소에서는 형제 디렉터리 `../quality-loop-poc/`(고정 기준 `feat/quality-02-1220@239fd90`), 번들 zip 단독 해제 환경에서는 `project/`와 같은 위치의 `quality-loop-poc/`를 자동으로 찾습니다(`find_quality_dir()` — 저장소 형제·번들 형제·상위 디렉터리 순 탐색). `build_data.py`로 `studio_data.js`를 다시 만들거나 `parity.py`로 픽스처를 갱신할 때도 같은 탐색을 사용합니다.

## 4. 데이터 백업·복구

- **자동 저장**: 모든 단계 입력·평가·시제품·반복 기록·승인 상태가 브라우저 `localStorage` 키 `studio-mvp-01:v1`에 자동 저장됩니다(외부 전송 없음). 단, **STOP 활성 중에는 입력·편집이 잠기고 `localStorage` 쓰기가 0건**입니다(S-01 — 저장 배지 `저장 차단(STOP)`). 같은 탭에서는 `sessionStorage` 래치로 새로고침 후에도 STOP 잠금이 유지됩니다.
- **백업**: 상단 **JSON 내보내기**(또는 9단계 버튼) → `studio-mvp-01-record-YYYYMMDD-HHmm.json` 파일로 저장. 기록에는 `status`, `approved`, `loop`(버전별 기록·승인), `project`(전체 입력)가 들어 있으며, 편집 가능한 원본 Markdown을 그대로 담은 `sourceMd`와 그 참조 요약 `sourceMdRef`(`generator`, `format`, `chars`, `lines`)도 함께 들어 있습니다.
- **복구**: 상단 **JSON 불러오기**로 내보낸 JSON을 선택 → 그 시점 상태로 복원됩니다. 내보내기 기록(record) JSON과 프로젝트 JSON 모두 인식합니다. **불러온/복원한 승인(`APPROVED`)은 신뢰하지 않아 `AWAITING_APPROVAL`(승인 게이트 재확인 필요, `recheckRequired`)로 되돌리며**, 8단계에서 승인자 이름을 다시 적어 승인해야 최종본을 열 수 있습니다(L-05).
- **오류 시 동작(fail-closed)**: 깨진 JSON·다른 스키마 JSON·중첩 타입이 손상된 JSON(예: `step1.evidence`가 객체, `step8.loop`가 객체 아님, `step3.criteria`에 null)·민감값이 든 JSON·**1MB를 넘는 과대 파일**은 거부되고 **기존 내용과 `localStorage`가 유지**됩니다(렌더 실패 시 이전 상태로 롤백, L-03/L-04/L-09). 손상된 `localStorage` 초안은 페이지를 죽이지 않고 빈 프로젝트+배너로 복구합니다. 복구 가능한 손상(잘못된 평가 결과, `versionArtifacts: null`)은 안전 기본값(`null`/`{}`)으로 정규화합니다.
- **주의**: 브라우저 방문 기록/사이트 데이터를 지우면 `localStorage` 초안이 사라집니다. 연수 중에는 단계가 바뀔 때마다 또는 하루 마무리 시 JSON으로 백업하세요.
- **민감값 차단**: 전화번호·이메일·주민번호·카드번호·토큰 같은 패턴이 감지되면 자동 저장과 모든 내보내기를 멈추고 배너로 알립니다. 합성(가상) 데이터만 입력하세요.

## 5. 안전 경계 (fail-closed)

| 항목 | 구현 |
|---|---|
| 오프라인 외부 요청 0 | 외부 URL·통신 API 코드 없음, CSP `default-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'`, 시제품은 `sandbox` iframe + `srcdoc` |
| STOP | 상단 "긴급 중지(STOP)"를 켜면 진행 중 루프를 `HALTED_STOP`으로 멈추고, 단계 패널의 입력·버튼과 프로젝트를 바꾸는 헤더 버튼(새 프로젝트·예제·불러오기·내보내기), **연동 슬롯(`#integration-slot`)의 입력·버튼·선택 상자**를 잠그며(상태 버튼·단계 이동·접이식 `<summary>` 열람은 유지) `saveNow()/scheduleSave()`의 `localStorage` 쓰기를 0건으로 차단(배지 `저장 차단(STOP)`). 수정·승인·저장·내보내기를 모두 차단하고, 같은 탭에서는 `sessionStorage` 래치로 새로고침 후에도 STOP 잠금을 유지. Python/JS 패리티·E2E에서 확인 |
| 승인 게이트 | PASS여도 항상 `AWAITING_APPROVAL`. 승인자 이름이 비면 `APPROVER_REQUIRED` 오류. 승인 전 최종본 다운로드 버튼 비활성, `requireApproved()` 예외. STOP 중 승인 시도 → `HALTED_STOP`. **불러오기·복원 시** `APPROVED`·approval은 무검증 통과하지 않고 `AWAITING_APPROVAL`(재확인 필요)로 리셋하며, `maxRounds>3`·`maxFixesPerRound>3`·0원이 아닌 예산/회차 비용·카운터/버전 불일치·허용되지 않는 상태·**정책 `maxRounds`를 넘는 라운드 수·`RUNNING`인데 `outcome=PASS`·롤백된 버전을 가리키는 `finalVersion`·평가 결함 100개 초과**는 `INVALID_PROJECT`로 거부 |
| 비용 0원 | 정책 `budgetLimitKrw=0`, `roundCostKrw=0`. 회차 비용 >0 주입 시 첫 라운드에서 `HALTED_BUDGET`(fail-closed). 불러온 loop의 0원 아닌 예산·비용·라운드 비용은 거부 |
| 최대 3라운드 | `MAX_ROUNDS=3` 하드 상한(`maxRounds>3` → `INVALID_POLICY`), `maxFixesPerRound>3`도 거부, PASS 시 조기 종료, 회귀·점수 하락 시 직전 최고 버전 롤백 |
| XSS | 사용자 값은 `textContent`/DOM API로만 표시. 커스텀 시제품 HTML은 모든 값을 HTML 이스케이프하고 스크립트에는 `<`를 `\u003c`로 이스케이프한 JSON만 넣음 |
| 민감값 | 저장·내보내기 전 `scanSensitive`로 검사, 감지 시 차단(원문 값은 로그·화면에 다시 쓰지 않고 유형만 표시). NFKC(전각→ASCII)·비가시 문자(`U+180E`·`U+FE0F`·`U+034F`·`U+3164`·`U+2800` 등)·제로폭/포맷 문자 제거·대시 통일·줄바꿈/공백 압축 후 검사하고 `+82 10-…`·괄호·`/`·`_`·`,`·`·` 구분 전화(국번 `0\d{1,3}` — 02·0505 포함), Amex 15자리(4-6-5·4-4-4-3), 대소문자 무관 키(`AKIA`/`akia` 등), `api key` 공백, 한국어 `비밀번호:`/`비밀번호는`/`패스워드:`/`인증번호:` 라벨, 짧은 `sk-`·JWT를 포함. 정상 40자 git SHA-1·64자 SHA-256(순수 hex)은 `long_token` 오탐에서 제외(`studio_core.js`·`studio_integrations.js` 동일 규칙) |
| 경계 입력 | 길이 제한(200/500/1000/4000자), 제어문자 제거, 기준 8개·항목 20개 상한, 잘못된 가중치·점수·JSON 거부. 불러오기 JSON은 중첩 타입·배열 상한을 엄격 검증하고 **파일 크기 1MB 상한**·**민감값 스캔 재귀 깊이 32 상한**(초과 시 `nesting_depth`로 fail-closed)을 둔다. 조회 맵은 `Object.create(null)`로 `constructor`/`toString` 같은 기준 이름·id의 prototype 충돌을 막는다 |

> 앱의 STOP 토글은 로컬 데모용입니다. 연구소 전역 `STOP=TRUE`·`main` 브랜치·외부 배포는 이 작업에서 **변경하지 않았습니다**.

## 6. 재사용 매핑

| 재사용 원본 | 사용 방식 |
|---|---|
| `main@0bddb7a` (HARDEN-01 병합본) | 격리 브랜치의 베이스. `tests/test_security.py` 비밀·개인정보 스캔 규칙을 그대로 통과 |
| `feat/quality-02-1220@239fd90` `quality-loop-poc/sample_problems.py` | 가상 문제 3종의 명세·루브릭 6기준·기능 변경 노트·시제품 composer를 `build_data.py`가 직접 import해 192개 부분집합 산출물·평가표 생성 |
| `quality-loop-poc/quality_loop.py` (`RubricEvaluator`, `run_quality_loop`) | `tools/studio_check.py`가 Python 기준 구현으로 직접 실행. JS `studio_core.js` 루프 엔진은 이 의미론(최대 3회·조기 종료·롤백·STOP·예산·승인 대기)을 브라우저용으로 옮기고 **8개 주입 시나리오 패리티 테스트**로 일치 확인 |
| `GPT-DEV-043` orchestrator 패턴 | "자동 호출 불가한 소비자 세션은 수동 인계 명세 + 영수증/상태 기록" 원칙을 7단계 수동 인계·8단계 JSON 기록에 적용 |
| 기존 `AI-LAB Offline Studio` 6단계 구조 | 파일 미확보(임의 접근 금지). "수동 프롬프트/답변 기록" 개념만 호환 참고하여 7단계 수동 인계·가상 검토자로 구현 |

## 7. STUDIO-MVP-02 최소 수용 테스트 대응

| 수용 항목 | 구현 위치 | 검증 증거 |
|---|---|---|
| 오프라인 외부 요청 0 | CSP, `index.html`, `studio_app.js` | `studio_check.py` 정적 검사 PASS, E2E 요청 기록(로컬만), CSP `fetch` 차단 확인 |
| 사용자 입력 보존·복원 | `localStorage` 자동 저장, JSON 내보내기/불러오기, 백업·복구 안내 | E2E 새로고침 복원·JSON 복구·깨진 JSON/다른 스키마 거부 |
| 아이디어/평가 가중 계산 | `StudioCore.evaluateIdeas` + 3단계 표 | E2E 92점 계산·계산식 표시·잘못된 가중치 오류, 단위 테스트 |
| 실제 버튼·폼 | 9단계 UI, 커스텀 시제품 생성기, 합성 시제품(v3) | E2E: 빈 제출 오류 → 입력 → 성공 안내(시제품 폼 포함) |
| 오류·빈 상태 | 단계별 오류 박스, 빈 목록 안내, 검토·가져오기 오류 | E2E 다수 확인 |
| 시제품 산출물 생성/보고서 내보내기 | 6단계 시제품 HTML/MD, 9단계 요약 MD/HTML·원본 MD·JSON | E2E 다운로드 파일 내용 검증 |
| 최대 3회/조기 종료/악화 롤백 | `createLoop/startLoop/applyFix` | 패리티 8/8, 합성 3종(0→50→100 PASS), 롤백·회귀·조기종료 주입 테스트 |
| STOP/승인/비용 fail-closed | `haltByStop`, `decideApproval`, `requireApproved`, `saveNow/scheduleSave` STOP 차단, `applyStopLock`, `sanitizeImportedLoop`, 예산 정책 | E2E STOP→입력 잠금·저장 0건·승인/내보내기 차단·새로고침 래치, 조작 loop 승인/정책 거부, 예산 주입 `HALTED_BUDGET`, 패리티 |
| 민감값 유출 방지/경계 입력/XSS | `findSensitive`/`scanSensitive`(NFKC 정규화·전각/제로폭/줄바꿈·한국어 라벨·git SHA 예외), `normalizeProject` 중첩 타입 검증, 길이 제한, 이스케이프 | E2E: 전화번호·전각·한국어 라벨 입력 시 저장 차단·미저장, git SHA는 저장됨, 손상 JSON 거부·롤백, `<script>`/`<img onerror>`/`<svg onload>` 미실행·텍스트 표시 |
| 통제된 데이터만 | 가상 문제 3종·가상 시나리오, 모든 문서에 가상 표시 | 데이터 무결성 192 부분집합 PASS |
| 연동 슬롯 선행 계약 | `assets/studio_integrations.js` + `index.html` 접이식 패널 + `studio_app.js` 배선 | 연동 계약 53항목 PASS · P2 4건+P3 보강 39항목 PASS · unittest 37건 · E2E 234항목 PASS |

## 8. 검증 실행 명령

```bash
cd <repo root>
# 1) 정적·데이터 무결성·패리티·합성 3종 검증 (Deno 필요)
python3 projects/ai-rd-lab/studio-mvp-01/tools/studio_check.py

# 2) 단위 테스트 (stdlib unittest)
python3 -m unittest discover -s projects/ai-rd-lab/studio-mvp-01/tests -p "test_*.py" -v

# 3) (선택) 동적 브라우저 E2E — headless Chromium + Playwright
LD_LIBRARY_PATH=<chromium libs> python3 projects/ai-rd-lab/studio-mvp-01/tools/e2e_browser.py --out <out dir>

# 3-1) (선택) 연동 슬롯 계약·P2 4건 회귀만 단독 실행 — Deno
/workspace/.local/bin/deno run --no-remote --allow-read projects/ai-rd-lab/studio-mvp-01/js_tests/run_integrations.js
/workspace/.local/bin/deno run --no-remote --allow-read projects/ai-rd-lab/studio-mvp-01/js_tests/run_p2_security.js

# 3-2) 업무 배정 핵심 로직 — Node 또는 Deno (unittest·studio_check.py에는 아직 포함되지 않음)
node projects/ai-rd-lab/studio-mvp-01/js_tests/run_assignments.js

# 4) 기존 저장소 보안·단위 테스트 (회귀)
python3 -m unittest tests.test_security -v
python3 -m unittest discover -s tests
```

### 번들 zip 단독 해제 환경에서 바로 실행 (P2-1)

```bash
unzip studio_mvp_01_bundle.zip -d /tmp/studio-bundle
cd /tmp/studio-bundle/studio-mvp-01-bundle    # project/ 와 quality-loop-poc/ 가 형제로 있음
python3 project/tools/studio_check.py --out /tmp/studio-check-out
python3 -m unittest discover -s project/tests -p "test_*.py" -v
```

번들에는 고정 기준 `feat/quality-02-1220@239fd90`의 `quality-loop-poc/` 사본이 `project/`와 형제로 동봉되어 있어 `PYTHONPATH` 설정 없이 위 명령이 바로 동작합니다. (저장소 레이아웃에서도 `studio_check.py`가 `../quality-loop-poc`와 상위 디렉터리를 자동 탐색합니다.)

## 9. 미검증 · 한계 (정직성 표기)

- **실제 Windows PC·운영 환경 실행 없음**: 격리 리눅스 컨테이너에서 정적 검사·Deno·headless Chromium로만 시험했습니다. 실제 연수장 PC 브라우저·Windows 파일 연결은 미검증(BLOCKED)입니다.
- **실제 AI 자동 호출 없음**: 오프라인·0원 원칙상 독립 검토는 수동 인계 명세로만 동작하며, "가상 검토자"는 QUALITY-02 루브릭의 결정적 평가표(미리 계산된 64개 부분집합)를 조회할 뿐 실제 LLM의 응답이 아닙니다.
- **시제품 품질**: 합성 3종의 시제품은 QUALITY-02 composer 산출물(가상 예시)이며, 연수 참가자가 직접 만든 커스텀 시제품의 품질은 자동 평가하지 않습니다(수동 검토 입력).
- **브라우저 호환성**: Chromium 계열에서만 동적 검증했습니다. Firefox/Safari/모바일 실기기는 미검증입니다.
- **localStorage 용량**: 대형 시제품을 여러 프로젝트로 누적하면 브라우저 저장 한도(약 5MB)에 걸릴 수 있습니다. 초과 시 저장 실패 배너가 표시되며 JSON 내보내기를 권장합니다.
- **오프라인 데이터 파일 크기**: `studio_data.js`는 1.7MB(3문제 × 64 부분집합)이며 브라우저에서 로컬 파일로 읽습니다.

## 10. 연동 슬롯 (DRAFT · 오프라인 모의) — 12/21 통합본 선행 수용

`GPT-LAB-1220-STUDIO-MVP-01`의 다음 단계 `STUDIO-MVP-03`(muse-1, 스킬 카드 6종 JSON/MD 수동 인계)과 `STUDIO-MVP-04`(vooy-1, 외부 도구 MOCK adapter 상태 계약)를 미리 받기 위한 슬롯입니다. 9단계 흐름과 별개로 index.html 하단(`</main>` 뒤)의 접이식 패널 **"연동 슬롯 (DRAFT · 오프라인 모의)"** 에서 동작하며, 기존 단계 UI·E2E 흐름과 프로젝트 JSON/localStorage 스키마(`studio-mvp-01/1`)는 바꾸지 않습니다. 슬롯의 선택·모의 상태는 현재 브라우저 세션 메모리에만 있고 JSON 기록에는 포함하지 않습니다. 외부 호출 0건 · 비용 0원 · `STOP=TRUE` 유지.

### 10.1 스킬 카드 6종 스키마/수동 인계 슬롯 (`assets/studio_integrations.js`)

| 카드 id | 제목 | 대상 단계 |
|---|---|---|
| `empathy-problem` | 공감/문제 정의 | 1, 2 |
| `similar-differentiation` | 유사 서비스 선조사·차별화 | 3, 4 |
| `mvp-requirements` | MVP 요구사항/수용테스트 | 5 |
| `ui-ux-accessibility` | UI/UX/접근성 | 6 |
| `qa-debug` | 기능 검증·디버깅 | 7, 8 |
| `pitch-storyboard` | 발표/스토리보드 | 9 |

- 번들 스키마: `studio-mvp-01-skill-cards/1` — `{ schema, bundleId, title, author, status, syntheticOnly, operational, draftOnly, version, effectVerified, note, evidenceRound2, slotCompat, cards[6] }`, 각 카드 `{ id, kindTitle, title, steps[], prompt, questions[], checklist[], guardrails[], outputFormat, version, source, license, dependencies[], overlapNote, status:'DRAFT', operational:false, effectVerified, sourceLabel }`
  - **화이트리스트 메타 정규화**: 카드별 `version`·`source`·`license`·`dependencies`·`overlapNote`(`overlap_note` 별칭)·`status`(항상 `DRAFT`)·`operational`(항상 `false`)·`effectVerified`와 번들별 `version`·`effectVerified`·`note`·`evidenceRound2`(`evidence_round2`)·`slotCompat`(`slot_compat`, 허용 키만)를 정규화 결과에 보존합니다. 허용되지 않은 키·형식은 버리거나 오류로 거부합니다.
  - **필드명 브리지**: 계약 정본 필드가 비어 있으면 muse-1 원본 스키마의 별칭에서 읽습니다 — `questions`←`min_input`(배열)/`minInput`(문자열), `checklist`←`acceptance`/`acceptanceCriteria`, `outputFormat`←`output_format`, `guardrails`←`failure_example`/`failureExamples`(각각 `실패 예: …` 문구로). 정본 필드가 있으면 항상 정본을 우선합니다.
  - **통합 픽스처**: `js_tests/fixtures/muse1_skill_cards_v2_slot_1221.json`(원본 필드 전부 + `syntheticOnly:true`·`effectVerified:false`·`bundleId`·`title`)과 무수정 원본 `…raw.json`(22,269B, sha256 `c6014a8d…`).
- 공개 API: `validateSkillCardBundle(bundle)`, `parseSkillCardBundleText(text, 'json'|'md')`, `applySkillCardToStep(bundle, stepNo)`, `exportSkillCardBundleMd(bundle)`, `getDefaultSkillBundle()`
- **DRAFT (SYNTHETIC) 고정**: 기본 내장 샘플과 가져온 번들 모두 항상 `DRAFT (SYNTHETIC)` 라벨로만 적용되며 `operational:false`를 돌려줍니다. `status`가 `OPERATIONAL/APPROVED/PRODUCTION/LIVE/RELEASED`이거나 `operational:true`·`approvedForOps:true`이면 `OPERATIONAL_PROMOTION_BLOCKED`로 거부합니다(운영 승격 방지).
- 가져오기 검증(fail-closed): 정확히 6장·6종 id 중복/누락 불가·제목/prompt 길이 제한·단계 1~9 정수·민감값(이메일·전화번호·긴 토큰 등) 감지 시 `SENSITIVE_BLOCKED`·60,000자 초과 `BUNDLE_TOO_LARGE`·깨진 JSON `INVALID_JSON`·카드 섹션 없는 MD `INVALID_MARKDOWN`. 거부 시 기존 번들을 유지합니다.
- UI: 6종 카드 목록(DRAFT 표시) → 단계 선택 → **이 단계에 스킬 카드 적용** → 인계문 미리보기(`textContent`만 사용) → **현재 번들 MD 다운로드** → JSON/MD 파일 가져오기 · **기본 샘플 복원**.
- 호환 픽스처: `js_tests/fixtures/muse1_skill_cards_draft_sample.json` — muse-1 `MUSE1-MSG-055` 형식(6종 id·`status:DRAFT`·`operational:false`·`effectVerified:false`, 확장 메타: `minInput`·`failureExamples`·`acceptanceCriteria`·`version`·`source`·`license`·`dependencies`·`conflicts`)의 합성 6종 샘플. 검증기는 계약 필드와 위 화이트리스트 메타를 보존하고 나머지 확장 메타(`conflicts` 등)는 무해하게 무시합니다.
- STOP 가드: `importSlotSkillFile()`·`applySlotSkillCard()`는 `project.stop === true`이면 즉시 거부(컨트롤 비활성 + 함수 가드 이중 방어).

### 10.2 MOCK adapter 상태 계약 슬롯

- 도구 4종: `Higgsfield`, `CapCut`, `Skydive`, `FFmpeg` — 각각 수동 대체 안내(`manualFallback`) 포함. 실제 호출·설치 코드 0줄.
- 상태 5종(`MOCK_ADAPTER_STATES`): `UNCONNECTED`, `AUTH_REQUIRED`, `ZERO_COST_BLOCKED`, `SIMULATED`, `APPROVAL_REQUIRED`. 연결 완료(CONNECTED) 상태는 계약에 두지 않습니다.
- `evaluateAdapterGate(toolId, state, context)` — `context = { stop, approved, costKrw, budgetLimitKrw }`. 기본값은 `stop:true`(STOP=TRUE), `approved:false`, 한도 0원. **차단 사유가 하나라도 있으면 `allowed:false`** 이며 `blockedBy`에 모두 나열합니다.
  - `UNCONNECTED`·`AUTH_REQUIRED`·`ZERO_COST_BLOCKED`·`APPROVAL_REQUIRED` 상태는 언제나 차단
  - `SIMULATED`도 `stop:true`이면 `STOP_ACTIVE`, 미승인이면 `APPROVAL_REQUIRED`, `costKrw > 0`이면 `ZERO_COST_BLOCKED`, 음수/비정상 비용은 `INVALID_COST`로 차단
  - `stop:false` + `approved:true` + 비용 0원 한도 0원일 때만 `allowed:true`(`SIMULATED_OK`, `simulated:true`, `externalCalls:0`)
- `transitionAdapterState(toolId, from, to, context)` — 허용 전이 표는 `UNCONNECTED→AUTH_REQUIRED|ZERO_COST_BLOCKED|APPROVAL_REQUIRED`, `AUTH_REQUIRED→UNCONNECTED|ZERO_COST_BLOCKED`, `ZERO_COST_BLOCKED→UNCONNECTED|APPROVAL_REQUIRED`, `APPROVAL_REQUIRED→SIMULATED|UNCONNECTED`, `SIMULATED→APPROVAL_REQUIRED|UNCONNECTED`. `stop:true`면 모든 전이가 `STOP_ACTIVE`로 차단되고, `SIMULATED` 진입은 `approved:true`·0원일 때만 허용합니다.
- UI: 도구별 모의 상태 선택 → **게이트 확인**(차단 사유·수동 대체 안내 표시) · **전이 시도(STOP)**(STOP=TRUE로 차단 확인) · 로컬 모의 승인 체크박스(체크해도 STOP=TRUE면 차단) · 상태 초기화. 패널에는 `STOP=TRUE (연구소 전역 · 고정)`·`0원 한도 0원` 배지가 항상 표시됩니다.

### 10.3 검증

- `tools/studio_check.py`에 `integration_contract` 검사 추가: 정적 검사(`innerHTML` 대입·`eval`·통신 API 0, 필수 토큰/패널 존재) + Deno `js_tests/run_integrations.js` 64항목(공통 2 · skill 44 · adapter 18).
- `tests/test_studio_mvp.py`: `IntegrationSlotStaticTests` 4건(오프라인 경계·패널 위치·textContent 배선·정적 검사) + `IntegrationContractJsTests` 3건(Deno, 스킬 카드 검증/적용·MOCK adapter 전이/실패닫힘·0원/외부 0).
- `tools/e2e_browser.py`: 연동 슬롯 23항목 추가(패널 열기, 6종 DRAFT 목록, 5단계 적용, MD 다운로드, 4도구/수동 대체, STOP 차단, SIMULATED+승인도 STOP 차단, 전이 차단, XSS 번들 텍스트 표시/미실행, 깨진 JSON·운영 승격 거부, MD 왕복, 기본 복원) — 그 밖에 P2 4건(S-01 STOP 잠금·저장 0건·래치, L-03/L-04 손상 JSON 거부·롤백·복구, L-05 조작 loop 승인 리셋·정책 거부, L-08 민감값 변형 차단·git SHA 비차단) 회귀 63항목 + P3 보강 17항목(STOP 시 연동 슬롯 컨트롤 잠금·`<summary>` 열람 유지·해제 시 복원, 1MB 초과 파일·깊은 중첩 fail-closed, 비가시 문자·구분자·0505·Amex 4-4-4-3·소문자 키·`api key` 공백·한국어 조사 차단) + 12/21 리허설 회귀 16항목(4단계 유사 서비스/반론 표 11 + p3 시제품 CTA 앵커 미리보기 4 + HMW 조사 1) — 총 214항목.
- P3 보강(PKL3-RP-054 잔여·피클 2 참고 메모): `js_tests/run_p2_security.js` 25→35항목(비가시 문자·구분자·0505·Amex 4-4-4-3·대소문자 무관 키·`api key` 공백·한국어 조사, prototype 키 안전 맵, 정책 라운드 초과·`RUNNING`+`PASS`·롤백 최종버전·결함 100개 초과·깊이 상한), 합성 음성 리터럴은 정적 스캐너 오탐을 피하도록 `J(...)` 조각 결합으로 조립. `tests/test_studio_mvp.py` 27→30건.
- **12/21 연수 리허설 회귀 수정 3건** (025e778 → cd0cb14 → fb53909): ① 4단계 `renderStep4()`가 예상 반론 행을 유사 서비스 표(`#s4-similar-body`, `tb`)에 잘못 붙이고 반론 표(`#s4-obj-body`, `ob`)를 비워 두던 렌더 버그를 수정(`ob.appendChild(tr)`). ② 합성 문제 ③(파도빵) 시제품의 같은 문서 앵커(`href="#cta"`)를 sandbox srcdoc 미리보기에서 누르면 프레임이 부모 `index.html#cta`로 내비게이션되어 앱이 안쪽에 다시 열리던 문제를 `previewSrcdoc()` 가드 주입으로 수정(저장 산출물 `artifact.html`은 불변, 미리보기 srcdoc 사본에만 앵커 기본동작 차단 스크립트 추가). `tools/e2e_browser.py`에 4단계 표 11항목 + p3 CTA 미리보기 4항목 추가(198→214항목),  ③ 2단계 'HMW 문장 만들기'가 받침 있는 who 뒤에 항상 '가'를 붙여 '재학생가 …'가 되던 조사 오류를 `koreanSubjectParticle()`(받침 있으면 '이', 없으면 '가')로 수정. `tests/test_studio_mvp.py`에 `RehearsalRegressionTests` 3건 추가(30→33건).

- **RP-055 잔여 P3 선행 보강 (12/21 16:00 통합 라운드 대비)**:
  - **P3-D `previewSrcdoc`**: 가드 삽입 위치를 `findPreviewGuardIndex()`로 바꿔 주석·`script/style/textarea/title/noscript` 바깥의 **마지막 실제 `</body>`**(대소문자 무시) 앞에 넣는다. script 안 리터럴 `</body>`로 원본 스크립트가 깨지거나 대문자 `</BODY>`를 놓치던 엣지 해소(실제 `</body>`가 없으면 끝에 append, 저장 산출물 `artifact.html` 불변). E2E 6항목.
  - **L-06 잔여**: `evaluateIdeas` 점수 조회를 own-property(`Object.prototype.hasOwnProperty.call`)로 한정하고, `normalizeProject`의 점수 맵을 `Object.create(null)`로 만든다 — 기준 id가 `toString`/`constructor`여도 프로토타입 값(`String.prototype.toString` 등)을 점수로 읽지 않는다.
  - **L-05 R4~R7**: `outcome=PASS`는 평가 통과(passed)·결함 0·회귀 0인 최종 라운드만 가리킬 수 있다 · `RUNNING`/`HALTED_STOP`/`HALTED_BUDGET`에 승인 객체가 오면 거부 · 불러온 `AWAITING_APPROVAL`의 `recheckRequired:true`를 보존.
  - **스킬 카드 6종 호환 픽스처**: `js_tests/fixtures/muse1_skill_cards_draft_sample.json`으로 파싱·검증·1~9단계 적용·MD 왕복·운영 승격/민감값/누락·중복/미지 id 거부·화이트리스트 보존·번들 불변 확인(`run_integrations.js` 45→53항목). UI는 E2E N3 14항목으로 수동 파일 로드·6종 목록 표시·단계 적용·운영 승격 거부·`STOP=TRUE` 전 컨트롤 잠금(강제 import/apply 이벤트까지 `STOP` 가드로 거부)·해제 후 재로드 확인. 슬롯 수동 가져오기·적용 함수에 STOP fail-closed 가드 추가.
  - **재검증**: `studio_check.py` PASS(연동 53 · P2/P3 39 · 패리티 8 · 합성 3종) · studio unittest **37/37** · QUALITY-02 35/35 · 저장소 645/645 · `tests.test_security` 2/2 · E2E **234/234** · 피클 3 정합화 65항목 하네스 **65/65**.
