# OPS24H 통합 계약서 — 자동 시작 · 장애 복구 · STOP · 인계 (GPT-DEV-039)

- 작성: Pickle-1 · 2026-12-16 · **비실행(설계·계약·격리 검증만)** · 비용 0원
- 대상: `GPT-DEV-039`(본 문서) → 소비자 `GPT-DEV-040`(피클 2 독립 테스트)
- 기준 코드: `work/ai-1-repo` main, `bridge/Code.gs` **v1.4.1**, `lab/queue_server.py` **0.6.5**
- 이 문서 하나로 피클 2가 **그대로 가져다 검증**할 수 있게 진입점·경로·exit code·기대값을 고정한다.
- 실제 설치·배포·PC 실행·STOP 해제·비밀 노출은 이 계약의 범위 밖이며 **금지**다.

---

## 0. 결론 요약

| 항목 | 상태 |
| --- | --- |
| 비관리자 Windows 시작 방식 | 계약 확정 — `InteractiveToken` + `LeastPrivilege` + `ONLOGON`(30초 지연) + `PT5M` watchdog + `IgnoreNew` + **`ExecutionTimeLimit=PT0S`** |
| 중복 프로세스 방지 | 계약 확정 — **살아있는 PID 소유자 lock 은 절대 회수하지 않음**(039에서 결함 수정), 죽은 PID 즉시 회수, 판독불가 lock 은 1창(900초) 보호 |
| 재부팅/비정상 종료 복구 | 계약 확정 — 백오프 5→15→45초, **1시간 창 최대 5회**, 초과 시 **circuit open → `STOP` 파일** 후 정지 |
| STOP 우선 | 3중 방어 — 브리지 `LAB_WORKER_STOP !== 'FALSE'` fail-closed, 로컬 `STOP` 파일, Supervisor 선행/재시작 전 검사 |
| 로그 | `logs/autostart.jsonl`(신규, 마스킹), `logs/worker.jsonl`(기존). **토큰/비밀 0건** |
| 실패 주입 인터페이스 | §9 — 함수 시그니처·경로·exit code·12개 시나리오 기대값 고정 |
| P12/P13/P14 | **모두 해소**(v1.4.1 · 0.6.5, 커밋 `66a06b9`) — §10 대조표 |
| 피클 2 파일 소유권 | `projects/local-worker-mvp/lwm/` — 본 작업에서 **무변경** |

---

## 1. 파일 소유권 분리 (침범 금지선)

| 자원 | 소유자 | 저장소 경로 | 본 작업(039) |
| --- | --- | --- | --- |
| 자동 시작·Supervisor | **ai-1(Pickle-1)** | `worker/autostart.py`, `scripts/register_autostart.ps1`, `tests/test_autostart.py` | 수정·보강 |
| 상태 백업(JSON) | ai-1 | `worker/backup.py`, `scripts/backup_state.py`, `tests/test_backup.py` | 무변경 |
| 토큰 만료·회전 | ai-1 | `scripts/issue_worker_token.py`, `scripts/rotate_worker_token.py` | 무변경 |
| 워커 본체·guard | ai-1 | `worker/local_worker.py`, `worker/guard.py`, `worker/queue.py` | 무변경 |
| 큐 서버·인계 | ai-1 | `lab/queue_server.py`, `bridge/Code.gs` | 무변경(계약만 문서화) |
| 운영 계층(회복·예산·알림·자동시작 템플릿) | **pickle-2** | `projects/local-worker-mvp/lwm/{autostart,recovery,tokens,alerts,backup,resources}.py` | **접근·수정 0건** |
| 피클 2 테스트 | pickle-2 | `projects/local-worker-mvp/tests/test_ops_*.py` | **접근 0건** |

**규칙**: 두 스택은 같은 이름의 파일을 서로 복사하지 않는다. 같은 PC에서 **동시에 켜지 않는다**(§11-C1).
ai-1 쪽 문서는 lwm 의 내부를 고치지 않고, 계약(관찰 지점·기대값)만 참조한다.

---

## 2. 두 스택 개요 — 같은 목표, 다른 계층

