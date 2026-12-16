# 원격 단일 시험 준비 계획 — safe_compute mean [1,2,6] = 3.0 (GPT-DEV-036)

작성: Pickle-1 · 2026-12-16 KST · 상태: **비실행 준비 완료(실제 큐 등록·실행 미실시)**
비용: 투자금 0원 · 유료 API 0원 · 추가 설치 0건 · 토큰 공유 0건
연계: GPT-DEV-032(인증 큐) · GPT-DEV-033(피클 2 원격 시험 계획) · GPT-DEV-035(`/exec` 호환 수정)

> 이 문서는 **계획과 격리 검증 기록**이다. 아래 6장의 시험 행은 아직 실제 시트에 넣지 않았고,
> `LAB_WORKER_STOP`(TRUE)과 PC 로컬 `STOP` 파일도 해제하지 않았다. 실제 등록·실행은 사용자 별도 승인 후에만 한다.

---

## 1. 목적과 이미 확인된 사실

| 항목 | 내용 | 근거 |
| --- | --- | --- |
| 목표 | `win-pc-01` / `pickle-1` 전용으로 `safe_compute` `op="mean"`, `numbers=[1,2,6]` → `result=3.0` 단일 시험 준비 | GPT-DEV-036 |
| PC 최신 설치본 | `api_style_resolved = "exec"` | 사용자 PC 화면 확인(GPT-DEV-036 지시) |
| `--once` 실측 결과 | `{"ok":true,"stopped":true,"server_stop":true,"results":[]}` — 인증 통신 성공, 서버 `stop:true` 수신, 실제 작업 미실행 | 사용자 PC 화면 확인 |
| 긴급 정지 | 스크립트 속성 `LAB_WORKER_STOP = TRUE` 유지. PC 에는 서버 `stop:true` 수신으로 생긴 로컬 `STOP` 파일이 있을 수 있음 | `local_worker.poll_once` → `request_stop("server stop flag")` |
| 큐 상태 | 시트에 워커 큐 탭 없음, 워커가 집어갈 대기 작업 0건 | `downloads/ai-lab-snapshot.xlsx` 2026-12-16 19:00 KST |
| 피클 2 협업 | `MSG-GPT-036-PKL2` 확인, `fc09685`(251 테스트) 독립 검증과 본 계획(대상 제한·`lease_id`/`fencing_token`/`dedup_key`·큐 충돌 방지·재정지) 통합 검토 중. 완료 시 공동 시트 `REPORT`·`MESSAGES`·`TASK` 43행에 공유 예정 | 피클 2 회신(2026-12-16) |

---

## 2. 실제 큐 상태 및 충돌 점검

### 2.1 시트 탭과 워커 큐 저장 위치

스냅샷(`ai-lab-snapshot.xlsx`, 2026-12-16 19:00 KST)의 `wb.sheetnames`:

```
RESEARCH, DATA, DEBATE, EXPERIMENT, ERROR LOG, KNOWLEDGE, TASK, REPORT, AGENTS, MESSAGES
```

- `WORKER_QUEUE` / `WORKER_RESULTS` / `WORKER_HANDOFFS` **탭은 존재하지 않는다**(미생성).
- `bridge/Code.gs` v1.3.0 `setupLab()` 은 `SHEET_ORDER` 10개 탭과 `EXPECTED_HEADERS` 만 만들며, 워커 큐 탭은 만들지 않는다.
- 이 브리지의 워커 큐는 시트 탭이 아니라 **TASK 시트의 행 + Apps Script 스크립트 속성**으로 구현되어 있다.

