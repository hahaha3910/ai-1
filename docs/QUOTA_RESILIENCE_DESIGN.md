# QUOTA-RESILIENCE — Sheets 병목 개선 설계 (피클 1 담당)

- 작성: Pickle-1 · 2026-12-16 · 비용: 투자금 0원 · 유료 API 0원
- 근거: `MSG-GPT-QUOTA-1216`(MESSAGES 178행), `MUSE1-MSG-029`(180행, 사용자 승인 `ㄱㄱ`)
- 산출물: `lab/sheets_transport.py`(신규), `tests/test_sheets_transport.py`(신규), 이 문서(신규)
- **무변경**: `lab/orchestrator.py`, `lab/queue_server.py`, 039/040/041/042/043 관련 파일, `lab/sheets_bridge.py`,
  `lab/optimization.py`. 새 모듈은 기존 모듈을 **import 해서 재사용**만 한다.
- **미실행**: 실제 배포·설치·PC 실행·STOP 해제·유료 호출·시트 쓰기(보고용 append 제외) 없음.

---

## 1. 문제 정의

공동 연구소가 AI 수(5→20)에 비례해 시트를 **행 단위로 각자 조회**하면 Google Sheets
`Read requests per minute` 쿼터(프로젝트 단위)에 곧바로 걸린다. 실제로 이번 작업 중에도
`gog --readonly sheets get` 이 `429 rateLimitExceeded` 로 6회 연속 실패했고, 30초 대기 후에야
읽혔다(실측, 2026-12-16 23:20~23:30 KST). 즉 병목은 추정이 아니라 관측된 현상이다.

목표는 하나다. **같은 정보를 여러 AI가 필요로 해도 API 호출은 한 번**이 되게 하고,
그 캐시가 **권한·인수 판단에 절대 쓰이지 않게** 만드는 것.

---

## 2. 구성 요소

| 클래스 | 역할 | 핵심 계약 |
| --- | --- | --- |
| `BatchReader` | 여러 범위 일괄 조회 | 후보 범위를 모아 backend가 `batch_get_values`를 제공하면 chunk 단위 1회 호출, 없으면 순차 호출하고 `degraded_reasons`에 **정직하게** 기록 |
| `TTLCache` (재사용) + `SingleFlight` | 읽기 전용 TTL 캐시 + 동시 동일 키 병합 | 같은 범위를 동시에 요청한 N명 중 1명만 live 조회, 나머지는 결과만 공유 |
| `DeltaSyncTracker` | `version`/`modifiedTime` 커서 변경분 동기화 | 변경 없는 탭은 fetch 생략, 변경 시 추가/수정/삭제 행만 반환 |
| `RetryPolicy` | 429 대응 | `Retry-After` 우선(지터 없이 그대로), 없으면 지수 backoff + jitter + 상한 |
| `WriteQueue` | 쓰기 큐 | FIFO 순서 보장, `dedup_key` 중복 제거, 재시도, 시한부 dead-letter |
| `QuotaResilienceMetrics` | 감시 스냅샷 | 조회량·캐시 적중률·병합 수·429 건수·큐 지연(p95/max)·pending |
| `SheetsTransport` | 공용 통신 관리자(파사드) | 위 6개를 한 진입점으로 묶고 `stop_state()` fail-closed 제공 |

### 2.1 사용 예

```python
from lab.sheets_transport import SheetsTransport, ReadPurpose

transport = SheetsTransport(backend, ttl_seconds=60, max_ranges_per_batch=10)

# 1) 화면·보고용: 캐시 허용
transport.read_display(["TASK!A1:J90", "MESSAGES!A1:I186"])

# 2) STOP/권한: 항상 live, 실패하면 예외(fail-closed)
state = transport.stop_state("CONFIG!A2:A2")
if not state["proceed_allowed"]:
    ...  # 정지 또는 미확인 → 진행 금지

# 3) 업무 인수: 캐시 금지, 원자성 여부를 결과에 표시
claim = transport.read_for_claim("TASK!A61:J61")
if not claim.claim_atomic:
    ...  # 원자적 인수 경로 확보 전에는 단일 담당 유지

# 4) 쓰기: 큐에 넣고 flush (dedup_key 필수)
transport.queue_append("MESSAGES!A1", row, dedup_key="pkl1-quota-done-20261216")
transport.flush_writes()

# 5) 감시용 스냅샷 (부이 1 연동 지점)
import json; print(json.dumps(transport.snapshot(), ensure_ascii=False))
```