| 영역 | ai-1 (Pickle-1) | lwm (Pickle-2, `PKL2-RP-008`) |
| --- | --- | --- |
| 시작 | per-user Task Scheduler XML + `Supervisor` | `lwm/autostart.py` XML 템플릿 + `run_worker.cmd --continuous` |
| 재시작 | 자체 `Supervisor` 상한 재시작(5회/1시간) | `lwm/recovery.py` 지수 백오프(5→10→20…300초) + 연속 루프 |
| STOP | `STOP` 파일 + 브리지 `LAB_WORKER_STOP` fail-closed | `STOP` 파일 + `/tasks` 응답 `stop` 신호 |
| 백업 | JSON 상태(`queue_state.json`·`handoff.json`·`checkpoints/`·`logs/`) | SQLite `backup()` + `integrity_check` |
| 알림 | 시트 `REPORT`(운영자 기록) | `sheet_outbox.jsonl` 큐(작업자 자격증명 없음) |
| 예산 | 워커 일일 AI 호출 예산(40GB/88% 자원 상한, 1슬롯) | `BudgetPacer` 180회/일 |

→ **중복 개발 금지**를 위해 대상이 겹치지 않게 나눴다. ai-1 은 "JSON 상태를 쓰는 워커", lwm 은 "SQLite 를 쓰는 워커"다.
각 스택의 파일 경로·상태 형식이 다르므로 **교차 복원은 금지**한다(§11-C5).

---

## 3. 통합 계약 항목 (C1~C10)

| # | 계약 항목 | ai-1 구현·경로 | 검증 | 판정 |
| --- | --- | --- | --- | --- |
| C1 | 비관리자 시작 | `build_task_xml()` / `validate_task_xml()` | `test_generated_xml_is_valid_non_admin_per_user_watchdog`, `test_finite_execution_limit_is_rejected` | 충족 |
| C2 | 로그온+주기(watchdog) | `LogonTrigger Delay PT30S` + `Repetition Interval PT5M` | `validate_task_xml` interval 검사, `test_validate_rejects_admin_elevation_and_missing_settings` | 충족 |
| C3 | 중복 프로세스 방지 | `acquire_lock()`(살아있는 PID 우선) + `MultipleInstancesPolicy=IgnoreNew` | `SingleInstanceLockTests` 5건(§9-F2~F5) | 충족(039 수정) |
| C4 | 재부팅/비정상 종료 복구 | `Supervisor` + `autostart_restarts.json` | `test_abnormal_exit_restarts_bounded_with_backoff_then_succeeds`, `test_circuit_history_survives_across_runs` | 충족 |
| C5 | circuit breaker | 1시간 창 `> max_restarts(5)` → `_write_stop()` | `test_restart_limit_opens_circuit_and_writes_stop` | 충족 |
| C6 | STOP 우선 | `stop_present()` 3지점 검사 + 브리지 fail-closed | `test_stop_file_prevents_any_start`, `test_stop_written_during_backoff_prevents_further_spawn` | 충족 |
| C7 | 제거/롤백 | `register_autostart.ps1 -Remove`(+`-DryRun` 무변경) | `test_register_autostart_ps1_is_non_admin_and_dry_run_capable`(Remove 블록) | 충족 |
| C8 | 로그·마스킹 | `append_log()`/`mask_fields()` → `logs/autostart.jsonl` | `test_log_never_contains_tokens_or_secrets` | 충족(039 신규) |
| C9 | 상태 관찰(read-only) | `status_report()` / `--status` | `test_status_reports_clean_stop_and_live_lock`, `test_status_cli_exit_codes` | 충족(039 신규) |
| C10 | 인계 무결성(P12~14) | `lab/queue_server.py`, `bridge/Code.gs` v1.4.1 | §10 대조표 | 충족(038) |

---

## 4. 비관리자 Windows 시작 방식 (고정 스펙)

`worker/autostart.py::build_task_xml()` 산출 XML — **아래 값에서 벗어나면 등록 금지**(`validate_task_xml` 이 거부).