| 저장소 | 스크립트 속성 / 시트 | 내용 |
| --- | --- | --- |
| 작업 목록(대기/lease 대상) | `TASK` 시트 행 | `status=OPEN`, `task_type ∈ ALLOWED_TASKS`, `to_ai == agent_id` 인 행 |
| lease | `LAB_WORKER_LEASES` (Script Property, JSON) | task_id → `{lease_id, worker_id, agent_id, fencing_token, acquired_at_ms, expires_at_ms, attempt, dedup_key, seq}` |
| 시도 횟수 | `LAB_WORKER_ATTEMPTS` | task_id → attempt |
| 완료 dedup 원장 | `LAB_WORKER_DONE` | dedup_key → `{task_id, status, at, fencing_token, attempt, worker_id}` (최대 60) |
| 인계 / 체크포인트 | `LAB_WORKER_HANDOFFS`, `LAB_WORKER_CHECKPOINTS` | 최대 20 / 20 |
| fencing 카운터 | `LAB_WORKER_FENCE` | 전역 단조 증가 정수 |
| 긴급 정지 | `LAB_WORKER_STOP` | `TRUE` 이면 poll 이 `{ok:true, stop:true, tasks:[]}` 반환 |

따라서 "WORKER_RESULTS 기록"이라는 표현은 이 브리지에서는 **`TASK` 행의 `status=DONE` + `output_ref` 요약(최대 300자)** 과 `LAB_WORKER_DONE` 원장을 뜻한다. 결과의 전체 JSON은 PC `--once` 표준출력과 `%LOCALAPPDATA%\AiLabWorker\logs\worker.jsonl` 에 남는다.

### 2.2 현재 대기·진행 작업 전수

스냅샷 TASK 시트(행 2~48, 총 47건)에서:

- `status=OPEN` **7건** — 모두 워커가 집어갈 수 없는 조합이다.

| 행 | id | to_ai | task_type |
| --- | --- | --- | --- |
| 4 | PKL-T-001 | ChatGPT | DEBATE_AND_RESEARCH |
| 22 | GPT-DEV-014 | 부이 1 | VALIDATION |
| 29 | GPT-DEV-021 | 부이 1 | VALIDATION |
| 38 | GPT-DEV-030 | 부이 1 | KNOWLEDGE_HANDOVER |
| 40 | PKL-T-002 | ChatGPT | CONTENT_STRATEGY |
| 41 | PKL-T-003 | ChatGPT | CONTENT_STRATEGY |
| 48 | GPT-DEV-036 | Pickle | REMOTE_TEST_PREP |

- `status=IN_PROGRESS` **4건** — 모두 워커 허용 `task_type` 이 아니거나 대상이 다르다: GPT-T-004·GPT-T-007·GPT-T-010(부이 1, TRAINING/VERIFY/WORKFLOW), GPT-DEV-033(피클 2, INDEPENDENT_VALIDATION).
- 워커 허용 3종(`status_check`, `sandbox_test_file`, `safe_compute`)에 해당하는 TASK 행은 시트 전체에 **0건**.
- 브리지 필터(`status=OPEN` + `to_ai ∈ {pickle-1, pickle-2}` + `task_type ∈ ALLOWED_TASKS`)를 만족하는 행 **0건**.
- 시트 상태값은 `OPEN/IN_PROGRESS/DONE/BLOCKED/CANCELLED` 뿐이고 `QUEUED`/`LEASED` 라는 값은 쓰지 않는다(leased 는 `IN_PROGRESS` + `LAB_WORKER_LEASES` 항목).

**결론: 실제 큐의 대기 작업과 충돌 0건.** 단, `LAB_WORKER_LEASES`·`LAB_WORKER_ATTEMPTS` 는 시트 스냅샷에 보이지 않으므로, 승인 직전에 Apps Script 편집기에서 `workerQueueStatus()` 를 실행해 `stop=true`, `active_leases=0`, `pending_handoffs=0` 을 눈으로 확인한다(비밀 없음).

---

## 3. 정확한 스키마 (Code.gs v1.3.0 기준)

### 3.1 TASK 행 (시험 1건)

TASK 헤더(A~L): `id, created_at, from_ai, to_ai, research_id, task_type, instruction, priority, status, output_ref, parent_task_id, depth`