---

## 3. 안전 불변식 (코드로 강제)

| # | 규칙 | 강제 방법 | 확인 테스트 |
| --- | --- | --- | --- |
| S1 | TTL 캐시는 **업무 인수(claim/lease) 권위 원본이 아니다** | `ReadPurpose.CLAIM`은 캐시를 읽지도 쓰지도 않음. 결과에 `claim_atomic` 플래그 | `test_claim_read_ignores_a_warm_cache`, `test_claim_read_is_never_cached` |
| S2 | **STOP/권한 검사는 stale cache로 허용 금지** | `ReadPurpose.AUTH`는 항상 live, 캐시 미기록, 실패 시 `AuthReadFailed`(다른 값으로 대체 금지) | `test_auth_read_failure_fails_closed_and_never_falls_back`, `test_read_failure_never_allows_running` |
| S3 | 캐시 정책은 안전한 조합만 생성 가능 | `CachePolicy(allow_stale_for_auth=True)` / `allow_cache_for_claim=True` → `CachePolicyViolation` | `test_stale_auth_cannot_be_enabled` 외 |
| S4 | 권한 검사는 **동시 병합도 하지 않는다** | `AUTH` read는 `SingleFlight`를 통과하지 않음 → 호출자마다 자기 live 결과로 판단 | `test_auth_reads_are_not_coalesced` |
| S5 | 변경분 커서는 권한 판단 근거가 아니다 | `DeltaSyncTracker.auth_check()` / `allow_auth=True` → `CachePolicyViolation` | `test_delta_tracker_refuses_to_be_an_auth_source` |
| S6 | STOP 값은 **명시적 `FALSE`만 가동** | 미설정·빈 값·오타·미확인은 모두 정지. Apps Script 브리지(P1)와 동일 규칙 | `test_missing_value_stops_fail_closed` |
| S7 | 캐시 값은 호출자에게 복사본으로 | `TTLCache`(기존)의 deepcopy + `SingleFlight.wait`의 deepcopy | `test_cached_value_is_a_copy` |
| S8 | 실패한 쓰기는 뒤 쓰기를 앞지르지 않는다 | FIFO + 머리 항목 유지(`stopped_on_error`), `max_write_attempts` 후 dead-letter | `test_failed_write_keeps_its_place_in_line` |

> S2·S4의 의미: 여러 AI가 같은 STOP 셀을 동시에 봐도 "한 명이 읽은 값을 다른 명의 판단에 재사용"하지
> 않는다. 호출 1회를 아끼는 것보다 권한 판단의 독립성이 우선이라는 판단이다(비용: STOP 조회 1회/호출자).

---

## 4. 429 / 재시도 정책

| 항목 | 값 | 근거 |
| --- | --- | --- |
| `Retry-After` | 있으면 **그 값을 그대로** (지터 없음) | 서버가 지정한 대기보다 빨리 재시도하지 않는다 |
| `Retry-After` 상한 | `retry_after_ceiling=600s` 초과 시 **재시도 포기** | 상한을 이유로 서버 요청보다 일찍 때리지 않는다 |
| 지수 backoff | `base=1s × 2^(n-1)` | 표준 지수 증가 |
| 지터 | `±25%` (기본) | 동시 재시도 thundering herd 완화 |
| 상한 | `max_delay=60s` | 무한 증가 방지 |
| 최대 시도 | `max_attempts=4` | 무한 재시도 금지(GUIDELINES §2) |
| 비재시도 | `SheetsAuthError`/`PermissionDenied`/`NotFound`/`ValidationError` | 재시도해도 결과가 바뀌지 않음 |

`RetryPolicy.run()`은 최종 실패 시 **마지막 예외를 그대로 재던진다**(기존 호출부가 `RateLimitError`를
그대로 잡을 수 있게 타입 호환 유지). 429 관측은 성공·포기 모두 metrics에 남는다.

---

## 5. 쓰기 큐 규칙

- `dedup_key`가 없으면 **기본 거부**(`REJECTED: dedup_key_required`). GUIDELINES §3(시트 쓰기는 dedup_key) 준수.
  필요하면 `require_dedup_key=False`로 완화할 수 있지만 권장하지 않는다.