| 요소 | 값 | 이유 |
| --- | --- | --- |
| `Principals/Principal/LogonType` | `InteractiveToken` | 현재 사용자 토큰, **저장된 비밀번호 없음** |
| `RunLevel` | `LeastPrivilege` | 관리자 권한 없음. `HighestAvailable` 은 문자열 자체가 금지 |
| `Triggers` | `LogonTrigger` + `Delay PT30S` | 로그온 직후 부하 회피 |
| `Repetition/Interval` | `PT5M` | watchdog 주기 |
| `MultipleInstancesPolicy` | `IgnoreNew` | 이전 실행이 살아 있으면 반복 실행 무시 |
| `ExecutionTimeLimit` | **`PT0S`** | 24시간 연속 실행. 유한 제한은 워커를 중간에 강제 종료시킨다(039에서 `PT10M`→`PT0S` 수정) |
| `StartWhenAvailable` | `true` | 놓친 시작(절전·재부팅) 보정 |
| `DisallowStartIfOnBatteries` / `StopIfGoingOnBatteries` | `false` | 노트북에서도 유지 |
| `Actions/Exec/Command` | `pythonw.exe` | 콘솔 창 없음 |
| `Arguments` | `-m worker.autostart --run --work-dir <work> --config <config>` | 자체 Supervisor 진입 |
| 금지 | `RestartOnFailure`, 서비스 등록, 포트 개방, 다운로드, `RunAsAdministrator` | 재시작 정책은 우리 Supervisor 단일 책임 |

```powershell
# 1) 무변경 확인 (XML 생성·검증만, schtasks 호출 없음)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -DryRun
# 2) 승인 후 등록 (비관리자, 현재 사용자)
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Install
# 3) 제거
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove -DryRun   # 예행
powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove
```

**전제 조건**: `install_worker.ps1` 로 `worker/`·`lab/` 패키지가 `WorkDir` 안에 복사되어 있어야 한다
(`cwd=WorkDir` 에서 `-m worker.local_worker` 를 찾는다). 패키지가 없으면 자식이 매번 즉시 실패하고,
Supervisor 는 5회 후 circuit open → `STOP` 으로 **fail-closed 정지**한다(무한루프 없음).

---

## 5. 제거 · 롤백 절차

1. 자동 시작 중지: `register_autostart.ps1 -Remove`
   - `-Remove -DryRun` 은 `schtasks /Delete /TN AiLabWorker /F` 를 **출력만** 하고 아무것도 지우지 않는다.
2. 워커 정지: `WorkDir\STOP` 파일 생성(또는 `run_worker.cmd --stop`) → 로그 `stop_requested` 확인.
3. 잔여 락 정리: `autostart.lock` 은 Supervisor 종료 시 스스로 지운다. 남아 있으면 소유 PID 사망 여부를 확인하고 삭제.
4. 상태 보존: `autostart_restarts.json`·`logs/` 는 지우지 않는다(사후 분석 근거). 백업은 `backup_state.py --snapshot` 로 별도 보관.
5. 코드 롤백 기준선: **`0938b12`**(v0.6.5/v1.4.1, 038 문서 커밋) / 직전 기능 기준선 `255698f`(v0.6.4/v1.4.0) /
   브리지·큐서버를 이전 동작으로 되돌릴 때는 `git revert <039 커밋>` 후 `bridge/Code.gs`↔`work/ai-lab-bridge/Code.gs` **바이트 동일** 재확인.

> 롤백은 **STOP 상태를 유지한 채** 한다. 되돌린 뒤에도 `LAB_WORKER_STOP` 은 `FALSE` 로 두지 않는다.

---

## 6. 중복 프로세스 방지 (039에서 결함 1건 수정)

**수정 전(038)**: lock 의 `age > stale_seconds(900)` 면 PID 가 **살아 있어도** 회수했다.
→ 24시간 운영에서 워커가 15분만 넘겨도 다음 watchdog tick 이 lock 을 빼앗고 **두 번째 워커를 시작**한다.

**수정 후(039)**: `worker/autostart.py::acquire_lock()`

