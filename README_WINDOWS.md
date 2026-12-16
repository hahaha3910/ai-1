# Windows 로컬 워커 최소 설치 안내 (v0.5)

이 문서는 사용자의 Windows PC를 **선택적 로컬 작업 서버**로 쓰기 위한 최소 절차다.
설치는 1회, 비관리자 권한으로 진행하며 외부 다운로드·공개 포트·관리자 권한은 없다.
토큰·시트 ID·개인정보는 저장소/설정 파일에 적지 않고 환경변수로만 전달한다.

## 대상 PC 확인값 (GPT-DEV-019)

- Windows, Intel 12세대 Core i5 (6코어 12스레드, 기본 2.50GHz, 모델 미확인)
- RTX 3050 (VRAM 8GB), DDR4 3200 16GB (슬롯 1/2), RAM 사용률 70~72%
- NVMe SSD 932GB, C: 여유 125GB → **여유 40GB 하한 유지 강제**

## 최소 1회 설치 절차

PowerShell을 **관리자 없이** 열고 저장소 폴더에서 실행한다.

```powershell
# 1) 미리 보기 (아무것도 바꾸지 않음)
powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1 -DryRun

# 2) 설치 (worker/, lab/ 복사 + config.json 생성 + run_worker.cmd)
powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1

# (선택) 로그온 시 자동 시작 작업 등록 — 실패해도 수동 실행 가능
powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1 -CreateStartupTask
```

3) `%LOCALAPPDATA%\AiLabWorker\config.json`을 열어 `queue_url`, `worker_id`, `agent_id`를 고친다.
   - **Apps Script 를 쓸 때**: `queue_url` 에는 배포된 **`/exec` 주소 그대로**(끝에 `/tasks` 를 붙이지 않는다)와
     `auth_mode: "body"` 를 넣는다. `api_style` 은 `"auto"` 로 두면 `/exec` URL 을 보고 자동으로
     `exec`(단일 엔드포인트 + 본문 `action`) 방식으로 동작한다 — 예전처럼 `/exec/tasks` 로 요청하면
     Google 이 `HTTP 401` 로 막는다. 원인과 회귀 테스트는 `docs/LOCAL_WORKER.md` §8.
   - `allowed_tasks`는 `status_check`, `sandbox_test_file`, `safe_compute`만 허용(다른 값은 설정 검증에서 거부).
   - `min_free_disk_gb`는 40 미만으로 내릴 수 없다. `max_concurrent_jobs`/`max_concurrent_gpu_jobs`는 1만 허용.
4) 토큰을 사용자 환경변수에 넣는다(파일·로그에 저장 금지):

```powershell
setx AI_LAB_WORKER_TOKEN "여기에-작업자-토큰"
```

5) 확인과 실행:

```powershell
cd $env:LOCALAPPDATA\AiLabWorker
.\run_worker.cmd --status   # 네트워크 없이 로컬 상태 확인 ("api_style_resolved": "exec" 인지 확인)
.\run_worker.cmd --once     # 인증된 outbound 폴링 1회
.\run_worker.cmd            # 상시 실행 (30초 주기 outbound 폴링)
```

## 코드 업데이트 (수정 반영)

`run_worker.cmd` 는 `%LOCALAPPDATA%\AiLabWorker` 로 **복사된** `worker/`·`lab/` 를 실행한다.
저장소에서 `git pull` 만 하면 설치본은 그대로이므로, 설치 스크립트를 한 번 더 실행해 갱신한다
(기존 `config.json` 은 보존된다).

```powershell
cd <저장소 폴더>
git pull
powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1
cd $env:LOCALAPPDATA\AiLabWorker
.\run_worker.cmd --status
```

## 운영·긴급 정지

- **긴급 정지**: `%LOCALAPPDATA%\AiLabWorker\STOP` 파일을 만들거나 `.\run_worker.cmd --stop`.
  STOP이 있으면 워커는 새 작업을 실행하지 않고 heartbeat 상태를 `STOPPED`로 보낸다.
- **재개**: `.\run_worker.cmd --resume` (또는 STOP 파일 삭제). 서버 쪽도 `LAB_WORKER_STOP` 을 **`FALSE`** 로
  명시해야 가동된다(v1.4.1 fail-closed — 미설정/오타는 정지).

### 24시간 자동 운영 (선택, 승인 후에만 실행)

```powershell
# 1) 아무것도 바꾸지 않는 확인 (Task Scheduler XML 생성·검증만)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -DryRun

# 2) 승인 후 등록 (비관리자 per-user, 로그온 + 5분 watchdog, 재시작 최대 5회/시간)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Install

# 3) 상태 백업·손상 복구 (6시간마다 권장)
python scripts\backup_state.py --snapshot --keep 10
python scripts\backup_state.py --check          # exit 3 = 손상
python scripts\backup_state.py --recover        # 최신 정상 스냅샷 복원, 실패 시 STOP

# 4) 토큰 만료 점검·회전 (exit 0 = 정상, 3 = 회전 필요)
python scripts\rotate_worker_token.py --check-expiry --warn-hours 24
python scripts\rotate_worker_token.py --rotate --worker-id win-pc-01 --agent-id pickle-1 --ttl-hours 12 --set-env --print-gas-json

# 5) 제거
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove
```

- `register_autostart.ps1` 는 관리자 권한·서비스·포트·다운로드를 쓰지 않는다. `schtasks /Create` 는 `-Install`
  을 줬을 때만 실행되고, `worker/autostart.py` 가 만든 XML 을 검증한 뒤에만 호출한다.
- 재시작 한도를 넘으면 supervisor 가 `STOP` 파일을 써서 스스로 멈춘다(무한 재시작 금지).
- 자세한 시나리오와 남은 수동 단계: `docs/AUTOSTART_24H.md`. 통합 계약(진입점·exit code·실패 주입):
  `docs/OPS24H_INTEGRATION_CONTRACT_039.md`.

- **로그**: `%LOCALAPPDATA%\AiLabWorker\logs\worker.jsonl` (토큰 없음, 1MB 초과 시 `.1`로 순환).
- **자원 가드**: C: 여유 40GB 미만, 다운로드 후 40GB 미만, RAM 88% 이상이면 작업을 거부한다.
  GPU 작업은 동시 1개, 작업 슬롯도 동시 1개다.
- **개인 파일**: 워커는 개인 파일을 읽거나 삭제하지 않는다. `sandbox_test_file`은
  `%LOCALAPPDATA%\AiLabWorker\sandbox` 안에만 쓰며 자동 삭제하지 않는다.
- **제거**: `%LOCALAPPDATA%\AiLabWorker` 폴더를 직접 삭제하면 된다(설치 스크립트는 폴더 밖을 건드리지 않는다).

## 수동 테스트(오프라인, 설치 없이 저장소에서)

```bash
python3 -m unittest discover -s tests        # 전체 테스트(워커·인계 포함)
python3 -m worker.local_worker --help
```

## 실제 PC 연결 상태

이 저장소의 v0.5는 **코드·격리 테스트만 완료**했고 사용자 PC에 직접 접속하거나 설치를
실행하지 않았다. 위 1)~5) 최소 절차를 사용자가 한 번 실행하면 연결이 시작된다.
PC가 오프라인이면 클라우드/시트 기반 작업만 진행하고 나머지는 시트 큐에 대기한다.
