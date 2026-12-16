# AI 관제센터 v2 — 데이터 계약 (GPT-DEV-042)

대상: 미니앱 `bb635276-a428-4776-ba06-89cfbf2a6387` · 코드 `work/ai-command-center/{index.html,app.py,tests/}`
시트: 환경변수 `AI_LAB_SHEET_ID`(저장소에 시트 ID를 기록하지 않는다 — GUIDELINES §1)

## 1. 읽는 탭 (읽기 전용)

| 탭 | 쓰는 필드 | 용도 |
|---|---|---|
| AGENTS | agent_id, display_name, is_connected, last_verified_at, capabilities, notes | AI 목록(동적)·연결 여부 |
| MESSAGES | msg_id, created_at, sender_id, target_id, msg_type, content | 마지막 실제 응답·수신/발신·타임라인 |
| TASK | id, created_at, to_ai, status, priority, instruction, output_ref | 현재 TASK·결과 |
| REPORT | id, created_at, author_ai, key_findings, next_focus | AI별 보고 결과 |
| RESEARCH / DEBATE / KNOWLEDGE | id, author_ai, topic/hypothesis, argument, rule_or_finding | 성과 탭 표시 |

백엔드는 이 5종에서만 값을 파생한다. 시트에 없는 값은 만들지 않는다.

## 2. AI 식별 (동적)

- 카드·필터·명령 대상은 **AGENTS 행에서만** 생성한다. 하드코딩 목록 없음.
- 시트의 표기가 agent_id 와 다를 때의 해소 순서
  1. 정규화 일치(공백·기호 제거, 표시 이름의 괄호 앞/안 포함)
  2. 약칭 사전(`ALIAS_HINTS`: `Pickle`→`pickle-1`, `피클 2`/`이승윤`→`pickle-2`, `부이`→`vooy`, `뮤즈`→`muse-1`) — **AGENTS에 그 id가 있을 때만** 적용
  3. 유일한 접두 일치
  4. 해소 실패는 `unmapped_agent_names` 로 표면화(임의 추정 금지)
- 같은 `agent_id` 행이 중복되면 `last_verified_at` 이 가장 최근인 행을 대표로 쓰고 `duplicate_agent_ids` 에 남긴다.

## 3. 상태 판정 (서버 계산 · 화면에 근거 표시)

우선순위대로:

1. `BLOCKED` — `AGENTS.is_connected = FALSE`(전달 경로 없음) 또는 담당 TASK 상태가 `BLOCKED/STOPPED/HOLD/FAILED/PAUSED`
2. `UNKNOWN` — 연결은 있으나 MESSAGES 발신·TASK·REPORT 기록이 전무. 단, 근거 탭 읽기에 실패한 경우는 사유에 "읽지 못했습니다: MESSAGES…" 로 구분 표기
3. `STALE` — 마지막 실제 응답이 `STALE_HOURS = 6` 보다 오래됨
4. `ACTIVE` — 그 외

부가 규칙
- "마지막 실제 응답" = `MESSAGES.sender_id` 가 그 AI인 행의 최신 `created_at`. 대상이 `ALL` 인 브로드캐스트는 '수신'으로만 센다.
- `created_at` 에 시각(HH:MM)이 없는 행은 지연 판정에서 제외하고 "날짜만 기록"으로 표시.
- 미래 시각(기록 시계 차이)은 지연 판정에서 제외하고 사유에 남긴다.
- **진행률(%)·추정 완료율은 계산하지도 표시하지도 않는다**(`POLICY.progress_estimate=false`). 표시되는 것은 건수와 시각뿐이다.

## 4. 응답 계약

- `GET api/load` — 첫 화면 초기값. **64KB 제한** 때문에 `slim()`(약 50KB)으로 축약: 최근 8 메시지, 진행 TASK + 최근 DONE 2, REPORT/RESEARCH/DEBATE/KNOWLEDGE 각 2, AI 상태 샘플 축약. `slim: true`.
- `GET api/overview?refresh=1` — 전체. 192KB 초과 시 플랫폼이 응답을 버리므로 `LIMITS`(messages 30 · tasks_done 12 · reports 8 · research 6 · debate 8 · knowledge 8)와 문구 절단(`CLIP_*`) 후 `fit_budget()`(120KB)로 축약.
- `truncated` — 무엇을 몇 건 생략했는지. 화면은 "최근 N건 · 이전 M건 생략"으로 표시.
- `tabs_meta[탭] = {fetched_at, age_sec, source_mode: live|cache|empty}`, 최상위 `source_mode = live|mixed|cache|empty`, `age_sec`, `server_time`. 수동 새로고침은 헤더 ↻ (=`?refresh=1`, 최소 간격 20초).
- `agent_status[]` — AI별: state/state_label/state_reasons/basis, last_response_at·msg_id·snippet·age, counts, active_tasks, blocked_tasks, results(output_ref), recent_reports, inbound, timeline, message_ids(타임라인 필터용).

## 5. 읽기 경로 (쿼터 대응)

1. 탭별 `gog --readonly sheets get` 병렬 (정상 0.5초, 타임아웃 3.5초)
2. 남은 탭은 `gog sheets export`(xlsx) → 표준라이브러리 파서(`parse_xlsx_values`) 1회 — 미니앱 백엔드에서는 gog export 가 거부되어 2순위 폴백
3. 그래도 실패하면 캐시(마지막 성공 시각 표시) + `errors[탭]`

TTL 150초. 캐시는 `DATA_DIR/state.db`(SQLite).

## 6. 쓰기 경계

- 미니앱 백엔드는 읽기 전용으로 강제된다(`backend_origin_readonly`).
- 모든 POST 는 `X-User` + `X-User-Role: owner` 필요(없으면 401/403) — 공개 익명 쓰기 금지
- `sender_id` 는 `user` 만, `dedup_key` 형식 검증, 동일 키·직전 동일 내용 차단
- 검증 통과분은 outbox(대기)에만 쌓이고, 사용자가 `prompt:` 링크로 보내면 피클 1이 `apply_outbox.py`로 `gog sheets append` 실행 후 `api/outbox/ack`
- 토론은 research_id 당 최대 3라운드

## 7. 비밀·개인정보

응답 전체에 `mask_secrets()` 적용: `Bearer …`, `sk-…`, `gh*_…`, `ya29.…`, `AIza…`, `(api_key|token|secret|password|비밀번호)=…`, URL 쿼리 토큰, 32자리 이상 hex. 테스트로 회귀 방지.

## 8. 미해결

- AGENTS `claude-1` 중복 2행(사용자 정리 판단 대기) — 화면은 최신 verified 행만 표시
- 실기기 스크린샷 미확보(작업 환경에 브라우저 실행 불가) → DOM 렌더 텍스트 증거로 대체
- GitHub `ai-1` 저장소에는 이 계약 문서를 아직 푸시하지 않음(사용자 승인 필요)
