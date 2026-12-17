# 외부 자동 운영 엔진 통합 오케스트레이터 — 구현·검증서 (GPT-DEV-043)

- 작성: Pickle-1 · 2026-12-16 · **격리 테스트만 실시** · 비용 **0원** · 실제 배포/PC 실행/STOP 해제 없음
- 구현: `lab/orchestrator.py` (**표준 라이브러리만 사용**, v0.7.0) · 테스트: `tests/test_orchestrator.py`
- 재사용 원본(무변경): `lab/queue_server.py`(0.6.5), `worker/autostart.py`(039), `worker/backup.py`(038)
- 소비자: 피클 2(독립 실패주입 테스트), 뮤즈 1(공식 기술 조사 교차검증), Claude(설계 검토), ChatGPT(데이터 계약), 부이(운영 감사)
- 이 문서의 F1~F15 표 하나로 제3자가 **그대로 가져다 실패를 주입해 검증**할 수 있게 진입점·함수·기대값을 고정한다.

---

## 0. 결론 요약

| 항목 | 결과 |
| --- | --- |
| 외부 프레임워크 채택 | **0개** — LangGraph·CrewAI·n8n·APScheduler 모두 공식 저장소 기준 검토 후 **미채택**(근거 §1) |
| 선택 | **표준 라이브러리 자체 통합 오케스트레이터** (`lab/orchestrator.py`) + APScheduler 호환 경량 인터페이스(`LightweightScheduler`, interval 트리거 부분집합) |
| 직접 재사용 | `QueueStore`(dedup_key·lease·fencing·ACK·재시도·체크포인트·STOP), `worker.autostart`(STOP 검사·백오프 이력·회로 차단·로그 마스킹), `worker.backup`(체크포인트 스냅샷·손상 복구) |
| 통합 항목 | 지속 폴링(429 적응형 간격 + STOP fail-closed), 이벤트 큐(`dedup_key` 멱등), ACK/lease/fencing, 재시도/backoff, 체크포인트 저장/복구, 가용성/예산(0원·유료 API 차단·일일 호출 상한), 독립 업무 자동 배정, 학습/지식 공유 인덱스, 미니앱 상태 스냅샷 |
| AI별 어댑터 | `OfficialAPIScheduledAdapter`(공식 연결·예약), `ManualHandoffAdapter`(ChatGPT·Claude **소비자 세션 자동 호출 미지원 명시**, 수동 인계 큐), `MiniAppStateAdapter`(읽기 전용 JSON 계약, **추정 진행률 금지**) |
| ChatGPT/Claude 소비자 세션 | **공식 자동 호출 미지원** — 우회 금지(브라우저 자동화·쿠키/세션 재사용·한도 우회 전부 차단, `BYPASS_FORBIDDEN`). 대안은 MESSAGES/TASK 수동 인계 행 또는 AI 본인이 시트를 폴링하는 공식 예약 |
| 실제 실행 여부 | **미실행** — 루프·어댑터·스케줄러 모두 테스트에서 주입된 clock/handler로만 동작. 네트워크·프로세스·유료 API 호출 0건, 비용 0원 |
| 격리 테스트 | `tests/test_orchestrator.py` — 엔진 결정·예산·간격·이벤트 큐·폴링·복구·어댑터·배정·지식·미니앱 계약·스케줄러·CLI |
| 피클 2 파일 | `projects/local-worker-mvp/lwm/` **열람·수정 0건** |
| 미니앱 파일 | GPT-DEV-042 병렬 작업 중 — 미니앱 자체 파일 수정 **0건**, 오케스트레이터 측 스냅샷 JSON 계약만 구현 |

---

## 1. 공식 저장소 검증 — 라이선스·의존성·보안·무료 범위 (2026-12-16 조회)

| 엔진 | 라이선스 | 런타임/의존성 | 보안·한도 주의 | 무료 범위 | 채택 |
| --- | --- | --- | --- | --- | --- |
| **LangGraph** | **MIT** (`langchain-ai/langgraph`, 46k★) | Python ≥3.11, `langgraph` 1.3.3 — `langchain-core>=1.4.7,<2`, `langgraph-checkpoint>=4.3`, `langgraph-sdk`, `langgraph-prebuilt`, `pydantic>=2.7.4`, `xxhash>=3.5` | 큰 전이 의존성 트리(공급망 표면 확대), 체크포인트 백엔드가 DB 드라이버를 끌어옴, LLM 호출은 별도 유료 API 키 필요 | 라이브러리만 0원, 모델 호출은 유료 | ❌ 미채택 — 로컬 stdlib 큐+스케줄 루프에 LangChain 의존성 트리는 과함. 저장소의 무의존성(오프라인 CI) 원칙을 깬다 |
| **CrewAI** | **MIT** (`crewAIInc/crewAI`, 61k★) | Python ≥3.10,<3.14, `crewai` 1.15.52 — `openai>=2.30`, `instructor`, `lancedb`, `qdrant-client`, `opentelemetry-*`, `pdfplumber`, `pydantic`, `pyjwt` 등 수십 개 | `OPENAI_API_KEY`·`ANTHROPIC_API_KEY` 등 LLM 제공자 API 키가 필수, 원격 텔레메트리/벡터DB 포함 | 라이브러리 0원, 실행에 **유료 LLM API 키** 필요 | ❌ 미채택 — 0원 원칙(유료 API 차단) 위반, 기존 어댑터와 역할 중복 |
| **n8n** | **Sustainable Use License(SUL, fair-code)** — OSI 오픈소스 아님, `.ee.` 파일은 Enterprise License | Node.js/Docker **상시 서버** 필수(n8n 3.0+ Docker 전용, Compose 기준 4GB RAM·2 vCPU), SQLite 또는 PostgreSQL | 공개 웹훅·자격증명 저장소를 직접 운영·보안해야 함. SUL: 내부 업무·비상업·개인만 무료, 외부인에게 워크플로 편집 허용·호스팅 서비스 제공 금지 | 자체 호스팅 Community만 개인/내부 무료, n8n Cloud는 유료 | ❌ 미채택 — 비표준 라이선스 + 상시 서버 운영 부담. 필요한 기능(예약·시트·HTTP)은 Pickle 예약 작업·Apps Script 트리거·GitHub Actions cron으로 이미 0원에 덮인다 |
| **APScheduler** | **MIT** (`agronholm/apscheduler`, 7.7k★) | 3.x 안정선 **3.11.3**(2026-06-28), Python ≥3.8 — `anyio~=4.0`, `attrs>=22.1`, `tenacity>=8.0,<10`, `tzlocal>=3.0`. 4.x는 **프리릴리스**(4.0.0a6, 공식 README가 "v4.0 프리릴리스는 프로덕션 사용 금지" 경고) | 순수 인프로세스 스케줄러, 의존성 적음, 선택적 DB 스토어는 드라이버 추가 | MIT, 0원, 완전 오프라인 | ⚠️ 기능은 가장 근접하나 **미채택** — 우리가 쓰는 것은 interval 트리거 부분집합뿐이라 stdlib 약 60줄로 충분. `LightweightScheduler`가 `add_job(func,'interval',seconds=…,id=…,kwargs=…)`·`remove_job`·`get_jobs`·`run_pending` 호환 인터페이스를 제공해 나중에 APScheduler 3.x로 교체 가능 |

**결정 근거 (코드 상수 `ENGINE_REVIEW`에도 박제)**

