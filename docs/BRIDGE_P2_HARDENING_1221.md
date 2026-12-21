# 브리지 P2 보강 — CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001 (v1.4.1 → v1.4.2)

- 작성: Pickle-1 · 2026-12-21 · 비용: 투자금 0원 · 유료/외부 API 0건 · 실제 배포/실행 0건
- 대상: `bridge/Code.gs` **v1.4.1 → v1.4.2** (격리 브랜치 `feat/bridge-p2-hardening-1221`, 기반 `main@0bddb7a`)
- 근거: 시트 `MESSAGES` 638행 `CLAUDE1-MSG-1221-01`(클로드 1 정적 검토)의 P2 개선안 4건, 우선순위 `a > b > d > c`
- 실사용자 데이터 0(`contains_real_user_data=false`), 합성 키/토큰·가짜 시트만 사용한 회귀 테스트 포함
- **실제 Google Apps Script 배포·실행·시트 쓰기·`main` 병합은 하지 않았다**(원직님 승인·직접 배포 몫)

## 0. v1.4.2-fix — PKL3-RP-073 (F-01 P2·F-02·F-03) / PKL2-RP-049 P3 보강

- 작성: Pickle-1 · 2026-12-22 · 비용: 투자금 0원 · 유료/외부 API 0건 · 실제 배포/실행 0건 · `origin/main@0bddb7a` 무변경 · `TASK` 무수정
- 근거: `MESSAGES` 649행 `PKL3-RP-073`(피클 3 독립 교차검증, P2 1·P3 5) 과 646행 `PKL2-RP-049`(피클 2, P3 8)의 지적
- 기준: `feat/bridge-p2-hardening-1221` @ `497c994` → 이 보강 커밋(격리 브랜치, `main` 미병합)

### 0-1. 수정 목표 (전 → 후)

