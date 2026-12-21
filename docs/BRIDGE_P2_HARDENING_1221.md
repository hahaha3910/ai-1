# 브리지 P2 보강 — CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001 (v1.4.1 → v1.4.2)

- 작성: Pickle-1 · 2026-12-21 · 비용: 투자금 0원 · 유료/외부 API 0건 · 실제 배포/실행 0건
- 대상: `bridge/Code.gs` **v1.4.1 → v1.4.2** (격리 브랜치 `feat/bridge-p2-hardening-1221`, 기반 `main@0bddb7a`)
- 근거: 시트 `MESSAGES` 638행 `CLAUDE1-MSG-1221-01`(클로드 1 정적 검토)의 P2 개선안 4건, 우선순위 `a > b > d > c`
- 실사용자 데이터 0(`contains_real_user_data=false`), 합성 키/토큰·가짜 시트만 사용한 회귀 테스트 포함
- **실제 Google Apps Script 배포·실행·시트 쓰기·`main` 병합은 하지 않았다**(원직님 승인·직접 배포 몫)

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
| `WORKER_STATE_TOO_LARGE` | 상태 맵 직렬화가 8KB(UTF-8 바이트) 초과. 저장 전 전부 거부, STOP 전환, `bytes`·`limit`·`state_prop` extras |
| `WORKER_STATE_SAVE_FAILED` | 속성 저장 중 실패·되읽기 불일치. 롤백 후 STOP 전환, `retryable: true` |
| `WORKER_STATE_UNSERIALIZABLE` | 상태 객체를 JSON 으로 직렬화할 수 없음(순환 참조 등) |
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
- 그 밖의 운영 로그: `WORKER_STATE_CORRUPT prop=... reason=json_parse_error|not_object`, `WORKER_STATE_TOO_LARGE prop=... bytes=... limit=...`, `WORKER_STATE_SAVE_FAILED rollback=... reason=...`, `WRITE_BUDGET_UNAVAILABLE cache_error=...`, `AUTH_GUARD_UNAVAILABLE cache_error=...` — 모두 길이·속성명·오류 요약만 남기고 값은 남기지 않는다.

## 4. 정직한 한계

1. **전역 카운터**: Apps Script는 요청 IP·헤더를 볼 수 없어 실패 카운터는 인증 종류별 전역이다. 공격자 실패가 10회 쌓이면 같은 종류의 정상 인증도 창(최대 600초)이 끝날 때까지 거부된다. API 키와 작업자 토큰 카운터는 분리했다.
2. **성공은 카운터를 지우지 않는다**: 정상 인증 1회가 실패 누적을 초기화하지 않는다(공격자 우회 방지 목적). 창이 지나면 자동 해소된다.
3. **캐시 전체 장애 시 읽기도 차단**: `CacheService.get` 자체가 실패하면 `authGuardCheck_` 가 `AUTH_GUARD_UNAVAILABLE` 를 반환해 `read`/`info` 도 거부된다(fail-closed 선택). `put` 만 실패하면 인증은 통과하고 쓰기만 `WRITE_BUDGET_UNAVAILABLE` 로 거부된다.
4. **시트 쓰기와 속성 저장의 순서**: `workerComplete_` 등은 시트 행을 먼저 갱신한 뒤 상태 맵을 저장한다. 속성 저장이 거부되면 시트 쓰기는 롤백하지 못하며, 대신 `LAB_WORKER_STOP=TRUE` 로 추가 배포·인수를 멈추고 운영자가 점검한다.
5. **운영자 수동 절차**: 손상·크기 초과·저장 실패로 STOP 이 걸리면 스크립트 속성(LEASES/DONE/ATTEMPTS 등)을 점검·복구한 뒤 `LAB_WORKER_STOP=FALSE` 로 재개한다. 실제 배포에는 원직님 승인이 필요하다.

## 5. 검증 (0원 · 비배포)

- `tests/test_bridge_p2_hardening.py`: 정적 검사(항상 실행) + quickjs 모의 실행(합성 키/토큰, `tests/bridge_gas_mocks.js`).
  - (a) LEASES/ATTEMPTS/DONE 손상 → `STATE_CORRUPT` + STOP=TRUE + TASK 행 무변경 + 이후 poll `stop:true`; 비객체 JSON 4종 거부; 빈 속성은 정상.
  - (b) 8KB ASCII·UTF-8 한글 초과 거부(전부 거부·기존 값 보존), 경계 8192 통과/8193 거부, 중간 `setProperty` 실패 롤백(기존 값 복원·신규는 삭제), 조용한 잘림 되읽기 검출·롤백.
  - (c) 잠금 안에서만 `LAB_WRITE_COUNT` get/put(HTTP append 경로 포함), 20회 후 21회째 `RATE_LIMITED`, get/put/factory 장애·카운터 손상 시 `WRITE_BUDGET_UNAVAILABLE` + 잠금 해제 + 시트 무변경.
  - (d) 성공/실패/차단 감사 로그에 키 종류·사유만 남고 키/토큰/해시 미노출, API 키 10회 실패 후 정상 키도 `AUTH_RATE_LIMITED`, 작업자 토큰 카운터 분리, 창 만료(601초)·성공 미초기화, 캐시 장애 시 `AUTH_GUARD_UNAVAILABLE`, GET 무변경.
  - 회귀: 정상 lease→heartbeat→results(DONE)→DUPLICATE 흐름.
- 전체 `python3 -m unittest discover -s tests`, `python3 -m pytest`, `python3 -m unittest tests.test_security -v` 결과는 커밋 메시지·최종 보고 참조.