1. **0원·무료 API 원칙**: CrewAI는 유료 LLM 키가 전제이고, LangGraph도 모델 호출은 유료다. 우리 어댑터는 공식 연결·예약·수동 인계만으로 동작해야 한다.
2. **라이선스**: n8n SUL은 OSI 오픈소스가 아니고 상시 서버·웹훅 운영을 떠안는다. MIT라 해도 외부 의존성을 새로 들이면 공급망 표면과 CI 결정성이 나빠진다(현재 ai-1 저장소는 **표준 라이브러리만** 사용).
3. **이미 있는 것 재사용**: `lab/queue_server.py`(dedup_key·lease·fencing·ACK·재시도·checkpoint·STOP), `worker/autostart.py`(STOP·백오프 이력·회로 차단·마스킹 로그), `worker/backup.py`(스냅샷·복구)가 이미 검증돼 있다. 이들을 조합하면 프레임워크 없이 같은 기능이 나온다.
4. **교체 경로 확보**: 스케줄 부분만 APScheduler와 같은 시그니처로 감싸 두어, 필요해지면 의존성 1개 추가로 바로 바꿀 수 있다.

출처(모두 2026-12-16 조회)
- LangGraph: https://github.com/langchain-ai/langgraph · https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/pyproject.toml · https://pypi.org/project/langgraph/ · https://github.com/langchain-ai/langgraph/blob/main/libs/langgraph/LICENSE
- CrewAI: https://github.com/crewAIInc/crewAI · https://github.com/crewAIInc/crewAI/blob/main/lib/crewai/pyproject.toml · https://pypi.org/project/crewai/ · https://docs.crewai.com/edge/en/concepts/llms
- n8n: https://docs.n8n.io/n8n-community-license · https://docs.n8n.io/n8n-community-license/community-license/license-faq · https://github.com/n8n-io/n8n/blob/master/LICENSE.md · https://docs.n8n.io/deploy/host-n8n/install-options/production-requirements
- APScheduler: https://github.com/agronholm/apscheduler · https://github.com/agronholm/apscheduler/blob/master/pyproject.toml · https://pypi.org/project/APScheduler/ · https://github.com/agronholm/apscheduler/releases · https://github.com/agronholm/apscheduler/blob/master/LICENSE.txt

---

## 2. 아키텍처 — 기존 모듈 직접 재사용 지도

```text
                    ┌──────────────────── lab/orchestrator.py (v0.7.0) ────────────────────┐
 이벤트 ─submit──▶  │ EventQueue ──dedup_key──▶ QueueStore.enqueue ──▶ queue_state.json   │
                    │                                            │                         │
                    │ tick(): STOP 검사 ─▶ LightweightScheduler ─▶ BudgetGuard.check       │
                    │        │                                              │               │
                    │        ├─ lease_tasks() ◀── QueueStore (lease_id + fencing_token)    │
                    │        ├─ handler(envelope) ─▶ BudgetGuard.consume(0원)              │
                    │        ├─ 선택: QueueStore.checkpoint ─▶ complete(ACK, status,        │
                    │        │        defer_seconds=backoff)              lease+fencing)    │
                    │        ├─ 실패: autostart.record_restart/recent_restarts → 회로 차단    │
                    │        │        (초과 시 QueueStore.set_stop → STOP 파일, fail-closed) │
                    │        ├─ 주기적 backup.snapshot / backup.recover (체크포인트)         │
                    │        └─ MiniAppStateAdapter.export(orchestrator_state.json)         │
                    │ AutoAssigner(유휴 AI → 비중복 배정) · KnowledgeIndex(RESEARCH/KNOWLEDGE)│
                    │ 어댑터: OfficialAPIScheduledAdapter / ManualHandoffAdapter             │
                    └───────────────────────────────────────────────────────────────────────┘
```

### 2-1. 재사용 매핑 (무변경)

| 통합 항목 | 재사용 대상 | 오케스트레이터에서 쓰는 방법 |
| --- | --- | --- |
| 이벤트 큐 `dedup_key` 멱등 | `QueueStore.enqueue` (`lab/queue_server.py`) | `EventQueue.submit`이 `evt-<sha256 24>` dedup_key를 파생(또는 명시값), 원장(`orchestrator_events.json`)을 먼저 조회해 같은 키의 두 번째 제출을 `DUPLICATE`로 반환 |
| ACK / lease / fencing | `QueueStore.lease_tasks` / `complete` / `checkpoint` | `tick()`이 `lease_tasks(worker_id, limit=1, agent_id)` → envelope에 `lease_id`·`fencing_token`·`attempt`를 실어 handler에 전달 → 결과를 같은 값으로 `complete` |
| 재시도 / backoff | `QueueStore.complete`의 `max_attempts`/`defer_seconds` + `autostart.DEFAULT_BACKOFF_SECONDS (5, 15, 45)` | 실패 시 `defer_seconds = backoff[attempt-1]` (5→15→45초, 상한 후 마지막 값 유지). 429(`RateLimitedError`/`QueueError(status=429)`)는 현재 적응형 interval을 `defer_seconds`로 사용 |
| 회로 차단 / STOP | `autostart.stop_present`, `record_restart`, `recent_restarts`; `QueueStore.set_stop` | 실패마다 `record_restart(state_dir, window_seconds=3600)` 누적 → 창 내 `> circuit_max_restarts(5)`면 `set_stop(True)`로 STOP 파일 기록, `action="circuit_open"` |
| 체크포인트 저장/복구 | `QueueStore.checkpoint`(태스크별 lease 체크포인트), `worker.backup.snapshot/recover`(상태 전체 스냅샷) | handler가 `checkpoint`를 반환하면 lease 검증 후 저장(다음 attempt envelope의 `checkpoint`로 전달). `save_state_snapshot()` = `backup.snapshot(state_dir)`, `recover_state()` = `backup.recover(state_dir)` → 복구 시 `QueueStore` 재로드. 복구 불가 시 STOP(fail-closed) |
| 로그 마스킹 | `autostart.mask_fields` | `logs/orchestrator.jsonl`에 이벤트 기록(토큰·비밀 패턴 `[REDACTED]`) |
| 미니앱 상태 연동 | 신규 `MiniAppStateAdapter` (계약만; 미니앱 파일 무수정) | 매 tick `orchestrator_state.json` 원자적 교체 |

### 2-2. 상태 파일 (모두 `state_dir` 아래)

| 파일 | 내용 |
| --- | --- |
| `queue_state.json` / `STOP` | `QueueStore` 상태·STOP 플래그(재사용) |
| `orchestrator_state.json` | 미니앱/관제센터가 읽는 읽기 전용 스냅샷(계약 `orchestrator-state/1`) |
| `orchestrator_budget.json` | `BudgetGuard` 일일 호출 카운터(UTC 날짜 롤오버, 비용 0) |
| `orchestrator_events.json` | `EventQueue` dedup_key 원장 |
| `orchestrator_assignments.json` | `AutoAssigner` 배정 원장(중복 배정 방지) |
| `manual_handoff_queue.json` | ChatGPT/Claude 수동 인계 큐(MESSAGES/TASK 행 템플릿) |
| `orchestrator_schedule.json` | 공식 예약 대안 기록(실행 안 함, `executed:false`) |
| `knowledge_index.json` | RESEARCH/KNOWLEDGE 공유 인덱스 스냅샷 |
| `autostart_restarts.json` | 회로 차단용 실패 이력(`autostart.record_restart` 재사용) |
| `logs/orchestrator.jsonl` | 마스킹 이벤트 로그 |
| `backups/snap-*` | `worker.backup` 체크포인트 스냅샷 |

