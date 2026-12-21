# QUALITY-04 — 사용자 명시 선호 기반 취향 프로필 (격리 선행 개발)

- 과제: `GPT-LAB-1220-QUALITY-04` (TASK 198) 격리 선행 구현 — 담당 `vooy-1`의 TASK 상태·원본 기록은 수정하지 않음
- 브랜치: `feat/quality-04-pref-1221` (분기 기준 `origin/main@0bddb7a`)
- 모듈: `lab/quality04/` (`schema.py`, `profile.py`, `evaluation.py`, `synthetic.py`, `cli.py`)
- 테스트: `tests/test_quality04_preference.py`
- 경계: **추가 비용 0원 · `STOP=TRUE` 불변 · 네트워크/외부 DB/임베딩 API 호출 0 · 실제 PC/파일 실행 0 · `main` 미변경**
- 데이터 원칙: **실제 개인 취향 데이터는 사용자 제공·확인 후에만 반영**한다. 이 저장소의 코드·테스트·문서에는 합성(Synthetic) 피드백만 들어 있으며, 실제 사용자 선호·개인정보·사적 대화 원문은 수집·추론하지 않는다.

## 1. 요구사항 대응표

| 요구 | 구현 |
| --- | --- |
| 사용자 명시 선호만 기반 | 선택형 입력 양식(`build_input_form`), 5개 영역 선택지 카탈로그, `user_confirmed` 필수, 미확인은 `HYPOTHESIS`로 격리 |
| 영상·글·이미지·UI 예시 요청 구체화 | `build_example_request(media_type, context)` — `상황`·`대상`·`사용처`·`목적`·`활용법` 5필드 필수 검증 |
| 수정/철회 | `revise`(버전+1·이력 보존), `withdraw`(즉시 비활성·`withdrawn_at`), `delete`(내용 없는 tombstone) |
| 즉시 철회 시 반영 차단 | `validate_evaluation_result` / `apply_evaluation_result`가 철회·삭제·수정·만료·승인 철회를 `PREFERENCE_WITHDRAWN` 등으로 차단 |
| 프로젝트/작업별 분리(기본 격리) | 모든 조회·수정 API에 `project_id` 필수, 교차 프로젝트 접근은 `NotFoundError`, `task_id` 스코프 격리, 공유 항목은 기본 제외 |
| 적용은 사용자 승인 후 | 프로젝트별 `approve_project` 기본값 `approved=False` → `AWAITING_APPROVAL`로 반영 차단 |
| 합성 평가 세트·단위 테스트 | `synthetic.py` 3회 비교 케이스 + 격리 점검, `tests/test_quality04_preference.py` |
| mem0 참고 | 클라우드·임베딩 API·외부 DB 없이 JSON 직렬화(`to_json`/`from_json`)로 자체 구현(설치 코드 재사용 없음, 설계 참고만) |

## 2. 스키마

### 2.1 선호 영역 (`DOMAINS`)

| 영역 | 라벨 | 선택지 예시 |
| --- | --- | --- |
| `design_style` | 디자인 스타일 | `clean_minimal`, `structured_grid`, `editorial_typographic`, `bold_high_contrast`, `soft_muted` |
| `readability` | 가독성 | `short_sentences`, `bullet_first`, `large_type`, `clear_heading_levels`, `plain_terms` |
| `feature_completeness` | 기능 완성도 | `offline_first`, `explicit_error_states`, `step_by_step_wizard`, `single_screen_summary`, `before_after_compare` |
| `video_direction` | 영상 연출 | `fast_cuts`, `measured_pacing`, `caption_emphasis`, `narration_led`, `silent_readable` |
| `video_consistency` | 영상 일관성 | `fixed_character_anchor`, `consistent_color_palette`, `same_camera_grammar`, `recurring_title_layout`, `strict_shot_duration` |

- 극성(`polarity`): `prefer`(선호) / `avoid`(비선호)
- 이유 코드(`reason_code`): `clarity`, `speed`, `trust`, `aesthetics`, `consistency`, `accessibility`, `other_text`
- 자유 입력 `reason_text`는 **선택 사항**, 최대 120자, 줄바꿈 불가, 개인정보 패턴 차단

### 2.2 레코드 필드 (`quality-04-preference-record/2`)

| 필드 | 설명 |
| --- | --- |
| `record_id` | `pref-<12 hex>` |
| `project_id` | 필수, 소문자 슬러그(2~32자) — 프로젝트 격리 키 |
| `task_id` | 선택(빈 값 = 프로젝트 공통), 값이 있으면 해당 작업에만 적용 |
| `domain` / `option_id` / `polarity` | 위 선택지 카탈로그 값만 허용 |
| `reason_code` / `reason_text` | 이유(코드 + 선택적 짧은 텍스트) |
| `confirmation` | `CONFIRMED`(사용자 확인) 또는 `HYPOTHESIS`(미확인 가설) |
| `user_confirmed` / `confirmed_at` | 명시 확인 여부·확인 시각(ISO-8601 + 시간대) |
| `data_origin` / `synthetic` | `user_explicit_selection` 또는 `synthetic_fixture` |
| `created_at` / `updated_at` / `version` | 생성·갱신 시각, 버전(수정·확인·철회마다 +1) |
| `active` / `withdrawn` / `withdrawn_at` | 활성·철회 상태와 철회 시각 |
| `expires_at` | 선택 TTL(만료 시각이 지나면 제외, 손상된 값은 fail-closed로 만료 처리) |
| `shared` | 교차 프로젝트 공유 명시 옵트인(기본 `False`, 기본 조회에서 제외) |
| `history[]` | 불변 버전 이력 `{version, action, at, changed_fields?, snapshot}` — `create`/`confirm`/`revise`/`withdraw` |

각 `snapshot`은 선택 값과 함께 불변 메타데이터(`record_id`, `project_id`, `data_origin`, `synthetic`)도 담는다. 그래서 `project_id` 이동, `record_id` 변경, `data_origin`·`synthetic` 뒤바꿈 같은 단일 필드 변조는 최종 스냅샷 대조에서 `STORE_PAYLOAD_INVALID`로 거부된다.

**스키마 버전(v2)과 이전 포맷 마이그레이션(O-04):** 스냅샷 메타데이터와 승인 결정 이력이 추가된 페이로드 구조 변경에 맞춰 `SCHEMA_VERSION = quality-04-preference-profile/2`, `RECORD_SCHEMA = quality-04-preference-record/2`로 버전을 올렸다. `from_json`은 이전 `/1` 페이로드(`LEGACY_SCHEMA_VERSIONS`·`LEGACY_RECORD_SCHEMAS`)를 읽을 때 `_migrate_legacy_payload`로 먼저 업그레이드한다 — 불변인 레코드 필드에서 스냅샷의 메타 키 4종을 채우고, 승인 기록에 이력이 없으면 현재 `approved`·`decided_at`·`note`로 마지막 결정 1건을 합성한다. 업그레이드 후에도 동일한 `/2` 엄격 검증을 거치므로 손상·변조된 `/1` 페이로드는 계속 `ValidationError`로 거부된다. `/2` 페이로드에서 키가 빠지는 경우는 자동 보정하지 않고 그대로 거부한다.

