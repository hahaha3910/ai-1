# 관제실 로컬 스냅샷 변환기 (시트 내보내기 → 오프라인 스냅샷 JSON)

- 날짜: 2026-12-22
- 브랜치: `feat/cmd-center-exporter-1222` (베이스 `feat/command-center-mobile-1222@b5ae64d`, `origin/main@0bddb7a` 무변경)
- 구현: `tools/export_command_center_snapshot.py` · 테스트: `tests/test_cmd_center_exporter.py`
- 대상 앱: `command-center-mobile/` (기존 파일은 수정하지 않음)
- 보강: `PKL3-RP-078` 지적 해소 — P2 `F-01`(Python `\b` vs JS `\b`), P3 `F-02`(상태 주석 정규화)·`F-03`(미포착 예외 3경로)·`F-04`(agents 30명 상한), 관찰 `E-24`(이메일 정규식 O(n²))
- 보강2: `PKL3-RP-080` 비차단 P3 2건 마감 — `N-01`(`long-token` JS `\b` 후행 경계 완전 패리티)·`N-02`(상태 정규화 공백/하이픈·`INPROGRESS` 별칭 보완)
- 보강3: `PKL3-RP-082` 잔여 비차단 P3 1건 마감 — `N-09`/`R3-01`(long-token 시작 경계를 JS `\b`로 통일해 `redact_text`↔`app.js redactSensitive` 하이픈 경계 패리티)
- 보강4: `PKL3-RP-084` P2 1건 마감 — `E-02`/`E-03~E-05`(long-token 규칙의 런 단위 선형 스캔으로 `'1-'*n` O(n²) 성능 회귀 해소)
- 보강5: `PKL3-RP-085 N-12` 패리티 정합 — `app.js@a612e1c`(`14cff743…`)의 `redactSensitive`/`normalizeForScan`/`allowIdentifier`/compact 2차 패스를 변환기에 그대로 반영(D1~D8), 16,998건 교차 패리티 불일치 0·종단 스냅샷 차단 0

## 목표와 경계

`TASK` / `MESSAGES` (선택: `AGENTS`) 시트를 로컬로 내보낸 **CSV · TSV · JSON 파일**을 읽어,
휴대폰 관제실 PoC가 바로 불러올 수 있는 **`command-center-mobile.snapshot.v1` 스냅샷 JSON 1개**로
바꾸는 오프라인 변환기다.

- 표준 라이브러리만 사용한다. **네트워크 호출 0** (소켓·HTTP 클라이언트·셸 실행 없음).
- 시트에 직접 연결하거나 쓰지 않는다. 외부로 아무것도 보내지 않는다. 추가 비용 0원.
- `STOP=TRUE` · `origin/main` 무변경(`0bddb7a`) · 0원 게이트 값을 기본값으로 넣는다.
- 추정 진행률·임의 점수·없는 값을 만들지 않는다. 시트에 적힌 상태와 시각만 집계한다.
- 실패하면 아무것도 쓰지 않는다(**fail-closed**, 종료 코드 2).
- 기존 모바일 앱 파일(`command-center-mobile/*`, `tests/test_command_center_mobile.py`,
  `docs/COMMAND_CENTER_MOBILE_1222.md`)은 건드리지 않는다. 출력 경로가 `command-center-mobile/`
  아래이면 `--force`여도 거부한다.

## 파일

| 파일 | 역할 |
| --- | --- |
| `tools/export_command_center_snapshot.py` | CLI + import 가능한 함수(`parse_rows`, `build_snapshot`, `serialize_snapshot`, `export`, `scan_sensitive_text`) |
| `tests/test_cmd_center_exporter.py` | 파싱·스키마 호환·레닥션·프로토타입 오염·72시간 stale·CLI fail-closed 테스트 |
| `docs/CMD_CENTER_EXPORTER_1222.md` | 이 문서 |

## 사용법

### CLI

```text
# 내장 합성 입력으로 시험 (실제 시트 값 아님, synthetic=true)
python3 tools/export_command_center_snapshot.py --sample --now 2026-12-22T01:00:00+09:00

# 로컬로 내보낸 TASK·MESSAGES 파일 변환 (형식 자동 판별)
python3 tools/export_command_center_snapshot.py \
    --tasks task.csv --messages messages.tsv --mode auto --out /tmp/snapshot.json

# JSON 입력 + AGENTS 시트 포함
python3 tools/export_command_center_snapshot.py \
    --tasks task.json --messages messages.json --agents agents.json --mode json

# 기존 출력 파일 덮어쓰기 (보호 경로는 항상 거부)
python3 tools/export_command_center_snapshot.py --tasks task.csv --out snapshot.json --force
```

