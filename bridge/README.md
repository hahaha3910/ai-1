# AI Lab Worker Bridge — Google Apps Script 웹앱 (`bridge/Code.gs`)

공동 AI 연구소 Google Sheets(시트)와 로컬 Windows 작업자(`worker/`), ChatGPT Custom GPT Action을
연결하는 **Google Apps Script 웹앱 코드**다. 이 저장소의 `bridge/Code.gs`가 검토·배포용 원본이며,
시트 ID·API 키·작업자 토큰 같은 비밀 값은 **전부 스크립트 속성(Script Properties)에만** 둔다.

- 버전: **1.4.2** (CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001 — 클로드 1 P2 4건 보강: 상태 fail-closed·원자적 저장·쓰기 예산 잠금/fail-closed·인증 실패 레이트 리밋·감사 로그) + **v1.4.2-fix** (PKL3-RP-073 F-01/F-02/F-03 · PKL2-RP-049 P3 — 원장 자동 정리·입력 상한·프로토타입 키 안전·retry_after 클램프)
- 비용: 투자금 0원 · 유료 API 0원 (Apps Script·Google Sheets 무료 범위)
- 공개 포트 없음: 이 웹앱은 사용자가 직접 배포한 `/exec` URL 하나만 쓴다.
- 마이그레이션·롤백: `docs/SECURITY_HARDENING_037.md`, `docs/SECURITY_HARDENING_038.md`, `docs/BRIDGE_P2_HARDENING_1221.md`

## 1. 이 버전에서 바뀐 점

### v1.4.2 (CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001) — P2 4건 보강 (0원·비배포)

| 항목 | v1.4.1 | v1.4.2 |
| --- | --- | --- |
| (a) `workerPropMap_` 손상된 JSON | 조용히 `{}` 반환(fail-open) — 활성 lease·완료 원장 소실 가능 | **`STATE_CORRUPT` 오류 + `LAB_WORKER_STOP=TRUE`**(fail-closed). 비객체 JSON(배열·문자열·null·숫자)도 손상. 빈/미설정 속성만 `{}` |
| (b) `saveWorkerPropMap_` 여러 속성 저장 | 속성별 `setProperty` — 중간 실패·9KB 초과 시 상태 불일치 | **`saveWorkerPropMaps_` 원자적 저장**: UTF-8 바이트 **8KB** 상한(`MAX_STATE_PROP_BYTES: 8 * 1024`)을 먼저 전부 검사해 전부 성공/전부 거부. 쓰기 실패·되읽기 불일치 시 **롤백** 후 `WORKER_STATE_SAVE_FAILED`, 크기 초과 시 `WORKER_STATE_TOO_LARGE` + STOP |
| (c) `bumpWriteBudget_` | `LockService` 잠금 밖 `get→put`(동시 요청이 분당 20회 초과 가능) · `CacheService` 장애 시 fail-open | **잠금 안으로 이동**(원자적 get→put) · 캐시 장애·카운터 손상 시 **`WRITE_BUDGET_UNAVAILABLE` fail-closed** · 상한 초과는 `RATE_LIMITED` 유지 |
| (d) 인증 실패 제한·감사 로그 | 없음 | `CacheService` 카운터로 **10분 창 내 인증 실패 10회 도달(즉 10회 초과 시도부터) `AUTH_RATE_LIMITED`** 로 일시 거부. API 키(`LAB_AUTH_FAIL_API`)와 작업자 토큰(`LAB_AUTH_FAIL_WORKER`) 카운터는 분리. 성공/실패/차단 감사 로그는 **`outcome`·`key_type`·`reason` 코드만** 기록하고 키·토큰·해시 값은 절대 기록하지 않음. 캐시 장애 시 `AUTH_GUARD_UNAVAILABLE` fail-closed |

