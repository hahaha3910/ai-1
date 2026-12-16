# 24시간 자동 운영 준비 — `MSG-GPT-MIDNIGHT-ALL` (GPT-DEV-038)

> **039 갱신(2026-12-16)**: 통합 계약서는 [`docs/OPS24H_INTEGRATION_CONTRACT_039.md`](OPS24H_INTEGRATION_CONTRACT_039.md) 이다.
> 039에서 ① 살아있는 PID lock 절대 보호(중복 워커 방지) ② `ExecutionTimeLimit=PT0S` ③ `logs/autostart.jsonl` 마스킹 로그
> ④ `--status`(read-only) 를 추가하고 `tests/test_autostart.py` 를 11→23건으로 늘렸다.

- 작성: Pickle-1 · 2026-12-16 · 비용 0원 · **비실행(설계·구현·격리 검증만)**
- 목표: 자정(12/17 00:00 KST) 이후 사람이 매번 개입하지 않아도 로컬 워커가 **스스로 살아 있고, 스스로 멈추고,
  스스로 복구**하는 24시간 운영의 기반을 코드로 갖춘다.
- 이 문서는 **무엇이 준비되었고 무엇이 아직 실행되지 않았는지**를 구분해 적는다.
- 실제 배포·PC 실행·스케줄러 등록·STOP 해제는 모두 **사용자 별도 승인 후**다.

## 1. 구성 요소 (기존 코드 재사용, 신규는 5개 파일)

| 영역 | 기존 코드 | 이번에 추가/보강 | 실제 실행 |
| --- | --- | --- | --- |
| 주기 실행(자동 시작 + watchdog) | `scripts/install_worker.ps1 -CreateStartupTask`(단순 ONLOGON) | `worker/autostart.py`, `scripts/register_autostart.ps1` | 미등록 |
| 안전 재시작 | `worker/local_worker.py run_forever` | `worker/autostart.py::Supervisor` (단일 lock·상한 재시작·circuit open) | 미실행 |
| heartbeat·자원 관리 | `LocalWorker.heartbeat`, `worker/guard.py`(40GB/88% 상한, 1슬롯) | 변경 없음(기존 그대로) | 미실행 |
| 토큰 만료·회전 | `scripts/issue_worker_token.py` | `scripts/rotate_worker_token.py`(`--check-expiry`, `--rotate`) | 미실행 |
| 상태 백업·장애 복구 | `lab/checkpoints.py`, `worker/handoff.py` | `worker/backup.py`, `scripts/backup_state.py` | 미실행 |
| 인계 | `worker/handoff.py`, `/handoff*` 라우트 | v1.4.1 accept/cancel 보안(§`SECURITY_HARDENING_038.md`) | 미실행 |
| 알림 | 없음(시트 기록이 알림 역할) | `REPORT`/`MESSAGES` 기록, 실패 시 STOP 파일로 정지 | — |

## 2. 자동 시작 + 5분 watchdog — `scripts/register_autostart.ps1`

```powershell
# 1) 아무것도 바꾸지 않는 확인 (XML 생성·검증만, schtasks 호출 없음)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -DryRun

# 2) 승인 후 등록 (비관리자, 현재 사용자)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Install

# 3) 제거
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove
```

- 생성되는 작업 정의(`worker/autostart.py::build_task_xml`):
  - `LogonType = InteractiveToken`, `RunLevel = LeastPrivilege` — **관리자 권한·저장된 비밀번호 없음**
  - `LogonTrigger` + `Repetition Interval = PT5M` — 로그온 30초 후 시작, 이후 5분마다 watchdog
  - `MultipleInstancesPolicy = IgnoreNew` — 이전 실행이 살아 있으면 반복 실행은 무시
  - `ExecutionTimeLimit = PT0S` — 연속 실행(유한 제한은 워커를 중간에 강제 종료시킨다. 038 의 `PT10M` 을 039 에서 교정)
  - 실행 명령: `pythonw.exe -m worker.autostart --run --work-dir <work> --config <config>`
  - 도메인/계정 인증·서비스 등록·포트 개방·다운로드 없음