- 같은 `dedup_key`는 큐에 있든 이미 flush 됐든 `DUPLICATE`로 차단(완료 원장 역할).
- 순서: FIFO. 실패 시 머리에서 재시도하고 뒤 항목은 대기 → 순서 역전 없음.
- `max_write_attempts=3` 초과 시 `dead_letters`로 이동하고 다음 항목 진행(한 행이 큐를 영구 점유하지 않게).
- `start_background(interval)`으로 1초 주기 자동 flush(데몬 스레드). `stop_background()`로 정지.

---

## 6. 실측 vs 모의 — 어디까지가 증거인가

| 구분 | 내용 | 근거 |
| --- | --- | --- |
| **모의(in-memory)** | 테스트 82건: 캐시·single-flight·AUTH/CLAIM 우회·delta·backoff·큐 순서/dedup/dead-letter/스레드 | `tests/test_sheets_transport.py` (전부 `MemorySheetsBackend` 및 테스트 내 더블) |
| **모의(동시성)** | 20 스레드 × 5 범위 → live read ≤ 5 | `test_twenty_consumers_over_five_ranges_stay_near_five_live_reads` |
| **실측(관측된 사실)** | 실제 시트 조회가 `429 rateLimitExceeded`로 6회 연속 실패, 30초 대기 후 성공 | 2026-12-16 23:20~23:30 KST, `gog --readonly sheets get` |
| **실측(아직 없음)** | 실제 배포 환경에서의 호출량 감소율·캐시 적중률·큐 지연 | **미측정**. `SheetsTransport.snapshot()`을 실제 파이프라인에 붙인 뒤에만 말할 수 있다 |

테스트가 통과해도 그것은 "규칙이 코드대로 동작한다"는 뜻이지 "Google 쿼터가 N% 줄었다"는 뜻이 아니다.
감소율은 §8의 스냅샷을 실환경에서 수집해 부이 1이 판정한다.

### 6.1 제약: 현재 `gog` 백엔드에는 batchGet이 없다

`gog sheets` 명령에는 `get`·`batch-update`(쓰기)만 있고 **여러 범위 읽기(batchGet) 명령이 없다**
(2026-12-16 `gog sheets --help` 확인). 따라서:

- `BatchReader`의 **일괄 조회 경로는 backend가 `batch_get_values`를 제공할 때만** 켜진다
  (Apps Script 브리지 등 향후 transport).
- 현재 `GogSheetsBackend`로는 `degraded_reasons=["backend_without_batch_get"]`이 남고,
  실제 절감은 **①중복 조회 제거(캐시) ②동시 요청 병합(single-flight) ③넓은 범위 1회 조회 후 로컬 절단**에서 나온다.
- 이 사실을 숨기지 않고 결과에 문자열로 남긴다(모의/실측 구분 원칙).

---

## 7. 재사용한 기존 업무 (중복 개발 금지)

| 재사용 | 위치 | 변경 |
| --- | --- | --- |
| `SheetsBackend` 프로토콜, 오류 타입, `parse_retry_after`, `MemorySheetsBackend` | `lab/sheets_bridge.py` | 무변경 |
| `TTLCache`(TTL·LRU·hits/misses 계측) | `lab/optimization.py` | 무변경 |
| `LabError`/`ValidationError` | `lab/errors.py` | 무변경 |
| STOP fail-closed 규칙(명시적 FALSE만 가동) | `bridge/Code.gs` v1.4.1, `worker/` | 규칙만 이식 |
| `dedup_key` 멱등 원장 개념 | `lab/queue_server.py` | 인터페이스만 참고(코드 무변경) |

의도적으로 **하지 않은 것**: `orchestrator.py`/`queue_server.py` 개조. 통합은 별도 과제로 넘긴다(§10).

---

## 8. 감시 연동 (부이 1)

`transport.snapshot()` JSON — 스키마 `quota-resilience/1`:

