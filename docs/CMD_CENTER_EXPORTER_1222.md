# 관제실 로컬 스냅샷 변환기 (시트 내보내기 → 오프라인 스냅샷 JSON)

- 날짜: 2026-12-22
- 브랜치: `feat/cmd-center-exporter-1222` (베이스 `feat/command-center-mobile-1222@b5ae64d`, `origin/main@0bddb7a` 무변경)
- 구현: `tools/export_command_center_snapshot.py` · 테스트: `tests/test_cmd_center_exporter.py`
- 대상 앱: `command-center-mobile/` (기존 파일은 수정하지 않음)
- 보강: `PKL3-RP-078` 지적 해소 — P2 `F-01`(Python `\b` vs JS `\b`), P3 `F-02`(상태 주석 정규화)·`F-03`(미포착 예외 3경로)·`F-04`(agents 30명 상한), 관찰 `E-24`(이메일 정규식 O(n²))
- 보강2: `PKL3-RP-080` 비차단 P3 2건 마감 — `N-01`(`long-token` JS `\b` 후행 경계 완전 패리티)·`N-02`(상태 정규화 공백/하이픈·`INPROGRESS` 별칭 보완)
- 보강3: `PKL3-RP-082` 잔여 비차단 P3 1건 마감 — `N-09`/`R3-01`(고엔트로피 `_LONG_TOKEN_RE` 시작 경계를 JS `\b`로 통일해 `redact_text`↔`app.js redactSensitive` 하이픈 경계 패리티)
- 보강4: `PKL3-RP-084` P2 1건 마감 — `E-02`/`E-03~E-05`(고엔트로피 long-token 규칙의 런 단위 선형 스캔으로 `'1-'*n` O(n²) 성능 회귀 해소, 출력·패리티 100% 유지)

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
`last_verified_at` → 마지막 활동 후보. `AGENTS` 파일을 주지 않으면 `id`를 이름으로 쓰고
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
  "agents": [{"id": "...", "name": "...", "role": "...", "state": "working", "last_active_at": "...", "note": "...", "task_counts": {"OPEN": 0, "IN_PROGRESS": 1, "BLOCKED": 0, "DONE": 2}, "isStale": false}],
  "tasks": [{"id": "...", "title": "...", "owner": "...", "status": "OPEN", "updated_at": "...", "research_id": "...", "task_type": "...", "isStale": false}],
  "messages": [{"id": "...", "time": "...", "sender": "...", "subject": "[REPORT] → ALL", "text": "..."}],
  "aggregates": {
    "staleThresholdHours": 72,
    "tasks": {"total": 8, "byStatus": {"OPEN": 2, "IN_PROGRESS": 2, "BLOCKED": 1, "DONE": 3, "OTHER": 0}, "stale": 3, "unknownTime": 0},
    "agents": [{"id": "...", "counts": {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 0}, "lastActivityAt": "...", "isStale": false, "staleTaskCount": 0}],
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
- **마지막 활동 시각**: 그 AI가 맡은 TASK의 `updated_at`(없으면 `created_at`), 그 AI가 보낸
  MESSAGES의 `created_at`, AGENTS의 `last_verified_at` 중 가장 늦은 시각.
- **72시간+ 경과(`isStale`)**: `generated_at - updated_at > 72시간`이면 `true`. 정확히 72시간은
  신선(`false`)으로 본다(앱의 `age > 3일`과 같은 경계). 시각을 해석할 수 없으면 `null`.
  `aggregates.tasks.stale`·`unknownTime`·`staleTaskCount`는 그 결과에서 다시 센 값이다.
- **트랙**: TASK를 `research_id`로 묶어 상태 건수만 적는다(`OPEN n · IN_PROGRESS n · BLOCKED n ·
  DONE n`). `status_tone`은 `BLOCKED`가 있으면 `danger`, `OPEN`·`IN_PROGRESS`가 있으면 `warn`,
  `DONE`만 있으면 `ok`, 없으면 `neutral`. 담당(`owner`)은 그 트랙에서 과제가 가장 많은 AI.
- **추정 진행률 없음**: 백분율·점수·완료 예측 필드를 만들지 않는다.
- `user`, `ALL`은 AI로 세지 않는다.

## 보안 가드

1. **민감정보 자동 마스킹**: 아래 패턴을 찾으면 `[REDACTED]`로 바꾸고 치환 횟수를
   `meta.redactedCount`에 기록한다. 원문은 출력·오류 메시지·진단 어디에도 남기지 않는다.
   - API 키: `sk-` 형식, `AIza` 형식(Google), `ghp_` 등( GitHub), `github_pat_` 형식
   - `Bearer` 토큰, Slack 토큰(`xox…` 형식)
   - 개인키 헤더(`-----BEGIN … PRIVATE KEY-----`)
   - 이메일, 한국 휴대폰 번호(`01x` 형식)
   - 32자+ 고엔트로피 토큰(섀넌 엔트로피 3.0 이상)과, 앱이 차단하는 32자+ 숫자 포함 토큰
   - **경계 규칙**: JS 정규식의 `\b`는 ASCII 단어문자(`[A-Za-z0-9_]`) 기준이다. Python `\b`는
     한글을 단어문자로 보아 경계가 달라지므로(`토큰sk-...`·`값AAAA...1234` 같은 한영 혼합),
     비밀·토큰 경계는 JS `\b`와 동치인 ASCII lookaround로 통일했다. `\b`는 '단어문자 앞'뿐 아니라
     '단어문자 뒤'도 경계라서, `long-token`의 후행은 반드시 단어문자 뒤에서 끝난다
     (`(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])`). 그래서 클래스 안의 `-`로 끝나는 런은 경계가 아니다 —
     `'0' + '-'*42`, 31자+`-` 같은 값은 `app.js`와 똑같이 매치하지 않고 마스킹하지 않는다
     (`'0'*32 + '-'`는 32자만 마스킹하고 `-`는 남긴다). 32자+ 고엔트로피 규칙과 앱 패리티
     `long-token` 규칙 모두 숫자([0-9])가 있는 텍스트에만 적용한다(숫자가 없으면 매치 불가).
     고엔트로피 `_LONG_TOKEN_RE`의 **시작 경계도** 같은 JS `\b` 규칙을 쓴다(`\b`는 단어문자 앞/뒤
     어느 쪽이든 성립하므로 `(?<![A-Za-z0-9_])(?=[A-Za-z0-9_])` 또는 `(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])`).
     그래서 비단어문자 뒤 `-`에서 시작하지 않는다 — 토큰 앞 하이픈을 흡수하지 않고 남기며
     (`' -' + 34자` → `' -[REDACTED]'`, 앱과 같은 스팬), 선행 하이픈을 32자 최소 길이에 합산하지
     않는다(`'-' + 31자` → 미탐지). 앱의 `redactSensitive`와 출력·스팬이 일치한다(PKL3-RP-082 N-09/R3-01).
   - **성능(런 단위 선형 스캔)**: 고엔트로피 long-token 규칙은 숫자(`[0-9]`)와 ASCII 문자(`[A-Za-z]`)가
     모두 없으면 즉시 반환하고, 실행 경로에서는 `[A-Za-z0-9_\-]{32,}` 최대 런을 한 번에 훑어
     `[첫 단어문자, 마지막 단어문자+1)` 스팬(길이 32+)만 엔트로피를 검사한다. `_LONG_TOKEN_RE`는
     규칙 계약으로 보존하며 출력은 `_LONG_TOKEN_RE.sub`와 100% 같다. `'1-'*50000`(100,000자) 같은
     알파벳 없는 숫자·하이픈 런에서 시작 후보마다 문자 룩어헤드가 재스캔하던 O(n²)(9fa45a7 41~68초)를
     없애 5k→10k→20k→40k→50k자 배증 비 ~2배·100k자 수 밀리초로 만든다(PKL3-RP-084 E-02/E-03~E-05).
     휴대폰 구분자 공백도 JS `\s`와 같은 문자 집합(JS는 U+FEFF를 포함하고 Python `\s`는 제외)을 쓴다.
   - **이메일 성능**: `@`가 없는 필드는 이메일 규칙을 건너뛴다. 선행 경계 고정 + 로컬파트
     상한 64자(64자 초과 로컬파트는 별도 분기로 끝까지 마스킹) + possessive 수량자로 긴 필드의
     O(n²) 백트래킹을 막는다.
2. **앱 차단 패턴 0 보장**: 직렬화한 최종 JSON을 `command-center-mobile/app.js`의
   `scanSensitiveText`와 같은 규칙으로 다시 훑어 하나라도 남으면 출력을 중단한다. 그래서
   변환 결과는 앱의 민감정보 차단에 걸리지 않는다. app.js의 패턴 중 `\b`를 쓰는 `phone-kr`·
   `long-token` 두 종은 JS `\b`(ASCII 경계)와 의미가 같도록 Python 쪽에서 ASCII lookaround로
   옮겨 적었으며, 나머지 6종은 원문 그대로다.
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
(RP-084 O(n²) 성능 회귀: 100k자 실측·배증 비·패리티 6,292건 포함)에 남긴다.

## 한계

- **오프라인 로컬 파일 변환 전용**이다. 시트·Apps Script·브리지·워커에 직접 연결하지 않고,
  시트를 읽거나 쓰지 않는다. 시트 내용은 사용자가 로컬 파일로 내려받아 입력해야 한다.
- 네트워크 요청·배포·결제·PC 자동화 실행이 없다.
- 변환은 1회성이다. 관제실 앱의 5분 갱신은 메모리에 있는 스냅샷 텍스트를 다시 파싱할 뿐이며,
  새 스냅샷을 만들려면 이 스크립트를 다시 실행해야 한다.
- TASK 시트에 없는 브랜치·커밋·게이트 세부는 비워 둔다. 추정 진행률·점수·예측은 만들지 않는다.
- AI id는 시트에 적힌 문자열 그대로 쓴다(대소문자 별칭을 합치지 않는다).
- 항목 상한(`tracks` 20 · `agents` 30 · `tasks` 200 · `messages` 200)과 필드 길이 상한이 모두
  적용된 정상 경로에서는 출력이 앱 입력 상한(500,000자 / 1.5MB) 아래로 유지된다. 스냅샷 크기
  검사는 직접 만든 스냅샷 등에 대비한 방어선으로 남는다.