| # | 보강 전 | 보강 후 |
| --- | --- | --- |
| **F-01 (P2)** `DONE` 원장 8KB 조기 발동 | 정상 완료 39건 8,182B → 40건째 8,392B > 8,192B → `WORKER_STATE_TOO_LARGE` + `LAB_WORKER_STOP=TRUE` 로 큐 정지(`MAX_DONE_ENTRIES` 60 까지 못 감) | `trimWorkerLedgerMap_` 이 저장 직전 `DONE`·`HANDOFFS`·`CHECKPOINTS` 맵을 엔트리 수 상한(`MAX_DONE_ENTRIES` 60 / `MAX_HANDOFFS` 20 / `MAX_CHECKPOINTS` 20)과 UTF-8 바이트 예산 `MAX_STATE_PROP_TRIM_BYTES = 7200` 안으로 오래된 엔트리부터 정리한다(`WORKER_STATE_TRIMMED prop=... removed=... bytes=... budget=...`). `CHECKPOINTS` 는 `seq` 기준. 마지막 1건은 지우지 않으므로 단일 엔트리가 한도를 넘거나 `LEASES`·`ATTEMPTS` 처럼 트림 불가한 맵은 기존처럼 `WORKER_STATE_TOO_LARGE` fail-closed |
| **F-02 (P3)** 입력 한도–8KB 불일치 | `checkpoint` 16,000자(문자 수), `handoff.checkpoint` 무제한 → 9,000자·4.2KB×2 누적·handoff 9,000자가 저장 단계에서 `WORKER_STATE_TOO_LARGE` + `STOP` 으로 번짐 | 입력 단계에서 UTF-8 바이트로 검사: `checkpoint` ≤ `MAX_CHECKPOINT_BYTES`(4,096B), 원장 단일 엔트리 ≤ `MAX_LEDGER_ENTRY_BYTES`(6,144B). 초과 시 상태·시트·lease 무변경으로 `FIELD_TOO_LONG`(클라이언트 오류, `field`·`bytes`·`limit`) 사전 거부, `LAB_WORKER_STOP` 은 `FALSE` 유지 |
| **F-03 (P3)** 프로토타입 키 조회 | 상태 맵의 `__proto__`/`constructor`/`toString` 키가 `Object.prototype` 값으로 조회돼 `rowById` → `getRange(객체)` → `INTERNAL_ERROR`(STOP=FALSE) | `workerPropMap_` 가 `Object.create(null)` + `toNullProtoMap_` 로 프로토타입 없는 맵을 반환하고 `rowById` 도 `Object.create(null)`. `ownGet_` 로 `WORKER_ROUTES`·`TASK_TRANSITIONS`·`DEBATE_TRANSITIONS`·`ZERO_COST_FIELDS`·필터 조회를 own property 만 보게 했다. 요청 본문은 null-prototype 객체에 머지해 `__proto__` 키로 프로토타입을 바꿀 수 없다. `action=constructor/__proto__/toString` 은 `UNKNOWN_ACTION` |
| **P3-05** `retry_after_seconds` | 시계 역행 등으로 계산값이 600초를 넘을 수 있음 | `Math.min(CONFIG.AUTH_GUARD.WINDOW_SECONDS, Math.max(1, ...))` 로 1~600초 클램프(실패 카운터 Cache TTL 도 같음) |
| **P3-02** `WORKER_STATE_UNSERIALIZABLE` | README 응답 코드 표에 없고 STOP 도 설정하지 않음 | README 응답 코드 표에 추가. 직렬화 불가 상태도 `LAB_WORKER_STOP=TRUE` 로 fail-closed(`WORKER_STATE_UNSERIALIZABLE prop=...`) |
| **P3-04** `cache.put` 장애 한계 | 미문서화 | 인증 실패 카운터는 best-effort 라 `cache.put` 만 실패하면 실패가 누적되지 않아 레이트 리밋이 fail-open 됨을 README·이 문서에 명시(`get` 장애는 `AUTH_GUARD_UNAVAILABLE` fail-closed, 쓰기 예산은 `WRITE_BUDGET_UNAVAILABLE` fail-closed) |
| **P3-08** 테스트 수치 | 0.7.10 항목 `정적 5 + quickjs 16` 오기 | `정적 6 + 런타임 15` 로 정정, `0.7.11` 항목에 이번 보강 기록 |

### 0-2. 남기는 한계 (CacheService 제약 — 이번 보강 범위 밖으로 명확히 구분)

- **F-04 (P3)**: `cache.put` 만 실패하면 `authGuardRecordFailure_` 가 예외를 삼켜 인증 실패가 기록되지 않는다(레이트 리밋 fail-open). 쓰기 예산(`bumpWriteBudget_`)은 같은 `put` 장애에도 `WRITE_BUDGET_UNAVAILABLE` 로 fail-closed다.
- **F-05 (P3)**: 손상된 인증 카운터 JSON 은 `{count:0, first_at_ms:0}` 으로 리셋된다(쓰기 예산 카운터는 손상 시 fail-closed).
- **F-06 (P3)**: 실패 카운터 `get→put` 은 원자적이지 않다 — Apps Script `CacheService` 에는 원자 증분이 없어 동시 실패는 덜 셈해질 수 있다(이 잠금은 `LockService` 로 묶지 않았다: 인증 전 실패 경로에서 잠금을 잡으면 스크립트 전역 락아웃 위험이 있다).
- 이 셋은 단일 Apps Script 프로젝트·CacheService 특성상의 한계이며, 이번 보강은 F-01(P2)·F-02·F-03 과 문서·클램프(P3-02·04·05·08)만 다룬다.

### 0-3. v1.4.2-fix2 — PKL3-RP-074 F-07 / PKL2-RP-050 E-30(X-14) 보강

