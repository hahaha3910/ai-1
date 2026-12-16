# 리소스·호출 최적화 및 전후 비교 (GPT-DEV-020)

작성: Pickle-1 (v0.5, 2026-12-16) · 비용 0원 · 유료 API 미호출
구현: `lab/optimization.py`, `worker/local_worker.py` · 벤치마크: `scripts/benchmark_v05.py`

## 원칙

- AI 호출보다 로컬 Python/규칙 기반 처리를 먼저 사용한다(수집·계산·테스트·중복 제거).
- 이벤트 기반 호출·배치, TTL 캐시(출처/버전 메타데이터 포함), 중복 제거.
- 변경분(delta)과 관련 문맥만 전달, 역할별 최소 호출.
- 최대 3회 토론은 상한이며 합의/기각 시 조기 종료한다.
- 실패 재시도는 최대 2회(1회 재시도) + exponential backoff 상한.
- 일일 호출 예산에는 사용자 수동 사용 여유분(`reserve_for_user`, 기본 20)을 남기고,
  한도에 가까워지면 대기·보고한다(`DailyCallBudget.consume` → `BUDGET_EXHAUSTED`/`NEAR_LIMIT`).
- 실제 토큰·쿼터 계측 API를 쓰지 않으므로 토큰은 **추정치(문자수//4)**이며 실측 시간은
  `time.perf_counter`로 잰 로컬 실행 시간이다.

## 동일 작업 전후 비교 (실측 실행 결과)

작업: 관측 30건(중복 5건, 애매한 3건) → 로컬/배치 판정 → 검증 1회 → 토론 → 실패 2건 재시도.
아래 수치는 `python3 scripts/benchmark_v05.py` 실행 결과(JSON: `work/ai-1-v0.5-metrics.json`)다.

| 지표 | 전(단순 방식) | 후(최적화) | 감소 |
| --- | ---: | ---: | ---: |
| 호출 수 | 36 | 3 | 91.67% |
| 토큰(추정) | 29,639 | 184 | 99.38% |
| 프롬프트 바이트 | 118,624 | 742 | 99.37% |
| 문맥 페이로드 바이트 | 3,205 | 183 | 94.29% |
| 품질(최종 판정 동일 여부) | 1.0 | 1.0 | 동일 |
| 비용(원) | 0.0 | 0.0 | 0 |

- 실행 시간(로컬 실측): 전 0.29ms, 후 0.12ms 수준(런타임 변동, 마이크로초~밀리초).
- 후(최적화) 내역: 중복 5건 제거 → 고유 25건, 로컬 규칙으로 22건 처리(호출 0),
  애매한 3건만 delta 문맥으로 배치 1회 + 검증 1회 + 제한 재시도 1회 = 총 3회,
  동일 요청 반복은 TTL 캐시 히트(0회), 토론은 1라운드 합의로 조기 종료.

## 워커 적용 내용

| 항목 | 구현 위치 |
| --- | --- |
| TTL 캐시(출처/버전) | `lab.optimization.TTLCache` → `LocalWorker.cache` |
| 일일 호출 예산 + 사용자 여유분 | `lab.optimization.DailyCallBudget` → `work_dir/state/budget.json` |
| 중복 제거 | `LocalWorker` TTL 캐시 + `state/worker_state.json` 처리 원장 |
| 변경분(delta)만 전달 | `lab.optimization.diff_records` → `LocalWorker.submit_result` |
| 역할별 최소 호출 | `lab.optimization.RoleRouter` |
| 조기 종료(최대 3회 상한) | `RoleRouter.should_stop_debate` |
| 재시도 제한/backoff | `lab.optimization.RetryPolicy` → `LocalWorker.poll_once` |
| 예산 소진 시 대기/보고 | `LocalWorker` → 상태 `WAITING_BUDGET`, heartbeat `BUDGET_NEAR_LIMIT` |

## 주의

- 실제 AI 토큰/쿼터 API는 연결되어 있지 않아 토큰은 추정치이며, "비용 0원"은 유료 API를
  호출하지 않았기 때문이다(한도 우회·유료 결제 없음).
- 보안·품질 검증은 생략하지 않는다: 비밀 스캔 테스트(`tests/test_security.py`)와 전체
  unittest가 CI(`.github/workflows/ci.yml`)에서 실행된다.