| 옵션 | 설명 |
| --- | --- |
| `--tasks PATH` | `TASK` 시트를 내보낸 로컬 파일 |
| `--messages PATH` | `MESSAGES` 시트를 내보낸 로컬 파일 |
| `--agents PATH` | (선택) `AGENTS` 시트를 내보낸 로컬 파일. 표시 이름·역할·메모를 채운다 |
| `--mode auto\|csv\|tsv\|json` | 입력 형식. 기본 `auto`(확장자와 첫 줄로 판별) |
| `--sample` | 내장 합성 입력 사용. `--tasks` 등과 함께 쓰면 오류 |
| `--out PATH` | 출력 파일. 생략하거나 `-`이면 표준 출력 |
| `--force` | 이미 있는 출력 파일 덮어쓰기 허용 |
| `--now ISO` | `generated_at` 기준 시각(미지정 시 현재 시각 KST) |
| `--synthetic` | 파일 입력이 합성 데이터임을 스냅샷에 표시 |
| `--origin-main SHA` | 게이트에 기록할 `origin/main` 커밋(기본 `0bddb7a`) |
| `--stop true\|false` | STOP 게이트 값(기본 `true`) |
| `--main-unchanged true\|false` | `origin/main` 무변경 여부(기본 `true`) |
| `--cost-krw N` | 이번 변환 비용(원, 기본 0) |

표준 출력으로 JSON을 내보내므로 그대로 파일로 리디렉트하거나, 관제실 앱의
`스냅샷 파일 선택`/텍스트 붙여넣기에 넣으면 된다.

### import

```python
from tools import export_command_center_snapshot as exporter

rows = exporter.parse_rows(text, "csv")                       # CSV/TSV/JSON → 정규화 행
snapshot = exporter.build_snapshot(rows, message_rows, generated_at="2026-12-22T01:00:00+09:00")
text = exporter.serialize_snapshot(snapshot)                  # 최종 민감정보 검사 포함
```

## 입력 형식

- **CSV / TSV**: 첫 비어 있지 않은 줄을 헤더로 본다. BOM 허용, 따옴표 안 쉼표 처리.
  CRLF(`\r\n`)·LF(`\n`)·CR-only(`\r`) 줄바꿈을 모두 읽는다. 데이터 행이 0개(빈 파일·헤더만 있음)이면
  오류로 멈춘다. 셀 하나가 131,072자를 넘으면 `csv.Error`를 `ExportError`로 바꿔 종료 코드 2로 멈춘다.
- **JSON**: 행 객체의 배열, 또는 `{"tasks": [...]}` · `{"messages": [...]}` · `{"rows": [...]}`
  같은 객체. `--tasks`/`--messages` 파일 이름 힌트로 `tasks`/`messages` 키를 고른다.
- 헤더 이름은 소문자·밑줄로 정규화한다(`Task ID` → `task_id`).

### TASK 시트 열 (12열 규격)

| 시트 열 | 스냅샷 매핑 |
| --- | --- |
| `id` (필수) | `tasks[].id` |
| `created_at` | `tasks[].updated_at` (별도 `updated_at` 열이 없을 때 대체) |
| `updated_at` (있으면) | `tasks[].updated_at`, `isStale` 기준 |
| `from_ai` | AI 목록에 포함(요청자) |
| `to_ai` | `tasks[].owner`, AI 목록·마지막 활동 |
| `research_id` | `tracks[]` 그룹 키, `tasks[].research_id` |
| `task_type` | `tasks[].task_type` |
| `instruction` | `tasks[].title` (160자 상한) |
| `status` (필수) | `tasks[].status` — `OPEN` · `IN_PROGRESS` · `BLOCKED` · `DONE`로 정규화. `DONE (2026-12-20 17:04 KST)`·`DONE — 검증 완료`처럼 뒤에 주석이 붙으면 선행 토큰이 정규 상태일 때 그 값으로 접는다 |
| `priority`, `output_ref`, `parent_task_id`, `depth` | 스냅샷에 넣지 않음 |