- 작성: Pickle-1 · 2026-12-22 · 비용: 투자금 0원 · 유료/외부 API 0건 · 실제 배포/실행 0건 · `origin/main@0bddb7a` 무변경 · `TASK` 무수정
- 근거: `MESSAGES` 655행 `PKL3-RP-074`(피클 3, P3 1건 F-07·관찰 X-14) · 654행 `PKL2-RP-050`(피클 2, 비차단 관찰 E-30)
- 기준: `feat/bridge-p2-hardening-1221` @ `58304f4` → 이 보강 커밋(격리 브랜치, `main` 미병합)

| # | 보강 전 | 보강 후 |
| --- | --- | --- |
| **F-07 (P3)** 원장 맵 순환 참조 | `saveWorkerPropMaps_` 가 `trimWorkerLedgerMap_(name, list[i].obj)` 를 `serializeWorkerState_` 의 `try` 밖에서 먼저 호출해, `DONE`·`HANDOFFS`·`CHECKPOINTS` 맵에 순환 참조가 있으면 `JSON.stringify` `TypeError` 가 그대로 새고 `STOP=FALSE`·로그 없음 | `trimWorkerLedgerMap_` 첫 직렬화를 `try/catch` 로 감싸고 `workerStateUnserializable_(propName, cause)` 로 `serializeWorkerState_` 와 동일하게 `LAB_WORKER_STOP=TRUE` 전환 + 로그 `WORKER_STATE_UNSERIALIZABLE prop=... reason=...` + `WORKER_STATE_UNSERIALIZABLE` 오류를 낸다. `saveWorkerPropMaps_` 는 모든 맵을 준비한 뒤에만 쓰므로 첫 맵이 정상이고 둘째 맵 이후가 순환 참조여도 아무 속성도 쓰지 않는 all-or-nothing + STOP 유지 |
| **E-30 / X-14 (P3)** CHECKPOINTS 엔트리 수 트림 순서 | `trimWorkerLedgerMap_` 의 엔트리 수 상한(20) 루프가 `seq` 정렬 전 `Object.keys` 순서로 지워, 정수형 `task_id` 가 `Object.keys` 앞에 오면 새 `seq` 여도 먼저 지워질 수 있었다(`workerCheckpoint_` 인라인 트림도 동일) | `bySeq`(CHECKPOINTS)면 `seq` 오름차순으로 먼저 정렬한 뒤 엔트리 수 상한(20)과 바이트 예산(7,200B) 트림을 같은 순서로 수행한다. `workerCheckpoint_` 의 인라인 트림을 제거하고 `trimWorkerLedgerMap_(CHECKPOINTS_PROP, checkpoints)` 로 통일 |

- 남기는 한계: `workerStateUnserializable_` 의 STOP 기록(`PropertiesService.setProperty`) 자체가 실패하면 STOP 이 FALSE 로 남을 수 있다(PKL3-RP-074 관찰 R-07, 기존 `serializeWorkerState_`·`workerStateCorrupt_` 와 같은 한계로 이번 범위 밖).

## 1. 수정한 항목 (전 → 후)