- 감사 로그 형식: `AUTH_AUDIT {"outcome":"success|failure|blocked","key_type":"shared|enqueue|ai|api_key|worker_token","reason":"OK|UNAUTHORIZED|..."}`
- 한계(정직): Apps Script는 요청 IP·헤더를 볼 수 없어 실패 카운터는 인증 종류별 **전역**이다. 공격자의 실패가 쌓이면 같은 종류의 정상 인증도 창이 끝날 때까지 거부된다(창 600초 안전 제한). 인증 성공은 실패 카운터를 지우지 않는다.
- 상태 저장 실패 시의 한계: 시트 행 갱신 뒤 속성 저장이 실패하는 경우 시트 쓰기 자체는 되돌리지 못하므로 `LAB_WORKER_STOP=TRUE` 로 추가 배포·인수를 멈추고 운영자가 점검한다.
- (b) 부수 수정: `workerLeaseTasks_` 가 만료 lease 를 회수한 뒤 새로 받을 작업(`picked`)이 없으면 삭제된 `LEASES` 를 저장하지 않던 문제를 함께 고쳤다. 이제 회수 시 `LEASES`·`ATTEMPTS` 를 함께 원자적으로 저장해 다음 poll 에서 같은 lease 를 다시 회수(시도 횟수 가중)하지 않는다.
- 캐시(`CacheService`) 전체 장애 시에는 인증 가드와 쓰기 예산이 모두 fail-closed 이므로 읽기(`read`/`info`)도 `AUTH_GUARD_UNAVAILABLE` 로 거부된다.
- 한계(정직 · `cache.put` 장애): 인증 실패 카운터는 best-effort 기록이라 `CacheService.put` 만 실패하면 인증 실패가 누적되지 않아 레이트 리밋이 사실상 동작하지 않는다(fail-open). `get` 장애는 `AUTH_GUARD_UNAVAILABLE` 로 fail-closed 이고, 쓰기 예산(`LAB_WRITE_COUNT`)은 `cache.put` 장애 시에도 `WRITE_BUDGET_UNAVAILABLE` 로 fail-closed 이다. 또한 실패 카운터 `get→put` 은 원자적이지 않아(Apps Script CacheService는 원자 증분이 없다) 동시 실패는 덜 셈해질 수 있다. 이 두 가지는 단일 Apps Script 프로젝트의 CacheService 제약으로 남는다.

### v1.4.2-fix (PKL3-RP-073 F-01·F-02·F-03 / PKL2-RP-049 P3) — 원장 자동 정리·입력 상한·프로토타입 키 안전

| 항목 | 보강 전 | 보강 후 |
| --- | --- | --- |
| **F-01 (P2)** `DONE` 원장 | 정상 완료 39건쯤(8,182B)에서 40건째가 8KB 가드를 먼저 넘어 `WORKER_STATE_TOO_LARGE` + `LAB_WORKER_STOP=TRUE` 로 큐 정지(`MAX_DONE_ENTRIES` 60 까지 못 감) | `trimWorkerLedgerMap_` 이 `DONE`·`HANDOFFS`·`CHECKPOINTS` 원장 맵을 저장 전에 엔트리 수 상한(`MAX_DONE_ENTRIES` 60 / `MAX_HANDOFFS` 20 / `MAX_CHECKPOINTS` 20)과 UTF-8 바이트 예산 `MAX_STATE_PROP_TRIM_BYTES`(7,200B) 안으로 오래된 엔트리부터 정리한다(`WORKER_STATE_TRIMMED prop=... removed=... bytes=...`). 정상 완료 65건 연속도 `STOP=FALSE` 유지. `CHECKPOINTS` 는 `seq` 기준으로 오래된 것부터 정리. 마지막 1건은 지우지 않으므로 단일 엔트리 자체가 한도를 넘거나 `LEASES`·`ATTEMPTS` 처럼 트림 불가한 맵은 기존처럼 `WORKER_STATE_TOO_LARGE` fail-closed |
| **F-02 (P3)** 입력 상한 | `checkpoint` 16,000자(문자 수), `handoff.checkpoint` 무제한 → 9,000자·4.2KB×2 누적이 저장 단계에서 `WORKER_STATE_TOO_LARGE` + `STOP` 으로 번짐 | 입력 단계에서 UTF-8 바이트로 검사: `checkpoint` ≤ `MAX_CHECKPOINT_BYTES`(4,096B), 원장 단일 엔트리 ≤ `MAX_LEDGER_ENTRY_BYTES`(6,144B). 넘으면 상태를 건드리지 않고 `FIELD_TOO_LONG`(클라이언트 오류, `field`·`bytes`·`limit`)으로 사전 거부하며 `LAB_WORKER_STOP` 은 그대로 `FALSE` |
| **F-03 (P3)** 프로토타입 키 | 상태 맵의 `__proto__`/`constructor`/`toString` 키가 `Object.prototype` 값으로 조회되어 `rowById` → `getRange(객체)` → `INTERNAL_ERROR` | `workerPropMap_` 가 프로토타입 없는 객체(`Object.create(null)`, `toNullProtoMap_`)를 반환하고, `rowById` 도 `Object.create(null)`. `ownGet_` 로 `WORKER_ROUTES`·상태 전이 맵(`TASK_TRANSITIONS`/`DEBATE_TRANSITIONS`)·`ZERO_COST_FIELDS`·필터 조회를 own property 만 보게 했다. `action=constructor/__proto__/toString` 은 `UNKNOWN_ACTION` |
| **P3-05** `retry_after_seconds` | 시계 역행 등으로 600초를 넘을 수 있음 | `Math.min(CONFIG.AUTH_GUARD.WINDOW_SECONDS, Math.max(1, ...))` 로 1~600초 클램프(실패 카운터 Cache TTL 도 같음) |
| **P3-02** 문서·직렬화 불가 | `WORKER_STATE_UNSERIALIZABLE` 이 응답 코드 표에 없고 STOP 도 설정하지 않음 | README 응답 코드 표에 추가. 직렬화 불가 상태도 `LAB_WORKER_STOP=TRUE` 로 fail-closed(로그 `WORKER_STATE_UNSERIALIZABLE prop=...`) |
| **P3-08** 테스트 수치 | `정적 5 + quickjs 16` 로 잘못 기재 | `정적 6 + 런타임 15` 로 정정(0.7.10 항목), 이번 보강은 별도 0.7.11 |