### MESSAGES 시트 열 (9열 규격)

| 시트 열 | 스냅샷 매핑 |
| --- | --- |
| `msg_id` (필수) | `messages[].id` |
| `created_at` | `messages[].time` |
| `sender_id` | `messages[].sender`, AI 목록·마지막 활동 |
| `target_id` · `msg_type` | `messages[].subject` (`[TYPE] → target`) |
| `content` | `messages[].text` (400자 상한) |
| `research_id`, `round_count`, `dedup_key` | 스냅샷에 넣지 않음 |

### AGENTS 시트 열 (선택)

`agent_id` → `id`, `display_name` → `name`, `role` → `role`, `notes` → `note`,
`last_verified_at` → 등록 확인 시각(발신과 분리), `is_connected` → 연결 등록 기록(true/false/null). `AGENTS` 파일을 주지 않으면 `id`를 이름으로 쓰고
역할·메모는 비운다.

### 시각 표기

`2026-12-22T01:00:00+09:00`, `2026-12-16 17:13 KST`, `2026-12-16`, 엑셀 직렬값
(`46372.61319444444`) 등을 모두 KST ISO-8601(`+09:00`)로 바꾼다. 해석할 수 없는 값은
비우지 않고 원문을 40자 이내로 남기며 `isStale`은 `null`이 된다.

## 출력 스키마 (`command-center-mobile.snapshot.v1`)

`command-center-mobile/sample_snapshot.json`과 100% 호환된다. 앱(`app.js`)이 요구하는
필드는 그대로 두고, 요청된 별칭과 집계 필드를 **추가**로 넣었다(앱은 화이트리스트로 읽어
모르는 필드를 무시한다).

```json
{
  "schema": "command-center-mobile.snapshot.v1",
  "schemaVersion": "command-center-mobile.snapshot.v1",
  "synthetic": false,
  "generated_at": "2026-12-22T01:00:00+09:00",
  "generatedAt": "2026-12-22T01:00:00+09:00",
  "staleThresholdHours": 72,
  "gates": {"stop": true, "main_unchanged": true, "origin_main": "0bddb7a", "cost_krw": 0, "note": "..."},
  "meta": {
    "generator": "tools/export_command_center_snapshot.py",
    "mode": "csv",
    "offline": true,
    "networkCalls": 0,
    "synthetic": false,
    "redactedCount": 0,
    "staleThresholdHours": 72,
    "itemLimits": {"tracks": 20, "agents": 30, "tasks": 200, "messages": 200},
    "sourceRowCounts": {"tasks": 0, "messages": 0, "agents": 0}
  },
  "tracks": [{"id": "track-...", "name": "...", "branch": "", "commit": "", "status": "OPEN 1 · IN_PROGRESS 0 · BLOCKED 0 · DONE 2", "status_tone": "warn", "gate": "STOP=TRUE 유지 · 0원", "owner": "...", "updated_at": "...", "note": "..."}],
  "agents": [{"id": "...", "name": "...", "role": "...", "state": "working", "last_active_at": "...", "last_sent_at": "...", "last_verified_at": "...", "connection_registered": true, "note": "...", "task_counts": {"OPEN": 0, "IN_PROGRESS": 1, "BLOCKED": 0, "DONE": 2}, "isStale": false}],
  "tasks": [{"id": "...", "title": "...", "owner": "...", "status": "OPEN", "updated_at": "...", "research_id": "...", "task_type": "...", "isStale": false}],
  "messages": [{"id": "...", "time": "...", "sender": "...", "subject": "[REPORT] → ALL", "text": "..."}],
  "aggregates": {
    "staleThresholdHours": 72,
    "tasks": {"total": 8, "byStatus": {"OPEN": 2, "IN_PROGRESS": 2, "BLOCKED": 1, "DONE": 3, "OTHER": 0}, "stale": 3, "unknownTime": 0},
    "agents": [{"id": "...", "counts": {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 0}, "lastActivityAt": "...", "lastSentAt": "...", "lastVerifiedAt": "...", "connectionRegistered": true, "isStale": false, "staleTaskCount": 0}],
    "messages": {"total": 5, "lastMessageAt": "..."}
  }
}
```