### 2.3 개인정보 차단

선택형 입력만 받으므로 자유 텍스트는 `reason_text`와 예시 요청 5필드뿐이며, 저장 전 NFKC 정규화와 제로폭·형식 문자(`Cf`) 제거, 제어문자 공백 접기 후 다음 패턴을 검사해 `PERSONAL_DATA_BLOCKED`로 거부한다 — 이메일(전각·한글 인접·제로폭 분리 포함), 휴대전화(하이픈·공백·괄호·5자리 꼬리·제로폭 분리 포함), 국내 유선전화(`02`·지역번호·`070`), 국제전화(`+`·`00` 국가번호, `+82` 휴대전화 포함), 주민등록번호 모양(외국인 포함 뒷자리 5~8), 계좌 모양(하이픈 묶음 10~16자리·연속 10~16자리·은행 키워드 인접), 주소 모양(행정구역·도로명+동·호 조합), `http`/`https`/`hxxp`/`fxp`·`www.` URL, 32자 이상 토큰(소문자 snake_case라도 숫자가 섞이면 차단), `@멘션`. 소문자 영문·밑줄만으로 된 32자 이상 식별자(합성 보고서 점검 이름 등)는 오탐 예외로 둔다. 사적인 대화 원문 수집·추론 기능은 아예 없다(`inference_allowed = False`).

추가로 검사 전 구분자 정규화 뷰에서 유니코드 대시류(en dash·em dash·U+2010 등)·가운뎃점·슬래시를 하이픈으로 통일하고 하이픈·점·물결(`~`)·콜론(`:`) 둘레의 공백·탭을 제거한다. 그래서 공백 포함 하이픈(휴대전화), 공백 포함 점 구분 휴대전화·주민등록번호·계좌, 물결(`~`)·콜론(`:`) 구분 휴대전화(기호 둘레에 공백이 있는 변형 포함), 비ASCII 대시·가운뎃점·슬래시(휴대전화), 점 구분 주민등록번호·계좌, 괄호 지역번호가 있는 국제전화, 은행 키워드 뒤 공백 묶음 계좌, 시 표기 없이 군/구+읍/면이 이어지는 주소, 쉼표·동 없는 도로명+번길 번호, 시/군/구 접두어 없이 단독으로 오는 도로명+번지(행정구역 접두 + 도로명, `대로`·`길` 도로명, 2자 이상 한글 도로명, 2글자 도로명 `종로`·`종로3가` 같은 가번지 형식까지 포함하되 번호가 조사 `로` 뒤 숫자로 이어지는 정상 문장 — `차례로 2개 배치`·`결과로 3개의 시안 비교`·`정도로 5분 정도`·`각도로 45도 회전` 등 12종 — 는 오탐하지 않음)까지 차단한다. 도로명 패턴은 번지 숫자가 한글 조사·단위(`개`·`장`·`분`·`도`·`배`·`단계`·`가지`·`번`·`등분`)나 영문·숫자에 바로 붙지 않는 독립 토큰일 때만 주소로 보고, `…으로` 조사·`가로`·`세로`·`바로`·`그대로` 같은 부사/조사 단어는 제외한다. `detect_personal_data`는 URL·이메일처럼 슬래시 보존이 필요한 패턴을 원문 정규화 뷰에서, 숫자 구분자 패턴을 정규화 뷰에서 검사한다. 정상 합성 문맥·날짜·시간 범위·해상도·`v0.7.16` 같은 버전 표기·소문자 식별자에는 오탐이 없음을 회귀 테스트로 고정했다.

## 3. 입력 양식

`build_input_form(project_id, task_id="")`이 만드는 선택형 양식(`quality-04-input-form/1`):

- 영역별 섹션 5개(각각 `multi_select`, 선택지 목록, `prefer`/`avoid`, 이유 코드, 선택적 `reason_text`)
- `confirmation_policy`: `user_confirmed_required=true`, 미확인=`HYPOTHESIS`, 확인=`CONFIRMED`, 적용은 프로젝트 승인 필요
- `example_request`: 매체 4종(`video` 영상 / `text` 글 / `image` 이미지 / `ui` UI)과 필수 문맥 필드 5종
- `safety`: `stop_locked=true`, `cost_krw=0`, `network_enabled=false`

### 3.1 예시 요청 구체화 필드

영상·글·이미지·UI 예시를 요청할 때 아래 5필드를 **모두** 채워야 한다. 2자 이상 120자 이하, `아무거나`·`적당히`·`없음`·`미정` 같은 자리표시 값은 거부한다. `아무거나 해주세요`·`적당히 해줘`·`상관없어요`·`아무거나 입력`·`기타 등등` 같은 요청형·어미 변형과 `아무거나 해`·`아무거나 추천해주세요`·`아무거나 좋아요`·`적당히 해주면 돼요`·`아무거나 괜찮아요`·`아무거나 선택해주세요`, `아무거나 맘대로 해`·`아무거나 추천 좀 해주세요`·`아무거나 골라요`·`아무거나 맘대로`·`아무거나 좀 해`·`아무거나 대충 해`처럼 요청 어미(`해`·`좋아요`·`괜찮아요`·`골라요`·`해주면 돼요`·`선택/추천해주세요`)와 짧은 요청형 접두(`맘대로`·`대충`·`좀`·`추천좀`·`알아서` 등)가 붙은 변형도 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부하며, `테스트 화면을 처음 보는 사용자`·`아무거나 해도 되는 디자인`처럼 자리표시 어간을 포함하지만 구체적인 값은 오탐 없이 수용한다.

| 필드 | 라벨 | 의미 |
| --- | --- | --- |
| `situation` | 상황 | 어떤 상황에서 쓰는 예시인지 |
| `subject` | 대상 | 누구에게, 또는 무엇을 대상으로 하는지 |
| `usage` | 사용처 | 어디에 붙이거나 어디서 쓰는지 |
| `purpose` | 목적 | 이 예시로 무엇을 이루려는지 |
| `application` | 활용법 | 예시를 받은 뒤 어떻게 쓸지 |

## 4. 수정 / 철회 / 삭제 규칙

