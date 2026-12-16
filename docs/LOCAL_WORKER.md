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