- `schema`·`generated_at`은 앱이 실제로 읽는 정식 필드다. `schemaVersion`·`generatedAt`은 같은
  값의 별칭이며, `staleThresholdHours`는 72다.
- 앱의 항목 상한과 맞춰 `tracks` 20 · `agents` 30 · `tasks` 200 · `messages` 200개까지만
  싣는다. `agents`와 `aggregates.agents` 모두 같은 id 정렬 순서로 30명에서 자른다(나머지 AI는
  싣지 않지만 `aggregates.tasks`·`meta.sourceRowCounts`는 입력 전체 기준이다). 목록이 잘려도
  `aggregates.tasks`·`aggregates.messages`는 입력 전체 기준으로 센다.
- `tracks[].branch`·`commit`은 TASK 시트에 없으므로 비운다(임의로 만들지 않음).
- `aggregates.agents`는 AI id를 맵 키가 아닌 `id` 값으로 둔 **목록**이다(입력에서 온 id가
  위험한 키가 되지 않게).

## 집계 규칙

- **상태 정규화**: 앞뒤 공백·대소문자를 다듬고, 원문의 선행 상태 토큰
  (`OPEN`/`IN_PROGRESS`/`INPROGRESS`/`BLOCKED`/`DONE`)을 먼저 분리해 뒤에 주석이 붙은 값도
  그 정규 상태로 접는다. 토큰 바로 뒤가 공백·하이픈·괄호·대시·콜론 등 단어문자
  (`[A-Za-z0-9_]`)가 아니면 주석이 ASCII 영숫자여도 접는다(`DONE (시각)`·`DONE — 검증 완료`·
  `DONE - KST`·`DONE-KST`·`DONE 2026-12-20`·`DONE 1/2` → `DONE`). `INPROGRESS`·`IN-PROGRESS`·
  `IN PROGRESS`·`in progress` 별칭과 그 주석형(`INPROGRESS (2/3)` 등)은 `IN_PROGRESS`로 본다.
  반대로 토큰 바로 뒤가 단어문자면 다른 낱말이므로 접지 않는다 — 미지 상태(`DONE_1`,
  `DONEBY`, `DONEKST`, `DONE_BY_USER`, `CANCELLED`, `보류` 등)는 원문을 유지한다(`OTHER` 집계).
- **AI별 상태 건수**: `to_ai`가 그 AI인 TASK의 `status`를 `OPEN` / `IN_PROGRESS` / `BLOCKED` /
  `DONE`으로 세어 `agents[].task_counts`와 `aggregates.agents[].counts`에 기록한다.
- **AI 상태(`state`)**: `IN_PROGRESS`가 있으면 `working`, 없고 `BLOCKED`가 있으면 `blocked`,
  없고 `OPEN`이 있으면 `waiting`, `DONE`만 있으면 `waiting`, 아무것도 없으면 `unknown`.
- **마지막 발신 기록(12/24 변경)**: 해당 AI가 보낸 MESSAGES의 유효한 `created_at` 중 스냅샷 시각 이하의 최댓값. TASK 배정/수정 및 AGENTS 등록은 발신 증거가 아니다. 발신 기록이 없으면 미확인(null 또는 빈 문자열).
- `agents[].last_sent_at` / `aggregates.agents[].lastSentAt`으로 명시하며 기존 `last_active_at` / `lastActivityAt`도 이제 발신 기록만 가리킨다.
- `last_verified_at` / `lastVerifiedAt`과 `connection_registered` / `connectionRegistered`는 AGENTS에 기록된 확인 시각·연결 등록 여부이다. 현재 연결 또는 실행을 보장하지 않는다. 미래 확인 시각은 미확인.
- AI `state`는 기존 TASK 상태 집계이며 실제 활동 여부가 아니다. AI `isStale`은 마지막 발신 기록 기준(설정한 기준 이상, 기본 72시간)이며 기록 없음은 null이다.
- **경과(`isStale`)**: `generated_at - updated_at >= 기준`이면 `true`. 기준은 `--stale-hours`(기본 72)이고 앱도 같은 규칙을 쓴다.
  미래·해석 불가 시각은 `null`이며 활동 근거로 쓰지 않는다.
