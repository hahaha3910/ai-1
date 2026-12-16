# 작업자 큐 · 단기 토큰 프로토콜 (GPT-DEV-032)

로컬 Windows 작업자(`worker/`)가 작업을 받고 결과를 보고하는 경로는 **하나의 프로토콜**이고,
그 프로토콜을 구현한 서버가 두 가지다. 둘 다 투자금 0원·유료 API 0원이고, 공개 포트를 열지 않는다.

| 서버 | 실제 주소 | 언제 쓰나 | 인증 전달 |
| --- | --- | --- | --- |
| Apps Script 브리지 v1.4 ([`bridge/Code.gs`](../bridge/Code.gs)) | **사용자가 직접 배포한 웹앱의 `/exec` URL** | PC 밖에서도 닿아야 할 때(무료 HTTPS). 5분 트리거 없이 호출 시에만 동작 | Apps Script 는 요청 헤더를 읽을 수 없어 **POST JSON 본문의 `worker_token` 필드로만** 받는다. GET 은 비비밀 상태만 반환 |
| 로컬 큐 서버 (`lab/queue_server.py`) | `127.0.0.1` 의 loopback 포트(실행 시 출력) | PC 안에서 프로토콜·lease·fencing·STOP 을 그대로 검증할 때 | `Authorization: Bearer <token>` 또는 POST JSON 본문 `worker_token` (쿼리 토큰 불허) |

### 클라이언트 설정 (`worker/config.example.json`)

| 서버 | `api_style` | `auth_mode` | 토큰 전달 |
| --- | --- | --- | --- |
| 로컬 큐 서버 | `"routes"`(또는 `"auto"`→routes) | `"header"` (기본) | `GET /tasks` + `Authorization: Bearer <token>` |
| 로컬 큐 서버(본문 토큰) | `"routes"` | `"body"` | `POST /tasks` JSON 본문 `worker_token` |
| Apps Script `/exec` | `"exec"`(`"auto"`→`/exec` URL 이면 자동) | `"body"` | `POST <queue_url>` 한 경로 + 본문 `{"action": "tasks"\|"heartbeat"\|"results", "worker_token": ...}` — URL 쿼리·Authorization 헤더에 토큰을 넣지 않는다 |

- `queue_url` 은 비워 두고, 사용자가 배포한 주소를 직접 넣는다(예시 도메인 없음).
- `auth_mode` 는 환경변수 `AI_LAB_WORKER_AUTH_MODE` 로, `api_style` 은 `AI_LAB_WORKER_API_STYLE` 로도 덮어쓸 수 있다.
- **Apps Script 는 `/exec` 한 주소만 서비스한다.** `queue_url` 뒤에 `/tasks` 같은 경로를 붙이면
  Google 액세스 계층이 먼저 응답해 `HTTP 401`/HTML 이 온다(2026-12-16 실측). 그래서 `/exec` URL 에는
  `api_style: "exec"` 가 **본문 `action`** 방식으로 보낸다 — 원인 분석은
  [`docs/LOCAL_WORKER.md`](./LOCAL_WORKER.md) §8.

> 실제 HTTPS 주소는 **사용자가 배포한 결과로만** 정해진다. 이 문서와 코드에는 예시 도메인을 적지 않는다.
> 큐 서버는 loopback 외 바인딩을 거부하므로(`create_server` 가 `0.0.0.0` 을 거부) 공개 포트가 생기지 않는다.

## 1. 토큰 — 원문은 PC 환경변수에만

- 서버가 아는 것은 **SHA-256 해시·만료 시각·scope·필수 worker_id/agent_id 바인딩** 뿐이다 (v0.6.4: 둘 다 없으면 `TOKEN_BINDING_MISSING`).
- 토큰 원문은 사용자 PC의 환경변수 `AI_LAB_WORKER_TOKEN` 에만 둔다. 시트·저장소·채팅·로그에 출력하지 않는다.
- scope 는 두 개뿐이다.
  - `worker:poll` — 작업 받기(`/tasks`, `/lease`), `heartbeat`, `checkpoint`, `handoff/accept`
  - `worker:report` — `/results`, `/handoff`, `/handoff/cancel`, `/status`

발급(사용자 PC, 저장소 루트):