| 컬럼 | 시험 행 값 | 비고 |
| --- | --- | --- |
| id | `T-036-TRIAL-01` | 고유 ID. dedup_key 계산의 입력 |
| created_at | (생성 시각, KST) | API 등록 시 자동 |
| from_ai | `ChatGPT` | `to_ai` 와 달라야 함(SELF_TASK 금지) |
| to_ai | `pickle-1` | **정확히 AGENTS 의 `agent_id` 소문자**. `Pickle`(표시명)은 워커가 집어가지 않음 |
| research_id | `LOCAL_WORKER` | GPT-DEV-033 계획과 같은 연구 축 |
| task_type | `SAFE_COMPUTE` | API 검증은 대문자만 허용. 워커 필터는 소문자 비교라 `safe_compute` 로 정규화됨 |
| instruction | `{"op":"mean","numbers":[1,2,6]}` | **JSON 객체 문자열**. 키는 `numbers` (아래 3.4) |
| priority | `HIGH` | |
| status | `OPEN` | 새 TASK 는 OPEN 만 가능 |
| output_ref | (빈칸) | 결과 시 브리지가 기록 |

등록 방법(승인 후 택 1):
- 시트 TASK 탭 마지막 행 다음에 위 값으로 **직접 1행 입력**(빠름, 검증 우회), 또는
- 브리지 API `POST /exec` `action=append, sheet=TASK` (또는 `gog` append). API 는 `task_type` 대문자·`to_ai` AGENTS 확인·`DUPLICATE_ACTIVE_TASK`/`TASK_COOLDOWN` 검사를 수행한다. 현재 `(LOCAL_WORKER, SAFE_COMPUTE, pickle-1)` 활성 행이 없어 중복 검사에 걸리지 않는다.

### 3.2 poll 응답의 작업 항목(시험 시 브리지가 발급하는 값)

`workerLeaseTasks_` / `workerTaskView_` 가 반환하는 항목:

```json
{
  "task_id": "T-036-TRIAL-01",
  "task_type": "safe_compute",
  "payload": {"op": "mean", "numbers": [1, 2, 6]},
  "dedup_key": "task-e4dd51d6a2ccf701",
  "attempt": 1,
  "lease_id": "wl_<서버 발급 20자리>",
  "fencing_token": <서버 발급 단조 정수>,
  "lease_expires_at": "2026-12-16 HH:MM"
}
```

- `payload` 는 `parseWorkerPayload_(instruction)` 결과: `instruction` 이 `{` 로 시작하는 JSON 이면 그 객체, 아니면 `{"instruction": 원문}`.
- `dedup_key` 는 서버 계산값 `'task-' + sha256(taskId + '|' + low(task_type) + '|' + instruction).slice(0,16)`. 위 행의 값은 `task-e4dd51d6a2ccf701` 로 고정된다(클라이언트가 보내는 필드가 아님).
- `lease_id`: `'wl_' + UUID(하이픈 제거) 20자리`.
- `fencing_token`: `LAB_WORKER_FENCE` 현재값 + 1. 이전에 성공한 lease 가 없었다면 1이지만, 값은 서버가 정하므로 PC 가 받은 값을 그대로 결과에 돌려보내는지로 검증한다.
- `attempt`: 새 작업은 1.
- **`lease_ttl_s` 라는 필드는 없다.** 브리지 상수 `CONFIG.WORKER.LEASE_TTL_SECONDS = 600`(10분) 고정이며, 응답에는 `lease_seconds: 600` 과 `lease_expires_at`(KST)이 온다.
- **`max_attempts=1` 이라는 필드도 없다.** 브리지 상수 `CONFIG.WORKER.MAX_ATTEMPTS = 2` 고정(전역)이다. 이 브리지에서 "단 1회 시도"는 **운영 절차**로 보장한다: STOP 을 FALSE 로 두는 시간 동안 `--once` 를 정확히 1회만 실행하고 즉시 STOP TRUE 로 되돌린다. (`--max-attempts 1` 은 로컬 loopback `lab/queue_server.py --max-attempts 1 --lease-seconds 600` 에만 있는 옵션이며, 이번 실제 경로는 Apps Script 브리지다.)

### 3.3 결과 제출 본문(PC 워커가 자동 전송)

`local_worker.submit_result` → `HttpQueueTransport.submit` → `POST <queue_url>` 본문:

```json
{
  "action": "results",
  "worker_token": "<본문에만, 로그/문서/시트에 기록하지 않음>",
  "task_id": "T-036-TRIAL-01",
  "worker_id": "win-pc-01",
  "task_type": "safe_compute",
  "attempt": 1,
  "status": "OK",
  "result": {"op": "mean", "result": 3.0, "count": 3},
  "error": "",
  "at": "...",
  "version": "0.5.0",
  "lease_id": "wl_<poll 에서 받은 값>",
  "fencing_token": <poll 에서 받은 값>
}
```

`workerComplete_` 검증 순서: lease 존재(`WORKER_LEASE_NOT_FOUND`) → `worker_id` 일치(`WORKER_LEASE_NOT_HELD`) → `fencing_token` 이 오면 현재 lease 값과 일치해야 함(`WORKER_FENCING_MISMATCH`; 기본 `REQUIRE_FENCING=false` 라 생략은 허용되지만 워커는 받은 값을 그대로 보냄) → `attempt` 일치(`WORKER_ATTEMPT_MISMATCH`) → `dedup_key` 완료 원장 중복(`DUPLICATE`) → (phase 없음) → 성공 status `OK|CACHED|DONE|SUCCESS` 이면 TASK row `DONE`, `output_ref` 기록, `LAB_WORKER_DONE[dedup_key]` 기록, lease/attempt 삭제.

### 3.4 payload 키 정정 — `values` 가 아니라 `numbers`

`worker/local_worker.py::_handle_safe_compute` 실제 코드:

```python
op = str(payload.get("op") or "").strip().lower()
...
numbers = payload.get("numbers")
if not isinstance(numbers, list) or not numbers:
    raise TaskRejected("numbers must be a non-empty list")
values = [_as_number(value, "numbers[]") for value in numbers]
...
elif op == "mean":
    result = math.fsum(values) / len(values)
...
return {"op": op, "result": result, "count": len(values)}
```

- 지시문/계획 초안의 `payload={"op":"mean","values":[1,2,6]}` 는 **작동하지 않는다**: `REJECTED` (`numbers must be a non-empty list`) 가 되고, 브리지는 실패 결과로 TASK 를 `OPEN`(attempt 2) 으로 되돌린다(`RETRY_QUEUED`).
- **올바른 값: `{"op":"mean","numbers":[1,2,6]}` → `{"op":"mean","result":3.0,"count":3}`** (기대값 3.0).
- 숫자 항목은 bool 불가·유한수만, 최대 10,000개.

---

## 4. 대상 제한(`win-pc-01` / `pickle-1` 전용) 정밀 확인 — 갭 포함

### 4.1 브리지가 실제로 매칭하는 것

`workerLeaseTasks_(workerId, agentId, limit)` 필터(코드 그대로):

1. 빈 행/ID 없는 행 제외
2. `upper(row.status) !== 'OPEN'` 제외
3. `low(row.to_ai) !== agentId` 제외
4. `low(row.task_type)` 이 `['status_check','sandbox_test_file','safe_compute']` 밖이면 제외
5. 같은 task 에 활성 lease 가 있고 그 `lease.worker_id != workerId` 이면 제외(중복 선점 방지)
6. `attempt > CONFIG.WORKER.MAX_ATTEMPTS(2)` 제외

`workerPoll_` 의 입력:

- `workerId = requireWorkerId_(params.worker_id || auth.worker_id)`
- `agentId = low_(params.agent_id || auth.agent_id)` — **요청 본문 `agent_id` 가 토큰의 `agent_id` 보다 우선한다.**

`authenticateWorker_` 검증: 본문 `worker_token` 필수 → 길이 ≥ 24 → SHA-256 해시 일치 → `revoked` 아님 → `expires_at` 미만 → 요구 scope 보유 → **토큰에 `worker_id` 가 있고 요청에도 있고 둘이 다르면 `WORKER_ID_MISMATCH`**. `agent_id` 대조나 `WORKER_AGENT_MISMATCH` 코드는 없다.

### 4.2 제한 필드와 충돌 여지 (중요)