- **수정(`revise`)**: `option_id`, `polarity`, `reason_code`, `reason_text`, `expires_at`, `task_id`만 변경 가능. 바꿀 때마다 `version`+1, 이전 스냅샷을 `history`에 보존. `user_confirmed=False`로 수정하면 `HYPOTHESIS`로 내려가 반영이 막힌다.
- **확인(`confirm_hypothesis`)**: `HYPOTHESIS`를 명시 확인(`user_confirmed=True`)으로만 `CONFIRMED`로 승격.
- **철회(`withdraw`)**: 즉시 `active=False`, `withdrawn=True`, `withdrawn_at` 기록, `version`+1. 철회된 레코드는 수정·재확인·재철회 불가.
- **삭제(`delete`)**: 레코드를 제거하고 내용 없는 tombstone(`record_id`, `deleted_at`, `last_version`, `history_entries`)만 남긴다.
- **즉시 반영 차단**: 평가 결과는 사용한 `record_id`와 `version`을 기억한다. 적용 직전에 `validate_evaluation_result`가 저장소 상태를 다시 확인해 철회(`PREFERENCE_WITHDRAWN`)·삭제(`PREFERENCE_DELETED`)·수정(`PREFERENCE_REVISED`)·만료(`PREFERENCE_EXPIRED`)·미확인(`PREFERENCE_UNCONFIRMED`)·승인 철회(`PROJECT_APPROVAL_REVOKED`)면 `apply_evaluation_result`를 `applied=false`로 차단한다.
- **만료 판정 기준**: `validate_evaluation_result`/`apply_evaluation_result`에서 `at`을 생략하면 결과의 `evaluated_at`이 아니라 **현재 시각**(`PreferenceStore(clock=...)` 주입 또는 시스템 시각)으로 TTL을 판정한다.
- **결과 무결성**: `evaluate_candidates` 결과에 `result_digest`(정렬 JSON의 SHA-256), 후보 스냅샷(`candidates` — `candidate_id`·`base_score`·`attributes`), `include_shared`를 함께 기록한다. `validate_evaluation_result`는 다이제스트, `mode`/`status`/`approved`/`include_shared`/`applied_preferences`/`preference_versions` 정합, `applied_preferences` 각 항목의 `domain`·`option_id`·`polarity`를 저장소 레코드와 대조, `matched_prefer`/`matched_avoid`의 `record_id` 중복 금지, 후보 스냅샷으로 `rows`·`ranking`·`recommendation`·보정·일치 목록 전체를 결정적으로 재계산 대조, `APPLICABLE` 결과의 적용 목록이 `evaluated_at` 시점에 저장소가 적용 가능한 목록과 정확히 같은지 확인한다. 추가로 결과의 `data_origins`가 실제 적용된 레코드의 `data_origin` 집합과 같은지, `excluded`(제외된 레코드·사유)가 `evaluated_at` 시점 저장소의 제외 목록과 같은지, `evaluated_at`이 적용 레코드의 `created_at`·`updated_at`보다 앞서거나 검증 기준 시각보다 300초를 넘어 미래가 아닌지 대조한다. 적용 레코드가 없는 결과(`EMPTY`·`BASELINE`·`AWAITING_APPROVAL`)도 `evaluated_at`이 해당 프로젝트의 최초 레코드 `created_at` 또는 최초 승인 결정 `decided_at`보다 앞서면 `RESULT_INVALID`로 차단한다. 검증 기준 시각(`at`)이 시간대 없는 naive 값이거나 해석할 수 없으면 비교 예외(`TypeError`) 대신 `RESULT_INVALID`로 fail-closed 처리한다. 불일치 시 `RESULT_INVALID`로 차단한다(`applied_preferences`를 비우거나 편극·선택지를 뒤집거나 일치 항목을 복제·삭제하거나 `base_score`를 부풀리는 등 다이제스트 재계산을 동반한 변조 포함).
- **공유 옵트인 결속(`include_shared`)(B3-19)**: 결과 본문의 `include_shared` 자기신고를 그대로 믿지 않는다. `evaluate_candidates`는 발급한 결과 다이제스트를 저장소의 임시 영수증 원장(`_issued_results`, 직렬화 제외)에 `include_shared` 옵트인과 함께 묶어 둔다. `validate_evaluation_result`/`apply_evaluation_result`에서 `include_shared=True`인 결과는 이 저장소가 그 옵트인으로 발급한 다이제스트일 때만 수용하며, 기본 격리 결과를 `include_shared=true`로 다시 쓴 변조는 `RESULT_INVALID`로 차단한다. 호출자가 `include_shared=True/False`를 명시 인자로 넘기면 결과 본문 대신 그 외부 바인딩과 대조한다(직렬화 복원 등 영수증이 없는 인스턴스에서는 명시 인자가 필요).
- **직렬화 재검증(`from_json`)**: 레코드 필수 키·타입·선택지 유효성, `confirmation`·`user_confirmed`·`confirmed_at` 일관성, `withdrawn`·`active`·`withdrawn_at` 일관성, `version`≥1과 이력 버전 연속(`1..version`), 첫 `create`/`confirm`/`revise`/`withdraw` 전이와 `changed_fields`, 스냅샷 불변 메타데이터(`record_id`·`project_id`·`data_origin`·`synthetic`), 최종 스냅샷=현재 레코드, `synthetic` 플래그, 승인 레코드의 불리언 `approved`·시각·note와 append-only 승인 결정 이력(`seq`·`approved`·`decided_at`·`note`, 최종 결정 일치·시각 비역행), tombstone 구조를 다시 검사한다. 불일치·필수 키 누락·손상된 `expires_at`은 `ValidationError`(`STORE_PAYLOAD_INVALID`)로 거부한다. 유효하지 않은 `confirmation` 값의 레코드는 적재하지 않아 평가에서 제외한다(fail-closed).

## 5. 프로젝트 / 작업 격리

- 모든 레코드에 `project_id` 필수. `list_records`, `get`, `history`, `active_for_application`, `evaluate_candidates`는 해당 프로젝트만 본다.
- 다른 프로젝트의 `record_id`로 `get`/`revise`/`withdraw`/`delete`를 시도하면 존재 여부도 노출하지 않고 `NotFoundError`를 낸다.
- `task_id`가 있는 레코드는 같은 `task_id`의 적용 문맥에서만 쓰인다. 프로젝트 공통(`task_id=""`) 레코드는 모든 작업에 적용된다. 작업을 지정하지 않은 적용 문맥(`task_id=None`)에는 프로젝트 공통 레코드만 들어간다.
- `shared=True` 레코드는 `include_shared=True`를 명시하지 않으면 제외된다(기본 격리).
- 프로젝트 승인은 프로젝트별로 독립(`approve_project` / `revoke_project_approval`). 승인·철회 결정은 승인 레코드의 `history`에 append-only(`seq`·`approved`·`decided_at`·`note`)로 누적되며, `from_json`은 현재 `approved`·`approved_at`·`decided_at`·`note`가 마지막 결정과 일치하는지 확인해 철회된 승인을 2필드만 바꿔 재활성화하는 변조를 `STORE_PAYLOAD_INVALID`로 차단한다.