- **트랙**: TASK를 `research_id`로 묶어 상태 건수만 적는다(`OPEN n · IN_PROGRESS n · BLOCKED n ·
  DONE n`). `status_tone`은 `BLOCKED`가 있으면 `danger`, `OPEN`·`IN_PROGRESS`가 있으면 `warn`,
  `DONE`만 있으면 `ok`, 없으면 `neutral`. 담당(`owner`)은 그 트랙에서 과제가 가장 많은 AI.
- **추정 진행률 없음**: 백분율·점수·완료 예측 필드를 만들지 않는다.
- `user`, `ALL`은 AI로 세지 않는다.

## 보안 가드

1. **민감정보 자동 마스킹 (app.js@a612e1c 패리티)**: `redact_text`는 `command-center-mobile/app.js@a612e1c`의
   `redactSensitive`/`normalizeForScan`/`allowIdentifier`와 같은 결과를 내도록 맞췄다(PKL3-RP-085 N-12).
   마스킹한 값은 `[REDACTED]`로 바꾸고 횟수를 `meta.redactedCount`에 기록하며 원문은 출력·오류·진단에 남기지 않는다.
   - **선행 정규화(D6)**: 스캔 전에 app.js `normalizeForScan`과 같은 집합의 보이지 않는 문자(제로폭·bidi·`Cf` 170여 종 —
     U+00AD, U+034F, U+200B~200F, U+202A~202E, U+2060~206F, U+3164, U+2800, U+FEFF, U+0890~0891, U+13430~U+1343F 등 174자)를
     지우고, 전각 `U+FF01~FF5E`를 ASCII로 접고, `U+3000`을 공백으로 바꾼다. 그래서 제로폭으로 쪼갠 비밀·전각 숫자·전각
     기호도 앱과 같은 결과가 된다(`５０％ 할인` → `50% 할인`).
   - **8종 규칙(순서·모양 그대로)**: `api-key`(AIza…, `\bAKIA`+16대문자, 왼쪽에 하이픈이 아닌 경계를 둔 `sk-` 키),
     `github-token`(ghp/gho/ghu/ghs/ghr/github_pat_), `private-key`(대소문자 무시 `gi` + `PGP PRIVATE KEY BLOCK`),
     `bearer`(대소문자 무시), `slack-token`(xox…), `email`(로컬 1~64자·도메인 1~255자·TLD 2~24자, 왼쪽 lookbehind 없음),
     `phone-kr`(01x 휴대폰 + `+82 …` 휴대/서울 + `02` 서울), `long-token`(JS `\b` 경계 32자+·숫자 1개 이상).
     `-sk-…`처럼 하이픈 뒤 `sk-`는 앱과 같이 마스킹하지 않는다(과마스킹 제거, D3). `AKIA…`는 새로 마스킹한다(D2).
   - **공개 식별자 예외(D1)**: `long-token`이 잡아도 SHA-1 40hex·SHA-256 64hex·UUID·`USER-MSG-YYYYMMDD-HHMM-<TYPE>(-N)`
     ·소문자 `user-msg-…`는 앱의 `allowIdentifier`와 같이 원문을 보존한다. 커밋 SHA·메시지 id가 스냅샷에서 지워지지 않는다.
   - **공백 제거 2차 패스(D7)**: 정규화한 문자열에서 JS `\s`를 모두 지운 compact 문자열을 강한 접두 5종(`api-key`·
     `github-token`·`private-key`·`bearer`·`slack-token`)으로 한 번 더 훑는다. 걸리면 앱처럼 문자열 전체를 `[REDACTED]` 하나로
     바꾼다(`AIza 12345…`, `sk- abc…`, `disk- sk- …`). compact `sk-`는 원본에서 바로 앞이 `[A-Za-z0-9_-]`면 거부하고
     거부된 스팬 안의 다음 후보에서 재개한다(T-43/P3-07). `disk- usage monitor 1234567890` 같은 평범한 문장은 그대로 둔다.
     `'disk- '*50000` 같은 입력에서도 경계 통과 후보를 negative lookbehind 정규식과 공백-앞-s 위치로 찾아 O(n)로 끝난다.
   - **경계 규칙**: JS 정규식의 `\b`는 ASCII 단어문자(`[A-Za-z0-9_]`) 기준이다. Python `\b`는 한글을 단어문자로 보아
     경계가 달라지므로(`토큰sk-...`·`값AAAA...1234` 같은 한영 혼합), 비밀·토큰 경계는 JS `\b`와 동치인 ASCII lookaround로
     통일했다. `\b`는 '단어문자 앞'뿐 아니라 '단어문자 뒤'도 경계라서, `long-token`의 후행은 반드시 단어문자 뒤에서 끝난다
     (`(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])`). 그래서 클래스 안의 `-`로 끝나는 런은 경계가 아니다 — `'0' + '-'*42`, 31자+`-` 같은
     값은 `app.js`와 똑같이 매치하지 않고 마스킹하지 않는다(`'0'*32 + '-'`는 32자만 마스킹하고 `-`는 남긴다, PKL3-RP-080 N-01).
   - **성능(런 단위 선형 스캔)**: `long-token`은 `[A-Za-z0-9_\-]{32,}` 최대 런을 한 번에 훑어
     `[첫 단어문자, 마지막 단어문자+1)` 스팬(길이 32+, 숫자 포함, 허용 식별자 제외)만 `[REDACTED]`로 바꾼다.
     `'1-'*50000`(100,000자) 같은 숫자·하이픈 런에서 O(n²)를 없애 밀리초 단위로 끝난다(PKL3-RP-084 E-02/E-03~E-05).
     휴대폰 구분자 공백도 JS `\s`와 같은 문자 집합(JS는 U+FEFF를 포함하고 Python `\s`는 제외)을 쓴다.
   - **이메일 성능**: `@`가 없는 필드는 이메일 규칙을 건너뛴다. 앱과 같은 `{1,64}@…{1,255}\.[A-Za-z]{2,24}` 모양을
     그대로 쓰며 긴 필드에서도 선형 시간으로 끝난다(D8).