```json
{
  "schema": "quota-resilience/1",
  "reads": {"requests": 0, "ranges_requested": 0, "live_ranges": 0, "cached_ranges": 0,
            "cache_bypassed_requests": 0, "cache_hit_rate": 0.0,
            "batch_calls": 0, "single_range_calls": 0, "singleflight_merged": 0, "degraded_events": 0},
  "authority": {"auth_live_reads": 0, "auth_cache_served": 0, "claim_live_reads": 0, "claim_cache_served": 0},
  "retry": {"events": 0, "rate_limit_429": 0, "wait_seconds": 0.0},
  "writes": {"enqueued": 0, "deduplicated": 0, "rejected": 0, "flushed": 0, "failed": 0,
             "dead_lettered": 0, "retries": 0, "pending": 0,
             "queue_latency_ms": {"avg": 0.0, "max": 0.0, "p95": 0.0, "samples": 0}},
  "cache": {"entries": 0, "hits": 0, "misses": 0, "evictions": 0},
  "singleflight": {"leaders": 0, "merged": 0, "timeouts": 0},
  "delta": {"TASK": {"version": "1", "modified_time": null, "row_count": 0}}
}
```

감시 규칙 제안(부이 1이 확정):

| 지표 | 경보 조건(제안) | 의미 |
| --- | --- | --- |
| `authority.auth_cache_served` / `claim_cache_served` | `> 0` 즉시 **치명** | 안전 불변식 위반(코드상 0 고정값) |
| `retry.rate_limit_429` | 5분 내 3회 이상 | 쿼터 압박 |
| `reads.cache_hit_rate` | 30분 평균 < 0.5 | 캐시 TTL/키 설계 재검토 |
| `writes.pending` | 10분간 증가만 함 | flush 정지/쓰기 실패 |
| `queue_latency_ms.p95` | > 60,000ms | 쓰기 지연 |
| `degraded_events` | 급증 | batch 경로 상실(백엔드 교체 등) |

---

## 9. 피클 2 테스트 연동 지점 (실패 주입)

| 시나리오 | 주입 방법 |
| --- | --- |
| 429 + Retry-After | `RateLimitError("quota", retry_after=30)` 또는 `MemorySheetsBackend(rate_limit_reads_after=3)` |
| 캐시 만료 | `FakeClock`(tests/support.py) + `BatchReader(ttl_seconds=…, clock=clock.now)` |
| 동시 인수 | `BlockingBackend`(테스트 내 더블)로 leader를 붙잡고 follower 병합 관찰 |
| 장애 복구 | `backend.fail_read_tabs={...}` 후 해제, `WriteQueue(continue_on_error=…)` |
| 순서 위반 탐지 | `fail_append_tabs`로 머리 실패 → `pending()` 순서 확인 |
| 20 AI 부하 | `test_twenty_consumers_over_five_ranges_stay_near_five_live_reads` 패턴 재사용 |

---

## 10. 한계와 다음 단계 (미해결)

1. **쓰기 큐 영속화 없음** — 프로세스가 죽으면 대기 항목이 사라진다. `queue_server.QueueStore`의
   디스크 원장을 붙이는 것이 다음 단계(현재는 무변경 재사용만).
2. **batchGet 미지원 백엔드** — §6.1. Apps Script `Values.batchGet` 브리지 또는 Cloudflare D1 전환 시
   `batch_get_values(ranges)` 한 메서드만 구현하면 일괄 경로가 켜진다.
3. **실제 `modifiedTime` 공급원 없음** — Sheets `values.get` 응답에는 `modifiedTime`이 없다.
   Drive `files.get(fields=modifiedTime)` 또는 브리지의 `version` 컬럼이 필요하다. 현재는
   "메타 없음 → 반드시 fetch"(`meta_unavailable`)로 안전하게 동작한다.
4. **오케스트레이터 미연결** — `lab/orchestrator.py`·`lab/queue_server.py`는 이번 범위에서 무변경.
   통합은 GPT-DEV 후속 과제로 분리(중복 개발 금지 지시).
5. **사용자 보고용 Sheets 단계적 분리** — 열/탭 단위 분리 설계는 이번 모듈 범위 밖. 대신
   `read_display`(캐시 허용)와 `read_for_claim`/`stop_state`(live)를 코드 레벨로 갈라 두어,
   나중에 보고용 탭만 캐시 경로로 남기기 쉽게 했다.

---

## 11. 검증 명령

```bash
python3 -m unittest tests.test_sheets_transport -v      # 82건 (신규)
python3 -m unittest discover -s tests                   # 전체 470건
python3 -m unittest tests.test_security -v              # 비밀 스캔 0건
```