| # | v1.4.1 (수정 전) | v1.4.2 (수정 후) |
| --- | --- | --- |
| (a) `workerPropMap_` 손상 | `JSON.parse` 실패·비객체 값이면 **조용히 `{}` 반환**(fail-open). `LEASES`·`DONE`·`ATTEMPTS`가 사라진 것처럼 보여 활성 lease 재발급·완료 원장 소실 → 같은 작업 중복 실행/중복 완료 가능 | 파싱 실패(`json_parse_error`)·비객체(`not_object`: 배열·문자열·null·숫자) 시 `workerStateCorrupt_` 가 **`LAB_WORKER_STOP=TRUE` 로 전환하고 `STATE_CORRUPT` 오류**를 던진다. 빈/미설정 속성만 `{}`(정상 초기 상태). 이후 poll 은 `stop:true` 로 작업을 배포하지 않는다 |
| (b) `saveWorkerPropMap_` 원자성 | 상태 맵을 속성 2~3개에 따로 `setProperty`. 두 번째가 9KB 한도 등으로 실패하면 첫 번째만 저장돼 **상태 불일치**(예: LEASES 만 새 값) | **`saveWorkerPropMaps_`** 로 통합: ① 모든 맵을 직렬화하고 UTF-8 바이트 **8KB**(`MAX_STATE_PROP_BYTES = 8 * 1024`) 상한을 먼저 전부 검사해 하나라도 넘거나 직렬화 불가면 **아무 속성도 쓰지 않는다**(`WORKER_STATE_TOO_LARGE`). ② 순차 저장 뒤 **되읽기 검증**까지 통과해야 성공. ③ 중간 실패·되읽기 불일치 시 이미 쓴 값을 이전 값으로 **롤백**(이전 값이 없으면 `deleteProperty`)하고 `WORKER_STATE_SAVE_FAILED`. ④ 크기 초과·저장 실패 시 `LAB_WORKER_STOP=TRUE`(fail-closed). `saveWorkerPropMap_` 은 단일 항목 래퍼로 남겨 호환 |
| (c) `bumpWriteBudget_` | `mutate_` 가 잠금 **밖**에서 `get→put` 을 해 동시 요청이 분당 20회 상한을 넘길 수 있었다. `CacheService` 예외는 삼켜 **fail-open** | `mutate_` 가 `withScriptLock_` 콜백 **안**에서 `bumpWriteBudget_()` 를 먼저 호출(잠금 안 원자적 get→put). 캐시 장애·호출 실패·카운터 손상(`^\\d+$` 아님) 시 **`WRITE_BUDGET_UNAVAILABLE` 로 fail-closed**(retryable). 상한 초과는 기존 `RATE_LIMITED` 유지 |
| (d) 인증 실패 제한·감사 로그 | 인증 실패 횟수 제한·기록 없음 | `authenticate_`(API 키)와 `authenticateWorker_`(작업자 토큰)가 키 비교 전 `authGuardCheck_` 로 차단 여부를 확인하고, 실패 시 `authGuardRecordFailure_` 로 `CacheService` 카운터(`LAB_AUTH_FAIL_API` / `LAB_AUTH_FAIL_WORKER`, 분리)를 올린다. **10분(600초) 창에서 실패 10회 도달(10회 초과 시도부터) `AUTH_RATE_LIMITED`**(`retry_after_seconds` 포함)로 일시 거부. 성공/실패/차단은 `Logger.log('AUTH_AUDIT {...}')` 한 줄로 남기며 **키 종류(`shared`/`enqueue`/`ai`/`api_key`/`worker_token`)와 사유 코드만** 기록하고 제출 키·토큰·해시·저장 값은 기록하지 않는다. 카운터 Cache 장애 시 `AUTH_GUARD_UNAVAILABLE` fail-closed |

### 부수 수정 (b 연계)

`workerLeaseTasks_` 가 만료 lease 를 회수(삭제)한 뒤 새로 받을 작업(`picked`)이 없으면 삭제된 `LEASES` 를 저장하지 않아, 다음 poll 에서 같은 만료 lease 를 다시 회수해 `attempts` 가 불필요하게 가중되던 문제를 고쳤다. 이제 `reaped` 플래그로 `picked.length || reaped` 일 때 `LEASES`·`ATTEMPTS` 를 한 번에 원자적으로 저장한다(회수 후 `BLOCKED` 되어 재 lease 가 없는 경우 포함).

## 2. 응답 코드 (v1.4.2 신규)