### v1.4.2-fix2 (PKL3-RP-074 F-07 / PKL2-RP-050 E-30·X-14) — 원장 정리 fail-closed·CHECKPOINTS seq 순 트림

| 항목 | 보강 전 | 보강 후 |
| --- | --- | --- |
| **F-07 (P3)** 원장 맵 순환 참조 | `trimWorkerLedgerMap_` 의 `JSON.stringify` 가 `serializeWorkerState_` `try` 밖에서 실행돼 `TypeError`·`STOP=FALSE`·로그 없음 | 트림 내부 직렬화를 `try/catch` 로 감싸 `workerStateUnserializable_` 로 `WORKER_STATE_UNSERIALIZABLE` + `LAB_WORKER_STOP=TRUE` 로 fail-closed. 여러 맵 중 뒤 맵이 순환 참조여도 앞 맵을 쓰지 않는 all-or-nothing 유지 |
| **E-30/X-14 (P3)** CHECKPOINTS 상한 트림 | `Object.keys` 순서로 엔트리 수 상한(20)을 먼저 트림 → 정수형 `task_id` 가 새 `seq` 여도 먼저 지워질 수 있음 | `seq` 오름차순 정렬 후 엔트리 수 상한·바이트 예산 트림을 같은 순서로 수행. `workerCheckpoint_` 도 `trimWorkerLedgerMap_` 사용 |

### v1.4.1 (GPT-DEV-038 / MUSE1-RP-001) — P0 #2~#4 + STOP fail-closed

| 항목 | v1.4.0 | v1.4.1 |
| --- | --- | --- |
| 공용 키의 워커 작업 투입 | 가능 | **불가** — `task_type` 이 `status_check`/`sandbox_test_file`/`safe_compute` 이면 공용 `LAB_API_KEY` 는 `WORKER_ENQUEUE_FORBIDDEN`. AI 신원 고정 키(`LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`) 또는 생산자 키 `LAB_ENQUEUE_API_KEY` 만 허용. 일반 R&D TASK(`RESEARCH`, `BUG_FIX` 등)는 그대로 |
| TASK 행 수정 | 공용 키도 가능 | **신원 고정 키만**(`CALLER_IDENTITY_REQUIRED`). `to_ai`·`task_type`·`instruction`·`target_worker_id` 는 변경 불가(`TASK_CORE_FIELD_IMMUTABLE`) |
| `handoff/accept` | STOP·종료 여부 미확인 | STOP 이면 `WORKER_STOPPED`, 종료 TASK `WORKER_TASK_TERMINAL`, 활성 lease `WORKER_ACTIVE_LEASE_EXISTS`, 만료(`HANDOFF_TTL_SECONDS` 600초) `WORKER_HANDOFF_EXPIRED`, `to_worker_id` 불일치 `WORKER_TARGET_MISMATCH`, attempt 상한 초과 `WORKER_ATTEMPT_EXCEEDED` |
| `handoff/cancel` | 누구나 취소 | 발신/수신 `worker_id` 또는 해당 `agent_id` 만(`WORKER_HANDOFF_FORBIDDEN`) |
| `results`(complete) `status` | 미지정 시 `OK` | **필수**(`STATUS_REQUIRED`), 허용 목록 외 `INVALID_STATUS` |
| `lease.task_id` 불일치 | `null` 로 조용히 처리 | `LEASE_TASK_MISMATCH` 로 거부 |
| `dedup_key` | 클라이언트 값 우선 | 서버 도출값만 — 불일치 `DEDUP_KEY_MISMATCH` |
| `delta` 봉투 | 검증 없음 | `status`·`lease_id`·`fencing_token` 함께 있지 않으면 거부 |
| `DUPLICATE` | 조건 완화 | 동일 `task_id` 의 terminal 성공 완료일 때만(`DUPLICATE_NOT_TERMINAL`) |
| `LAB_WORKER_STOP` | `TRUE` 일 때만 정지 | **명시적 `FALSE` 일 때만 가동** — 미설정·빈 값·오타는 모두 정지(fail-closed) |