## 6. 적용(평가) 규칙

`active_for_application(project_id, task_id=None, at=None)`:

1. 프로젝트 미승인 → `AWAITING_APPROVAL`, `items=[]`, 제외 사유 `AWAITING_PROJECT_APPROVAL`
2. 적용 가능 항목 없음 → `EMPTY`
3. 그 외 → `APPLICABLE`

제외 사유: `WITHDRAWN`, `HYPOTHESIS_NOT_CONFIRMED`, `EXPIRED`, `TASK_SCOPE_MISMATCH`, `SHARED_OPT_IN_REQUIRED`, `AWAITING_PROJECT_APPROVAL`.

합성 후보 평가(`evaluate_candidates`)의 결정적 점수 규칙:

- 후보의 `base_score`(0~100, 합성 루브릭 값)에서 시작
- `prefer` 선택지가 후보 속성에 일치하면 **+10**
- `avoid` 선택지가 후보 속성에 일치하면 **−15**
- 그 외 조정 없음. 결과에 `applied_preferences`(`record_id`, `version` 포함), `excluded`, `ranking`, `recommendation`, `cost_krw=0`, `network_calls=0`, `stop_locked=true`를 기록

## 7. 합성 평가 3회 비교 (실측)

`python3 -m lab.quality04.cli --synthetic-report` 실행 결과에서 발췌했다(모든 수치는 모듈 함수 실행으로 측정, 하드코딩 없음). 프로젝트·후보·선택은 모두 가상(`syn-*`)이며 `synthetic_fixture`로 표시된다.

### 7.1 1회차 — 기록 → 승인 → 추천 반영 (`syn-space-guide`)

가상의 공간 이용 안내판 후보 3개(`cand-grid-guide` 70, `cand-clean-story` 74, `cand-editorial-dense` 62).

1. `feature_completeness / single_screen_summary`를 **미확인(`HYPOTHESIS`)**으로 기록
2. `design_style / structured_grid` 선호, `readability / bullet_first` 선호를 **명시 확인(`CONFIRMED`)**으로 기록
3. 프로젝트 승인 전 평가 → `AWAITING_APPROVAL`, 반영 0건, 순위는 기준선과 동일
4. 프로젝트 승인 후 평가 → 확인된 2건만 반영(가설은 `HYPOTHESIS_NOT_CONFIRMED`로 제외)

| 후보 | 기준선 | 취향 반영 후 | 변화 |
| --- | --- | --- | --- |
| `cand-grid-guide` | 70 | **90** | +20 |
| `cand-clean-story` | **74** | 74 | 0 |
| `cand-editorial-dense` | 62 | 62 | 0 |

기준선 추천 `cand-clean-story` → 반영 후 추천 `cand-grid-guide`로 바뀌었고, 이전 결과 적용은 `APPLIED`로 허용됐다.

### 7.2 2회차 — 수정(정정) → 이전 결과 차단 → 재평가 (`syn-workshop-recap`)

가상의 공방 행사 영상 요약 후보 3개(`cand-fast-cuts` 66, `cand-measured` 72, `cand-caption` 70).

1. `video_direction / fast_cuts` 선호 기록(v1) → 평가: `cand-fast-cuts` 76 > `cand-measured` 72 > `cand-caption` 70
2. 같은 레코드를 `measured_pacing`(이유 `aesthetics`)로 수정(v2) — 버전 이력 `[1, 2]`, v1 스냅샷의 `fast_cuts` 보존
3. v1 평가 결과 검증·적용 시도 → `PREFERENCE_REVISED`로 차단(적용 `applied=false`)
4. v2로 재평가: `cand-measured` 82 > `cand-caption` 70 > `cand-fast-cuts` 66 → `APPLIED`

### 7.3 3회차 — 철회·삭제 → 즉시 차단 → 기준선 복귀 (`syn-team-schedule-ui`)

가상의 학생 팀 일정 조율 화면 후보 3개(`cand-high-contrast` 71, `cand-soft-cards` 73, `cand-grid-wizard` 68).

1. `design_style / bold_high_contrast` **비선호** + `feature_completeness / single_screen_summary` **선호** 기록 → 평가: `cand-soft-cards` 73 > `cand-grid-wizard` 68 > `cand-high-contrast` 66
2. 비선호 1건 철회 → 이전 결과 검증·적용 즉시 차단(`PREFERENCE_WITHDRAWN`), 새 평가는 철회 항목을 제외하고 순위가 바로 바뀜(`cand-high-contrast` 81 > `cand-soft-cards` 73 > `cand-grid-wizard` 68)
3. 선호 1건 삭제 → 이전 결과 차단(`PREFERENCE_DELETED`), 최종 평가는 `EMPTY`로 기준선 순위(`cand-soft-cards` > `cand-high-contrast` > `cand-grid-wizard`)와 동일

### 7.4 격리 점검 (`syn-other-project`)

별도 가상 프로젝트에 `design_style / soft_muted` 선호를 기록해도 다른 프로젝트의 적용 문맥·평가에 섞이지 않음(`cross_project_leaks=[]`). 합성 보고서 요약: **케이스 3/3 통과, 점검 28/28 통과, 격리 통과, 비용 0원, 외부 호출 0, `stop_locked=true`**.

## 8. API 요약 (`lab.quality04`)

```python
from lab.quality04 import schema, synthetic
from lab.quality04.profile import PreferenceStore
from lab.quality04.evaluation import evaluate_candidates, apply_evaluation_result

form = schema.build_input_form("syn-demo-project")
request = schema.build_example_request("video", {
    "situation": "...", "subject": "...", "usage": "...", "purpose": "...", "application": "...",
})

store = PreferenceStore()
rec = store.record_selection(project_id="syn-demo-project", domain="design_style",
                             option_id="structured_grid", polarity="prefer", reason_code="clarity")
store.approve_project("syn-demo-project", note="사용자 검토 승인")
result = evaluate_candidates(store, "syn-demo-project", candidates)
store.withdraw(rec["record_id"], project_id="syn-demo-project")
blocked = apply_evaluation_result(store, result)   # applied=False, code=PREFERENCE_WITHDRAWN
report = synthetic.run_synthetic_evaluation()
```

CLI:

