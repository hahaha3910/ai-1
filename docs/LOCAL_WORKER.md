# Windows 로컬 워커 설계·MVP (GPT-DEV-017 / 019 / 022 / 024)

작성: Pickle-1 (v0.5, 2026-12-16) · 비용 0원 · 유료 API 0원 · 실제 PC 미접속(설계·격리 테스트만 수행)

## 1. 대상 PC 사양과 강제 규칙 (GPT-DEV-019)

사용자 제공 작업관리자 확인값(추정 금지):

| 항목 | 확인값 |
| --- | --- |
| OS | Windows |
| CPU | Intel 12세대 Core i5, 6코어 12스레드, 기본 2.50GHz (정확 모델 미확인) |
| GPU | RTX 3050, 전용 VRAM 8GB |
| RAM | DDR4 3200 16GB (슬롯 1/2 사용), 사용률 70~72% |
| 저장장치 | NVMe SSD 932GB, C: 여유 125GB |

강제 규칙(코드에 하드 하한으로 구현):
- **C: 여유 40GB 하한 유지**: `ResourceGuard`는 `min_free_disk_gb < 40` 설정을 거부하고,
  여유가 40GB 미만이면 작업을 `DENIED` 처리한다.
- **다운로드 전 용량 검사**: `download_bytes`가 있으면 `여유 - 다운로드 < 40GB`일 때 거부.
- **GPU 작업 동시 1개 / 작업 슬롯 동시 1개**: 설정에서 1이 아니면 거부, 실행 시 lease 파일
  잠금(`locks/job.lock`, `locks/gpu.lock`)으로 강제.
- **RAM 상한**: 사용률이 `max_ram_used_percent`(기본 88%) 이상이면 작업 거부(기본 사용률 70~72% 고려).
- **개인 파일 자동 삭제 금지**: 워커는 어떤 개인 파일도 열람·삭제하지 않는다. 작업 파일은
  전용 `sandbox/` 폴더 안에만 쓰며, 자기 잠금 파일/로그만 다룬다.

## 2. 안전 경계 (GPT-DEV-017)

| 위협 | 차단 방법 |
| --- | --- |
| 임의 원격 셸 | 화이트리스트 3종만 실행: `status_check`, `sandbox_test_file`, `safe_compute`. `subprocess`/`eval`/`exec` 없음(단, GPU 감지용 `nvidia-smi` 조회만 예외, 읽기 전용) |
| 개인 파일 접근 | `sandbox_test_file`은 영문/숫자/`._-` 64자 이내 파일명만, symlink 거부, resolve 후 `sandbox/` 부모 일치 검사. 그 외 경로 인자 없음 |
| 공개 포트 | 서버 소켓을 열지 않음. `HttpQueueTransport`는 outbound HTTPS 요청만 수행(평문 HTTP는 loopback만). heartbeat에 `listening_ports: 0` 기록 |
| 관리자 권한 | 설치 스크립트는 표준 사용자 권한만 사용(`%LOCALAPPDATA%\AiLabWorker`), 서비스·방화벽 규칙 없음 |
| 비밀 노출 | 토큰은 환경변수(`token_env`, 기본 `AI_LAB_WORKER_TOKEN`)에서만 읽고 로그·상태 JSON에 기록하지 않음 |
| 중복 실행 | `dedup_key` + TTL 캐시 + `state/worker_state.json` 처리 원장 |
| 긴급 정지 | `STOP` 파일(작업 폴더) 또는 플래그. 감지 시 폴링 중단, 새 작업 `STOPPED`, heartbeat `STOPPED`. `--resume`으로 재개 |
| 무단 설치/결제 | 설치 스크립트는 외부 다운로드 없음. `ai_calls` 예산 외 유료 호출 경로 없음 |
| PC 오프라인 | 워커가 없으면 클라우드/시트 기반 작업만 진행하고 나머지는 큐에 대기(워커는 재접속 시 자동 재개) |

## 3. 인증된 outbound 큐 프로토콜 (GPT-DEV-022)