---

## 3. 구성 요소 계약

### 3-1. `BudgetGuard` — 가용성/예산

| 규칙 | 동작 |
| --- | --- |
| 0원 원칙 | `cost_krw != 0`(음수·NaN 포함) → `PAID_API_BLOCKED`. `max_cost_krw`는 0만 허용(아니면 `ValueError`) |
| 일일 호출 상한 | 기본 200회/일(UTC 날짜). 초과 시 `DAILY_CALL_LIMIT`, tick은 리스 없이 `action="budget_blocked"` |
| 기록 | `total_calls`, `calls_by_agent`, `cost_krw=0.0`, `paid_api="blocked"`, `blocked_calls`, `paid_api_blocked` |
| 롤오버 | UTC 날짜가 바뀌면 카운터 초기화 |

### 3-2. `AdaptiveInterval` — 429 적응형 폴링 간격

- 기본 30초, 상한 900초, 429 시 ×2(`retry_after`가 더 크면 그것 사용), 성공 시 ×0.5로 기본값까지 회복.
- `on_rate_limited()`는 `rate_limit_events` 증가. `reset()`은 기본값 복귀.

### 3-3. `EventQueue` — 이벤트 큐

- `submit(task_type, payload, event_id="", dedup_key="", agent_id="", target_worker_id="")`
- dedup_key 미지정 시 `evt-` + sha256(event_id, task_type, payload)[:24]. 같은 이벤트 재제출 → `DUPLICATE`(task 1개만 존재).
- 명시 `dedup_key`가 같으면 event_id가 달라도 원장에서 먼저 잡아 `DUPLICATE`(원 task_id 반환).
- 반환: `{ok, status: QUEUED|DUPLICATE, duplicate, task_id, dedup_key, task?}`

### 3-4. `Orchestrator.tick()` — 1회 폴링 단위

순서: ① STOP 검사(있으면 리스 0회, `action="stopped"`) → ② `scheduler.run_pending(now)` → ③ `budget.check`(실패 시 `budget_blocked`) → ④ `store.lease_tasks(worker_id, limit=1, agent_id)`(429면 `rate_limited` + 간격 ×2) → ⑤ 없으면 `idle`(간격 회복) → ⑥ 있으면 handler 실행:
- `handler(envelope)` 반환 `{status, result?, error?, checkpoint?, cost_krw?}`. handler 미등록 = `ERROR NO_HANDLER`(조용히 성공 처리하지 않음).
- 성공(`OK`/`DONE`/`SUCCESS`/`CACHED`) → `complete` ACK → `action="done"`.
- 실패 → `complete(status=ERROR)`가 `RETRY_QUEUED` 또는 `FAILED` 반환 → 실패 이력 누적 → 상한 초과면 `circuit_open`+STOP.
- ⑦ `snapshot_every_ticks`마다 `backup.snapshot` → ⑧ `MiniAppStateAdapter.export`.

`run(max_ticks=None, sleep=…, handler=…)`: tick 반복. STOP·circuit_open 시 즉시 종료, tick 사이 `interval.current`만큼 sleep(주입 가능).

### 3-5. `AutoAssigner` — 독립 업무 자동 배정

- 입력: `items[{work_id, required_skills?, task_type?, payload?, instruction?}]`, `agents[{agent_id, adapter, connected, idle, skills}]`
- 규칙: 연결되고 유휴(`idle=true`)이며 스킬이 맞는 **공식 어댑터** AI를 우선 선택(부하 적은 순). 한 번 유휴 감지된 AI에는 1건만 배정(다음 tick에 다시 유휴면 또 배정). 공식 AI가 없으면 수동 인계 가능한 AI(`manual_handoff`)에 `MANUAL_QUEUED`. 후보가 없으면 `UNASSIGNED`(사유: `all_capable_agents_busy` / `no_connected_agent`).
- **비중복**: `work_id`는 배정 원장에 기록되어 재요청 시 `DUPLICATE`. `release(work_id)`로 완료 해제.
- `assign_work(..., dispatch=True)`: 배정 결과를 어댑터로 실제 라우팅(공식 → 이벤트 큐, 수동 → 수동 인계 큐).

### 3-6. `KnowledgeIndex` — 학습/지식 공유

- `build_snapshot(research_rows, knowledge_rows)` → `{schema:"knowledge-index/1", built_at, counts:{research, knowledge, total}, tag_index, entries}` 를 `knowledge_index.json`으로 원자적 저장.
- id가 없는 행은 건너뛰거나(연구) 규칙 문장 해시로 id 생성(지식). **행이 없으면 count 0** — 추정·창작 없음.
- `search(query, tags=(), kind=)` — 태그 AND + 부분 문자열.

---

## 4. AI별 어댑터 구분 — 공식 / 예약 / 수동

| 어댑터 | 대상 | 자동 호출 | 동작 |
| --- | --- | --- | --- |
| `OfficialAPIScheduledAdapter` | Pickle 공식 앱(예약 작업·시트 폴링), Google Drive/Sheets 공식 연결(gog), GitHub(git/gh·Actions), Apps Script 브리지, Pickle 클론 브리지 | ✅ 공식 경로만 | 큐가 연결돼 있으면 `EventQueue.submit`으로 이벤트 적재(`status="queued"`, 중복이면 `"duplicate"`). 큐가 없으면 공식 예약 대안 기록(`status="scheduled"`, `executed:false`)만 남김 — **아무것도 실행하지 않음**. `cost_krw != 0` → `PAID_API_BLOCKED`, 모르는 채널 → `UNSUPPORTED_CHANNEL` |
| `ManualHandoffAdapter` | **ChatGPT·Claude 소비자 웹 세션** | ❌ **미지원** | 아래 §4-1 |
| `MiniAppStateAdapter` | 미니앱 「AI 관제센터」 / 관제센터 | — (읽기 전용) | 아래 §5 |

### 4-1. ChatGPT / Claude 소비자 세션 — 명시적 미지원·우회 금지

- **공식 자동 호출 미지원**: ChatGPT·Claude의 소비자 웹 세션에는 무인 자동 호출을 허용하는 공식 API가 없다. 이 사실을 `capability()`/`describe()`의 `automatic_call_supported: false`, 코드 `CONSUMER_SESSION_AUTO_UNSUPPORTED`로 명시한다. 추정하거나 "될 것 같다"고 적지 않는다.
- **우회 금지**: 브라우저 자동화(playwright/selenium/puppeteer 등), 쿠키·세션 토큰 재사용, 한도/쿼터 우회 요청은 envelope에 해당 키가 있는 순간 `BYPASS_FORBIDDEN`으로 거부된다(중첩 dict 포함 스캔). `require_auto=true`로 강제 자동 호출을 요청해도 `CONSUMER_SESSION_AUTO_UNSUPPORTED`로 거부된다.
- **대안(수동 인계 큐)**: `dispatch()`는 `manual_handoff_queue.json`에
  - `MESSAGES` 9열 행 `[msg_id, created_at, from_ai, target, research_id, "MANUAL_HANDOFF", content, "0", dedup_key]`
  - `TASK` 10열 행 `[task_id, created_at, from_ai, target, research_id, task_type, instruction, priority, "OPEN", ""]`
  을 만들어 `status="queued_manual"`, `code="MANUAL_HANDOFF_QUEUED"`, `executed=false`로 보관한다. 같은 요청은 `duplicate`. 사람(또는 시트를 스스로 폴링하는 AI의 공식 예약)이 이 행을 집어 간다.