- `worker/autostart.py::validate_task_xml` 이 `HighestAvailable`·`Parallel`·잘못된 interval 을
  **등록 전에** 거부한다. `register_autostart.ps1` 도 `schtasks` 호출 전 같은 검사를 한 번 더 한다.

## 3. 안전 재시작 (무한루프 금지) — `Supervisor`

한 번의 task 실행이 하는 일:

1. `STOP` 파일이 있으면 **아무것도 시작하지 않고** 종료(exit 0).
2. `autostart.lock` 단일 인스턴스 lock 획득 — **PID 가 살아 있으면 나이와 무관하게 `already_running`** 으로 즉시 종료
   (24시간 실행은 15분을 쉽게 넘기므로, 나이만 보고 회수하면 두 번째 워커가 뜬다). 죽은 PID 는 즉시 회수하고,
   판독불가 lock 은 900초 창 안에서만 보호한다.
3. 워커 1개를 자식 프로세스로 실행하고 종료를 기다린다.
4. 비정상 종료면 `autostart_restarts.json` 에 기록하고 백오프(5초 → 15초 → 45초)로 **최대 5회** 재시작.
5. 1시간 창에서 5회를 넘으면 **circuit open** — `STOP` 파일을 쓰고 스스로 멈춘다(사람이 확인할 때까지).
6. 종료 시 lock 을 해제한다.

즉 "죽으면 다시 살린다"와 "미친 듯이 다시 살리지는 않는다"를 동시에 지킨다. 회복 불가한 상태(설정 오류·토큰 만료 등)에서
무한 재시도로 할당량·로그를 태우지 않는다.

## 4. 토큰 만료 점검·회전 — `scripts/rotate_worker_token.py`

```powershell
# 점검 (exit 0 = 정상, 3 = 회전 필요)
python scripts\rotate_worker_token.py --check-expiry --warn-hours 24

# 회전: 같은 worker_id/agent_id 의 기존 토큰 폐기 + 새 토큰 발급
python scripts\rotate_worker_token.py --rotate --worker-id win-pc-01 --agent-id pickle-1 ^
    --ttl-hours 12 --set-env --print-gas-json
```

- 원문 토큰은 **메모리에서 `setx AI_LAB_WORKER_TOKEN` 으로만** 전달되고 stdout·레지스트리·시트에 남지 않는다.
  `--print-gas-json` 은 해시 메타데이터만 출력한다(스크립트 속성 `LAB_WORKER_TOKENS` 에 붙여넣는 값).
- 회전 시 같은 바인딩의 기존 토큰은 `revoked: true` + `revoked_reason: "rotated"` 로 폐기된다(다른 바인딩 토큰은 그대로).
- `--check-expiry` 는 `needs_rotation` 이 true 면 exit 3 이므로 24시간 루프의 사전 점검 스텝으로 쓸 수 있다.
- **회전만으로는 서버 반영이 끝나지 않는다.** `--print-gas-json` 값을 스크립트 속성에 붙여넣는 단계까지가 한 세트다(문서 §7).

## 5. 상태 백업·장애 복구 — `scripts/backup_state.py` + `worker/backup.py`

```powershell
# 점검만 (손상 여부, 아무것도 바꾸지 않음)
python scripts\backup_state.py --state-dir %LOCALAPPDATA%\AiLabWorker\state --check

# 백업 1회
python scripts\backup_state.py --snapshot --keep 10

# 손상 감지 시 최신 정상 백업으로 자동 복원 + 복원 직후 스냅샷
python scripts\backup_state.py --recover

# 손상 시 자동 복원하지 않고 STOP 으로 멈춤(가장 보수적)
python scripts\backup_state.py --recover --fail-closed
```