`worker/queue.py`의 `HttpQueueTransport`는 `queue_url` 기준으로 세 엔드포인트만 호출한다.
모두 `Authorization: Bearer <토큰>` 헤더를 사용한다(토큰은 환경변수에서 읽음).

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| GET | `/tasks?worker_id=<id>&limit=1` | - | `{"tasks": [{"task_id","task_type","payload","dedup_key","attempt"}]}` |
| POST | `/heartbeat` | 작업자 상태·자원·예산·캐시 지표 | `{"ok": true}` |
| POST | `/results` | 결과(첫 전송 전체, 이후 변경분 delta만) + `attempt` | `{"ok": true}` |

작업 형식 예(선택 필드 `attempt`: 정수, 기본값 1 — 피클 2와 합의된 재시도 횟수 추적용 호환 필드):
```json
{"task_id": "T-100", "task_type": "safe_compute", "dedup_key": "t-100-v1", "attempt": 1,
 "payload": {"op": "mean", "numbers": [1, 2, 3]}}
```
`attempt`는 생략하면 1로 정규화되고(음수·불리언·소수 거부), 작업 결과·부분(delta) 결과·heartbeat
결과 전송에 그대로 유지된다. lease/체크포인트/인계 기록(`handoff.py`)에도 같은 `attempt` 필드가
포함되어 피클 1↔2가 같은 재시도 횟수를 공유한다.
허용 작업:
- `status_check`: 워커 상태·자원 스냅샷·예산·캐시 지표 반환.
- `sandbox_test_file`: `{"name": "probe.txt", "content": "..."}` → 전용 sandbox에 쓰고 검증 후 유지.
- `safe_compute`: `sum|mean|min|max|count|median|clamp|sha256`만 허용, 숫자 10,000개·텍스트 64KB 제한.

예산: `payload.ai_calls`가 0 초과일 때만 `DailyCallBudget`에서 차감한다(로컬 작업은 0회).
사용자 수동 사용 여유분(기본 20)을 남기고, 소진되면 `WAITING_BUDGET`으로 대기·보고한다.

## 4. 피클 1 ↔ 피클 2 체크포인트 인계 (GPT-DEV-024)

`worker/handoff.py`의 `HandoffStore`가 `state/handoff.json` 한 파일에 lease·체크포인트·인계·
중복 원장을 원자적으로 저장한다.

- **lease**: 소유자(`pickle-1`/`pickle-2`)별 1개, `fencing_token` 증가. 다른 소유자가 활성
  lease를 가져가면 `LeaseConflict`. 오래된 토큰으로 갱신/체크포인트 쓰기를 거부.
- **체크포인트**: 진행률, 남은 작업, 파일 참조, 테스트 상태, 상태 데이터, `dedup_key`,
  `attempt`(선택, 기본 1, lease에서 상속)를 SHA-256 체크섬과 함께 저장. 읽을 때 체크섬 불일치면 `CheckpointCorrupt`.
- **인계 흐름**: `acquire` → `handoff`(체크포인트 저장 + lease 반납 + OFFERED) →
  `accept`(체크섬 검증 + 새 fencing token으로 lease 획득, 중복 accept는 멱등) →
  `complete`(lease 반납 + 중복 원장 기록).
- **양쪽 부족 시**: `route(... available={"pickle-1": False, "pickle-2": False})` →
  `WAIT` + `BOTH_UNAVAILABLE_WAITING` 이벤트 기록(보고), 무한 재시도 없음.
- **약관 준수**: 각 피클은 자기 독립 할당량만 사용한다. 토큰·자격증명은 인계 파일에 넣지
  않으며 한도 우회를 하지 않는다. 인계 파일에는 작업 상태만 담긴다.

## 5. 실제 PC 접근 여부와 최소 1회 설치 절차

- **실제 PC 접근 여부**: Pickle 1은 사용자 Windows PC에 직접 접속하지 않는다(원격 셸·포트
  없음). 이번 작업은 코드·격리 테스트만 수행했고, 실제 PC 설치·실행은 아직 하지 않았다.
- **최소 1회 설치 절차(사용자, 비관리자)**:
  1. 저장소를 받은 폴더에서 `powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1`
     (미리 보기: `-DryRun`). 관리자 권한 불필요, 외부 다운로드 없음.
  2. `%LOCALAPPDATA%\AiLabWorker\config.json`에서 `queue_url`, `worker_id` 수정.
  3. 사용자 환경변수에 토큰 설정: `setx AI_LAB_WORKER_TOKEN "..."` (파일에 저장 금지).
  4. 오프라인 확인 `run_worker.cmd --status` → 단일 폴링 `run_worker.cmd --once` →
     상시 실행 `run_worker.cmd` (원하면 설치 시 `-CreateStartupTask`로 로그온 작업 등록).
  5. 긴급 정지: `%LOCALAPPDATA%\AiLabWorker\STOP` 파일 생성 또는 `run_worker.cmd --stop`.