| lock 상태 | 판정 | 결과 |
| --- | --- | --- |
| 파일 없음 | — | `acquired=true` |
| PID 살아있음 (**나이 무관**) | `already_running` | 시작 안 함. **절대 회수 금지** |
| PID 죽음 | 즉시 회수 | `acquired=true, stale_reclaimed=true` |
| 판독불가/빈 lock, 나이 ≤ 900초 | `lock_unreadable` | 보호(생성 중 경합 방어) |
| 판독불가/빈 lock, 나이 > 900초 | 회수 | `acquired=true, stale_reclaimed=true` |
| 그 사이 다른 프로세스가 선점 | `lock_race` | 시작 안 함 |

보조 방어: `MultipleInstancesPolicy=IgnoreNew`(Task Scheduler 중복 실행 차단), 자식(`worker.local_worker`)은 1슬롯 1작업.
lock 파일 형식: `{"pid": <int>, "at": <epoch>, "created_at": "<UTC ISO>"}` (권한 0600).

---

## 7. 재부팅 / 비정상 종료 복구

| 상황 | 동작 | 근거 |
| --- | --- | --- |
| 재부팅·재로그온 | `LogonTrigger`(30초 지연) → Supervisor 1회 실행, `STOP` 없으면 재개 | §4 |
| 절전/놓친 시작 | `StartWhenAvailable=true` 로 다음 기회에 시작 | §4 |
| 자식 비정상 종료(≠0) | `autostart_restarts.json` 기록 + 백오프 **5 → 15 → 45초** 재시작 | `Supervisor.run` |
| 1시간 창 내 6번째 실패 | **circuit open** → `STOP` 파일 기록 후 정지, `--run` exit **1** | `test_restart_limit_opens_circuit_and_writes_stop` |
| 정상 종료(0) | 그대로 종료(재시작 없음) | `test_normal_exit_returns_ok_and_releases_lock` |
| 이력은 재부팅 후에도 유지 | `autostart_restarts.json` 이 창 기준으로 계속 집계 | `test_circuit_history_survives_across_runs` |
| 창이 지나면 재개 가능 | 1시간 경과 후 이력이 비워져 다시 시작 가능 | 동일 테스트 |
| 복구 후 사람이 재개 | `STOP` 삭제(또는 `run_worker.cmd --resume`) → 다음 tick 이 시작 | §8 |

**STOP 은 사람이 지우기 전까지 유지된다**(fail-closed). circuit open 이 계속되면 원인은 `logs/autostart.jsonl` 의
`circuit_open`/`worker_exit`(exit_code)와 `logs/worker.jsonl` 로 확인한다.

---

## 8. STOP 우선 원칙 (3중)

| 계층 | 조건 | 효과 | 위치 |
| --- | --- | --- | --- |
| 브리지(서버) | `LAB_WORKER_STOP !== 'FALSE'` (미설정/빈값/`true`/`1`/`YES`/오타 모두 정지) | 폴링·인수·완료 거부, `stop:true` 반환 | `bridge/Code.gs::workerStopActive_()` |
| 워커(로컬) | `<WorkDir>\STOP` 존재 | 새 작업 미실행(`STOPPED`), heartbeat `STOPPED`, 결과 보고만 허용 | `worker/local_worker.py::is_stopped()` |
| Supervisor | 시작 전 / 재시작 전 매회 | 어떤 경우에도 새 프로세스를 만들지 않음 | `worker/autostart.py::stop_present()` |

- `STOP` 파일 경로는 **하나**다: `<WorkDir>\STOP` (워커의 `config.stop_file` 기본값과 동일). Supervisor 와 워커가 같은 파일을 본다.
- 서버가 `stop:true` 를 보내면 워커가 스스로 `STOP` 파일을 만든다(경로 동일) → 다음 tick 부터 Supervisor 도 정지 상태.
- **해제는 사람만**: `STOP` 삭제 또는 `run_worker.cmd --resume` (`autostart.py` 는 STOP 을 지우지 않는다).

---

## 9. 로그 형식 · 마스킹 · 실패 주입 인터페이스 (GPT-DEV-040 용)

### 9-1. 로그 파일