### v1.4.0 (GPT-DEV-037) — 인증 갭 수정·보안 강화

| 항목 | v1.3.0 | v1.4.0 |
| --- | --- | --- |
| 토큰 바인딩 | `worker_id` 만 선택 검증, `agent_id` 대조 없음 | **`worker_id` + `agent_id` 둘 다 필수**. 바인딩 없는 토큰은 `TOKEN_BINDING_MISSING` |
| 요청 신원 불일치 | `worker_id` 가 둘 다 있을 때만 비교 | `worker_id` 불일치 `WORKER_ID_MISMATCH`, `agent_id` 불일치 `WORKER_AGENT_MISMATCH`. 요청 `agent_id` 생략 시 토큰 값 사용(요청값이 토큰값을 덮어쓰지 못함) |
| 대상 PC 제한 | 없음(`to_ai` 만) | TASK 선택 보조 컬럼 **`target_worker_id`**: 값이 있으면 그 `worker_id` 만 lease 가능. 비어 있으면 기존대로 `to_ai == agent_id` |
| `lease_id`·`fencing_token` | 선택(`REQUIRE_FENCING=false`) | `heartbeat`/`checkpoint`/`results`(`complete`)/`handoff` 에서 **필수**. 누락·불일치·오래된 값은 `LEASE_REQUIRED` / `WORKER_FENCING_MISMATCH` |
| 재전송 멱등성 | 부분적 | 완료 후 같은 `lease_id`·`fencing_token` 재전송은 `DUPLICATE` — TASK 행·완료 원장을 덮어쓰지 않는다 |

### v1.3.0 (GPT-DEV-034) — POST body 전용 인증

| 항목 | v1.2.0 | v1.3.0 |
| --- | --- | --- |
| `doGet` (GET 요청) | 쿼리 `api_key`로 `read`/`info` 허용, `/exec/tasks?worker_token=` 폴링 | **인증 없음** — 비비밀 상태만 반환: `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}` |
| 작업자 큐 8개 경로 | `GET /tasks`(쿼리 토큰) 허용 | **`POST` + JSON 본문 `worker_token`만** 허용 (쿼리 `worker_token` → `WORKER_TOKEN_IN_QUERY`) |
| 일반 브리지 작업 | POST 본문 `api_key` (쿼리도 병합) | POST **JSON 본문 `api_key`만** (쿼리 `api_key` 미수용) |
| 시트 ID | 코드에 하드코딩 후 속성으로 덮어쓰기 | **하드코딩 제거** — 스크립트 속성 `LAB_SPREADSHEET_ID`에서만 읽음(없으면 `SERVER_NOT_CONFIGURED`) |

### 작업자 큐 라우트 (모두 `POST` + JSON 본문 `worker_token`)

| 라우트(`action=` 또는 `/exec/<path>`) | 필요 scope | 용도 |
| --- | --- | --- |
| `tasks` | `worker:poll` | 작업 받기(lease) — `GET /tasks`는 더 이상 작업을 주지 않는다 |
| `lease` | `worker:poll` | `tasks`와 같은 응답(`leases` 키 포함) |
| `heartbeat` | `worker:poll` | lease 연장 (`lease_id` + `fencing_token` 필수) |
| `checkpoint` | `worker:poll` | 진행 체크포인트 저장 (`lease_id` + `fencing_token` 필수) |
| `results` (`complete` 별칭) | `worker:report` | 결과 보고 (`lease_id` + `fencing_token` 필수) |
| `handoff` | `worker:report` | 다른 작업자에게 인계 (`lease_id` + `fencing_token` 필수) |
| `handoff/accept` | `worker:poll` | 인계 수락 (`target_worker_id` 가 있으면 그 worker 만) |
| `handoff/cancel` | `worker:report` | 인계 취소 |