## 7. 인증 큐 연결 (GPT-DEV-032)

워커가 실제로 작업을 받는 경로는 두 가지이고, 프로토콜·토큰 규칙은 하나다.
자세한 스키마·상태·재시도 규칙은 `docs/WORKER_QUEUE.md` 참고.

1. **무료 HTTPS (PC 밖에서도 닿음)** — 사용자가 직접 배포한 Apps Script 웹앱 v1.3(`bridge/Code.gs`)의
   `/exec` URL 을 `config.json` 의 `queue_url` 에 넣는다(`auth_mode: "body"`). Apps Script 는 헤더를 읽을 수 없으므로
   토큰은 **POST JSON 본문(`worker_token`)으로만** 보내고 URL 쿼리에는 넣지 않는다(브리지·큐 서버 모두 쿼리 토큰을 거부).
   서버는 해시·만료·scope 만 갖는다. GET 은 비비밀 상태만 반환한다.
2. **로컬 검증 (loopback 전용)** — `python -m lab.queue_server --tokens-file <레지스트리>` 로 127.0.0.1 에만 띄운다.
   공개 포트는 열지 않으며, `0.0.0.0` 바인딩은 코드가 거부한다.

토큰 발급(원문은 환경변수에만, 해시만 서버로):

```
python scripts\issue_worker_token.py --ttl-hours 12 --set-env
python scripts\issue_worker_token.py --print-gas-json     # Apps Script LAB_WORKER_TOKENS 값
python scripts\issue_worker_token.py --list --revoke <token_id>
```

- 긴급 정지: 로컬은 `STOP` 파일/`--stop`, 브리지는 스크립트 속성 `LAB_WORKER_STOP=TRUE`(`setWorkerStop(true)`).
  STOP 중에도 이미 받은 작업의 결과 보고는 허용된다.
- 결과 제출 시 `fencing_token`(poll 이 발급)을 함께 보내면 이전 lease 보유자의 늦은 결과가 거부된다.
- **실제 엔드포인트·토큰을 넣기 전에는 `--once` 를 실행하지 않는다.** 먼저 `--status` 로 오프라인 상태만 확인한다.

## 6. 파일 구성

```
worker/
  __init__.py          버전 0.5.0
  guard.py             ResourceGuard, SystemProbe, FileLock (40GB/GPU 1개/RAM 상한)
  queue.py             HttpQueueTransport(아웃바운드 인증), InMemoryQueueTransport
  local_worker.py      LocalWorker, 화이트리스트 핸들러, 예산/캐시/delta, CLI
  handoff.py           HandoffStore (lease/체크포인트/인계/양쪽 부족 대기)
  config.example.json  설정 예시(비밀 없음)
scripts/
  install_worker.ps1   비관리자 설치 스크립트(외부 다운로드 없음)
  issue_worker_token.py 단기 worker 토큰 발급(원문 미출력, 해시 레지스트리)
  benchmark_v05.py     전후 최적화 벤치마크
lab/
  queue_server.py      인증 큐 서버(해시 토큰·lease·fencing·dedup·attempt·STOP, loopback 전용)
README_WINDOWS.md      Windows 설치·운영 안내
```

## 8. Apps Script `/exec` 전용 호환 모드 (GPT-DEV-035)

### 8.1 실제 증상 (2026-12-16, 사용자 Windows PC)

| 항목 | 값 |
| --- | --- |
| 실행 | `run_worker.cmd --once` (수정 전 v0.6.1 워커) |
| 설정 | `config.json` 의 `queue_url` = 배포된 `/exec` URL, `auth_mode: "body"` |
| 결과 | `{"ok": false, "error": "queue auth failed: HTTP 401", "results": []}` |
| 대조 실험 | 같은 PC·같은 `/exec` URL 로 PowerShell `POST` + JSON 본문 `{"action":"tasks", "worker_token": ...}` → `ok=true, stop=true` (긴급정지 TRUE 상태), 잘못된 토큰은 거부됨 |