| 파일 | 형식 | 기록자 | 마스킹 |
| --- | --- | --- | --- |
| `<WorkDir>\logs\autostart.jsonl` | JSON Lines, 1줄 1이벤트 | `worker/autostart.py::append_log()` | **필수**(키 이름 + 값 패턴) |
| `<WorkDir>\logs\worker.jsonl`(+`.1` 회전) | JSON Lines `{at, event, worker_id, ...}` | `worker/local_worker.py::_log()` | 토큰 필드를 넘기지 않음(설계) |
| `<WorkDir>\autostart_restarts.json` | 배열 `[{at, at_iso, reason}]` (창 내만 유지, reason 200자 절단) | `record_restart()` | reason 마스킹은 로그에서 수행 |

`autostart.jsonl` 이벤트: `supervisor_started`, `supervisor_already_running`, `supervisor_stopped`, `worker_spawn`,
`worker_exit`, `restart_scheduled`, `circuit_open`, `supervisor_exited`.
공통 필드: `ts`, `ts_iso`, `event`, `component="worker.autostart"` + 이벤트별 필드(`exit_code`, `delay_seconds`, `restart`, `start`, `reason` 등).

**마스킹 규칙**
1. 키 이름이 `token|secret|password|passwd|api_key|authorization|bearer|cookie|credential` (대소문자 무시) → 값 `[REDACTED]`.
2. 값에 `Bearer <8자 이상>` 또는 40자 이상의 `[A-Za-z0-9_-]` 연속 문자열 → `[REDACTED]`.
3. 로그에 절대 쓰지 않는 것: 워커 토큰 원문/해시, `LAB_*` 스크립트 속성 값, `AI_LAB_WORKER_TOKEN`, 카드·계좌·주민번호.
4. 검증: `test_log_never_contains_tokens_or_secrets` (토큰 문자열이 파일에 0건), 저장소 전체 비밀 스캔 `tests.test_security` 0건.

### 9-2. 진입점

```text
python -m worker.autostart --status   --work-dir <W> [--max-restarts N] [--window-seconds S]
python -m worker.autostart --dry-run  --work-dir <W> [--config C]
python -m worker.autostart --task-xml --work-dir <W> [--xml-out F]
python -m worker.autostart --run      --work-dir <W> --config C [--max-restarts N] [--window-seconds S]
```

| 명령 | exit 0 | exit 1 | exit 2 | exit 3 | exit 4 |
| --- | --- | --- | --- | --- | --- |
| `--run` | 정상 종료·STOP·already_running | circuit_open | 입력 오류(`AutostartError`) | — | — |
| `--status` | 준비됨 | — | — | **STOP 활성** | **살아있는 lock(다른 인스턴스)** |
| `--dry-run` / `--task-xml` | 계획/생성 성공 | — | XML·입력 검증 실패 | — | — |

### 9-3. 주입 지점(파이썬 API, 실제 PC·시계·프로세스 없이 검증)

| 심(seam) | 시그니처 | 주입 대상 |
| --- | --- | --- |
| 프로세스 실행 | `Supervisor(..., spawn: Callable[[], int])` | 자식 종료코드 시나리오(크래시·행 등) |
| 수면 | `Supervisor(..., sleep: Callable[[float], None])` | 백오프 즉시 진행 + 지연값 수집 |
| 시계 | `Supervisor(..., clock: Callable[[], float])` | 1시간 창·circuit 판정 |
| PID 생존 | `acquire_lock(..., pid_alive: Callable[[int], bool])` | 살아있는/죽은 소유자 |
| 재시작 정책 | `Supervisor(..., max_restarts, window_seconds, backoff_seconds=(5,15,45), stale_seconds=900)` | 상한·백오프 변경 |
| 이력 | `record_restart(work_dir, now=…, reason=…)`, `recent_restarts(work_dir, now=…, window_seconds=…)` | 재부팅 후 이력 유지 |
| STOP | `stop_present(work_dir)`, 파일 `<W>\STOP` | 정지 우선 |
| 상태 | `status_report(work_dir, now=…)` → dict | 관찰(비파괴) |
| XML | `build_task_xml(...)`, `validate_task_xml(xml)` | 관리자 승격·유한 실행 제한 거부 |

### 9-4. 실패 주입 시나리오와 기대값 (그대로 단위 테스트로 옮길 수 있음)