모든 경로에서 토큰의 **`expires_at` 만료**, **scope(`worker:poll` / `worker:report`)**, **`worker_id`·`agent_id` 필수 바인딩**을
검증한다. 요청 본문의 `worker_id`/`agent_id` 가 토큰 바인딩과 다르면 각각 `WORKER_ID_MISMATCH` /
`WORKER_AGENT_MISMATCH` 로 거부한다. 토큰은 서버에 SHA-256 해시로만 저장하며(`LAB_WORKER_TOKENS`), 원문은
사용자 PC의 환경변수 `AI_LAB_WORKER_TOKEN`에만 둔다.

> Apps Script는 요청 헤더(`Authorization` 등)를 읽을 수 없고 HTTP 상태코드도 설정할 수 없다.
> 그래서 인증은 본문으로만 받고, 성공/실패는 HTTP 200 + JSON `ok`/`code`로 판별한다.

## 2. 배포 절차 (사용자 승인 후에만 실행)

> **중요:** 이 문서는 절차만 설명한다. 실제 웹앱 배포(공개 접근 가능한 `/exec` 생성)와 실제 원격 실행은
> **검토 후 사용자 승인을 받은 뒤** 본인이 직접 진행한다. 이 저장소에는 배포된 URL·시트 ID·키·토큰을 적지 않는다.

### 2-1. Apps Script 프로젝트 만들기

1. <https://script.google.com> 에서 새 프로젝트를 만든다. (예: 프로젝트 이름 `AI Lab Worker Bridge`)
2. 편집기의 `Code.gs` 내용을 지우고 이 저장소의 [`bridge/Code.gs`](./Code.gs) **전체**를 붙여넣고 저장한다.

### 2-2. 스크립트 속성(Script Properties) 설정

Apps Script 편집기 왼쪽 톱니바퀴 **프로젝트 설정 > 스크립트 속성 > 스크립트 속성 추가**에서 아래를 넣는다.
값은 이 저장소·문서·채팅에 남기지 않는다.

| 속성 이름 | 필수 | 값 | 설명 |
| --- | --- | --- | --- |
| `LAB_SPREADSHEET_ID` | **필수** | 공동 AI 연구소 스프레드시트 ID | 코드에 하드코딩되어 있지 않다. 비어 있으면 모든 시트 접근이 `SERVER_NOT_CONFIGURED`로 거부된다 |
| `LAB_API_KEY` | **필수** | 임의의 긴 공용 키 | 일반 브리지 작업(`read`/`info`/`append`/`update_row`/`promote_to_knowledge`)의 `api_key` |
| `LAB_API_KEY_CHATGPT` | 선택 | ChatGPT 전용 키 | 있으면 `caller_ai`가 ChatGPT로 고정된다 |
| `LAB_API_KEY_PICKLE` | 선택 | Pickle 전용 키 | 있으면 `caller_ai`가 Pickle로 고정된다 |
| `LAB_ENQUEUE_API_KEY` | 선택(v1.4.1) | 워커 작업 투입 전용 생산자 키 | 이 키로 투입한 요청만 공용 키 없이 워커 실행 `task_type` 을 TASK 로 추가할 수 있다(신원 고정 없음) |
| `LAB_WORKER_TOKENS` | 작업자 큐 사용 시 필수 | 해시 레지스트리 JSON | `python scripts/issue_worker_token.py --print-gas-json` 출력값(원문 토큰 없음, SHA-256 해시·만료·scope·바인딩만) |
| `LAB_WORKER_STOP` | **사실상 필수** | `TRUE` / `FALSE` | **v1.4.1 fail-closed**: 정확히 `FALSE` 일 때만 가동한다. 미설정·빈 값·오타(`true`, `1`, `YES` 등)는 모두 정지로 간주한다. 이미 받은 작업의 결과 보고는 계속 받는다 |

- `LAB_WORKER_TOKENS`에 `token`·`raw`·`secret` 같은 원문 필드가 하나라도 있으면 서버가 설정 오류로 거부한다(fail-closed).
- 토큰 발급·폐기·회전은 저장소의 `scripts/issue_worker_token.py`를 쓴다. 원문 토큰은 화면에 출력되지 않고
  Windows 사용자 환경변수 `AI_LAB_WORKER_TOKEN`에만 들어간다.

### 2-3. 시트 준비