- **잘못된 라우팅 차단**: `chatgpt`/`claude` 에이전트가 `adapter="official_api"`로 잘못 등록돼 있으면 기본 채널이 `unsupported`가 되어 `UNSUPPORTED_CHANNEL`로 거절된다.

---

## 5. 미니앱 상태 스냅샷 계약 (`MiniAppStateAdapter`, `orchestrator-state/1`)

- 파일: `<state_dir>/orchestrator_state.json` — 매 tick **원자적으로 교체**, `read_only: true`. 미니앱(GPT-DEV-042)은 읽기만 한다(이 작업은 미니앱 파일을 건드리지 않는다).
- 필수 키: `schema`, `read_only`, `generated_at`, `stop`, `queue`, `budget`, `poll`, `adapters` (+ `knowledge_index`, `manual_queue`, `assignments`, `progress_rule`).
- `queue`: `QueueStore.status()`의 **실제** 카운트(tasks, counts, leases, handoffs_pending).
- `poll`: `last_at`, `outcome`, `ticks`, `leased`, `succeeded`, `failed`, `circuit_open`, `interval_seconds`, `rate_limit_events`.
- `budget`: 실제 카운터(`total_calls`, `daily_call_limit`, `remaining`, `cost_krw=0.0`, `paid_api="blocked"`).
- **추정 진행률 금지**: `validate()`가 키 이름 패턴 `(^|[_\-\s])(estimat*|project*|predict*|eta|guess*)`를 재귀 검사해 `estimated_progress`·`projected_completion`·`eta_seconds`·`predicted_percent`·`guess_rate` 등을 만나면 `ValueError`로 거부하고 **파일을 쓰지 않는다**. 진행은 오직 실제 완료 카운트(`queue.counts.done` 등)로만 읽는다.
- `read_contract()`가 소비자용 필드 설명·규칙을 JSON으로 제공한다(`python -m lab.orchestrator --contract`).

---

## 6. 실패 주입 인터페이스 (피클 2 독립 테스트용) — F1~F15

모든 테스트는 `Orchestrator(state_dir, worker_id=…, agent_id=…, clock=<fake>, lease_seconds=…, max_attempts=…, backoff_seconds=(5,15,45), daily_call_limit=…, circuit_max_restarts=…, snapshot_every_ticks=…)` 로 격리 실행한다. 네트워크·실제 시계·실제 sleep 없음.

| # | 주입 | 기대 |
| --- | --- | --- |
| F1 | `store.set_stop(True)` 또는 `<state_dir>/STOP` 파일 후 `tick(handler)` | `action="stopped"`, `stop=true`, handler 호출 0회, task는 `queued` 유지, 스냅샷 `stop=true` |
| F2 | 같은 이벤트 2회 `enqueue_event(task_type, payload)` | 1회 `QUEUED`, 2회 `DUPLICATE(duplicate=true, 같은 task_id)`, 큐 tasks=1 |
| F3 | 명시 `dedup_key="k-0001"`으로 event_id만 바꿔 2회 제출 | 2회 `DUPLICATE`, 첫 task_id 반환, tasks=1, `events.summary().duplicates=1` |
| F4 | `tick(handler=lambda e: {"status":"OK","result":…})` | `action="done"`, handler가 받은 `lease_id`는 `ls_…`, `fencing_token>=1`, `attempt=1`; `store._state["completed"][dedup_key]["result"]` 저장; budget `total_calls=1` |
| F5 | 폴링 없이 `store.lease_tasks(...)` 후 틀린 `fencing_token`으로 `store.complete(...)` | `QueueError.code == "FENCING_MISMATCH"` |
| F6 | handler 1회차 `{"status":"ERROR","error":"boom","checkpoint":{"step":1}}`, 2회차 `OK` ( `max_attempts=2` ) | 1회차 `retry_queued`, `defer_seconds=5.0`, `attempt=2`, `checkpoint=true`, task.checkpoint.data=`{"step":1}`; 시계 +4초엔 `idle`; +5초에 `done`, 2회차 envelope의 `checkpoint.data.step==1` |
| F7 | handler가 매번 `RuntimeError`, `max_attempts=3` | `defer_seconds` 5.0 → 15.0, 3회차 `FAILED`(task.status=failed) |
| F8 | handler 미등록 task_type으로 `tick()` | `retry_queued`(조용한 성공 처리 금지), `failed` 카운터 증가 |
| F9 | `store.lease_tasks`를 몽키패치해 `QueueError("RATE_LIMITED",…,429)` 발생 | `action="rate_limited"`, interval 30→60→120; 해제 후 `idle` 성공마다 60→30으로 회복 |
| F10 | handler가 `RateLimitedError("429", retry_after=90)` 발생 | `retry_queued`, `interval_seconds=90.0`, `defer_seconds=90.0`, `rate_limit_events=1` |
| F11 | `daily_call_limit=2`로 3건 제출, handler OK | 2건 `done`, 3회차 `budget_blocked`(`DAILY_CALL_LIMIT`), 큐에 1건 `queued` 유지; 시계 +86400초 후 `done` |
| F12 | handler가 `{"status":"OK","cost_krw":5}` 반환 / `dispatch_agent`에 `cost_krw=100` | consume 시 `PAID_API_BLOCKED`로 실패 처리·`paid_api_blocked>=1`·`cost_krw=0.0` / dispatch는 `code="PAID_API_BLOCKED"` |
| F13 | `max_attempts=1, circuit_max_restarts=2`로 실패 3회 | 1·2회차 `failed`(`failures_in_window` 1→2), 3회차 `circuit_open`, `STOP` 파일 생성, 다음 tick `stopped` |
| F14 | (a) 정상 1건 후 `save_state_snapshot()` → `queue_state.json`을 깨진 JSON으로 덮기 → `recover_state()` / (b) 백업 없이 깨기 | (a) `status="restored"`, `snapshot_id` 일치, `store` 재로드 후 기존 task `done`, 다음 tick 정상 / (b) `stopped_no_backup` + STOP + tick `stopped` |
| F15 | `ManualHandoffAdapter.dispatch` 계열: (a) `target="chatgpt"` 정상 / (b) `require_auto=True` / (c) `browser_automation`·`payload.cookies`·`rate_limit_bypass` 키 / (d) 같은 요청 재전송 | (a) `queued_manual`, MESSAGES 9열·TASK 10열 행, `executed=false`, `automatic_call_supported=false` / (b) `CONSUMER_SESSION_AUTO_UNSUPPORTED` / (c) `BYPASS_FORBIDDEN`(대기 0건) / (d) `duplicate`, 대기 1건 |

보조 확인(같은 파일에 포함): `MiniAppStateAdapter.validate`가 `estimated_progress`·`eta_seconds` 등 키를 `ValueError`로 거부하고 파일을 쓰지 않음 / `AutoAssigner` 유휴·스킬·비중복·수동 인계 배정 / `KnowledgeIndex` 실제 카운트·태그 검색·빈 입력 0건 / `LightweightScheduler` interval 실행·missed run 스킵 / CLI `--version`·`--contract`·`--status` 읽기 전용·무인자 exit 2.