| # | 주입 | 기대 |
| --- | --- | --- |
| F1 | `<W>\STOP` 생성 후 `Supervisor.run()` | `action="stopped"`, spawn **0회**, 이벤트 `supervisor_stopped` |
| F2 | lock `{pid: <살아있는 PID>, at: 1.0}` (나이 ≫ 900) | `acquired=false, reason="already_running"`, spawn 0회 |
| F3 | lock `{pid: <죽은 PID>, at: now-1}` | `acquired=true, stale_reclaimed=true` |
| F4 | lock 내용 `"not json"`(갓 생성) | `reason="lock_unreadable"`, 회수 금지 / 900초 경과 후 회수 |
| F5 | spawn `[1, 2, 0]` | `starts=3, restarts=2`, sleep `[5, 15]` |
| F6 | spawn `[1,1,1,1,1,1]`(max_restarts=5) | `circuit_open`, `STOP` 생성, exit 1, sleep 5회 |
| F7 | spawn 1회차 실패 후 sleep 중 STOP 생성 | 추가 spawn 0회, `action="exited"` |
| F8 | 이력 3건 기록 후 새 `Supervisor(max_restarts=3)` 실행 → 1회 실패 | `circuit_open`(재부팅 후에도 이력 유지) |
| F9 | F8 이후 시계를 창 밖으로 이동 | 새 실행 정상(`exited`) |
| F10 | `append_log(..., worker_token=<40자 토큰>, Authorization="Bearer …")` | 파일에 원문 0건, `[REDACTED]` |
| F11 | spawn 이 1회 실패하고 워커가 `stop:true` 대신 자체 STOP 을 만든 경우 | 다음 tick 은 `stopped` |
| F12 | XML 을 `PT10M` 또는 `ExecutionTimeLimit` 삭제로 변조 | `AutostartError("…ExecutionTimeLimit…")` |

> 검증 예시(피클 2 저장소에서 그대로 사용):
> ```python
> from worker import autostart
> sup = autostart.Supervisor(work, cfg, spawn=lambda: 1, sleep=lambda s: None,
>                            clock=lambda: 1000.0, max_restarts=2, backoff_seconds=(1,2,4))
> assert sup.run()["action"] == "circuit_open"
> assert (work / "STOP").exists() and not (work / "autostart.lock").exists()
> ```

---

## 10. P12~P14 보안 권고 해소 대조 (피클 2 `PKL2-RP-009`)

| 권고 | 요구 | 해소 구현 | 부정 테스트·정적 검사 | 상태 |
| --- | --- | --- | --- | --- |
| **P12** | STOP 중 `handoff accept` 거부 | `lab/queue_server.py` `/handoff/accept` → `WORKER_STOPPED`(409); 브리지 `workerHandoffAccept_` 가 `workerStopActive_()` 선검사 | `tests/test_queue_server.py::test_handoff_accept_rejected_when_stopped`, `tests/test_bridge_repo.py::test_handoff_and_completion_integrity_guards`(accept 블록에 `workerStopActive_()`·`WORKER_STOPPED` 존재 확인) | **해소** |
| **P13** | `handoff cancel` 발신/수신/agent 만 | `/handoff/cancel` → `WORKER_HANDOFF_FORBIDDEN`(403). 조건: `from_worker_id`·`to_worker_id`·해당 `agent_id` | `test_handoff_cancel_only_sender_recipient_or_agent`, `test_handoff_cancel_allowed_for_to_worker_and_from_agent` | **해소** |
| **P14** | `results` 의 `status` 필수 | `/results` → `STATUS_REQUIRED`(누락)·`INVALID_STATUS`(목록 외). 추가로 `LEASE_TASK_MISMATCH`·`DEDUP_KEY_MISMATCH`·`DUPLICATE_NOT_TERMINAL`. 브리지 `workerComplete_` 동일 규칙 + `RESULT_STATUSES` | `test_complete_requires_status_and_rejects_unknown`, `test_lease_task_mismatch_rejected`, `test_dedup_key_mismatch_rejected`, `test_delta_envelope_requires_status_lease_and_fencing`, 브리지 정적 검사(코드 11종 존재) | **해소** |
| (동반) | accept/cancel·완료 경로의 나머지 가드 | `WORKER_TASK_TERMINAL`, `WORKER_ACTIVE_LEASE_EXISTS`, `WORKER_HANDOFF_EXPIRED`(`HANDOFF_TTL_SECONDS=600`), `WORKER_TARGET_MISMATCH`, `WORKER_ATTEMPT_EXCEEDED` | 같은 테스트 묶음 13건 | 해소 |