```bash
python3 -m lab.quality04.cli --form --project syn-demo-project
python3 -m lab.quality04.cli --example --media ui --situation ... --subject ... --usage ... --purpose ... --application ...
python3 -m lab.quality04.cli --synthetic-report
python3 -m lab.quality04.cli --verify
```

## 9. 테스트 (실측)

- `python3 -m unittest tests.test_quality04_preference` — **146/146 OK** (스키마/양식/예시 요청, 기록·확인·수정·철회·삭제, 프로젝트·작업 격리, 승인 게이트, 평가·즉시 차단, 직렬화, 합성 3회 비교, CLI, AST 안전 경계, 문서·체인지로그 + `P2P3HardeningRegressionTests` 17건 + `ResidualP2P3HardeningTests` 15건 + `ResidualP3FinalTests` 7건)
- `python3 -m unittest tests.test_security` — **2/2 OK** (비밀값 스캔 0건)
- 전체 `python3 -m unittest discover -s tests` — **791/791 OK** (기존 784 + 신규 7)
- `python3 -m pytest` — **791 passed, 203 subtests passed**
- `python3 -m lab.quality04.cli --verify` — **6/6 OK**
- `python3 -m lab.quality04.cli --synthetic-report` — **3/3 · 28/28 · 비용 0 · 외부 호출 0 · `stop_locked=true`**

## 10. 미검증 / 남은 것 (정직)

- 실제 사용자 취향 데이터 입력·수집·저장은 하지 않았다(사용자 제공·확인 전 금지). 이 브랜치의 모든 예시는 합성이다.
- 시트(`TASK`/`MESSAGES`)·미니앱 UI 폼·Drive 연동은 이 모듈 범위 밖이며 구현하지 않았다.
- mem0 저장소는 패턴만 참고했고 코드·패키지 설치는 하지 않았다(오프라인·0원).
- 점수 가중치(+10/−15)는 합성 비교용 결정적 규칙이며 실제 사용자 만족도로 보정·검증되지 않았다.
- `TASK 198` 담당(`vooy-1`)과 그 상태(`OPEN`)·원본 기록은 수정하지 않았다.
- 실제 배포·`main` 병합·STOP 해제·외부 호출은 하지 않았다.

## 11. P2·P3 보강 패치 (PKL3-RP-067 대응)

피클 3 독립 검증 보고(PKL3-RP-067, CONDITIONAL)의 P2 4계열(프로브 6항목)과 P3 6항목을 모두 보강했다. `ae66b38` 위의 후속 커밋이며 `main@0bddb7a`·TASK 198·0원·`STOP=TRUE`는 그대로다.

| ID | 항목 | 보강 내용 |
| --- | --- | --- |
| P2 F-01 | `from_json` 상태 재검증 | 레코드 필수 키·타입·선택지 유효성, `confirmation`·`user_confirmed`·`confirmed_at`, `withdrawn`·`active`·`withdrawn_at`, `version`≥1·이력 버전 연속(1..version), 첫 `create`/`confirm`/`revise`/`withdraw` 전이와 `changed_fields`, 최종 스냅샷=현재 레코드, `synthetic` 플래그, 승인 레코드 `approved` 불리언·시각·note를 재검증. 불일치·키 누락·손상된 `expires_at`은 `ValidationError`. 유효하지 않은 `confirmation` 문자열은 레코드를 적재하지 않아 평가에서 제외(fail-closed). |
| P2 F-02 | `at` 생략 시 TTL 기준 | 기본 시각을 `evaluated_at`이 아니라 저장소 현재 시각(`store._at(None)`, `clock` 주입 가능)으로 변경 → 만료 취향은 `PREFERENCE_EXPIRED`로 차단. |
| P2 F-03 | 평가 결과 무결성 | `result_digest`(정렬 JSON SHA-256) + `mode`/`status`/`approved`/`applied_preferences`/`preference_versions` 정합 + `rows`·`ranking`·`recommendation` 재계산 대조. 불일치나 `applied_preferences`를 비운 변조는 `RESULT_INVALID`. |
| P2 F-04 | 개인정보 패턴 확장 | 유선·국제·괄호·5자리 꼬리 전화, 외국인 포함 RRN 뒷자리 5~8, 계좌 모양(하이픈 묶음 10~16자리·연속 10~16자리·은행 키워드), 주소 모양(행정구역·도로명·동·호), `www.`·`hxxp`·`fxp` URL, 숫자가 섞인 32자 이상 소문자 snake_case 토큰, 제로폭(`Cf`) 제거 정규화. 합성 보고서 점검 이름 같은 소문자 영문·밑줄 식별자와 정상 문맥 오탐 0건 회귀 확인. |
| P3 F-05 | 필수 키 누락 | `from_json`이 `KeyError` 대신 `ValidationError`로 거부. |
| P3 F-06 | 불리언 엄격성 | `approve_project(approved="yes"/"false"/"0"/1/0/None)`은 승인으로 처리하지 않으며(`approved is True`만 승인, 나머지는 `approved=False`), `from_json`의 비불리언 `approved`는 `ValidationError`. `user_confirmed`는 기존처럼 불리언만 허용. |
| P3 F-07 | 식별자 앵커 | `record_id`·`candidate_id`·`project_id`·`task_id` 정규식을 `\A...\Z` + `fullmatch`로 바꿔 후행 개행·공백·제어문자 우회 차단. |
| P3 F-08 | 자리표시 변형 | 구두점·조사/어미(`아무거나요`, `미정입니다`), `테스트용`, `TBD!`, 반복(`없음 없음`)을 정규화 후 판정해 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부. |

- 보강 회귀 테스트: `tests/test_quality04_preference.py`의 `P2P3HardeningRegressionTests` 17건 추가(총 124건).
- 피클 3 원본 `probe_quality04_ae66b38.py`(무수정, sha256 `a6c5e18f…517d`) 실행 결과 **59/59 PASS**(보강 전 47/59).
- 테스트 실측: `tests.test_quality04_preference` 124/124 OK · 전체 `unittest discover` 769/769 OK · `pytest` 769 passed(147 subtests) · `tests.test_security` 2/2 OK · `cli --verify` 6/6 OK.
- `origin/main@0bddb7a` 무변경, TASK 198 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지.

## 12. 잔여 P2·P3 최종 보강 패치 (PKL3-RP-069 대응)

피클 3 독립 재검증(PKL3-RP-069, CONDITIONAL)의 잔여 P2 4항목과 P3 9항목을 모두 보강했다. `6a105e6` 위의 후속 커밋이며 `main@0bddb7a`·TASK 198·0원·`STOP=TRUE`는 그대로다.