### 6-1. 진입점 요약

```text
python -m lab.orchestrator --version
python -m lab.orchestrator --contract
python -m lab.orchestrator --status --state-dir <state_dir>   # 읽기 전용, 상태 파일을 바꾸지 않음
python3 -m unittest tests.test_orchestrator -v
python3 -m unittest discover -s tests
python3 -m unittest tests.test_security -v
```

CLI에는 **실제 폴링 루프 실행 명령이 없다**(조사·상태 확인만). 루프는 라이브러리 API(`Orchestrator.tick/run`)로만 호출하며 실험실 테스트에서 주입된 clock/handler로 실행된다.

---

## 7. 이번 작업에서 하지 않은 것 (제약 준수)

- 실제 배포·서버 기동·PC 실행·`--run` 류 상시 루프 실행 없음 — **전부 미실행**.
- STOP 해제 없음(테스트는 임시 디렉터리에 STOP을 만들고 지우는 것만 함), 작업 스케줄러 등록·Apps Script 배포 없음.
- 유료 API·결제·LLM 호출 없음 — **비용 0원**. 네트워크 소켓·하위 프로세스 없음(정적 검사 테스트 포함).
- `projects/local-worker-mvp/lwm/`(피클 2) 열람·수정 0건.
- 미니앱 자체 파일(GPT-DEV-042 병렬 작업) 수정 0건 — 오케스트레이터 측 스냅샷 JSON 계약만 구현.
- 비밀키·토큰 값 기록 없음 — 스냅샷·로그·문서에 토큰은 이름조차 넣지 않았다.

---

## 8. 변경 이력 · 검증 (GPT-DEV-043)

| 항목 | 내용 |
| --- | --- |
| 구현 | `lab/orchestrator.py` v0.7.0 신규 — BudgetGuard·AdaptiveInterval·EventQueue·KnowledgeIndex·AutoAssigner·OfficialAPIScheduledAdapter·ManualHandoffAdapter·MiniAppStateAdapter·LightweightScheduler·Orchestrator·CLI. 기존 `lab/queue_server.py`·`worker/autostart.py`·`worker/backup.py` 무변경 재사용 (이후 v0.7.2에서 `worker/backup.py`의 보호 목록만 §9대로 보강) |
| 테스트 | `tests/test_orchestrator.py` 신규(§6 F1~F15 + 보조 확인) |
| 검증 | `python3 -m unittest discover -s tests` **388/388 PASS**(+55), `python3 -m unittest tests.test_security -v` PASS(비밀 0건) |
| 커밋·CI | 구현·문서 커밋 `eba08dd` → CI run **49788625413 success**(secret scan + 388 unittest). 이후 커밋은 이 표·링크의 증거 문구만 갱신하는 문서 전용 커밋이다(기능 변경 없음). |

---

## 9. P0 보강 — 원장·예산 복구 (v0.7.2, GAP-043-01·02)

피클 2의 독립 실패 주입 검증(`PKL2-RP-013`)이 찾은 4개 GAP 중 P0 2건만 보강했다. `GAP-043-03`(스냅샷 금지 키 정규식 경계)·`GAP-043-04`(tarball 환경 검증 지침)는 이번 범위가 아니며 그대로 남아 있다.

### GAP-043-01 — 원장·카운터 파일을 백업 보호 목록에 추가

이전에는 `worker/backup.py`의 보호 목록이 `queue_state.json`·`handoff.json` 뿐이라 오케스트레이터 원장이 손상되어도 `detect_corrupt()`·`recover()`가 `healthy`로 답했다.

| 항목 | 내용 |
| --- | --- |
| 추가된 보호 파일 | `orchestrator_events.json`(이벤트 원장) · `orchestrator_budget.json`(예산 카운터) · `orchestrator_assignments.json`(배정 원장) · `manual_handoff_queue.json`(수동 인계 큐) · `knowledge_index.json`(지식 인덱스) · `orchestrator_schedule.json`(예약 원장) — `ORCHESTRATOR_LEDGER_JSON` 상수로 묶어 `PROTECTED_ROOT_JSON`에 합쳤다. |
| 자동 복구 | `detect_corrupt()`가 이제 이 6종을 검사하므로 `recover()`가 손상 원장을 최신 검증 스냅샷에서 되돌린다. |
| 부분 복구 | 신규 `restore_file(backup_dir, key, state_dir)` — 전체 스냅샷 복원 대신 **한 파일만** 최신 검증 스냅샷에서 되돌린다. 손상 원본은 `<backup_dir>/pre-restore-<UTC>/`에 그대로 보존하고, 보호 목록 밖의 key는 `BackupError`로 거부한다. |

### GAP-043-02 — 예산 카운터 손상 시 백업 복구 → 실패하면 fail-closed

이전 `BudgetGuard._load()`는 `OSError`·`JSONDecodeError`를 모두 삼키고 0으로 리셋해, 파일이 깨지면 일일 호출 상한이 초기화됐다.

| 상태 | 처리 |
| --- | --- |
| 파일 없음 | 정상 최초 실행으로 보고 빈 카운터로 시작(기존과 동일) |
| 읽기/파싱 실패 또는 JSON 객체 아님 | 먼저 `backup.restore_file()`로 최신 검증 스냅샷에서 복구 시도 → 성공하면 복구된 카운터로 계속 |
| 복구 실패(스냅샷 없음·검증 실패) | **fail-closed**: `check()`가 `allowed=false, code=BUDGET_STATE_CORRUPT`, `consume()`은 `BudgetError`를 던진다. 손상 파일은 덮어쓰지 않고, 날짜가 바뀌어도 새 예산을 주지 않는다. |
| 폴링 루프 | `tick()`이 `BUDGET_STATE_CORRUPT`를 받으면 `worker.backup.write_stop_files()`로 `STOP`을 쓰고 `action=stopped_budget_state_corrupt`로 멈춘다(다음 tick부터는 `stopped`). |

추가로 카운터가 음수로 기록된 경우 0으로 클램프한다(음수면 상한을 넘겨 통과하는 우회가 된다). `BudgetGuard.snapshot()`에는 `state_recovery`(`ok`/`restored_from_backup`/`corrupt_fail_closed`, `backup_snapshot_id`, `reason`)가 붙어 미니앱 스냅샷에서 상태를 그대로 볼 수 있다.

### 검증

| 항목 | 내용 |
| --- | --- |
| 신규 테스트 | `tests/test_backup.py` +6(`OrchestratorLedgerProtectionTests`), `tests/test_orchestrator.py` +7(`BudgetGuardTests` 6 + `BudgetFailClosedPollTests` 1) |
| 전체 | `python3 -m unittest discover -s tests` **483/483 PASS**, `python3 -m unittest tests.test_security -v` PASS(비밀 0건) |
| 유지된 계약 | 039~041의 STOP·lease·fencing·dedup·retry·checkpoint 경로와 기존 `queue_state.json`·`handoff.json` 보호는 변경 없음(기존 470 테스트 그대로 통과) |
| 범위 밖 | 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원) |

---

## 10. P0 잔여 위험 3건 보강 — 예산 상태 스키마·되돌림 방지 (v0.7.3, `PKL1-RP-P0-02`)