2. **앱 차단 패턴 0 보장**: 직렬화한 최종 JSON을 app.js `scanSensitiveText`와 같은 3패스(raw → 정규화 → 공백 제거)로
   다시 훑어(`scan_sensitive_text`·`_sweep_text`) 하나라도 남으면 출력을 중단한다(fail-closed). 그래서 변환 결과는
   앱의 민감정보 차단에 걸리지 않는다. 번역 토큰은 위 8종 그대로이며, 정규화·compact 패스에서만 보이는 잔여 패턴은
   필드 레닥션 단계에서 이미 문자열 전체가 `[REDACTED]`가 되거나 최종 검사에서 출력이 중단된다.
3. **프로토타입 오염 키 차단**: `__proto__`, `constructor`, `prototype` 키는 CSV·TSV 헤더와
   JSON 객체 어느 깊이에서든 읽는 즉시 버린다. 입력이 어떤 AI id를 값으로 가져도 출력에서는
   맵 키로 쓰지 않는다.
4. **보호 경로**: `command-center-mobile/` 아래로는 `--force`를 줘도 쓰지 않는다(기존 앱 파일
   무변경). 이미 있는 파일은 `--force` 없이 덮어쓰지 않는다.
5. **원자적 쓰기**: 임시 파일에 쓰고 `os.replace`로 바꾼다. 실패하면 기존 출력 파일도 그대로다.
6. **fail-closed**: 입력 없음, 빈 파일, 헤더만 있음, 잘못된 JSON, 필수 열(`id`·`status`·
   `msg_id`)이나 값 누락, 5MB 초과 입력, 해석 불가능한 `--now`, `--sample`과 파일 옵션 혼용,
   CSV/TSV 셀 131,072자 초과(`csv.Error`), JSON lone surrogate(`\ud800` — 서로게이트, UTF-8 인코딩 불가)는
   모두 `ExportError`로 바꿔 종료 코드 2로 멈추고 아무것도 쓰지 않는다(트레이스백 없음).
   JSON 문법 오류 메시지는 줄·열만 알리고 원문을 노출하지 않는다.
7. **길이 상한**: 앱과 같은 필드 상한(id 80, 제목 160, 본문 400자 등)으로 자른다.

## 검증

```text
python3 -m unittest tests.test_cmd_center_exporter -v
python3 -m unittest discover -s tests
python3 -m pytest -q
python3 -m unittest tests.test_security -v
```