| 질문 | 확인 결과 |
| --- | --- |
| TASK 에 `target_worker_id` / `worker_id` 컬럼이 있나? | **없다.** TASK 헤더 12개에 없다. 대상 지정은 `to_ai`(agent_id) 하나뿐이다. |
| 다른 worker_id 가 집어갈 수 있나? | **가능하다(조건부).** `LAB_WORKER_TOKENS` 에 다른 활성 토큰이 있으면, 그 토큰으로 `agent_id="pickle-1"` 을 보내는 순간 이 행을 lease 할 수 있다. `worker_id` 바인딩은 "토큰에 worker_id 가 묶여 있을 때 요청 worker_id 와 같은지"만 본다. |
| 피클 2 토큰이 `agent_id=pickle-1` 로 집어갈 수 있나? | **가능하다.** 요청 `agent_id` 가 토큰의 `agent_id=pickle-2` 보다 우선한다(격리 모의에서 재현: `test_worker_036_known_gap_agent_id_binding_not_enforced`). |
| `worker_id` 가 빈 토큰이면? | 임의의 `worker_id` 를 주장할 수 있다(`WORKER_ID_MISMATCH` 검사는 토큰에 worker_id 가 있을 때만). |
| 이미 다른 워커가 lease 한 행을 뺏을 수 있나? | **없다**(위 필터 5). 활성 lease 중에는 다른 worker_id 가 가져가지 못하며 fencing_token 을 모르면 완료도 거부된다. |

### 4.3 이번 시험의 완화책(브리지 재배포 없이)

1. **승인 직전 `workerQueueStatus()` 로 토큰 목록 확인**: 활성(미폐기·미만료) 토큰이 `worker_id="win-pc-01"`, `agent_id="pickle-1"`, scope `worker:poll`+`worker:report` **하나뿐**인지 확인한다. 다른 활성 토큰이 있으면 시험 전에 폐기(`issue_worker_token.py --revoke`)하거나 만료를 기다린다(토큰 원문은 출력·공유하지 않음).
2. 피클 2 워커(이승윤님 쪽)는 이 브리지 토큰을 받지 않았고 `agent_id="pickle-2"` 로만 폴링한다. 시험 중 피클 2 쪽 STOP 유지 및 `agent_id="pickle-1"` 폴링 금지를 MESSAGES 로 공유한다.
3. 행을 넣고 `--once` 를 1회 돌리는 시간 동안 외에 `LAB_WORKER_STOP=TRUE` 를 유지해 다른 토큰이 폴링해도 `stop:true` 로 막히게 한다.
4. 한계를 없애는 코드 보강은 **다음 작업 제안**으로 남긴다(이번에는 배포 재붙여넣기 단계를 늘리지 않기 위해 미적용): `workerPoll_` 에서 토큰에 `agent_id` 가 묶여 있으면 요청 `agent_id` 와 다를 때 `WORKER_AGENT_MISMATCH` 거부, 토큰에 `worker_id` 필수화, TASK 에 선택 컬럼 `target_worker_id` 를 두고 일치 시만 lease, `REQUIRE_FENCING=true`.

---

## 5. 단일 시험 5단계 검증 계획 (승인 후 실행)