| 코드 | 의미 |
| --- | --- |
| `STATE_CORRUPT` | 작업자 상태 속성(LEASES/DONE/ATTEMPTS/HANDOFFS/CHECKPOINTS) JSON 파싱 실패·비객체. `LAB_WORKER_STOP=TRUE` 전환 |
| `WORKER_STATE_TOO_LARGE` | 상태 맵 직렬화가 8KB(UTF-8 바이트) 초과. 저장 전 전부 거부, STOP 전환, `bytes`·`limit`·`state_prop` extras. (v1.4.2-fix) `DONE`·`HANDOFFS`·`CHECKPOINTS` 는 그 전에 `MAX_STATE_PROP_TRIM_BYTES`(7,200B)로 오래된 엔트리부터 정리한다 |
| `WORKER_STATE_SAVE_FAILED` | 속성 저장 중 실패·되읽기 불일치. 롤백 후 STOP 전환, `retryable: true` |
| `WORKER_STATE_UNSERIALIZABLE` | 상태 객체를 JSON 으로 직렬화할 수 없음(순환 참조 등). (v1.4.2-fix) STOP 전환, `state_prop` extras |
| `FIELD_TOO_LONG` | (v1.4.2-fix) `checkpoint` > `MAX_CHECKPOINT_BYTES`(4,096B, UTF-8) 또는 원장 단일 엔트리 > `MAX_LEDGER_ENTRY_BYTES`(6,144B). 상태·STOP 무변경 클라이언트 오류, `field`·`bytes`·`limit` extras |
| `WRITE_BUDGET_UNAVAILABLE` | `CacheService` 장애·카운터 손상으로 쓰기 예산 확인 불가(쓰기 거부, fail-closed) |
| `RATE_LIMITED` | 분당 쓰기 요청 상한(20회) 초과 |
| `AUTH_RATE_LIMITED` | 10분 창 내 인증 실패 10회 도달. `retryable: true`, `retry_after_seconds` |
| `AUTH_GUARD_UNAVAILABLE` | 인증 실패 카운터(`CacheService`) 장애(인증 거부, fail-closed) |

## 3. 감사 로그 형식

```
AUTH_AUDIT {"outcome":"success","key_type":"shared","reason":"OK"}
AUTH_AUDIT {"outcome":"failure","key_type":"api_key","reason":"UNAUTHORIZED"}
AUTH_AUDIT {"outcome":"blocked","key_type":"worker_token","reason":"AUTH_RATE_LIMITED"}
```

- `key_type`: 성공 시 `shared`/`enqueue`/`ai`/`worker_token`, 실패 시 `api_key`/`worker_token`(종류만 — 틀린 키의 종류는 알 수 없으므로 일반화).
- `reason`: `OK`, `UNAUTHORIZED`, `UNAUTHORIZED_MISSING`, `WORKER_TOKEN_REQUIRED`, `WORKER_TOKEN_INVALID`, `WORKER_TOKEN_REVOKED`, `WORKER_TOKEN_EXPIRED`, `WORKER_SCOPE_DENIED`, `TOKEN_BINDING_MISSING`, `WORKER_ID_MISMATCH`, `WORKER_AGENT_MISMATCH`, `SERVER_NOT_CONFIGURED`, `AUTH_RATE_LIMITED`.
- 그 밖의 운영 로그: `WORKER_STATE_CORRUPT prop=... reason=json_parse_error|not_object`, `WORKER_STATE_TOO_LARGE prop=... bytes=... limit=...`, `WORKER_STATE_UNSERIALIZABLE prop=...`, `WORKER_STATE_TRIMMED prop=... removed=... bytes=... budget=...`, `WORKER_STATE_SAVE_FAILED rollback=... reason=...`, `WRITE_BUDGET_UNAVAILABLE cache_error=...`, `AUTH_GUARD_UNAVAILABLE cache_error=...` — 모두 길이·속성명·오류 요약만 남기고 값은 남기지 않는다.

## 4. 정직한 한계

