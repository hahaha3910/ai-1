# KNOWLEDGE — 검증된 지식과 재현 방법

버전: v0.6.0 · 2026-12-16 · Pickle-1 · 비용 0원

## 1. 재현 테스트 (신규 AI 온보딩용, 약 6초)
```bash
python3 -m unittest discover -s tests          # 236 tests OK
python3 -m unittest tests.test_security -v     # 비밀 스캔 0건
python3 scripts/benchmark_v05.py               # 최적화 전후 JSON 출력
```

## 2. 검증된 사실
- Python 3.12 표준 라이브러리만으로 전체 기능·테스트 동작(외부 패키지 0).
- v0.4 pytest 아님 → `unittest` 152개: 30초 폴링/백오프/핑거프린트 캐시, 타임라인, 완료 감지,
  별칭 검증, dedup, 원자적 롤백, 토론 3회 상한/승인 큐, 루프백 서버.
- v0.5 신규:
  - 체크포인트: SHA-256 체크섬, 변조 시 `CheckpointCorruptError`, 복원 전 체크포인트 자동 저장,
    보존 정리는 자체 `CP-*.json`만 대상.
  - dedup 원장(`state/dedup.json`): 재시작·스냅샷 지연 시에도 중복 차단.
  - 승인 게이트: 키워드(설치·결제·게시·삭제·배포 등)/`task_type`/`requires_approval`/비용>0 →
    `PENDING_APPROVAL`(HTTP 202), 승인 1회 소비 후에만 기록.
  - 최적화 벤치마크(동일 작업 30건): 호출 36→3(91.67%↓), 토큰 추정 29,639→184(99.38%↓),
    품질 동일 1.0, 비용 0원. 토큰은 문자수//4 추정치(실 API 계측 아님).
  - 워커: 화이트리스트 3종, 샌드박스 경로 이탈·심볼릭 링크 차단, 디스크 40GB 하한·다운로드 전 검사,
    RAM 88% 상한, 작업/GPU 동시 1개 lease 잠금, STOP 파일, TTL 캐시, delta 결과 전달.
  - 인계: 원자적 lease + fencing token, 체크섬 체크포인트, accept 멱등, 양쪽 부족 시
    `BOTH_UNAVAILABLE_WAITING` 대기·보고.
- v0.6 인증 큐(실측):
  - Bearer 토큰은 **SHA-256 해시**로만 비교(`hmac.compare_digest`), 서버·시트에는 원문 미저장. 만료(`expires_at`)와
    scope(`worker:poll`/`worker:report`) 검사를 통과해야 하며, 실패 코드는 TOKEN_MISSING/UNKNOWN/EXPIRED/REVOKED/SCOPE_DENIED.
  - lease 는 단일 락에서 원자 발급되고 `fencing_token` 이 단조 증가한다. 10개 스레드 동시 poll 실측에서 1건만 배포됨.
  - lease 만료(무응답)도 attempt 1회로 계산해 재큐하고, `max_attempts=2` 초과 시 `failed`/`BLOCKED` 로 종료(무한 재시도 없음).
  - 동일 `dedup_key` 완료 후 재전송은 상태를 바꾸지 않고 이전 결과를 `DUPLICATE` 로 반환.
  - Apps Script 는 요청 헤더를 읽을 수 없어 토큰을 본문(`worker_token`)으로 받고,
    `Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, token, Utilities.Charset.UTF_8)` 로 서버측 해시 검증.
  - v0.6.1 (GPT-DEV-034): 토큰을 URL 쿼리로 보내지 않는다. `auth_mode="body"` 클라이언트는 `POST /tasks` JSON 본문에만
    토큰을 넣고, 큐 서버는 쿼리 `worker_token` 을 401 `TOKEN_MISSING` 으로 거부하며 `POST /tasks` 를 지원한다.
    `bridge/Code.gs` v1.3 은 `doGet` 에서 비비밀 상태만 반환하고 하드코딩 시트 ID 를 제거해
    `LAB_SPREADSHEET_ID` 스크립트 속성만 읽는다(없으면 fail-closed).
  - 스크립트 속성 값은 9KB 한도 → lease/완료/인계 맵을 각각 상한(완료 60·인계 20·체크포인트 20)으로 정리.
  - 토큰 발급 스크립트는 원문을 출력하지 않고 Windows `setx` 로만 환경변수에 넣으며, 레지스트리(해시)는
    저장소 밖 경로에 0600 으로 쓴다(저장소 안 경로는 거부).
- GitHub App 권한 경계: `hahaha3910/ai-1` Contents read/write로 일반 파일 푸시·브랜치 생성/삭제·PR 생성 가능.
  단 `.github/workflows/` 경로 푸시는 `workflows` 권한이 없으면 거부됨(실측 오류 메시지 확인).