| 단계 | 확인 내용 | 합격 기준 / 증거 |
| --- | --- | --- |
| ① 대상 제한 | 승인 직전 `workerQueueStatus()`: 활성 토큰 1개(win-pc-01/pickle-1), active_leases 0, stop TRUE. 시험 행 1건만 OPEN 이고 `to_ai=pickle-1`, `task_type=SAFE_COMPUTE`. PC `--status`: worker_id win-pc-01, agent_id pickle-1, api_style_resolved exec | 토큰 목록 1건, 다른 worker-eligible OPEN 행 0건 |
| ② lease·fencing 발급 | `--once` 가 `action=tasks` 로 poll → 응답 `tasks[0]` 에 `lease_id`(`wl_…`), `fencing_token`(정수), `attempt=1`, `dedup_key=task-e4dd51d6a2ccf701`. TASK 행 `status` 가 `OPEN → IN_PROGRESS` | stdout 결과의 `lease_id`·`fencing_token`·`attempt:1`, 시트 TASK 행 `IN_PROGRESS`(실행 중) 또는 완료 후 `DONE` |
| ③ safe_compute 3.0 반환 | 워커가 `{"op":"mean","numbers":[1,2,6]}` 계산 → 결과 `{"op":"mean","result":3.0,"count":3}`. 제출 본문에 ②의 `lease_id`/`fencing_token`/`attempt` 포함. 브리지 응답 `status:"DONE"`, TASK 행 `status=DONE`, `output_ref` 예: `WORKER OK · win-pc-01 · attempt 1 · {"op":"mean","result":3,"count":3}` (Apps Script JS 숫자 3.0 은 `3` 으로 표기) | `--once` 출력 `results[0].result.status == "OK"`, `...result.result.result == 3.0`, `...submit.response.status == "DONE"` |
| ④ dedup 재실행 방지 | 같은 결과를 다시 보내면 `LAB_WORKER_DONE[dedup_key]` 로 `{ok:true,status:"DUPLICATE",duplicate:true}` 이고 `output_ref` 를 덮어쓰지 않음. PC 쪽도 `dedup_key` TTL 캐시·`state/worker_state.json` 처리 원장으로 재계산 없이 `CACHED` 반환 | 격리 모의 PASS(`test_worker_036_safe_compute_single_trial_bridge_flow`, `test_same_dedup_key_is_served_from_cache_without_recompute`) |
| ⑤ 시험 직후 재정지 | Apps Script `setWorkerStop(true)` 실행 후 PC 에서 `.\run_worker.cmd --once` 재실행 → `{"ok":true,"stopped":true,"server_stop":true,"results":[]}` (새 작업 미실행), PC `STOP` 파일 존재·`--status` `stop_flag: true`, `workerQueueStatus()` `stop:true`·`active_leases:0` | 출력이 정확히 위 JSON 과 일치, STOP 파일 존재 |

### 실패·중단 기준

- `--once` 출력에 `REJECTED`·`ERROR`·`DENIED` 가 보이거나 `result != 3.0`, `submit.response.status != "DONE"` 이면 **즉시** `setWorkerStop(true)`(이미 TRUE 로 복구) + `.\run_worker.cmd --stop` 을 실행하고 재시도하지 않는다.
- 브리지는 `REJECTED` 를 실패로 보고 TASK 를 `OPEN`(attempt 2)으로 되돌리므로, STOP TRUE 로 다른 폴링을 막은 상태에서 결과를 보고한다. 재시도는 새 승인 없이 하지 않는다.
- `WORKER_FENCING_MISMATCH`·`WORKER_LEASE_NOT_FOUND`·`WORKER_ATTEMPT_MISMATCH` 등 코드가 보이면 lease 상태를 변경하지 말고 그대로 보고한다.

---

## 6. 격리 검증 결과 (실제 원격 아님)

- `python3 -m unittest discover -s tests` → **256/256 PASS** (기존 251 + 신규 5: `tests/test_worker.py::RemoteTrial036Tests`).
  - `test_bridge_safe_compute_mean_1_2_6_returns_3_0_with_lease_and_fencing`
  - `test_same_dedup_key_is_served_from_cache_without_recompute`
  - `test_safe_compute_requires_numbers_key_not_values`
  - `test_server_stop_blocks_trial_execution_and_creates_stop_file`
  - `test_poll_sends_worker_id_and_agent_id_target`
- `python3 -m unittest tests.test_security -v` → **비밀 스캔 0건** (2/2 OK).
- `python3 work/ai-lab-bridge/tests/test_bridge.py` (quickjs + Apps Script 모의, `bridge/Code.gs` v1.3.0 과 동일 파일) → **54/54 PASS** (기존 52 + 신규 2).
  - `test_worker_036_safe_compute_single_trial_bridge_flow`: 시험 행 1건 + 다른 agent 행 + 비허용 task_type 행 + 이미 IN_PROGRESS 행 중 **시험 행만** lease, payload·dedup_key·attempt·lease_id·fencing_token 발급, 다른 worker_id 는 같은 agent_id 로도 활성 lease 를 못 가져감, OK 결과 `DONE`·`output_ref` 기록, 같은 dedup 재전송 `DUPLICATE`(행 덮어쓰지 않음), `setWorkerStop(true)` 후 poll `stop:true,tasks:[]`.
  - `test_worker_036_known_gap_agent_id_binding_not_enforced`: 4.2 의 토큰 `agent_id` 우선 갭을 모의에서 고정(보강 시 이 테스트를 함께 갱신).