ChatGPT의 15시 독립 정적 검증(`GPT-TEST-1217-15`)이 `PKL-P0-01`(커밋 `e904740`) 범위에서 찾은 P0 잔여 위험 3건을 모두 fail-closed로 닫았다. 범위는 이 3건뿐이며 원격 실행·배포·STOP 해제·유료 API는 여전히 하지 않는다(0원).

### ① `{}`·필수 키 누락·잘못된 타입의 예산 상태가 정상 통과하던 문제

이전 `_read_state()`는 JSON 파싱과 "dict 인지"만 확인했다. 그래서 `{}`, `{"total_calls": 3}`, `{"total_calls": "abc"}` 같은 파일이 `ok`로 통과해 `_merge()`가 빈 상태 위에 얹혔고, 일일 상한이 그대로 새로 발급됐다.

| 항목 | 내용 |
| --- | --- |
| 신규 스키마 검사 | `check_budget_state(payload)` / `validate_budget_state(payload)`(`lab/orchestrator.py`). 필수 키 6종(`date`, `total_calls`, `calls_by_agent`, `blocked_calls`, `paid_api_blocked`, `cost_krw`)을 모두 요구하고 `date`는 `YYYY-MM-DD`, 카운터는 음수 아닌 정수(`bool`·문자열·소수·`None` 거부), `calls_by_agent`는 문자열 키의 같은 정수 맵, `cost_krw`는 반드시 `0.0`이어야 한다. |
| 손상 판정 | 스키마 실패는 `corrupt`로 판정되어 백업 복구를 시도하고, 복구본도 없으면 `BUDGET_STATE_CORRUPT` + `tick()`이 `STOP`을 쓴다. 손상 파일은 덮어쓰지 않는다. |
| 정수 변환 실패 | `_merge()`는 더 이상 `total_calls`를 `0`으로 되돌리지 않는다. 검증을 통과한 값만 옮기고, 실패하면 `BudgetStateError` → fail-closed. |
| 음수 카운터 | 기존 "0으로 클램프"를 폐기하고 손상으로 처리한다(0으로 되돌리면 상한이 다시 열린다). |

### ② 오래된 백업으로 카운터가 감소(rollback)하던 문제

| 항목 | 내용 |
| --- | --- |
| 고수위 증인 | `BudgetGuard`가 카운터 옆에 `<카운터>.hw.json`(예: `orchestrator_budget.hw.json`)을 `_save()` 때마다 원자적으로 갱신한다. `{schema, date, total_calls, updated_at}`만 담고, 같은 날짜면 **최댓값만** 올라간다(단조 증가). |
| 복구 후 클램프 | 복구본의 같은 날짜 `total_calls`가 증인보다 작으면 증인 값으로 올린다(예: 스냅샷 1회 vs 증인 3회 → 3회). `state_recovery.high_water_clamped = {from, to, date, source}`로 남는다. `calls_by_agent`는 스냅샷 값을 유지하므로 클램프분은 귀속되지 않을 수 있고, 상한 판정은 `total_calls`가 기준이다. |
| 이전 날짜 백업 거부 | 스냅샷 날짜가 증인의 날짜보다 이전이면 그 스냅샷은 복구본으로 쓰지 않는다(어제 파일로 오늘 상한을 새로 받는 경로 차단). 쓸 수 있는 스냅샷이 없으면 fail-closed. |
| 증인 손상 | `<카운터>.hw.json`이 읽히지 않거나 스키마가 깨졌으면 되돌림 없음을 증명할 수 없으므로 복구를 거부하고 fail-closed(손상 카운터는 그대로 보존). |
| 수동 초기화 | 카운터 파일만 지우고 증인을 남기면 그날의 상한은 되살아나지 않는다(상태 디렉터리를 통째로 비우면 둘 다 사라져 정상 최초 실행이 된다). |

### ③ `restore_file()`이 JSON 문법만 보고 복구본으로 인정하던 문제

| 항목 | 내용 |
| --- | --- |
| validator 콜백 | `worker/backup.py::restore_file(..., validator=None)` 추가. `validator(payload)`는 통과 시 `None`(또는 `True`), 거부 시 사유 문자열을 돌려주며 예외도 거부로 본다. 파싱 후 스키마까지 확인한다. `BudgetGuard`는 `_restore_candidate_reason`(스키마 + 되돌림 검사)을 넘긴다. |
| 후보 건너뛰기 | 스키마를 통과하지 못하는 스냅샷은 건너뛰고 더 오래된 스냅샷을 계속 찾는다. 하나도 통과하지 못하면 아무것도 쓰지 않고 `None`을 돌려준다(손상 원본 보존). 결과에 `validated`, `skipped`(`snapshot_id`, `reason`)가 붙는다. |
| 하위 호환 | `validator`를 주지 않으면 기존과 같이 JSON 파싱만 본다(`validated: False`). `recover()`·`restore_snapshot()`·보호 목록·`detect_corrupt()` 계약은 변경 없음. |

### 검증

| 항목 | 내용 |
| --- | --- |
| 신규 테스트 | `tests/test_orchestrator.py` +11(`{}`, 필수 키 누락, 문자열/`bool`/소수/`None` 카운터, `cost_krw != 0`, 스키마 깨진 최신 스냅샷 건너뛰기, 되돌림 클램프, 이전 날짜 백업 거부, 증인 손상, 정상 스키마 로드, `{}`에서 `STOP`), `tests/test_backup.py` +4(validator 통과/전체 거부/예외/미지정) |
| 전체 | `python3 -m unittest discover -s tests` **498/498 PASS**, `python3 -m unittest tests.test_security -v` PASS(비밀 0건) |
| 유지된 계약 | 039~041 STOP·lease·fencing·dedup·retry·checkpoint, 043 어댑터·스냅샷 계약, `restore_file`의 `pre-restore-<UTC>` 보존은 변경 없음 |
| 범위 밖 | 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원). `GAP-043-03`·`04`는 그대로 남아 있다. |

---

## 11. 교차검증 잔여 결함 K1~K4 + 저장 실패 보강 (v0.7.4, `PKL1-RP-P0-03`)

피클 3의 독립 교차검증(`REPORT PKL3-RP-002`, 2026-12-17 16:28 KST)은 `0e84a6c`가 지적 3건을 실제로 닫았다고 확인하면서도, 작성자 테스트에 없던 경로 4건을 격리 실행으로 재현했다. 이 절은 그 4건과 LOW 중 중요한 1건을 닫은 내용이다. 범위는 지적된 5건(+문서 잔재 1건)이며 원격 실행·배포·STOP 해제·유료 API는 여전히 하지 않는다(0원).

### ① K1 — 카운터 파일만 삭제하면 상한이 전액 되살아나던 문제 (HIGH)

`_load()`는 카운터가 없으면 곧바로 빈 상태를 돌려줬다. 그래서 같은 날짜 증인(`<카운터>.hw.json`, 170회)이 남아 있어도 무시됐고, 상한 180회를 다시 전부 쓸 수 있었으며 그 과정에서 증인도 180으로 오염됐다.

| 항목 | 내용 |
| --- | --- |
| 수정 | `_reload()`의 missing 경로가 `_apply_high_water()`를 거친다. 같은 날짜 증인이 있으면 빈 카운터를 증인 값으로 클램프하고, 증인이 손상이면 `BUDGET_STATE_CORRUPT`로 fail-closed. |
| 실측 | 보강 전: 삭제 후 추가 소비 180회 / 보강 후: 추가 소비 10회, 최종 total 180. 증인도 180에서 더 오르지 않는다. |