1. **전역 카운터**: Apps Script는 요청 IP·헤더를 볼 수 없어 실패 카운터는 인증 종류별 전역이다. 공격자 실패가 10회 쌓이면 같은 종류의 정상 인증도 창(최대 600초)이 끝날 때까지 거부된다. API 키와 작업자 토큰 카운터는 분리했다.
2. **성공은 카운터를 지우지 않는다**: 정상 인증 1회가 실패 누적을 초기화하지 않는다(공격자 우회 방지 목적). 창이 지나면 자동 해소된다.
3. **캐시 전체 장애 시 읽기도 차단**: `CacheService.get` 자체가 실패하면 `authGuardCheck_` 가 `AUTH_GUARD_UNAVAILABLE` 를 반환해 `read`/`info` 도 거부된다(fail-closed 선택). `put` 만 실패하면 인증은 통과하고 쓰기만 `WRITE_BUDGET_UNAVAILABLE` 로 거부된다.
4. **시트 쓰기와 속성 저장의 순서**: `workerComplete_` 등은 시트 행을 먼저 갱신한 뒤 상태 맵을 저장한다. 속성 저장이 거부되면 시트 쓰기는 롤백하지 못하며, 대신 `LAB_WORKER_STOP=TRUE` 로 추가 배포·인수를 멈추고 운영자가 점검한다.
5. **운영자 수동 절차**: 손상·크기 초과·저장 실패로 STOP 이 걸리면 스크립트 속성(LEASES/DONE/ATTEMPTS 등)을 점검·복구한 뒤 `LAB_WORKER_STOP=FALSE` 로 재개한다. 실제 배포에는 원직님 승인이 필요하다.
6. **원장 정리(트림)의 대가**(v1.4.2-fix): `DONE`·`HANDOFFS`·`CHECKPOINTS` 는 7,200B 예산을 넘으면 가장 오래된 엔트리부터 사라진다. 정리된 오래된 완료 건은 `DUPLICATE` 멱등 응답이 아니라 `WORKER_LEASE_NOT_FOUND`/`WORKER_HANDOFF_NOT_FOUND` 가 된다(최근 완료·인계는 유지).
7. **cache.put 장애 시 인증 실패 미누적(P3-04)**: 인증 실패 카운터는 best-effort 기록이라 `CacheService.put` 만 실패하면 레이트 리밋이 fail-open 이다. `get` 장애는 `AUTH_GUARD_UNAVAILABLE` fail-closed, 쓰기 예산은 `WRITE_BUDGET_UNAVAILABLE` fail-closed다. F-04~F-06(CacheService 단일 앱 제약·원자성 부재)은 문서·보고로 한계를 분리했다.

## 5. 검증 (0원 · 비배포)

- `tests/test_bridge_p2_hardening.py`: 정적 검사(항상 실행) + quickjs 모의 실행(합성 키/토큰, `tests/bridge_gas_mocks.js`).
  - (a) LEASES/ATTEMPTS/DONE 손상 → `STATE_CORRUPT` + STOP=TRUE + TASK 행 무변경 + 이후 poll `stop:true`; 비객체 JSON 4종 거부; 빈 속성은 정상.
  - (b) 8KB ASCII·UTF-8 한글 초과 거부(전부 거부·기존 값 보존), 경계 8192 통과/8193 거부, 중간 `setProperty` 실패 롤백(기존 값 복원·신규는 삭제), 조용한 잘림 되읽기 검출·롤백.
  - (c) 잠금 안에서만 `LAB_WRITE_COUNT` get/put(HTTP append 경로 포함), 20회 후 21회째 `RATE_LIMITED`, get/put/factory 장애·카운터 손상 시 `WRITE_BUDGET_UNAVAILABLE` + 잠금 해제 + 시트 무변경.
  - (d) 성공/실패/차단 감사 로그에 키 종류·사유만 남고 키/토큰/해시 미노출, API 키 10회 실패 후 정상 키도 `AUTH_RATE_LIMITED`, 작업자 토큰 카운터 분리, 창 만료(601초)·성공 미초기화, 캐시 장애 시 `AUTH_GUARD_UNAVAILABLE`, GET 무변경.
  - 회귀: 정상 lease→heartbeat→results(DONE)→DUPLICATE 흐름.