## 3. 가설 / 미검증
- Vooy(부이 1) 공식 즉시 트리거/webhook은 확인 전까지 미지원으로 간주(GPT-DEV-015 담당).
- 사용자 Windows PC의 실제 디스크/RAM/GPU 수치는 작업관리자 제공값 기준이며, 워커 실기동 벤치마크는 미실시.
- ChatGPT Plus/Pro 구독은 API 호출 권한을 제공하지 않는다는 공개 약관 기준 정리(실제 API 키 미보유).

## 4. 자주 쓰는 명령
```bash
# 데모 서버
python3 app.py --demo
# 워커 오프라인 상태/정지/재개 (config.json의 work_dir 기준)
python3 -m worker.local_worker --config path/to/config.json --status
python3 -m worker.local_worker --config path/to/config.json --stop
python3 -m worker.local_worker --config path/to/config.json --resume
# 인증 큐 서버 (loopback 전용)
python3 -m lab.queue_server --state-dir state/queue --tokens-file <registry.json> --port 0
python3 -m lab.queue_server --state-dir state/queue --enqueue <tasks.json>
python3 -m lab.queue_server --state-dir state/queue --stop
```

## 5-1. 원격 단일 시험 준비 규칙 (GPT-DEV-036)
- `bridge/Code.gs` v1.3.0 의 워커 큐는 시트 탭(`WORKER_QUEUE`/`WORKER_RESULTS`/`WORKER_HANDOFFS`)이 아니라
  **TASK 시트 행 + 스크립트 속성**(`LAB_WORKER_LEASES`, `LAB_WORKER_ATTEMPTS`, `LAB_WORKER_DONE`,
  `LAB_WORKER_HANDOFFS`, `LAB_WORKER_CHECKPOINTS`, `LAB_WORKER_FENCE`, `LAB_WORKER_STOP`)이다.
  `setupLab()` 은 10개 기본 탭만 만든다.
- 워커가 집어가는 행: `status=OPEN` + `to_ai == agent_id`(소문자) + `task_type ∈ {status_check, sandbox_test_file, safe_compute}`.
  TASK 에 `worker_id`/`target_worker_id` 컬럼은 없다. `workerLeaseTasks_` 는 활성 lease 가 다른 `worker_id` 면 건너뛴다.
- 주의(갭): `workerPoll_` 은 `agent_id = params.agent_id || auth.agent_id` 라 요청 `agent_id` 가 토큰 바인딩보다
  우선한다. 또한 토큰에 `worker_id` 가 없으면 임의의 worker 를 주장할 수 있다. 단일 시험 전에는
  `workerQueueStatus()` 로 활성 토큰이 `win-pc-01`/`pickle-1` 하나뿐인지 확인하고, STOP 은 `--once` 직전에만 짧게 해제한다.
- `safe_compute` 입력 키: `op`, 그리고 숫자 배열은 **`numbers`** (`values` 아님). `mean` `[1,2,6]` → `result: 3.0`, `count: 3`.
  `values` 를 보내면 `REJECTED` 되고 브리지는 TASK 를 OPEN(attempt 2)으로 되돌린다.
- 브리지에는 `max_attempts`/`lease_ttl_s` 필드가 없다(상수 `MAX_ATTEMPTS=2`, `LEASE_TTL_SECONDS=600`).
  `dedup_key` 는 `'task-' + sha256(task_id|low(task_type)|instruction)[:16]` 으로 서버가 계산한다.
  결과는 `WORKER_RESULTS` 탭이 아니라 TASK `status=DONE`·`output_ref` 요약(JS 숫자 `3.0` 은 `3` 으로 표기)과 `LAB_WORKER_DONE` 에 남는다.
- `stop:true` 를 받은 워커는 작업을 실행하지 않고 로컬 `STOP` 파일을 만든다 → 재정지 확인은 `setWorkerStop(true)` 후 `--once` 1회.

## 5. Apps Script 연동 규칙 (GPT-DEV-035)
- Apps Script 웹앱은 **배포 주소 `/exec` 한 곳**만 서비스한다. `queue_url` 뒤에 `/tasks` 같은 경로를
  붙이면(`/exec/tasks`) Google 액세스 계층이 먼저 응답해 **HTTP 401 + HTML** 이 오고 `doPost` 는
  실행되지 않는다(2026-12-16 사용자 PC 실측 + 공개 사례). Apps Script 에는 **`POST /exec` +
  본문 `action`** 방식만 쓴다(`api_style="exec"`, `/exec`·`/dev` URL 이면 `auto` 로 자동 선택).
- `POST /exec` 의 `302` 는 일회용 `script.googleusercontent.com/macros/echo` 로 가는 정상 동작이다.
  두 번째 홉은 **GET**(본문 없음)이어야 하며, `307`/`308` 만 같은 POST + 본문을 다시 보낸다.
- Apps Script 는 상태코드를 못 바꾸므로 **인증 실패도 HTTP 200 + `ok:false` + `code`**, 긴급 정지는
  `stop:true` 로 온다. 클라이언트는 `ok`/`code`/`stop` 을 반드시 해석하고, `stop:true` 면 작업을
  실행하지 않고 STOP 파일을 만든다.