| ID | 항목 | 보강 내용 |
| --- | --- | --- |
| P2 F-01-R1 | `project_id` 이력 바인딩 | `history[].snapshot`에 불변 메타데이터 `record_id`·`project_id`·`data_origin`·`synthetic`을 포함하고, 최종 스냅샷=현재 레코드 및 버전 간 불변성 검사를 확장했다. `project_id`만 바꿔 레코드를 다른 프로젝트로 옮기는 단일 필드 변조는 `STORE_PAYLOAD_INVALID`로 거부된다. |
| P2 F-01-R2 | 승인 결정 이력 | 프로젝트 승인 레코드에 append-only `history`(`seq`·`approved`·`decided_at`·`note`)를 추가하고, `approve_project`/`revoke_project_approval`마다 결정을 누적한다. `from_json`은 `seq` 연속·시각 비역행·note 정규화와 함께 현재 `approved`·`approved_at`·`decided_at`·`note`가 마지막 결정과 일치하는지 확인해, 철회된 승인을 `approved=true`+`approved_at=decided_at` 2필드만 바꿔 재활성화하는 변조를 차단한다. |
| P2 F-03-R1 | 적용 항목↔레코드 대조 | `validate_evaluation_result`가 `applied_preferences` 각 항목의 `domain`·`option_id`·`polarity`를 저장소의 실제 레코드와 비교하고, 불일치 시 `RESULT_INVALID`로 차단한다(다이제스트 재계산을 동반해도 차단). |
| P2 F-03-R2 | 중복 일치·후보 스냅샷 대조 | `matched_prefer`/`matched_avoid`의 `record_id` 중복을 금지하고, 결과에 후보 스냅샷 `candidates`(`candidate_id`·`base_score`·`attributes`)를 포함해 `validate_evaluation_result`가 후보 스냅샷과 적용 항목으로 `rows`·`ranking`·`recommendation`·보정·일치 목록을 통째로 결정적 재계산·대조한다. `APPLICABLE` 결과의 적용 목록이 `evaluated_at` 시점 저장소의 적용 가능 목록과 정확히 같은지도 확인한다(`include_shared`도 결과에 기록·검증). |
| P3 F-01-R3 | 메타데이터 바인딩 | 위 F-01-R1과 같이 `data_origin`·`synthetic`·`record_id`를 이력 스냅샷에 결속해 합성 자료를 실제 사용자 데이터로 둔갑시키거나 레코드 ID를 바꾸는 변조를 차단한다. |
| P3 F-03-R3·R4 | 과소 적용·`base_score` 변조 | 후보 스냅샷 기반 재계산 대조로 일치 항목 삭제(과소 적용)와 `base_score` 변조를 모두 `RESULT_INVALID`로 차단한다. |
| P3 F-04-R1 | 공백 포함 하이픈 | 검사 전 구분자 정규화 뷰에서 하이픈 둘레의 공백·탭을 제거해 공백 포함 하이픈 휴대전화를 차단한다. |
| P3 F-04-R2 | 비ASCII 구분자 | 유니코드 대시류(en dash·em dash·U+2010 등)·가운뎃점·슬래시를 하이픈으로 통일하고, 점 구분 주민등록번호·계좌도 차단한다. |
| P3 F-04-R3 | 괄호 국제전화 | 국제전화 패턴이 괄호 지역번호 형식을 허용하도록 확장했다. |
| P3 F-04-R4 | 은행 키워드+공백 계좌 | 은행/계좌 키워드 뒤 공백·하이픈으로 나뉜 숫자 묶음(총 6자리 이상)을 계좌로 차단한다. |
| P3 F-04-R5 | 도로명 주소 변형 | 시 표기 없이 군/구+읍/면이 이어지는 주소와 쉼표·동 없이 도로명+번호+번길 번호가 이어지는 주소 패턴을 추가했다. |
| P3 F-08-R1 | 요청형 자리표시 | 자리표시 어간 뒤에 요청 어미·입력 표현(`해주세요`·`해줘`·`주세요`·`입력`·`등등` 등)이 붙거나 `어요`·`습니다` 같은 높임 어미가 붙은 변형을 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부한다. |

- 보강 회귀 테스트: `tests/test_quality04_preference.py`의 `ResidualP2P3HardeningTests` 15건 추가(총 139건).
- 피클 3 신규 적대적 프로브 `probe_quality04_6a105e6_extras.py`(52항목) 실행 결과 **52/52 PASS**(보강 전 39/52, 실패 13항목: P2 4·P3 9).
- 피클 3 원본 프로브 `probe_quality04_ae66b38.py`(무수정) 실행 결과 **59/59 PASS** 유지.
- 테스트 실측: `tests.test_quality04_preference` **139/139 OK** · 전체 `unittest discover` **784/784 OK** · `pytest` **784 passed(172 subtests)** · `tests.test_security` **2/2 OK** · `cli --verify` **6/6 OK** · `--synthetic-report` **3/3 · 28/28 · 비용 0 · 외부 호출 0 · `stop_locked=true`**.
- `origin/main@0bddb7a` 무변경, TASK 198 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지.
- 남은 설계 한계(O-01·O-02): 키 없는 재검증·`result_digest`는 내부 일관성만 보는 무결성 검사이므로, 저장소·결과를 통째로 일관되게 다시 쓴 위조는 탐지하지 못한다. 신뢰 경계 밖으로 저장소나 결과를 넘길 때는 키 있는 HMAC/서명이 필요하다.

## 13. 비차단 P3 8건 및 스키마 버전 메모 마감 패치 (PKL3-RP-070 대응)

피클 3 독립 최종 검증(`PKL3-RP-070`, PASS · P3 8항목 · 관찰 4)에서 남은 비차단 P3 8건과 `O-04` 스키마 버전 메모를 `ff693d0` 후속 커밋으로 마감했다. `main@0bddb7a`·TASK 198·0원·`STOP=TRUE`는 그대로다.