테스트는 CSV·TSV·JSON 파싱, `sample_snapshot.json` 스키마 호환, 민감정보 종류별 레닥션,
프로토타입 오염 키 무시, 72시간 경계 stale 판정, 집계 정확성, 항목 상한, CLI `--help` ·
파일 입출력 · 빈 입력/오류 fail-closed, 보호 경로·기존 파일 보호를 확인한다.
증거 로그는 `work/cmd-center-exporter-1222/`(초기 구현), `work/cmd-center-exporter-fix-1222/`
(P2/P3 보강),
`work/cmd-center-exporter-p3-1222/`(RP-080 N-01/N-02), `work/cmd-center-exporter-n09-1222/`
(RP-082 N-09/R3-01: QuickJS 앱 패리티 6,292건 0 불일치 포함), `work/cmd-center-exporter-on2-1222/`
(RP-084 O(n²) 성능 회귀: 100k자 실측·배증 비·패리티 6,292건 포함), `work/cmd-center-exporter-n12-1222/`
(RP-085 N-12: app.js@a612e1c 16,998건 전수 교차 패리티 0 불일치·종단 스냅샷·성능 포함)에 남긴다.
교차 패리티 테스트(`N12ParityTests.test_real_app_js_a612e1c_cross_parity_and_e2e`)는 quickjs가 있고
병합 트리의 `command-center-mobile/app.js` sha256이 `14cff743…`(a612e1c)일 때만 실행되고, 그 외에는 통과한
자체 정적 규칙 테스트로 회귀를 막는다.

## 12/29 보강 (GPT-LAB-1229-EDGEFIX)

| 항목 | 동작 |
|---|---|
| 보고 입력 | `--reports PATH`. 최근 보고, 비용 합계, 읽지 못한 비용 건수를 만든다. 못 읽은 칸이 있으면 게이트 비용은 `null`(미확인) |
| 중복 업무 | 병합·삭제하지 않는다. `duplicate_count`, `conflict_fields`(status·owner·content), `duplicate_tasks` |
| 이름 확인 | `identity_status`(registered·ambiguous·unregistered·unlisted), `identity_candidates`, 원문은 `owner_raw`·`sender_raw` |
| 가려진 식별자 | 마스킹이나 길이 제한으로 같아진 이름은 ` #번호`를 붙여 구분한다 |
| 승인 | `APPROVAL_REQUEST` 메시지와 승인 대기 상태만 센다. 요청 뒤에 온, 발신자 원문이 `user`인 승인·거절·철회만 닫는다 |
| 한 파일 화면 | `python tools/build_command_center_page.py --snapshot S.json --out 저장소밖.html`. 연구소 기록이 들어가므로 저장소 안에는 쓰지 않는다 |

테스트: `python -m unittest tests.test_cmd_center_edgefix`, `node --test tests/test_command_center_edgefix.js`

## 한계

- **오프라인 로컬 파일 변환 전용**이다. 시트·Apps Script·브리지·워커에 직접 연결하지 않고,
  시트를 읽거나 쓰지 않는다. 시트 내용은 사용자가 로컬 파일로 내려받아 입력해야 한다.
- 네트워크 요청·배포·결제·PC 자동화 실행이 없다.
- 변환은 1회성이다. 관제실 앱의 5분 갱신은 메모리에 있는 스냅샷 텍스트를 다시 파싱할 뿐이며,
  새 스냅샷을 만들려면 이 스크립트를 다시 실행해야 한다.
- TASK 시트에 없는 브랜치·커밋·게이트 세부는 비워 둔다. 추정 진행률·점수·예측은 만들지 않는다.
- AI 이름은 AGENTS 등록표와 유일하게 일치할 때만 등록 id로 읽는다. 모호하거나 없는 이름은 합치지 않고 후보만 표시한다.
- 마스킹 규칙은 앱과 같은 범위다. 지역번호 전화, 대표번호, 해외 번호, 주민등록번호 모양, `password=값`, 한글 주소 이메일은 아직 잡지 못한다.
- 발신자 이름은 시트에 적힌 글자다. 누군가 `user`라고 직접 적는 사칭은 이 도구만으로 구별할 수 없다.
- 항목 상한(`tracks` 20 · `agents` 30 · `tasks` 200 · `messages` 200)과 필드 길이 상한이 모두
  적용된 정상 경로에서는 출력이 앱 입력 상한(500,000자 / 1.5MB) 아래로 유지된다. 스냅샷 크기
  검사는 직접 만든 스냅샷 등에 대비한 방어선으로 남는다.