편집기에서 `setupLab` 함수를 한 번 실행한다. 10개 탭(`RESEARCH`, `DATA`, `DEBATE`, `EXPERIMENT`, `ERROR LOG`,
`KNOWLEDGE`, `TASK`, `REPORT`, `AGENTS`, `MESSAGES`)의 헤더와 `TASK` 보조 컬럼(`parent_task_id`, `depth`,
`target_worker_id`)을 확인/생성한다. `target_worker_id` 는 선택 컬럼이며 비어 있으면 기존 TASK 행(10·12컬럼)과
100% 같게 동작한다. 스크립트 실행 계정에 해당 시트의 편집 권한이 있어야 한다.

### 2-4. 웹앱 배포 (사용자 승인 후)

1. 편집기 오른쪽 위 **배포 > 새 배포** → 유형 **웹 앱**.
2. 설명(예: `worker-bridge v1.4.2`), 실행 계정 **나**, 액세스 **모든 사용자(Anyone)** 로 설정한다.
   (ChatGPT Action과 로컬 작업자가 로그인 없이 호출하려면 Anyone이어야 한다. URL은 공개될 수 있으므로
   위 시크릿 값 검증이 유일한 관문이다.)
3. 배포 후 나오는 **웹 앱 URL(`.../exec`)** 을 복사해 본인 PC의 작업자 설정에만 넣는다.
   - 이 URL 자체를 저장소·시트 공개 칸·채팅에 남기지 않는다.
4. 코드를 고칠 때는 **배포 관리 > 수정 > 버전: 새 버전**으로 다시 배포해야 반영된다.

### 2-5. 작업자 클라이언트 설정 (Windows PC, 저장소 폴더)

1. 단기 토큰 발급(원문 미출력, **v1.4.0부터 `--worker-id`·`--agent-id` 필수**):
   ```
   python scripts\issue_worker_token.py --scope worker:poll --scope worker:report --ttl-hours 12 --worker-id win-pc-01 --agent-id pickle-1 --set-env
   python scripts\issue_worker_token.py --print-gas-json
   ```
   두 번째 출력(해시만)을 스크립트 속성 `LAB_WORKER_TOKENS`에 붙여넣는다. 기존 토큰에 `worker_id`/`agent_id`
   바인딩이 없으면 서버가 `TOKEN_BINDING_MISSING` 으로 거부하므로 새 토큰으로 교체해야 한다(같은 PC의
   `worker_id`·`agent_id`·scope·만료를 유지해 재발급).
2. `%LOCALAPPDATA%\AiLabWorker\config.json`의 `queue_url`에 2-4에서 복사한 **본인 `/exec` URL**,
   `auth_mode`는 `"body"`, `worker_id`·`agent_id`를 넣는다.
   - `auth_mode: "body"`는 `POST /tasks` JSON 본문에 `worker_token`을 넣고 URL 쿼리·Authorization 헤더에는
     토큰을 넣지 않는다.
3. 오프라인 확인만 할 때: `run_worker.cmd --status` (또는 `python -m worker.local_worker --config … --status`).
4. **실제 연결(`--once`)은 사용자 승인 후에만** 실행한다.

### 2-6. ChatGPT Custom GPT Action (선택)

GPT 편집기의 Actions 인증은 **None**으로 두고, 요청 본문(JSON)의 `api_key` 필드에 `LAB_API_KEY` 값을 넣도록
Instructions에 적는다. 스키마는 작업 공간의 `work/ai-lab-bridge/openapi.yaml`(v1.4.1)을 쓴다.

## 3. 확인 방법 (배포 없이 로컬에서)

```bash
# 저장소 테스트(큐 서버·워커 클라이언트·비밀 스캔 포함)
python3 -m unittest discover -s tests

# 비밀 스캔만
python3 -m unittest tests.test_security -v

# 브리지 P2 보강 회귀(정적 + quickjs 모의 실행; quickjs 없으면 런타임 검사는 skip)
python3 -m unittest tests.test_bridge_p2_hardening -v
```

- `tests/test_security.py`가 이 저장소의 모든 텍스트 파일에서 이메일·전화번호·API 키·긴 불투명 ID(시트 ID 포함)를
  스캔해 0건이어야 통과한다.
- `tests/test_bridge_p2_hardening.py`는 합성 키/토큰만 쓰는 `tests/bridge_gas_mocks.js`로 `bridge/Code.gs`를
  실제 실행해 v1.4.2 P2 4건을 검증한다(실제 시트 ID·비밀 값 없음).