```
python scripts\issue_worker_token.py --scope worker:poll --scope worker:report --ttl-hours 12 --worker-id win-pc-01 --agent-id pickle-1 --set-env
```

- `--set-env` 는 Windows `setx` 로 사용자 환경변수를 설정하며 **토큰을 화면에 출력하지 않는다**(새 프로세스부터 적용).
- 레지스트리(해시만)는 저장소 밖 기본 경로(`%USERPROFILE%\.ai-lab-queue\worker_tokens.json`)에 0600 으로 쓰인다.
  저장소 안 경로를 `--out` 으로 주면 거부한다.
- Apps Script 에 넣을 값은 `--print-gas-json` 으로 출력한 압축 JSON(해시만)을 스크립트 속성
  `LAB_WORKER_TOKENS` 에 붙여넣는다. 큐 서버는 같은 파일을 `--tokens-file` 로 읽는다.
- 폐기·회전: `--revoke <token_id>`, `--list` 로 만료·scope 확인.

레지스트리 형식(해시만; 원문 필드가 있으면 서버가 설정을 거부한다):

```json
{
  "tokens": [
    {
      "token_id": "wt-1a2b3c4d5e6f",
      "sha256": "<64 hex sha256 of the raw token>",
      "expires_at": 1766000000,
      "scopes": ["worker:poll", "worker:report"],
      "worker_id": "win-pc-01",
      "agent_id": "pickle-1"
    }
  ]
}
```

`expires_at` 은 epoch 초/밀리초 또는 ISO·KST 문자열을 모두 받는다.

## 2. 공통 스키마

모든 응답은 JSON 이다. Apps Script 는 HTTP 200 + `ok:false` + `code` 로 실패를 알리고,
큐 서버는 같은 `code` 를 HTTP 상태(400/401/403/404/409)와 함께 돌려준다.

| 메서드·경로 | scope | 요청 | 응답 |
| --- | --- | --- | --- |
| `GET /health` | 없음 | — | `{ok, service, version}` (데이터 없음) |
| `GET /tasks?worker_id=&limit=` | poll | — (Bearer 헤더만) | `{ok, stop, tasks:[...], leases:[...]}` — 쿼리 `worker_token` 이 있으면 401 `TOKEN_MISSING` |
| `POST /tasks` | poll | `{worker_token, worker_id, limit?, agent_id?}` | `GET /tasks` 와 동일 (`auth_mode="body"` 클라이언트가 쓴다) |
| `POST /lease` | poll | `{worker_token, worker_id, limit?, agent_id?}` | `GET /tasks` 와 동일 |
| `POST /heartbeat` | poll | `{worker_token, worker_id, lease_id, fencing_token}` (필수) | `{ok, stop, lease_expires_at}` |
| `POST /checkpoint` | poll | `{worker_token, worker_id, lease_id, fencing_token, checkpoint:{progress, remaining, files, test_status}}` | `{ok, checkpoint_seq}` |
| `POST /results` | report | `{worker_token, worker_id, task_id, lease_id, fencing_token, attempt, status, result, error?, phase?, seq?, release?, defer_seconds?, dedup_key?}` (`lease_id`·`fencing_token` 필수) | `{ok, status, task_status, attempt}` |
| `POST /handoff` | report | `{worker_token, worker_id, lease_id, fencing_token, to_worker_id?, reason?, checkpoint}` | `{ok, handoff_id, task_status:"handoff_pending"}` |
| `POST /handoff/accept` | poll | `{worker_id, handoff_id}` | `{ok, lease_id, fencing_token, task}` |
| `POST /handoff/cancel` | report | `{worker_id, handoff_id}` | `{ok, task_status:"queued"}` |
| `GET /status` | report | — (Bearer 헤더만) | `{ok, stop, counts, leases, tokens:[메타데이터]}` |

- **인증 규칙(v1.3, GPT-DEV-034)**: 큐 서버는 `Authorization: Bearer` 헤더 또는 POST JSON 본문의
  `worker_token` 만 검증한다. **URL 쿼리 `?worker_token=` 은 거부**한다. 모든 경로에서 토큰의
  `expires_at`·scope·`worker_id`·`agent_id` 바인딩을 검증한다(둘 다 토큰에 필수, 불일치 403 `WORKER_ID_MISMATCH` / `WORKER_AGENT_MISMATCH`).