- 보호 대상: `queue_state.json`, `handoff.json`, `checkpoints/`, `logs/`(+ 워커 폴더의 `logs/`).
- 스냅샷은 `backups/snap-<UTC>/` 에 파일 + `manifest.json`(파일별 SHA-256·크기)로 저장, 임시폴더 → rename 으로 원자적.
  기본 10개 보관, 그 이상은 자기 스냅샷만 정리한다.
- 복원은 **검증된(해시 일치) 최신 스냅샷**만 사용한다. 복원 전에 손상 파일을 `pre-restore-<UTC>/` 로 보존하므로
  원본을 잃지 않는다.
- 자동 복원이 실패하거나 `--fail-closed` 면 STOP 파일(`state/STOP`, `worker/STOP`)을 써서 **자동 운영을 멈춘다**.
  손상된 상태로 계속 도는 것보다 멈추는 쪽이 안전하다.

## 6. 24시간 무인 운영 시나리오 (승인 후 사용자가 실행할 순서)

| 시각 | 동작 | 실행 주체 |
| --- | --- | --- |
| 승인 직전 | `workerQueueStatus()` 로 `stop`·활성 토큰·`active_leases=0` 확인 | 사용자(편집기) |
| T-10분 | `rotate_worker_token.py --check-expiry` → 필요 시 `--rotate` + `LAB_WORKER_TOKENS` 반영 | 사용자 PC |
| T-5분 | `backup_state.py --snapshot` (기준 스냅샷) | 사용자 PC |
| T-0 | `register_autostart.ps1 -Install`, `LAB_WORKER_STOP=FALSE` | 사용자 |
| 운영 중 | 5분마다 watchdog → 살아있는 워커는 무시, 죽어 있으면 재시작(≤5회/시간) | Task Scheduler |
| 6시간마다 | `backup_state.py`(복구+스냅샷) | 사용자 또는 별도 예약 |
| 12시간 | `rotate_worker_token.py --check-expiry --warn-hours 24` | 사용자 또는 별도 예약 |
| 이상 발생 | circuit open → `STOP` 파일 → 자동 정지, `logs/worker.jsonl`·`autostart_restarts.json` 확인 | 사용자 |

> 이 표는 **계획**이다. 이번 작업에서 위 실행 중 **어느 것도 실제로 하지 않았다.**

## 7. 아직 남은 수동 단계 (자동화하지 않은 이유)

1. **`LAB_WORKER_TOKENS` 반영** — 토큰 회전 결과를 Apps Script 스크립트 속성에 붙여넣는 일은 사용자만 할 수 있다
   (편집기 접근). 자동화하면 비밀·권한 경계를 넘게 된다.
2. **STOP 해제·재설정** — 안전 정지의 해제는 사람의 명시적 결정이어야 한다(fail-closed 원칙).
3. **시험 TASK 등록** — 실제 시트에 실행 가능한 행을 만드는 일은 승인 범위 밖이다.
4. **배포 재붙여넣기** — Apps Script 배포는 사용자 계정에서만 가능하다.

## 8. 격리 검증 결과

- 단위 테스트: `tests/test_autostart.py` **23건**(비관리자 XML, 관리자 승격 거부, 유한 `ExecutionTimeLimit` 거부, dry-run 무변경,
  정상 종료, 상한 재시작 + 백오프, circuit open + STOP, STOP 우선·백오프 중 STOP, 살아있는 lock 나이 무관 보호·죽은 PID 회수·
  판독불가 lock 보호, watchdog tick 중복 방지, 이력의 재부팅 후 유지, 로그 마스킹, `--status` exit 0/3/4)
- `tests/test_backup.py` 13건(스냅샷·manifest·해시 검증, 정리 개수, 손상 감지, 최신 정상 복원, 변조 스냅샷 스킵,
  fail-closed STOP, 경로 탈출 거부, CLI exit 코드)
- `tests/test_rotate_worker_token.py` 9건(만료/임박/폐기 판정, 바인딩 한정 폐기, 원문 미노출, `setx` 인자, exit 3)
- 실제 Windows PC·Task Scheduler·Apps Script 에 대해서는 **아무 것도 실행하지 않았다**(모의/정적 검증만).
