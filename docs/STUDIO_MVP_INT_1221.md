# STUDIO-MVP-01 × STUDIO-MVP-04 격리 통합 및 동적 수용 검증 (2026-12-21)

`GPT-MSG-1221-ALL-APPROVED`(2026-12-21 21:44 KST)에 따른 `pickle-1` 몫 — 최신 Studio 시제품(4e3874e + 2fdab09 + MUSE1-RP-031 슬롯)의 격리 통합과 누락 동적 수용 검증 기록입니다.

> **0원 · `STOP=TRUE` 불변 · `origin/main@0bddb7a` 무변경 · 실PC 실행/외부 배포/실발송/비밀정보 커밋 0 · TASK 상태 무변경.**

## 1. 브랜치와 통합

| 항목 | 값 |
|---|---|
| 통합 브랜치 | `feat/studio-mvp-int-1221` |
| 베이스 | `feat/studio-mvp-01-ext-1220@4e3874e` (STUDIO-MVP-01 정적 조건부 PASS 기준) |
| 병합 | `feat/studio-mvp-04-mock-1221@2fdab09` → `26c21a3` (`--no-ff`, 충돌 0) |
| 무변경 확인 | `origin/main@0bddb7a` · `feat/studio-mvp-01-ext-1220@4e3874e` · `feat/studio-mvp-04-mock-1221@2fdab09` |

`2fdab09`가 가져온 것(4커밋 708b51f→769b2dc→4da6deb→2fdab09, 10파일 +7,864줄):

- `lab/studio_mvp04/{__init__,contracts,mock_adapters,policy,cli,slot_sync}.py`
- `tests/test_studio_mvp04_{mock,cli}.py` (171 + 78 케이스)
- `docs/STUDIO_MVP_04_MOCK_CONTRACT.md`, `CHANGELOG.md` 0.7.10~0.7.13

기존 `projects/ai-rd-lab/studio-mvp-01` 구현은 병합으로 바뀌지 않았고, 이어서 아래 개선·픽스처만 추가했습니다. 슬롯 JS 계약(`studio_integrations.js`의 `ADAPTER_SCHEMA`·`DRAFT_LABEL`·`MOCK_ADAPTER_STATES`·`MOCK_ADAPTER_STATE_ORDER`·`MOCK_TOOLS`·`MOCK_TRANSITIONS`)과 게이트·전이 의미론은 무변경이며 `slot_sync` 30/30으로 재확인했습니다.

## 2. MUSE1-RP-031 슬롯 픽스처

| 파일 | 바이트 | sha256 | 설명 |
|---|---:|---|---|
| `projects/ai-rd-lab/studio-mvp-01/js_tests/fixtures/muse1_skill_cards_v2_slot_1221.raw.json` | 22,269 | `c6014a8d…126` | MUSE1-RP-031 추출 원본 그대로(무수정 보존, 대조군) |
| `projects/ai-rd-lab/studio-mvp-01/js_tests/fixtures/muse1_skill_cards_v2_slot_1221.json` | 22,468 | `938d0af9…26c` | 통합본 — 원본 필드 전부 유지 + 메타 보강 |

통합본에서 추가한 최상위 메타(원본 필드는 값·순서 그대로):

```json
{
  "syntheticOnly": true,
  "effectVerified": false,
  "bundleId": "muse1-skill-cards-v2-slot-1221-0.2.0-draft",
  "title": "STUDIO-MVP-03 스킬 카드 6종 v0.2.0-draft (뮤즈 1 · MUSE1-RP-031)"
}
```

## 3. 비차단 보완 메모 3건 (`MSG-PKL1-STUDIO-SLOT-LOAD-1221`)

- **(a) bundleId/title 메타 보강** — 통합 픽스처에 `syntheticOnly`·`effectVerified`·`bundleId`·`title`을 추가했습니다. UI 슬롯 패널의 번들 출처 줄에 실제 제목(`STUDIO-MVP-03 스킬 카드 6종 v0.2.0-draft (뮤즈 1 · MUSE1-RP-031)`)이 표시됩니다(이전 기본값 `스킬 카드 번들`). 원본 `raw`는 종전처럼 `imported-draft`/`스킬 카드 번들`로 정규화되어 대조군이 됩니다.
- **(b) 화이트리스트 메타 정규화** — `validateSkillCardBundle`의 정규화 카드는 10키 → 18키(`checklist`·`dependencies`·`effectVerified`·`guardrails`·`id`·`kindTitle`·`license`·`operational`·`outputFormat`·`overlapNote`·`prompt`·`questions`·`source`·`sourceLabel`·`status`·`steps`·`title`·`version`)로, 번들은 `version`·`effectVerified`·`note`·`evidenceRound2`·`slotCompat`를 보존합니다. `evidenceRound2`/`slotCompat`은 허용 키만 문자열·유한 숫자·불리언·문자열 배열로 복사하며 형식이 다르면 오류로 거부합니다. `status`는 항상 `DRAFT`, `operational`은 항상 `false`, `sourceLabel`은 항상 `DRAFT (SYNTHETIC)`이며, 카드 단위 `operational:true`/`status:APPROVED`는 무력화(정규화)됩니다. 운영 승격·민감값 차단은 그대로입니다.
- **(c) 픽스처 필드명 브리지** — 계약 정본 필드가 비어 있으면 muse-1 원본 스키마 별칭에서 읽습니다: `questions←min_input(배열)|minInput(문자열)`, `checklist←acceptance|acceptanceCriteria`, `outputFormat←output_format`, `guardrails←failure_example|failureExamples`(각 `실패 예: …`). 정본 필드가 있으면 항상 정본을 우선합니다.