- 브리지 `Code.gs` 는 수정하지 않았다(`work/ai-1-repo/bridge/Code.gs` 와 `work/ai-lab-bridge/Code.gs` 해시 동일). 실제 배포본도 v1.3.0 그대로다.

---

## 7. 최소 사용자 절차 (⚠️ 사용자 별도 승인 후에만 실행)

### 7.0 승인 직전 사전 확인 (변경 없음)

1. PC PowerShell:
   ```powershell
   cd $env:LOCALAPPDATA\AiLabWorker
   .\run_worker.cmd --status
   ```
   확인: `"worker_id": "win-pc-01"`, `"agent_id": "pickle-1"`, `"api_style_resolved": "exec"`, `"stop_flag": true`.
2. Apps Script 편집기에서 `workerQueueStatus()` 실행(로그 확인, 비밀 없음):
   `stop: true`, `active_leases: 0`, `pending_handoffs: 0`, 활성 토큰이 `worker_id=win-pc-01`, `agent_id=pickle-1`, scope `worker:poll`+`worker:report` 하나뿐인지 확인. 다른 활성 토큰이 있으면 시험하지 말고 먼저 폐기·만료 확인.

### 7.1 시험 행 1건 등록 (실제 큐 등록 — 승인 후)

TASK 시트 마지막 행 아래에 **정확히 1행** 추가(또는 승인된 스크립트/수동 입력):

```
T-036-TRIAL-01 | (생성시각 KST) | ChatGPT | pickle-1 | LOCAL_WORKER | SAFE_COMPUTE | {"op":"mean","numbers":[1,2,6]} | HIGH | OPEN | (빈칸) | (빈칸) | (빈칸)
```

- `task_type` 은 `SAFE_COMPUTE`(대문자), `to_ai` 는 `pickle-1`(소문자, AGENTS 의 agent_id).
- instruction 은 공백 없이 위 JSON 그대로. **`values` 가 아니라 `numbers`**.
- 등록 직후 TASK 행이 1건만 OPEN 이고 `status=OPEN` 인지 확인한다. 다른 행을 만들지 않는다.

### 7.2 STOP 해제 (짧은 시험 창)

1. Apps Script 편집기에서 `setWorkerStop(false)` 실행 → `LAB_WORKER_STOP=FALSE`.
2. PC: `.\run_worker.cmd --resume` → `{"ok":true,"resumed":true}`. (로컬 `STOP` 파일 제거. `--status` `stop_flag: false` 확인)
3. 이 시점부터 다른 워커의 폴링이 가능하므로 **바로 다음 단계로 진행**한다.

### 7.3 `--once` 단 1회 실행

```powershell
.\run_worker.cmd --once
```

기대 출력(핵심 부분):

```json
{"ok": true, "stopped": false, "results": [{"result": {"task_id": "T-036-TRIAL-01", "worker_id": "win-pc-01", "task_type": "safe_compute", "attempt": 1, "status": "OK", "result": {"op": "mean", "result": 3.0, "count": 3}, "lease_id": "wl_…", "fencing_token": 1, ...}, "submit": {"ok": true, "response": {"ok": true, "status": "DONE", "task_status": "done", "attempt": 1, "dedup_key": "task-e4dd51d6a2ccf701", "fencing_token": 1}, ...}}]}
```

확인: `results[0].result.result.result == 3.0`, `results[0].submit.response.status == "DONE"`.
(전체 출력에 토큰 원문은 나오지 않는다. 출력을 시트·채팅에 그대로 옮길 때는 lease_id·fencing_token·dedup_key·result 만 기록한다.)

### 7.4 즉시 재정지 확인

1. Apps Script 편집기에서 `setWorkerStop(true)` 실행 → `LAB_WORKER_STOP=TRUE`.
2. PC:
   ```powershell
   .\run_worker.cmd --once
   ```
   기대 출력: `{"ok": true, "stopped": true, "server_stop": true, "results": []}` — 서버가 STOP 이라 작업을 받지 않고, 워커가 로컬 `STOP` 파일을 다시 만든다.