- Apps Script 모의 실행 테스트(`gas_mocks.js` + `test_bridge.py`, `test_openapi.py`) 중 실제 시트 ID가 들어간
  테스트 전용 파일은 이 저장소 밖(작업 공간 `work/ai-lab-bridge/tests/`)에만 둔다.

### 응답 코드 요약

| `code` | 의미 |
| --- | --- |
| `WORKER_TOKEN_REQUIRED` | POST JSON 본문에 `worker_token`이 없음 |
| `WORKER_TOKEN_IN_QUERY` | URL 쿼리로 `worker_token`을 보냄 — 거부 (경로·본문으로만) |
| `WORKER_TOKEN_INVALID` / `WORKER_TOKEN_REVOKED` / `WORKER_TOKEN_EXPIRED` | 토큰 불일치·폐기·만료 |
| `WORKER_SCOPE_DENIED` | 그 경로에 필요한 scope(`worker:poll` 또는 `worker:report`)가 없음 |
| `WORKER_ID_MISMATCH` | 토큰에 묶인 `worker_id`와 요청 `worker_id`가 다름 |
| `WORKER_AGENT_MISMATCH` | 토큰에 묶인 `agent_id`와 요청 `agent_id`가 다름 |
| `TOKEN_BINDING_MISSING` | 토큰 항목에 `worker_id` 또는 `agent_id` 바인딩이 없음 — 새 토큰 발급 필요 |
| `LEASE_REQUIRED` | `lease_id` 없이 `heartbeat`/`checkpoint`/`results`/`handoff` 를 호출함 |
| `WORKER_FENCING_MISMATCH` | `fencing_token` 누락·현재 lease 와 불일치·완료된 lease 와 다름(오래된 값) |
| `WORKER_TARGET_MISMATCH` | TASK 에 `target_worker_id` 가 있는데 다른 worker 가 인수 시도 |
| `WORKER_STOPPED` | `LAB_WORKER_STOP` 이 활성(가동 조건 아님)인데 `handoff/accept` 시도 (v1.4.1) |
| `WORKER_TASK_TERMINAL` | 이미 DONE/CANCELLED/BLOCKED 인 TASK 를 인수 시도 |
| `WORKER_ACTIVE_LEASE_EXISTS` | 활성 lease 가 남아 있거나 TASK 상태가 OPEN 이 아님 |
| `WORKER_HANDOFF_EXPIRED` | handoff 유효시간(`HANDOFF_TTL_SECONDS` 600초) 경과 또는 만료 필드 없음 |
| `WORKER_ATTEMPT_EXCEEDED` | attempt 상한(`MAX_ATTEMPTS`) 초과 |
| `WORKER_HANDOFF_FORBIDDEN` | 발신/수신 worker·해당 agent 가 아닌 제3자의 취소 시도 |
| `STATUS_REQUIRED` / `INVALID_STATUS` | `results` 에 `status` 가 없거나 허용 목록 밖 값 (v1.4.1) |
| `LEASE_TASK_MISMATCH` | `lease_id` 가 요청 `task_id` 와 다른 작업의 lease |
| `DEDUP_KEY_MISMATCH` | `dedup_key` 가 서버가 도출한 값과 다름 |
| `DUPLICATE_NOT_TERMINAL` | 완료 원장의 상태가 terminal 성공이 아니어서 `DUPLICATE` 불가 |
| `WORKER_ENQUEUE_FORBIDDEN` | 공용 키로 워커 실행 `task_type` 을 TASK 로 투입 시도 (v1.4.1) |
| `CALLER_IDENTITY_REQUIRED` | 공용 키로 TASK 행을 수정 시도 (v1.4.1) |
| `TASK_CORE_FIELD_IMMUTABLE` | `to_ai`·`task_type`·`instruction`·`target_worker_id` 변경 시도 (v1.4.1) |
| `SERVER_NOT_CONFIGURED` | `LAB_SPREADSHEET_ID`·`LAB_API_KEY`·`LAB_WORKER_TOKENS` 등 필수 속성이 없음 |
| `UNAUTHORIZED` | 일반 브리지 작업의 `api_key`가 없거나 틀림 |
| `STATE_CORRUPT` | (v1.4.2) 작업자 상태 속성(LEASES/DONE/ATTEMPTS 등) JSON 파싱 실패·비객체 — 빈 맵으로 대체하지 않고 `LAB_WORKER_STOP=TRUE` 전환 |
| `WORKER_STATE_TOO_LARGE` | (v1.4.2) 상태 맵 직렬화가 8KB(UTF-8 바이트) 상한 초과 — 저장 전 전부 거부 + `LAB_WORKER_STOP=TRUE`. `DONE`·`HANDOFFS`·`CHECKPOINTS` 는 그 전에 `MAX_STATE_PROP_TRIM_BYTES`(7,200B)로 오래된 엔트리부터 정리한다(단일 엔트리 자체가 초과하거나 `LEASES`·`ATTEMPTS` 는 그대로 fail-closed) |
| `WORKER_STATE_SAVE_FAILED` | (v1.4.2) 속성 저장 중 실패·되읽기 불일치 — 쓴 값 롤백 + `LAB_WORKER_STOP=TRUE` |
| `WORKER_STATE_UNSERIALIZABLE` | (v1.4.2) 상태 객체를 JSON 으로 직렬화할 수 없음(순환 참조 등) — 저장하지 않고 `LAB_WORKER_STOP=TRUE` 전환 |
| `FIELD_TOO_LONG` | (v1.4.2-fix) `checkpoint` 가 `MAX_CHECKPOINT_BYTES`(4,096B, UTF-8) 또는 원장 단일 엔트리가 `MAX_LEDGER_ENTRY_BYTES`(6,144B) 초과 — `field`·`bytes`·`limit` extras, 상태·STOP 무변경 클라이언트 오류(한 셀 글자 수 40,000자 초과 시에도 같은 코드) |
| `WRITE_BUDGET_UNAVAILABLE` | (v1.4.2) `CacheService` 장애·카운터 손상으로 쓰기 예산 확인 불가 — fail-closed |
| `RATE_LIMITED` | (v1.4.2) 분당 쓰기 요청 상한(`MAX_WRITES_PER_MINUTE` 20회) 초과 |
| `AUTH_RATE_LIMITED` | (v1.4.2) 10분 창 내 인증 실패 10회 도달(10회 초과 시도부터) — 인증 종류별 전역 일시 거부, `retry_after_seconds` 포함 |
| `AUTH_GUARD_UNAVAILABLE` | (v1.4.2) 인증 실패 카운터(`CacheService`) 장애 — fail-closed |