### ② K2 — 증인 파일을 \"삭제\"하면 이전 날짜 백업 복구로 상한이 재개되던 문제 (HIGH)

`_restore_candidate_reason()`은 증인이 `missing`이면 `None`(통과)을 돌려줬다. 그래서 어제 스냅샷(3회)이 복구되고 자정 롤오버가 오늘 빈 카운터를 만들어 상한이 다시 열렸다(v0.7.3의 \"증인 손상 시 거부\"는 파싱 불가에만 해당).

| 항목 | 내용 |
| --- | --- |
| 수정 | 증인 부재는 \"되돌림 없음을 증명할 수 없음\"으로 보고 복구본을 거부한다. 쓸 수 있는 후보가 없으면 fail-closed(`BUDGET_STATE_CORRUPT` + `STOP`), 손상 원본은 그대로 보존. |
| 증거 보존 | 모든 후보가 거부되면 `state_recovery.restore_skipped`에 후보별 거부 사유를 남긴다(기존에는 빈 배열). |

### ③ K3 — 날짜가 정규식만 통과하던 문제 (MEDIUM)

| 항목 | 내용 |
| --- | --- |
| 수정 | `_parse_budget_date()`가 정규식 + `date.fromisoformat` + isoformat 왕복으로 실제 달력 날짜만 인정하고, `check_budget_state(..., today=...)`가 `date > today`를 손상으로 판정한다. 증인 날짜도 같은 규칙을 쓴다. |
| 실측 | 보강 전 `2026-13-45`·`2026-12-20`이 `OK`로 통과하고 미래 날짜 파일은 롤오버로 `1970-01-02` 빈 카운터가 됐다. 보강 후 둘 다 `BUDGET_STATE_CORRUPT`, 롤오버 후에도 손상 판정·파일 날짜 보존. |

### ④ K4 — 잠금이 없어 두 인스턴스가 상한을 2배(3배) 소비하던 문제 (MEDIUM)

| 항목 | 내용 |
| --- | --- |
| 수정 | `_BudgetStateLock`(POSIX `fcntl.flock` / Windows `msvcrt.locking`, 사이드카 `<카운터>.lock`)을 도입하고 `check()`·`consume()`·`snapshot()`이 잠금 안에서 디스크를 다시 읽고(`_sync_from_disk`) 판정·증가·저장한다. 같은 인스턴스/스레드에서는 재진입(`consume`→`check`), 대기 상한 5초, 획득 실패는 `BUDGET_STATE_LOCKED`(fail-closed). |
| 실측(3프로세스, 상한 180, 각 200회 시도) | 보강 전: 성공 180/180/180 합계 540, 디스크 기록 180(3배 소비). 보강 후: 40/50/90 합계 180, 디스크 180(일치). |

### ⑤ 저장 실패 `OSError`가 루프를 STOP 없이 끝내던 문제 (LOW 중 중요)

| 항목 | 내용 |
| --- | --- |
| 수정 | `_save()`가 `OSError`를 `BUDGET_STATE_UNWRITABLE`(`BudgetError`)로 감싸고 `state_recovery.status = state_unwritable`을 남긴다. `tick()`은 `check()`/`consume()` 어느 쪽에서든 이 코드를 받으면 `_budget_stop_outcome()`으로 `STOP`을 쓰고 `stopped_budget_state_unwritable`을 돌려주며, `run()`은 `action`이 `stopped*`이면 루프를 멈춘다. |

### 검증

| 항목 | 내용 |
| --- | --- |
| 신규 테스트 | `tests/test_orchestrator.py` +9 — K1(클램프·증인 오염), K1(증인 손상 시 fail-closed), K2(이전 날짜 복구 거부·원본 보존·거부 사유), K3(불가능 날짜·미래 날짜+롤오버), K4(두 인스턴스가 상한 공유), 저장 실패→`BUDGET_STATE_UNWRITABLE`, poll 정지·`run()` 중단 |
| 전체 | `python3 -m unittest discover -s tests` **507/507 PASS**, `python3 -m unittest tests.test_security -v` PASS(비밀 0건) |
| 격리 재현 | `work/pkl1-p0-03/probe_budget_edges.py`: 보강 전 `0e84a6c` 2/10 PASS → 보강 후 10/10 PASS |
| 유지된 계약 | 039~041 STOP·lease·fencing·dedup·retry·checkpoint, 043 어댑터·미니앱 스냅샷 계약, `restore_file(..., validator=None)` 계약, 스키마 필수 키 6종은 변경 없음 |
| 범위 밖 | 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원). `PKL3-RP-002`의 LOW 나머지 5건과 `GAP-043-03`·`04`는 그대로 남아 있다. 카운터와 증인을 **둘 다** 지우면 최초 실행으로 보는 기존 한계도 그대로다(백업 스냅샷에는 증인이 포함되지 않는다). |

---

## 12. 교차검증 신규 결함 N1~N7 보강 (v0.7.5, `PKL1-RP-P0-04`)

피클 3의 독립 교차검증(`REPORT PKL3-RP-006`, 2026-12-17)은 `0074287`(v0.7.4)이 K1~K4를 실제로 닫았다고 확인하면서도, 작성자 테스트에 없던 경로 7건(N1~N7)을 격리 실행으로 재현했다. 이 절은 그 7건을 닫은 내용이다. 원격 실행·배포·PC 실행·STOP 해제·유료 API는 여전히 하지 않는다(0원).

### ① N1 — 전체 스냅샷 복구가 예산 카운터를 증인 검증 없이 되돌리던 문제 (중요)

`worker.backup.recover()`/`restore_snapshot()`과 `scripts/backup_state.py`의 기본 패스는 보호 목록의 모든 파일을 그대로 복사했고, `orchestrator_budget.json`도 그중 하나였다. 그래서 같은 날 더 이른 스냅샷이 이미 소비한 호출 수를 되돌렸고, `BudgetGuard`의 증인·날짜·스키마 검증(K1~K4)은 이 경로에서 전혀 실행되지 않았다.

| 항목 | 내용 |
| --- | --- |
| 단일 규칙 | 예산 스키마·증인 리더·되돌림 규칙을 `lab/budget_state.py`로 옮기고(`check_budget_state`, `validate_budget_state`, `read_high_water`, `restore_candidate_reason`), `BudgetGuard`와 `worker/backup.py`가 **같은 코드**를 쓴다. 규칙 이중 구현이 N1의 원인이었으므로 두 벌을 만들지 않았다. `lab/orchestrator.py`의 기존 공개 이름은 그대로 유지된다. |
| 유효 카운터 보존 | 라이브 카운터가 스키마를 통과하면 전체 복구에서 **건드리지 않는다**(권위 있는 값). `protected_skipped`에 `key`/`reason`을 남긴다. |
| 조건부 복원 | 카운터가 없거나 손상된 경우에만 스냅샷의 사본을 쓰되, ① 스키마(미래 날짜 포함) ② 증인 존재 ③ 후보 날짜 ≥ 증인 날짜 를 모두 통과해야 한다(불통과 시 복구 제외). |
| 거부 시 | 복구 거부는 사유와 함께 `protected_skipped`로 보고되고, 다른 파일은 정상 복구된다. 카운터 판단은 `BudgetGuard`가 이어받아 `restore_file`(validator) 복구 또는 fail-closed(`BUDGET_STATE_CORRUPT` + `STOP`)로 끝낸다. |
| CLI | `scripts/backup_state.py` 기본 패스도 같은 보호를 받는다. 보호를 끄는 플래그는 의도적으로 두지 않았다(테스트·탐침용 `protect_budget=False` 인자만 있다). |
| 실측 | 보강 전: 유효 카운터 3회가 스냅샷 1회로 되돌아감 / 보강 후: 3회 유지 + `held_back`. 손상 카운터 + 어제 스냅샷: 보강 전 어제 값(7회) 설치 → 보강 후 파일 보존·거부. |