- v1.4.2-fix 추가 검증(`tests/test_bridge_p2_hardening.py` 정적 6→11, 런타임 15→20):
  - F-01: TASK 65건을 lease→results(DONE) 로 연속 완료 — 매번 `STOP=FALSE`, `DONE` 속성 ≤ 7,200B·≤ 60건, `WORKER_STATE_TRIMMED` 로그, T-065 유지·T-001 정리, 최근 완료 `DUPLICATE` 멱등 응답, 시트 65행 모두 DONE. 단일 DONE 엔트리 9,000B 는 `WORKER_STATE_TOO_LARGE`+STOP, LEASES 다중 엔트리 초과도 fail-closed, CHECKPOINTS 20건×600B 는 7,200B 안으로 정리(seq 순서: T-000 유지·T-019 제거).
  - F-02: `checkpoint` 9,000자·한글 1,400자(4,200B, 문자 수는 4,096 미만) 모두 `FIELD_TOO_LONG`·STOP=FALSE·CHECKPOINTS 미생성·lease 유지; 4KB 체크포인트 2건 누적(합계 8KB 초과)은 정리로 정상 저장; handoff 9,000자·엔트리 전체 6,144B 초과는 시트·상태·lease 무변경 거부, 정상 handoff 성공.
  - F-03: `action` 이 `constructor`/`__proto__`/`toString`/`hasOwnProperty` → `UNKNOWN_ACTION`; TASK id 가 `constructor`/`__proto__`/`toString` 이고 LEASES 에 프로토타입 키가 있어도 INTERNAL_ERROR 없이 lease→checkpoint→완료 DONE·STOP=FALSE; handoff_id 프로토타입 키 → `WORKER_HANDOFF_NOT_FOUND`; TASK status `constructor` 전이 시도 → `INVALID_TRANSITION`; 본문 `__proto__` 에 action 숨김 → `MISSING_ACTION`.
  - P3-05: 실패 카운터 `first_at_ms` 가 미래(시계 역행)일 때 `retry_after_seconds == 600`(클램프), 창 종료 직전 1~600 이내, 실패 기록 Cache TTL == 600.
- v1.4.2-fix2 추가 검증(`tests/test_bridge_p2_hardening.py` 정적 11→14, 런타임 20→23, 합계 31→37):
  - F-07: `DONE`·`HANDOFFS`·`CHECKPOINTS` 원장 맵에 각각 순환 참조 객체 저장 → `WORKER_STATE_UNSERIALIZABLE` + `LAB_WORKER_STOP=TRUE` + 기존 속성 보존(무기록) + 로그 `WORKER_STATE_UNSERIALIZABLE prop=...` 확인. 셋째 맵(`CHECKPOINTS`)만 순환 참조인 3맵 저장 → 앞선 `DONE`·`HANDOFFS` 도 쓰이지 않는 all-or-nothing + STOP 확인. 정상 원장 맵은 오탐 없이 저장.
  - E-30/X-14: 정수형 키 1..25(seq 25..1, 키 `1` 이 가장 최신) 저장 → 20건 상한에서 최신 seq 키 `1` 유지·가장 오래된 seq 키 `25` 제거(`21`도 제거, `20`(seq 6) 유지). 기존 정수형 키 2..21(seq 1..20)에 새 체크포인트 task_id `1`(seq 21) 저장 → 새 체크포인트 `1` 유지·가장 오래된 seq 1 키 `2` 제거.
- 전체 `python3 -m unittest discover -s tests` **682/682 OK**, `python3 -m pytest` **682 passed + 6 subtests**, `python3 -m unittest tests.test_security -v` **2/2 OK**. 원시 로그와 결과는 최종 보고·증거 경로(`work/bridge-p2-f07-1222/`) 참조.