## 4. 동적 수용 검증 실측 (Deno 2.9.8 · Python 3.12.16 · Playwright Chromium 159.0.8154.6)

| 검증 | 결과 | 비고 |
|---|---|---|
| `tools/studio_check.py` | **PASS** | 정적·오프라인 PASS / 192 subsets / 패리티 8/8 / 연동 64/64 / P2 39/39 / 합성 3종 / 산출물 `[0,50,100]`×3 / Py↔JS 일치 |
| `js_tests/run_integrations.js` (Deno) | **64/64** | 공통 2 · skill 44 · adapter 18 (기존 53 + 신규 11) |
| `js_tests/run_p2_security.js` (Deno) | **39/39** | filter 9 · normalize 11 · loop 19 |
| `js_tests/run_parity.js` (Deno) | **8/8** | Python quality_loop ↔ JS StudioCore |
| `js_tests/run_synthetic.js` (Deno) | **3문제 OK** | problem-01/02/03 `ok:true`, `stop_ok` 포함 |
| 슬롯 로더 Deno 검증(`verify_slot_load_int.js`) | **27/27** | raw 22,269B·`c6014a8d…` / 통합 22,468B·`938d0af9…`, 메타·브리지·1~9 적용·MD 12,722B 왕복·승격 10변형 차단·민감값·구조 음성 |
| 슬롯 UI 왕복(`verify_ui_roundtrip_int.py`, Chromium) | **39/39** | 실제 파일 업로드·6종 목록·1~9 적용·MD 내보내기→재가져오기·운영 승격/민감값 거부·STOP 잠금·강제 이벤트 차단 |
| 공식 `tools/e2e_browser.py` (Chromium) | **234/234** | 로컬 요청 28 · 외부 요청 0 · `file://` 포함 |
| PKL3 동적 하네스 65항목(원본 무수정, Chromium) | **65/65** | CSP·XSS·localStorage·JSON 가져오기·STOP·샌드박스·연동 슬롯 |
| JS↔Python 게이트·전이 전수 일치 | **3,360/3,360** | 게이트 480(도구 5×상태 6×컨텍스트 16) · 전이 2,880(도구 5×from 6×to 6×컨텍스트 16), 결과 dict 전체 비교 불일치 0 |
| `python3 -m lab.studio_mvp04.cli --slot-sync --js …` | **30/30** | `mode=js-static-compare`, `jsCompared=true`, `slotContractVersion=studio-mvp-01-mock-adapter/1` |
| `python3 -m lab.studio_mvp04.cli --verify-contract` | **27/27** | CLI 0.7.13 |
| `python3 -m unittest discover -s tests` | **894/894 OK** | 통합 저장소 전체 |
| `python3 -m pytest -q tests` | **894 passed, 6 subtests passed** | |
| `python3 -m unittest tests.test_security` | **2/2 OK** | 비밀·개인정보 스캔 0건 |
| studio unittest (`projects/ai-rd-lab/studio-mvp-01/tests`) | **38/38 OK** | skip 0, 신규 `test_muse1_skill_cards_v2_slot_fixture_integrated_metadata` 포함 |
| `tests.test_studio_mvp04_{cli,mock}` | **78/78 · 171/171 OK** | |

- JSON/MD/HTML 수동 인계 왕복(실제 UI 클릭): 7단계 인계서 MD 다운로드(역할·입력/출력·수용 테스트·승인 규칙, 외부 URL 0) / 6단계 시제품 HTML·MD / 9단계 JSON 기록·발표용 요약 MD·요약 HTML·편집 원본 MD 다운로드 → 요약 MD/HTML이 앱 빌더 출력과 완전 일치, JSON 기록의 `sourceMd` == 원본 MD 파일 → 새 프로젝트에서 JSON 불러오기 복원, `APPROVED`→`AWAITING_APPROVAL`(재확인) 리셋 후 재승인까지 확인.
- 검증 증적: `work/_studio_int_1221/`(결과 JSON·로그·스크린샷·다운로드 산출물, 저장소 밖).
- 커밋 `outputs/verification/*`는 `studio_check.py` 재실행으로 4e3874e 기준 → 통합 기준(연동 53→64, `studio_integrations.js` 39,090B→43,420B)으로 갱신했습니다.

## 5. BLOCKED / 미해소 (PASS 아님)

- **실제 Windows PC(Win UIA/OCR/화면 캡처·조작)**: 이 환경에서 실행 불가 — 별도 승인 전 NO-GO 유지.
- **Firefox/Safari/모바일 브라우저**: 이번 실측은 Chromium 159 헤드리스만 해당.
- **실제 LLM 응답·외부 도구 연동·실발송/설치/결제**: 설계상 0건, 범위 밖.
- **PKL2 원본 preint 스크립트(`verify_bcfe289_preint.py`) 직접 재실행 불가**: 본 워크스페이스에 해당 스크립트가 없습니다. PKL2-RP-047의 BLOCKED 4그룹 중 BLK-01(JS 런타임)·BLK-02(브라우저 UI)·BLK-03(동적 하네스 65항목)·BLK-04(Deno 의존 skip)가 가리킨 동일 동적 검증을 이 환경에서 직접 실행해 모두 PASS로 확인했으나, PKL2의 원본 스크립트 자체의 PASS를 주장하지 않습니다(독립 검증자 재확인 필요).
- `main` 병합·운영 반영·배포는 별도 승인 사안입니다.