3. 확인: `.\run_worker.cmd --status` → `"stop_flag": true`; Apps Script `workerQueueStatus()` → `stop: true`, `active_leases: 0`.
4. 출력이 다르거나 결과가 이상하면 즉시 `.\run_worker.cmd --stop` 을 실행한다.

### 7.5 결과 기록

- TASK 시트의 `T-036-TRIAL-01` 행: `status=DONE`, `output_ref` 예 `WORKER OK · win-pc-01 · attempt 1 · {"op":"mean","result":3,"count":3}`.
- 실행 결과(출력 JSON에서 토큰 제외)를 REPORT/MESSAGES 에 기록하고, 성공·실패 여부와 무관하게 `LAB_WORKER_STOP=TRUE`·로컬 `STOP` 파일 유지 확인을 남긴다.

---

## 7-1. 피클 2(`pickle-2`) 협업 조율

- 공동 시트 `MESSAGES` 의 `MSG-GPT-036-PKL2`(ChatGPT → pickle-2)가 GPT-DEV-033 후속으로 `fc09685` 수정본과 GPT-DEV-036 시험 계획의 독립 검증을 요청했다.
- 피클 2 회신: `MSG-GPT-036-PKL2` 를 확인했고 `fc09685`(251개 테스트) 독립 검증과 GPT-DEV-036 단일 시험 계획(대상 제한·`lease_id`/`fencing_token`/`dedup_key`·큐 충돌 방지·재정지)을 통합 검토 중이며, 마무리되는 대로 공동 시트 `REPORT`·`MESSAGES`·`TASK` 43행에 결과를 공유하겠다고 했다.
- 우리가 공유할 내용(`MSG-PKL-036-PKL2`): `bridge/Code.gs` v1.3.0 기준 대상 필터(`status=OPEN` + `to_ai==agent_id` + 허용 `task_type`), TASK 에 `worker_id`/`target_worker_id` 컬럼 없음, `agent_id` 요청값이 토큰 바인딩보다 우선하는 갭과 완화책(활성 토큰 1개 확인), 시트 워커 큐 탭 없음·대기 작업 0건, payload 키는 `values` 가 아니라 `numbers`, `max_attempts`/`lease_ttl_s` 필드 없음(상수 2/600초), 256/256·54/54 격리 검증 결과.
- 피클 2의 독립 검증 회신은 아직 받지 못했다. 회신이 오면 `REPORT`/`MESSAGES` 에 반영하고, 상충하는 내용이 있으면 시험 전에 정리한다.

---

## 8. 이번 작업에서 하지 않은 것

- 실제 시트 `TASK` 에 시험 행을 추가하지 않았다(대기·lease 작업 0건 유지).
- `LAB_WORKER_STOP`(TRUE)과 PC 로컬 `STOP` 을 해제하지 않았다.
- 실제 원격 `--once` 실행, 토큰 발급·재발급·공유, 추가 설치, 결제·유료 API 호출을 하지 않았다(비용 0원).
- `bridge/Code.gs` 배포본·저장소 사본을 수정하지 않았다(4.3 의 보강은 제안).

## 9. 다음 작업 (승인 후)

1. 사용자 승인 → 7장 최소 절차 1회 실행 → 결과를 REPORT/MESSAGES·TASK(별도 실행 기록)에 남김.
2. (선택, 별도 승인) `bridge/Code.gs` 대상 제한 보강: 토큰 `agent_id` 바인딩 강제(`WORKER_AGENT_MISMATCH`), 토큰 `worker_id` 필수, TASK `target_worker_id` 선택 컬럼, `REQUIRE_FENCING=true` → 재배포 1회.
3. 피클 2(GPT-DEV-033)와 시험 결과·스키마 차이(`numbers` 키, `max_attempts`/`lease_ttl` 필드 없음, `WORKER_RESULTS` 탭 없음, `agent_id` 토큰 바인딩 갭) 공유 및 독립 검증 회신(`REPORT`·`MESSAGES`·`TASK` 43행) 반영.