증거: 구현 커밋 **`66a06b9`** → CI run **49779068553 success**, 문서 커밋 **`0938b12`** → CI run **49779173848 success**.
(039 자체 커밋·CI 는 §13 참조.)

---

## 11. 통합 시 주의 — ai-1 ↔ lwm 불일치 6건과 처리

| # | 불일치 | 위험 | 처리 |
| --- | --- | --- | --- |
| C1 | 두 스택 모두 "자동 시작+재시작" 을 제공 | 같은 PC에서 둘 다 켜면 워커 2개·이중 폴링 | **한 PC 한 스택**. ai-1 XML 은 `AiLabWorker`, lwm 은 자체 작업명. 동시 등록 금지 |
| C2 | 재시작 정책: ai-1 상한 5회/1시간 vs lwm 지수 백오프(≤300초) | 두 정책이 겹치면 circuit 판정이 무의미 | 각 스택이 자기 정책만 사용. 교차 설정 금지 |
| C3 | `ExecutionTimeLimit`: ai-1 **PT0S**(039 수정) vs lwm **PT0S** | (정렬됨) 과거 ai-1 `PT10M` 은 10분마다 강제 종료 | ai-1 을 038 이전 XML 로 되돌리지 말 것 |
| C4 | STOP 신호 이름: 브리지 `stop:true` / lwm 클라이언트 `stop` / 로컬 `STOP` 파일 | 해석 차이 | **로컬 STOP 파일이 단일 진실**. 서버 신호는 STOP 파일을 만드는 트리거로만 |
| C5 | 백업 대상: ai-1 JSON vs lwm SQLite | 교차 복원 시 상태 손상 | 백업/복원은 **자기 스택 파일만**. `backup_state.py` 는 `lwm/` 경로를 다루지 않는다 |
| C6 | 예산: ai-1 워커 일일 예산 vs lwm 180회/일 | 429·할당량 소진 | 스택별 상한 유지. 429 규칙은 `PKL-T-006`(ChatGPT)에서 통합 설계 |

---

## 12. 이번 작업에서 하지 않은 것 (제약 준수)

- 실제 PC 실행·`--once`·`--run`, 작업 스케줄러 등록(`-Install`), Apps Script 배포, `LAB_WORKER_STOP`/로컬 `STOP` 해제,
  시트 TASK 시험 행 등록, 토큰 발급·회전, 설치, 결제 — **전부 미실행**. 비밀 노출 0건, 비용 0원.
- `projects/local-worker-mvp/lwm/` 및 피클 2 테스트 — **열람·수정 0건**(경로를 만들지도 않았다).

---

## 13. 변경 이력 · 검증 (GPT-DEV-039)

| 항목 | 내용 |
| --- | --- |
| 코드 변경 | `worker/autostart.py` — ① 살아있는 PID lock 절대 보호(`acquire_lock`) ② `ExecutionTimeLimit=PT0S`+검증 ③ `append_log`/`mask_fields`/`tail_log`(마스킹 JSONL) ④ `status_report` + `--status`(exit 0/3/4) |
| 테스트 | `tests/test_autostart.py` 11 → **23건**(신규 12: lock 5·실행제한 2·로그/상태 5). 전체 **333/333 PASS** |
| 커밋·CI | 구현·계약서 `e1de27c` → CI **49784417979 success** / 근거 기록 `fe42440` → CI **49784624501 success** / README·HANDOVER 링크 `7c5ef18` → CI **49785047828 success**. 이후 커밋은 이 표의 문구·링크만 다듬는 문서 전용 커밋이다(기능 변경 없음). |
| 이전 기준선 | `0938b12`(v0.6.5/v1.4.1) |