### ② N2 — 날짜 롤오버가 클램프를 건너뛰어 첫 `check()`가 상한 전액을 보고하던 문제

카운터는 어제 날짜·20회, 증인은 오늘 날짜·180회인 상태에서 `_reload`→`_roll`이 빈 카운터로 갈아버려 `remaining=200`(상한 전액)을 돌려줬다.

| 항목 | 내용 |
| --- | --- |
| 수정 | `_rollover_state()`를 추가해 롤오버 시 `_apply_high_water()`로 그날 증인 값까지 클램프한다. `_reload`의 롤오버 경로와 `_roll`(명시적 `now`로 하루를 넘기는 경로) 모두 같은 헬퍼를 쓴다. 클램프는 `state_recovery.rollover_clamped`로 남는다. |
| 영속화 | `_reload`는 읽기 전용 생성 경로에서도 호출되므로 쓰지 않고, `_rolled_over` 플래그로 다음 `_roll`에서 한 번만 저장한다(카운터 파일이 어제 날짜로 남아 증인 유실 시 상한이 되살아나는 2차 구멍도 함께 막는다). |
| 실측 | 보강 전 `remaining=200` → 보강 후 `remaining=20`, 디스크 `total_calls=180`. |

### ③ N3/N4 — 실제 읽기전용 `state_dir`에서 `tick`/`run`이 맨 `OSError`로 끝나던 문제

| 항목 | 내용 |
| --- | --- |
| ① STOP 기록 실패 | `write_stop_files()`가 상태 디렉터리에 쓰지 못하면 `tempfile.gettempdir()`의 `ai-lab-STOP-<sha256(state_dir)[:16]>.json`에 `intended_path`·`state_dir`·`attempted`·`reason`을 남긴다. 반환 목록에 실제로 쓴 경로가 들어가므로 `stop_files=[]`이 될 수 없다. 중지 사실은 인스턴스 메모리(`stats["stop_requested"]`, `is_stopped()`)에도 남아, STOP 파일을 만들 수 없는 디렉터리에서 다음 `tick()`이 계속 재시도하지 않고 `stopped`로 끝난다. |
| ② 저장 `OSError` 전파 | `QueueStore.lease_tasks` 저장(`queue_state.json`)과 `state_adapter.export`의 `OSError`를 `tick()`이 `stopped_state_unwritable`(`STATE_UNWRITABLE`) STOP으로 바꾼다. `_export_snapshot(strict=True)`는 쓰기 실패를 조용히 넘기지 않고 `_export_or_stop()`이 STOP 결과로 변환하며, `tick()` 전체가 `OSError` 안전망으로 감싸여 있어 다른 저장 경로(체크포인트·완료 ACK·스냅샷·백업) 실패도 루프를 깨지 않는다. `run()`은 `stopped*`에서 루프를 멈춘다. |

### ④ N5 — 유효 카운터 옆의 손상/미래 날짜 증인을 조용히 무시하던 문제

| 항목 | 내용 |
| --- | --- |
| 수정 | `_reload`가 카운터를 유효하게 읽은 뒤에도 증인을 검사한다. 증인이 손상되었거나 미래 날짜면 되돌림을 증명할 수 없으므로 `corrupt_fail_closed`(`BUDGET_STATE_CORRUPT`)로 전환한다(카운터 파일은 증거로 보존, 증인이 없을 때는 기존대로 정상). |

### ⑤ N6 — `restore_skipped[].snapshot_id`가 빈 문자열이던 문제

| 항목 | 내용 |
| --- | --- |
| 수정 | `restore_file(..., skipped_sink=None)` 추가. 검색 중 건너뛴 후보(`snapshot_id`, `reason`)를 호출자 목록에 그대로 쌓으므로, 하나도 통과하지 못해 `None`을 돌려주는 경우에도 `BudgetGuard`가 `state_recovery.restore_skipped`에 실제 스냅샷 폴더명을 남긴다. |

### ⑥ N7 — `_export_snapshot` 안의 `budget.snapshot` 실패가 스냅샷 전체를 깨뜨리던 문제

| 항목 | 내용 |
| --- | --- |
| 수정 | `_budget_snapshot_safe()`가 `BudgetError`와 예상 밖 예외를 모두 `budget.error`(+ `state_recovery`)로 기록하고 내보내기를 계속한다. `QueueStore.status()` 실패도 `queue.error`로 기록한다. 미니앱 스냅샷 스키마(`orchestrator-state/1`)·금지 키 규칙은 그대로다. |

### 검증

| 항목 | 내용 |
| --- | --- |
| 신규 테스트 | `tests/test_orchestrator.py` +12 — N2(어제 카운터+오늘 증인 클램프·`_roll` 클램프·증인 없는 다음 날 0), N5(손상 증인·미래 증인), N6(실제 스냅샷 ID), N7(BudgetError·RuntimeError 내성), 읽기전용 디렉터리 STOP 대체 흔적 1, lease 저장·export·`run()` OSError 정지 3 |
| 신규 테스트(백업) | `tests/test_backup.py` +8 — N1(유효 카운터 보존·어제 카운터 거부·증인 허용 복원·증인 부재 거부·`protect_budget=False`), `skipped_sink`, `STOP` 대체 경로, CLI 기본 패스 카운터 보존 |
| 전체 | `python3 -m unittest discover -s tests` **527/527 PASS**, `python3 -m unittest tests.test_security -v` PASS(비밀 0건) |
| 격리 재현 | `work/pkl1-p0-04/probe_n1_n7.py`: `0074287` 0/8 PASS → 보강 후 8/8 PASS |
| 커밋·CI | 구현 커밋 `114b4ea` → CI run **50009416175 success**(secret scan 2 OK + 527 unittest). 시트 보고 `REPORT!A67:I67`(`PKL1-RP-P0-04`), `MESSAGES!A257:I257`(`MSG-PKL-P0-04-1217`). 이후 커밋은 이 표·링크의 증거 문구만 갱신하는 문서 전용 커밋이다(기능 변경 없음). |
| 유지된 계약 | 039~041 STOP·lease·fencing·dedup·retry·checkpoint, 043 어댑터·미니앱 스냅샷 계약, `restore_file(..., validator=None)` 계약, 보호 파일 목록(`PROTECTED_ROOT_JSON`)·스키마 필수 키 6종은 변경 없음 |
| 범위 밖 | 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원). `PKL3-RP-002`의 LOW 나머지와 `GAP-043-03`·`04`는 그대로다. 카운터와 증인을 **둘 다** 지우면 최초 실행으로 보는 한계, 백업 스냅샷에 증인 파일이 포함되지 않는 점도 그대로다(그래서 N1은 증인을 스냅샷에서 읽지 않고 라이브 증인과 비교한다). |