대조 실험은 Apps Script 쪽이 정상이라는 증거다. 401 은 **워커가 만든 URL** 에서 났다.

### 8.2 원인

1. **경로 결합(직접 원인)** — 수정 전 `HttpQueueTransport` 는 `auth_mode="body"` 에서
   `base_url + "/tasks"` 로 요청했다. `queue_url` 이 `/exec` 이므로 실제 요청은 `.../exec/tasks` 가 된다.
   Apps Script 웹앱은 **배포 주소 `/exec` 자체**에만 서비스된다. `/exec/<추가 경로>` 는 `e.pathInfo` 로
   전달되기 *전에* Google 액세스 계층이 응답하며, 익명(로그인·쿠키 없는) POST 에서는 **첫 홉에서
   HTTP 401 + HTML** 이 오고 `doPost` 는 실행되지 않는다(공개 사례: Apps Script 이슈 트래커의
   "Web app with anonymous access returns 401 before doPost execution", 요청 경로 `/exec/<path>`).
   사용자가 본 `HTTP 401` 과 일치한다.
2. **브리지 계약과 불일치** — `bridge/Code.gs` v1.3.0 은 경로 접미사 방식이 아니라
   **`POST /exec` 한 엔드포인트 + JSON 본문 `action`** 방식이다(`WORKER_ROUTES`:
   `tasks`, `lease`, `heartbeat`, `checkpoint`, `results`, `complete`, `handoff`,
   `handoff/accept`, `handoff/cancel`). 즉 `/exec/tasks` 라는 경로는 브리지에 존재하지 않는다.
3. **응답 봉투 미해석** — Apps Script 는 인증·권한 실패도 **HTTP 200 + `{"ok": false, "code": ...}`**
   로, 긴급 정지는 **`stop: true`** 로 알린다(ContentService 는 상태코드를 못 바꾼다). 수정 전 워커는
   `ok`/`stop` 을 읽지 않아 서버 정지 신호를 무시했다.

### 8.3 리다이렉트 동작

- `POST https://script.google.com/macros/s/<배포ID>/exec` → **302** + `Location: https://script.googleusercontent.com/macros/echo?user_content_key=...`
- 브라우저는 이 두 번째 홉을 **GET**(본문 없음)으로 보낸다. 스크립트는 첫 홉에서 이미 실행되었고
  결과만 일회용 URL 에서 받아오는 구조다. Python `urllib` 기본 `HTTPRedirectHandler` 도 302 에서
  POST→GET 으로 바꾸고 본문을 버리므로 이 경로는 정상 동작한다.
- 다만 **307/308 은 "같은 요청을 다시"** 라는 뜻이고, stdlib 핸들러는 POST 리다이렉트에서 예외를
  던진다. 그래서 전용 핸들러(`_QueueRedirectHandler`)로 307/308 은 **같은 POST + 본문 재전송**,
  301/302/303 은 GET, 최대 6회, http/https 외 스킴은 차단한다.
- 진단용으로 마지막 홉의 **호스트만** 기억한다(`final_host`). `user_content_key` 같은 쿼리 값은
  비밀일 수 있어 기록하지 않는다.

### 8.4 수정 (호환 모드)

`worker/queue.py` 에 `api_style` 을 추가했다. **기존 로컬 큐 호환은 그대로**다.

| `api_style` | 대상 | 요청 |
| --- | --- | --- |
| `auto`(기본) | — | `queue_url` 경로가 `/exec`·`/dev` 로 끝나면 `exec`, 그 외 `routes` |
| `routes` | `lab/queue_server.py` 등 경로형 큐 | `header`: `GET /tasks?...` + `Authorization: Bearer` / `body`: `POST /tasks` / `POST /heartbeat` / `POST /results` |
| `exec` | Apps Script 웹앱(`/exec`) | `POST <queue_url>` + 본문 `{"action": "tasks"\|"heartbeat"\|"results", "worker_token": ..., ...}` (토큰은 본문에만, 헤더·쿼리 없음) |

`queue_url` 이 `/exec` 이면 **설정을 바꾸지 않아도** 자동으로 `exec` 로 동작한다. 명시하려면
`config.json` 의 `api_style` 또는 환경변수 `AI_LAB_WORKER_API_STYLE` 을 쓴다
(우선순위: 환경변수 > `config.json` > `auto`). `--status` 는 네트워크 없이
`api_style_resolved` 를 보여준다.