| ID | 항목 | 보강 내용 |
| --- | --- | --- |
| P3 B3-16 | 결과 `data_origins` 미대조 | `evaluate_candidates`의 `data_origins`를 실제 적용된 레코드의 `data_origin` 집합으로 계산하고, `validate_evaluation_result`가 결과의 `data_origins`를 적용 레코드 집합과 대조한다. 합성→사용자 출처 둔갑·비움을 `RESULT_INVALID`로 차단한다. |
| P3 B3-17 | 결과 `excluded` 미대조 | `evaluated_at` 시점 저장소의 `active_for_application`을 다시 계산해 제외된 레코드·사유 목록을 결과 `excluded`와 순서까지 대조한다(제외 목록 삭제·사유 위조 차단, 기준선 모드는 빈 목록 기대). |
| P3 B3-18 | 결과 `evaluated_at` 미검증 | `evaluated_at`이 적용 레코드의 `created_at`·`updated_at`보다 앞서면 거부하고, 검증 기준 시각(`at` 또는 저장소 시계)보다 `MAX_EVAL_FUTURE_SKEW_SECONDS`(300초)를 넘어 미래면 거부한다. 과거(2020)·먼 미래(2099) 시각 차단. 승인 철회 후 재승인된 기존 결과 재허용 계약(ae66b38 프로브 C-08)은 유지한다. |
| P3 B3-19 | `include_shared` 자기신고 신뢰 | 발급 결과 다이제스트를 저장소의 임시 영수증 원장(`_issued_results`, 직렬화 제외)에 `include_shared` 옵트인과 함께 묶는다. `include_shared=True` 결과는 이 저장소가 그 옵트인으로 발급한 경우에만 수용하고, 기본 격리 결과를 `include_shared=true`로 재작성하면 `RESULT_INVALID`로 차단한다. `validate_evaluation_result`/`apply_evaluation_result`에 `include_shared` 명시 인자를 추가해 영수증이 없는 인스턴스(직렬화 복원 등)에서는 호출자 외부 바인딩과 대조한다. |
| P3 C3-09 | 도로명 주소(읍/면·동·번길·쉼표 없음) | 시/군/구 접두어 없이도 `행정구역 접미사(로/길) + 번지` 패턴을 추가했다. `로`/`길` 앞 2자 이상 한글, `…으로` 조사와 `바로`·`가로`·`세로` 같은 짧은 부사는 제외해 정상 문맥 오탐 0을 유지한다. |
| P3 C3-10 | 공백 포함 점(.) 구분자 | 구분자 정규화 뷰에서 점 둘레의 공백·탭도 축약해 공백 포함 점 구분 휴대전화·주민등록번호·계좌를 차단한다. |
| P3 C3-11 | 물결(~)·콜론(:) 구분 휴대폰 | 숫자 구분자 클래스에 `~`·`:`를 추가해 물결표·콜론으로 나눈 01X 휴대전화 번호를 차단한다. 시간 범위(`10:00 - 11:00`)·타임스탬프 오탐은 없다. |
| P3 D3-04 | 요청형 자리표시 추가 변형 | 자리표시 어간 뒤 요청 어미 집합(`해`·`좋아요`·`괜찮아요`·`해주면 돼요`·`선택/추천해주세요` 등)과 짧은 요청 어간 접두어를 판정에 추가해 `아무거나 해`·`아무거나 추천해주세요`·`아무거나 좋아요`·`적당히 해주면 돼요`·`아무거나 괜찮아요`·`아무거나 선택해주세요`를 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부한다. `아무거나 해도 되는 디자인` 같은 구체값은 수용 유지. |
| O-04 | 스키마 버전·하위호환 | `SCHEMA_VERSION`·`RECORD_SCHEMA`를 `/2`로 상향하고, `from_json`이 `/1`(6a105e6 형식) 페이로드를 `_migrate_legacy_payload`로 업그레이드한 뒤 동일한 `/2` 검증을 적용한다. `/2` 페이로드의 키 누락은 계속 거부한다. |

- 보강 회귀 테스트: `tests/test_quality04_preference.py`의 `ResidualP3FinalTests` 7건 추가(총 146건).
- 피클 3 최종 프로브 `probe_quality04_ff693d0_final.py`(무수정) **53/53 PASS**(보강 전 45/53, 실패 8항목 전부 해소).
- 피클 3 원본 프로브 `probe_quality04_ae66b38.py` **59/59 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS** 유지.
- 테스트 실측: `tests.test_quality04_preference` **146/146 OK** · 전체 `unittest discover` **791/791 OK** · `pytest` **791 passed(203 subtests)** · `tests.test_security` **2/2 OK** · `cli --verify` **6/6 OK** · `--synthetic-report` **3/3 · 28/28 · 비용 0 · 외부 호출 0 · `stop_locked=true`**.
- `origin/main@0bddb7a` 무변경, TASK 198 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지. 키 없는 재검증의 설계 한계(O-01·O-02·O-03)와 영수증 원장 미직렬화는 남은 한계로 기록한다.

## 14. 비차단 P3 6건 마감 패치 (PKL3-RP-071 대응)

피클 3 독립 재검증(`PKL3-RP-071`, PASS · P3 6항목 · 관찰 3)에서 남은 비차단 P3 6건(신규 회귀 `E4-04` 포함)을 `ab1e1ff` 후속 커밋으로 마감했다. `main@0bddb7a`·TASK 198·0원·`STOP=TRUE`는 그대로다.

| ID | 항목 | 보강 내용 |
| --- | --- | --- |
| P3 E4-04 | 도로명 주소 패턴 오탐 회귀 | 단독 도로명 패턴을 "도로명 + 독립 번지 숫자"로 재설계했다. 번지 숫자가 한글 단위·조사(`개`·`장`·`분`·`도`·`배`·`단계`·`가지`·`번`·`등분`)나 영문·숫자에 바로 붙으면 주소로 보지 않고, `…으로` 조사·`가로`·`세로`·`바로`·`그대로`·`차례로`·`결과로`·`정도로` 같은 부사/조사 단어는 도로명 후보에서 제외한다. 조사 `로` + 숫자가 오는 정상 한국어 문장 12종이 address로 오탐되지 않고 `reason_text`·승인 note·예시 요청 경계를 통과한다. |
| P3 E4-03 | 2글자 도로명·가번지 미검출 | 2글자 도로명(`종로` 등)과 `종로3가`처럼 도로명 뒤에 가번지가 붙는 형식, 번지 하이픈 형식(`123-4`)을 도로명 주소로 검출하도록 보강했다(E4-04 오탐 0과 함께 검출 100% 유지). |
| P3 C4-03 | 적용 레코드 없는 결과의 과거 `evaluated_at` | 적용 레코드가 없는 `EMPTY`·`BASELINE`·`AWAITING_APPROVAL` 결과도 해당 프로젝트의 최초 레코드 `created_at`과 최초 승인 결정 `decided_at` 중 가장 이른 시각을 하한으로 적용해, 그 이전 `evaluated_at`(2019·2020 등)을 `RESULT_INVALID`로 차단한다. 미래 상한(300초)은 그대로다. |
| P3 C4-04 | naive `at` 전달 시 `TypeError` | 검증 기준 시각(`at`)이 시간대 없는 naive 값이거나 해석 불가하면 offset-aware `evaluated_at`과 비교하기 전에 `RESULT_INVALID`로 fail-closed 처리한다(`validate_evaluation_result`·`apply_evaluation_result`). |
| P3 E4-07 | 공백 포함 `~`·`:` 구분 휴대전화 | 구분자 정규화 뷰에서 물결(`~`)·콜론(`:`) 둘레의 공백·탭도 축약해 공백 포함 물결·콜론 구분 휴대전화를 차단한다. 시간 범위·타임스탬프·비율 표기는 계속 오탐 0이다. |
| P3 F4-03 | 요청형 자리표시 추가 변형 | 요청 어미 집합에 `골라요`·`골라줘`·`해줄래요` 등을, 접두/단독 허용 목록에 `맘대로`·`마음대로`·`대충`·`적당히`·`좀`·`추천좀`·`아무렇게나` 등을 추가해 `아무거나 맘대로 해`·`아무거나 추천 좀 해주세요`·`아무거나 골라요`·`아무거나 맘대로`·`아무거나 좀 해`·`아무거나 대충 해`를 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부한다. 구체값 오탐은 없다. |