- **Apps Script 브리지(v1.4)**: `doGet` 은 어떤 인증도 받지 않고 비비밀 상태
  `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}` 만 반환한다. 모든 작업자 경로는
  `POST` + JSON 본문 `worker_token` 전용이고 쿼리 `worker_token` 은 `WORKER_TOKEN_IN_QUERY` 로 거부한다.

작업 항목(`task`)은 `task_id`, `task_type`, `payload`, `dedup_key`, `attempt`, `lease_id`,
`fencing_token`, `lease_expires_at` 를 담는다. `payload` 는 화이트리스트 작업
(`status_check`, `sandbox_test_file`, `safe_compute`)의 인자이며, 시트 기반 브리지에서는
`TASK.instruction` 이 JSON 이면 그대로 payload 로 쓴다.

### 결과 필드

- `fencing_token` — poll 이 발급한 값. 이전 lease 보유자의 늦은 결과를 차단한다.
  v0.6.4부터 모든 경로에서 **필수**다(누락·불일치·오래된 값 409 `FENCING_MISMATCH`; `lease_id` 누락 409 `LEASE_REQUIRED`).
- `phase` — `progress` 면 lease 를 유지한 채 진행 상황만 기록한다(완료 아님).
- `seq` — 같은 lease 안에서 단조 증가해야 한다(중복·역순 결과 차단, `SEQ_OUT_OF_ORDER`).
- `release` — 실패 결과를 낼 때 즉시 재큐(대기 시간 무시).
- `defer_seconds` — 재시도 간격(최대 1시간). 기본은 `min(60, 5×다음 attempt)`.

## 3. 상태와 재시도

- 작업 상태: `queued` → `leased` → `done` / `failed`, 인계 중에는 `handoff_pending`.
- `attempt` 는 1부터. 실패 결과나 lease 만료(무응답)는 attempt 를 1 올려 재큐하고,
  `max_attempts`(기본 2)를 넘으면 `failed` 로 종료한다. **무한 재시도는 없다.**
- `dedup_key` 가 이미 완료된 작업이면 결과를 다시 쓰지 않고 `status:"DUPLICATE"` 와 이전 결과를 돌려준다. 같은 lease·fencing 재전송도 `DUPLICATE`(덮어쓰기 0), 다른 fencing 은 거부한다.
- 작업 항목에 선택 `target_worker_id` 가 있으면 그 `worker_id` 만 lease 할 수 있다(없으면 기존 `agent_id` 매칭).
- lease 는 `lease_seconds`(기본 600초)마다 heartbeat 로 연장한다. 만료된 lease 는 자동 회수된다.
- `fencing_token` 은 서버가 단조 증가로 발급한다. lease 가 바뀌면 반드시 커진다.

## 4. STOP (긴급 정지)

- 큐 서버: 상태 폴더의 `STOP` 파일 또는 `python -m lab.queue_server --state-dir <dir> --stop`.
  브리지: 스크립트 속성 `LAB_WORKER_STOP=TRUE`(편집기 함수 `setWorkerStop(true)`).
- STOP 이 켜지면 `/tasks`·`/lease` 는 `stop:true` 와 빈 목록을 돌려주고 heartbeat 도 `stop:true` 를 알린다.
  **이미 받은 작업의 결과 보고는 계속 허용**한다(일을 미완으로 버리지 않기 위해).

## 5. 검증 (실제 연결 전)

```
python3 -m unittest tests.test_queue_server -v      # 57 tests
python3 -m unittest tests.test_issue_worker_token -v
python3 -m unittest tests.test_bridge_repo -v       # bridge/Code.gs 정적 검사 6 tests
```

로컬 큐 서버를 사람 손으로 확인할 때:

```
python -m lab.queue_server --state-dir state/queue --tokens-file <레지스트리 경로> --port 0
python -m lab.queue_server --state-dir state/queue --enqueue <작업 JSON 파일>   # 작업 넣기
python -m lab.queue_server --state-dir state/queue --status                     # 상태
```

이 검증은 loopback 안에서만 한다. **사용자가 실제 엔드포인트·토큰을 넣기 전에는 `--once` 를 실행하지 않는다.**