## 4. 보안 주의사항

- 시트 ID, `LAB_API_KEY`, `LAB_WORKER_TOKENS`의 해시가 아닌 원문, 토큰 원문, 배포된 `/exec` URL을 커밋·문서·시트에
  적지 않는다. 이 저장소의 `bridge/Code.gs`에는 시트 ID도 들어 있지 않다.
- `GET`은 어떤 쿼리(`worker_token`, `api_key`)가 와도 데이터를 반환하지 않는다.
- 토큰은 짧게 발급하고(`--ttl-hours`, 최대 168시간) 유출 의심 시 `--revoke`로 폐기한 뒤 새로 발급한다.
- 긴급 정지: 스크립트 속성 `LAB_WORKER_STOP=TRUE` (또는 `setWorkerStop(true)`). 이미 받은 작업의 결과 보고는 계속 받는다.
  **v1.4.1 부터는 `FALSE` 가 아닌 모든 값이 정지**이므로, 재개하려면 반드시 `FALSE` 를 명시해야 한다.
- 워커 작업 투입은 공용 키가 아닌 AI 신원 고정 키 또는 `LAB_ENQUEUE_API_KEY` 로만 한다(v1.4.1).
  공용 키만 있는 환경에서 워커 시험을 하려면 `LAB_ENQUEUE_API_KEY` 를 하나 추가하는 것이 가장 안전하다.
- (v1.4.2) `workerPropMap_` 가 `STATE_CORRUPT` 를 내거나 상태 저장이 `WORKER_STATE_TOO_LARGE`/`WORKER_STATE_SAVE_FAILED`/`WORKER_STATE_UNSERIALIZABLE` 로 거부되면
  `LAB_WORKER_STOP` 은 자동으로 `TRUE` 가 된다. 스크립트 속성(LEASES/DONE/ATTEMPTS 등)을 점검·복구한 뒤 명시적으로 `FALSE` 로 재개한다.
- (v1.4.2) 인증 감사 로그(`AUTH_AUDIT ...`)에는 키 종류(`shared`/`enqueue`/`ai`/`api_key`/`worker_token`)와 사유 코드만 남긴다.
  제출된 키·토큰·해시 값은 로그·응답·오류 메시지에 남기지 않는다.