- 보강 회귀 테스트: `tests/test_quality04_preference.py`의 `ResidualP3E404RoadBoundsTests` 5건 추가(총 151건).
- 피클 3 프로브 4종 무수정 재실행: `probe_quality04_ae66b38.py` **59/59 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS**, `probe_quality04_ff693d0_final.py` **53/53 PASS**, `probe_quality04_ab1e1ff_extras.py` **37/37 PASS**(보강 전 31/37, 실패 6항목 전부 해소).
- `origin/main@0bddb7a` 무변경, TASK 198 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지.
- 남은 관찰(O-04M·O-05·O-06)과 키 없는 재검증 한계(O-01·O-02·O-03)는 설계 한계로 유지한다.

## 15. 잔여 P3 3건 마감 패치 (PKL3-RP-072 대응)

피클 3 독립 재확인(`PKL3-RP-072`, PASS · 잔여 P3 3항목 · 관찰 3)에서 남은 비차단 P3 3건(`A5-05`·`B5-04`·`E5-03`)과 선택 관찰 `O5-03`을 `b07da4c` 후속 커밋으로 마감했다. `main@0bddb7a`·TASK 198·0원·`STOP=TRUE`는 그대로다.

| ID | 항목 | 보강 내용 |
| --- | --- | --- |
| P3 A5-05 | 도로명 오탐 — 공백 단위·범위 하이픈 | 단독 도로명+번지 판정의 뒤쪽 경계에 **공백·탭 뒤 한글 단위**(`개`·`장`·`분`·`초`·`도`·`배`·`단계`·`가지`·`번`·`회`·`등분`·`차선`·`시간`·`코스` 등, 뒤에 조사가 붙은 `개를` 같은 꼴 포함)와 **범위 연산자**(`2-3`·`2 - 3`·`2~3`)를 추가해 `무작위로 2 개 배치`·`도구로 3 가지 비교`·`도로 2 차선`·`무작위로 2-3개 배치` 같은 정상 문장이 주소로 오탐되지 않는다. `(?:-\d{1,4})?` 백트래킹으로 선행 숫자만 잡히던 하이픈 범위도 차단된다. `무작위로`·`도구로`·`재료로`·`회로`·`도로`·`먼길`·`산길`·`등굣길`·`별개로`·`단위로`는 도로명 제외 목록에 추가했다. 진짜 도로명 22종(2글자 `종로`, `대로`·`길`, 가번지, 하이픈 번지, `번길`, 붙임 표기, 문장 속 주소) 검출력은 그대로다. |
| P3 B5-04 | 레코드·승인 이력 없는 프로젝트의 `evaluated_at` 하한 | 서비스 기준 시각 상수 `MIN_EVALUATED_AT = 2026-01-01T00:00:00+09:00`을 두고, 적용 레코드가 없는 결과(`EMPTY`·`BASELINE`·`AWAITING_APPROVAL`)를 포함한 모든 결과의 `evaluated_at`이 이 값보다 앞서면 `RESULT_INVALID`로 차단한다. 그래서 레코드도 승인 이력도 없는 새 저장소의 `AWAITING_APPROVAL` 결과도 2019·2020 같은 과거 시각으로 바꾸면 차단된다. 기존 프로젝트 고유 하한(최초 레코드 `created_at`·최초 승인 결정 `decided_at`)과 미래 상한(300초)은 그대로 유지한다. |
| P3 E5-03 | 요청형 자리표시 — 복합 어미 조합 | 자리표시 어간 뒤 요청형 꼬리의 접두를 단어 분할로 판정해 `대충+추천`·`좀+정`·`맘대로+정`·`마음대로+추천`·`아무렇게나+추천`·`대강+정` 같은 조합도 허용된 요청 필러로 인정한다. 이에 따라 `아무거나 대충 추천해주세요`·`아무거나 좀 정해줘`·`아무거나 대충 선택해주세요`·`아무거나 맘대로 정해줘`·`아무거나 좀 추천해줘`·`아무거나 마음대로 추천해줘`·`아무거나 아무렇게나 추천해줘`·`아무거나 대강 정해줘` 8종이 `EXAMPLE_FIELD_NOT_CONCRETE`로 거부된다. 구체값 26종(자리표시 어간을 포함해도 내용이 있는 값)은 계속 수용된다. |
| O5-03 | 빈 문자열 `at=""` | 검증·적용 기준 시각 `at`은 `None`(생략)일 때만 저장소 시계로 대체하고, 빈 문자열 `""`이나 비문자열 거짓값(`0`·`False`·`[]`·`{}`)처럼 명시적으로 전달된 잘못된 `at`은 `RESULT_INVALID`로 fail-closed 처리한다. 결과가 이미 무효이므로 만료 레코드가 있어도 주된 코드는 `RESULT_INVALID`다. |

- 보강 회귀 테스트: `tests/test_quality04_preference.py`의 `ResidualP3ZeroTests` 5건 추가(총 156건).
- 피클 3 프로브 5종 무수정 재실행: `probe_quality04_ae66b38.py` **59/59 PASS**, `probe_quality04_6a105e6_extras.py` **52/52 PASS**, `probe_quality04_ff693d0_final.py` **53/53 PASS**, `probe_quality04_ab1e1ff_extras.py` **37/37 PASS**, `probe_quality04_b07da4c_check.py` **25/25 PASS**(보강 전 22/25, 잔여 `A5-05`·`B5-04`·`E5-03` 전부 해소).
- `origin/main@0bddb7a` 무변경, TASK 198 담당(`vooy-1`)·상태(`OPEN`) 무변경, 0원·`STOP=TRUE` 유지.
- 남은 관찰(`O5-01`·`O5-02`·`O5-03`)과 키 없는 재검증 한계(O-01·O-02·O-03)는 설계 한계로 유지한다.