추가로 맞춘 것:

- **`agent_id` 전송**: 브리지 `workerPoll_` 는 `agent_id` 가 없으면 `WORKER_AGENT_REQUIRED` 로 거절한다.
  이제 poll 이 `config.agent_id` 를 함께 보낸다(큐 서버도 같은 필드를 받는다).
- **lease/fencing 반환**: 브리지가 발급한 `lease_id`·`fencing_token` 을 작업 결과에 그대로 실어 보낸다
  (`workerComplete_` 는 lease 일치를 요구한다). 큐 서버도 "보내면 검증" 규칙으로 동일하게 동작한다.
- **`ok`/`code`/`stop` 검증**: `ok:false` 는 `code` 를 담은 `QueueError`(토큰·권한 코드는 `QueueAuthError`),
  `stop:true` 는 `transport.stop_signal` 로 기록하고 `LocalWorker.poll_once` 가 **STOP 파일을 만들고
  받은 작업을 실행하지 않는다**(서버 긴급 정지 = 안전 정지).
- **비JSON 응답**: 상태코드·`content-type` 만 담아 오류를 올린다(HTML 본문·토큰·URL 은 기록하지 않음).
- **heartbeat**: Apps Script 는 lease 없는 생존 신고를 `MISSING_FIELD` 로 거절하므로 실패가 아니라
  `heartbeat_unsupported` 로 기록한다.

### 8.5 회귀 테스트 (`tests/test_apps_script_transport.py`, 15건)

| 검증 | 내용 |
| --- | --- |
| `/exec` 자동 인식 | `/exec`·`/dev`·`/exec/` → `exec`, 일반 URL → `routes` |
| 단일 엔드포인트 | POST 경로가 정확히 `/exec`(즉 `/exec/tasks` 아님), 본문 `action=tasks`, 토큰은 본문에만, `Authorization` 헤더 없음 |
| action 분기 | `heartbeat`·`results` 가 각각의 `action` 으로 나감 |
| 401 재현 | 경로 방식으로 `/exec` 에 붙이면 `HTTP 401` → 원인·해결(`api_style=exec`) 안내를 담은 `QueueAuthError` |
| 302 | POST → GET(본문 없음)로 따라가 결과 수신, 마지막 홉 호스트만 기록 |
| 307 | 같은 POST + 본문 재전송 |
| 응답 검증 | `ok:false` + `code`, 잘못된 토큰 → `QueueAuthError(WORKER_TOKEN_INVALID)`, HTML → `NOT_JSON`(본문 미노출), `stop:true` → `stop_signal` |
| 로컬 큐 호환 | `body` 모드 `POST /api/tasks`, `header` 모드 `GET /api/tasks` + Bearer 모두 유지 |
| 워커 종단 | `/exec` 상대 `poll_once` 1회: `action=tasks` → `status_check` 실행 → `action=results`(task_id·lease·token), 로그에 토큰 없음, `heartbeat_unsupported` 기록 |
| 서버 stop | `stop:true` 응답 시 작업 실행 없이 STOP 파일 생성 |
| 설정 | `api_style` 검증·환경변수 우선순위·`config.example.json` 기본값 |

### 8.6 사용자 최소 업데이트

**주의 — `git pull` 만으로는 설치된 워커가 바뀌지 않는다.** `run_worker.cmd` 는
`%LOCALAPPDATA%\AiLabWorker` 안에 복사된 `worker/`·`lab/` 패키지를 실행하므로, 설치 스크립트를
한 번 더 실행해 코드를 갱신해야 한다(설치 스크립트는 기존 `config.json` 을 덮어쓰지 않는다).

```powershell
cd <저장소 폴더>
git pull                                                       # 이 수정(커밋 해시는 REPORT 참고)
powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1   # worker/·lab/ 갱신, config.json 유지
cd $env:LOCALAPPDATA\AiLabWorker
.\run_worker.cmd --status                                      # 네트워크 없음. "api_style_resolved": "exec" 확인
```

`config.json` 은 그대로 둔다(`queue_url` = `/exec` URL, `auth_mode: "body"`).
`--once`(실제 원격 폴링)는 **별도 승인 후**에만 실행한다. 긴급 정지(STOP)는 계속 유지한다.
