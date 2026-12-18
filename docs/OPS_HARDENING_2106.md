# 운영 하드닝 ③ — STOP 재시작 영속 · 사용량 원장 단조 비감소 · 시트 429/metrics · 알림 스키마 연계

작업 ID: `GPT-LAB-1218-21-06` / 보고 `PKL1-RP-OPS-001` (Pickle 1)
브랜치: `feat/ops-hardening-2106` (기준 `main 9839325`, `main` 미변경)
조건: 0원 · 유료 API/결제 0 · 실제 PC 캡처/조작/설치/배포 **0** · 실발송 **0** (`delivery.sent=false`) · `STOP=TRUE` 유지

이 문서는 **이미 있던 구현을 다시 만들지 않고**, 직전 P0 보강(`PKL1-RP-P0-04`, `114b4ea`, `PKL1-RP-P0-03`, `0074287`)과
`QUOTA-RESILIENCE`(`lab/sheets_transport.py`) 위에 남아 있던 차이(gap)만 보강한 내용을 기록한다.

---

## 1. 먼저 확인한 기존 구현 (중복 아님)

| 영역 | 이미 있던 것 | 근거 |
| --- | --- | --- |
| STOP | `<state_dir>/STOP` 파일(QueueStore·autostart·local_worker·orchestrator), 읽기전용 state_dir용 temp 대체 파일(`ai-lab-STOP-<sha>.json`) **기록**, 인스턴스 메모리 중지 | `lab/queue_server.py`, `worker/autostart.py`, `worker/backup.py`, `lab/orchestrator.py` (`PKL1-RP-P0-04` N3/N4) |
| 예산 원장 | 스키마 검사·미래 날짜 차단·고수위 증인(`orchestrator_budget.hw.json`, `total_calls`만)·파일 잠금(`_BudgetStateLock`)·백업 복구 시 증인/스키마 규칙(`restore_candidate_reason`)·전체 스냅샷 복구의 카운터 보호 | `lab/budget_state.py`, `lab/orchestrator.py` (`PKL1-RP-P0-02~04`, `PKL3-RP-002` K1~K4) |
| 시트 전송 | batch 조회·TTL 캐시·`SingleFlight` 읽기 병합·`RetryPolicy`(Retry-After 우선)·`WriteQueue` dedup/dead-letter·`QuotaResilienceMetrics` snapshot | `lab/sheets_transport.py` (v0.7.1, 470/470 PASS) |
| 알림 | 부이 1 필드표 `VOOY1-RP-005-FIELDS`(REPORT 78행), 억제 상태 머신 `VOOY1-RP-PKLVOOY002`(REPORT 58행), `PKL3-RP-008`의 `dedupe_key=alert:<CODE>:<YYYYMMDDTHH>`, 뮤즈 1 상태 문구 `MUSE1-RP-025` | 시트 기록만 있고 **코드 없음** |
| 부이 1 `GPT-LAB-1218-21-04` 설계 초안 | 시트 `TASK 187`·`REPORT`·`MESSAGES`에 본문 없음(출처가 부이 1 로컬 out 파일로 표시) | 시트 스냅샷에서 확인. 초안 원문이 공유되면 필드명 어댑터만 맞추면 됨(§6) |

## 2. 남아 있던 gap과 보강

### 2.1 STOP 재시작 영속 · fail-closed (신규 `lab/stop_state.py`)

| gap (전) | 보강 (후) |
| --- | --- |
| 읽기전용 state_dir에서 STOP은 temp 대체 파일에만 기록됐고, **재시작한 인스턴스는 `<state_dir>/STOP`만 확인** → 대체 STOP 인지 못 함(fail-open). `PKL3-RP-008` N8 권고사항. | `stop_state.stop_present(work_dir, fallback_key=...)`가 `<work_dir>/STOP`과 `state_dir` 기준 temp 대체 파일을 **둘 다** 확인. QueueStore·autostart·local_worker·Orchestrator가 같은 함수 사용 → 재시작 후에도 STOP 유지. |
| `Path.exists()`는 `PermissionError`/`OSError`를 `False`로 삼켜 **권한 이상이 "STOP 없음"**으로 보임. | `os.lstat` 직접 사용. `FileNotFoundError`만 "없음"이고 그 외 stat 오류·`NotADirectoryError`는 `unreadable=true, stop=true`(fail-closed). |
| STOP 내용이 손상(`{broken`)되거나 STOP이 디렉터리·dangling symlink이면 해석에 따라 "없음"으로 오인할 수 있음. | lstat 상 **엔트리가 존재하면 무조건 STOP**. 손상 내용은 사유 텍스트로만 쓰고 판정은 STOP 유지(N8 R6). |
| 해제 절차가 `<state_dir>/STOP`만 지움 → 숨은 temp 대체 STOP이 남아 다음 시작을 막음. | `clear_stop_markers()`/`backup.clear_stop_markers()`/`QueueStore.set_stop(False)`/`worker.resume()`이 state-dir STOP·stop_dir STOP·temp 대체 파일을 **함께** 제거하고, 제거 실패는 `ok=false`/`STOP_CLEAR_FAILED`로 알려 재개를 가장하지 않음(N8 R5). |
| Orchestrator `_stop_outcome`이 `stop_dir`(워커 폴더)에 STOP을 쓰지 않음. | `write_stop_files(state_dir, reason, worker_dir=stop_dir)`로 양쪽에 기록(같은 경로 중복 기록은 제거). |
| `LocalWorker.is_stopped()`가 `<work_dir>/STOP`만 확인해 `config.stop_file`(예: `HALT`) 마커를 무시(fail-open, `PKL3-RP-043 STOP-17`). | `stop_state.stop_status()`/`stop_present()`에 `extra_markers`를 추가하고 `LocalWorker.is_stopped()`·`request_stop()`·`resume()`·`read_status()`·CLI `--stop/--resume`이 `config.stop_file` 경로(상대경로는 `work_dir` 기준, 절대경로 그대로)를 함께 본다. 해당 경로의 dangling symlink·디렉터리·손상 내용·stat 오류는 STOP(fail-closed), `FileNotFoundError`만 없음. `write_marker()`는 기존 엔트리를 덮거나 symlink를 따라가지 않는다. |

### 2.2 사용량 원장(ledger) 단조 비감소 (monotonic non-decreasing)

| gap (전) | 보강 (후) |
| --- | --- |
| 고수위 증인이 `total_calls` 하나만 기록. `blocked_calls`·`paid_api_blocked`·`calls_by_agent`는 백업 복구로 낮아져도 감지 안 됨. | 증인 스키마 2: 네 가지 사용량 카운터 전부 기록(`budget_state.read_high_water`, 기존 schema 1 파일은 누락 필드를 0/`{}`로 하위 호환). `witness_regressions()`가 같은 날짜 후보가 증인보다 낮은 모든 필드를 이름 붙임. |
| 같은 날짜의 낮은 스냅샷 후보가 전체 스냅샷 복구(`backup.recover`/`restore_snapshot`)에서 **거부되지 않음** → 디스크 카운터가 줄어듦. | `restore_candidate_reason(..., require_no_decrease=True)`가 "candidate would decrease recorded usage: …"으로 거부 → `protected_skipped`에 사유 남기고 덮어쓰지 않음. `BudgetGuard` 단일 파일 복구만 `require_no_decrease=False`로 받아 즉시 클램프·영속화(§다음 행). |
| `BudgetGuard`가 낮은 복구본을 클램프해도 **메모리 값만** 올리고 디스크 파일은 낮은 값 그대로였음(다음 저장 전까지, 생성 직후 디스크를 본 스크립트는 감소 확인). | `_reload`가 클램프를 감지하면 `_finish_reload()`가 **잠금 안에서 즉시** 클램프된 카운터를 원자적으로 다시 씀(생성 직후 디스크도 증인 이상). `_load()`도 잠금 안에서 실행해 다른 인스턴스 증가분을 덮지 않음. |
| 역행 클램프가 조용히 기록만 됨(알림·fail-closed 이벤트 없음). | `recovery["monotonic"]`(regressions·fields) + `LEDGER_REGRESSION` 표준 알림 이벤트 생성(합성, 미발송) + `state_recovery.alert_events`. 손상 `BUDGET_STATE_CORRUPT`, 저장 실패 `BUDGET_STATE_UNWRITABLE`, 잠금 실패 `BUDGET_STATE_LOCKED`도 이벤트 생성. |
| 증인 쓰기 실패(`OSError`)를 `"write_failed"`로만 남기고 계속 진행 → 카운터는 늘고 증인은 뒤처져 나중 되돌림 클램프가 실제보다 낮아질 수 있음. | `_advance_high_water()`의 증인 쓰기 실패는 `BUDGET_STATE_UNWRITABLE` 반올림 → 호출자(`consume`/`check`)가 `BudgetError` → `tick`이 STOP 기록 후 중단(fail-closed). |
| 동시 쓰기 경합은 잠금으로 막혀 있었으나 다중 인스턴스 스레드 실측 테스트 없음. | 4스레드×15호출(서로 다른 `BudgetGuard` 인스턴스, 같은 state_dir)로 `total_calls=60`·`calls_by_agent` 합 60·증인 60 일치 확인. |

### 2.3 시트 전송: read 429 재시도 배선 + 메트릭 별칭 (`lab/sheets_transport.py`)

| gap (전) | 보강 (후) |
| --- | --- |
| `RetryPolicy`는 `WriteQueue`에만 연결되어 **읽기(`BatchReader`)에서 429가 나면 재시도 없이 바로 예외**. | `BatchReader(retry_policy=...)` 추가, `SheetsTransport`가 자기 `RetryPolicy`를 전달. `batch_get_values`/`get_values` 각 시도가 정책을 거쳐 Retry-After 우선·지수 백오프로 재시도. 시도 횟수는 `batch_calls`/`single_range_calls`에 정직하게 누적. |
| 모니터링 요청 지표명 `coalesced_reads`, `429_retries`, `dedup_skipped_writes`가 없음(`singleflight_merged`, `rate_limit_429`, `writes_deduplicated`만 존재). | 같은 이벤트를 기록하는 별칭 카운터 추가 + snapshot에 최상위 키(`coalesced_reads`·`429_retries`·`dedup_skipped_writes`)와 섹션 키(`reads.coalesced_reads`, `retry.rate_limit_429_retries`/`retries_429`, `writes.dedup_skipped`). 기존 필드·`schema="quota-resilience/1"` 유지. |

### 2.4 부이 1 알림 스키마 연계 (신규 `lab/alert_events.py`)

시트에 기록된 계약을 코드로 옮겼다. **전송 기능 없음**(표준 라이브러리만, 네트워크/프로세스/메일 import 0).

- `build_alert_event(code, now=..., …)` → `lab-alert-event/1` 레코드
- `validate_alert_event(event)` → 문제 목록(빈 목록 = 통과), `serialize_alert_event()` → 정규 JSON
- `AlertOutbox` → 인메모리 게이트: `submit()`(EMIT / SUPPRESSED_DUPLICATE / HELD_NIGHT / SUPPRESSED_DAILY_CAP / SUPPRESSED_P0_RESERVED), `ack()`, `schedule_retry()`(attempt·next_retry·DEAD_LETTER), `pending()`, `snapshot()` — `sent`는 항상 0

| 필드 | 내용 | 근거 |
| --- | --- | --- |
| `code` | `[A-Z0-9_-]{2,40}` — STOP/상태/오류/토큰 만료/예산·ledger 손상/동의 상태 | `PKL3-RP-008` |
| `severity`/`severity_level` | `P0|P1|P2` → `critical|warn|info` | `PKL3-RP-008` |
| `title` | `[P0] {CODE} {한 줄 요약}` ≤120자 | `VOOY1-RP-005-FIELDS` |
| `body` | 고정 6줄 순서: 발생 시각 KST · 심각도 · 영향 범위 · 지금 필요한 조치 1개 · 자동 조치 결과 · 다음 확인 시각, ≤400자(6줄 보존 위해 자유 텍스트 길이 자동 축소) | `VOOY1-RP-005-FIELDS` + `PKL3-RP-008`(400자) |
| `occurred_at`/`occurred_at_kst`/`day_kst`/`hour_bucket_kst` | ISO-8601 `+09:00` 저장, 표시만 KST | `PKL3-RP-008` |
| `dedupe_key`/`dedup` | `alert:<CODE>:<YYYYMMDDTHH>` (KST 시간 버킷), window 3600초 | `PKL3-RP-008` |
| `ack` | `required`(사용자 조치 필요 여부), `status` `UNACKED|ACKED|NOT_REQUIRED`, `acked_at`, `acked_by` | 브리프·`VOOY1-RP-PKLVOOY002` |
| `user_action_required` | 사용자 조치 필요/불필요 구분 | 브리프·`MUSE1-RP-025` |
| `state`/`state_label`/`run_mode` | 화면 상태 코드와 문구, `stop|running` | `MUSE1-RP-025`, `PKL3-RP-008` |
| `consent` | `status`(`not_applicable|not_required|required|granted|revoked|expired`), `revoked_at`, `scope` | 브리프 "동의/철회 상태 필드 지원" |
| `fields` | 6필드 원문(발생 시각·심각도·영향 범위·조치·자동 조치·다음 확인) | `VOOY1-RP-005-FIELDS` |
| `retry` | attempt·max_attempts(3)·next_retry_at | 브리프 |
| `delivery` | `channel="vooy-1"`, `status="NOT_SENT"`, `sent=false`, `live_verified=false`, 사유 "실발송 미승인·합성 이벤트(즉시 알림 미검증)" | 브리프·"실발송 금지" |

**코드 목록(카탈로그)**: `STOP_ACTIVE`, `CIRCUIT_OPEN`, `STATE_CORRUPT`, `STATE_UNWRITABLE`, `BUDGET_STATE_CORRUPT`, `BUDGET_STATE_UNWRITABLE`, `BUDGET_STATE_LOCKED`, `LEDGER_REGRESSION`(이상 P0), `DAILY_CALL_LIMIT`, `PAID_API_BLOCKED`, `RATE_LIMITED`, `TOKEN_EXPIRED`, `CONSENT_REQUIRED`, `CONSENT_REVOKED`, `TTL_EXPIRED`, `WINDOW_CHANGED`, `SENSITIVE_WINDOW`, `EGRESS_BLOCKED`, `TASK_ERROR`(P1), `CONSENT_GRANTED`(P2).
사용자 조치 필요(True): STOP_ACTIVE·CIRCUIT_OPEN·상태/예산 손상·STATE_UNWRITABLE·TOKEN_EXPIRED·CONSENT_REQUIRED·TTL_EXPIRED·WINDOW_CHANGED·SENSITIVE_WINDOW·EGRESS_BLOCKED. 불필요(False): CONSENT_REVOKED·RATE_LIMITED·DAILY_CALL_LIMIT·PAID_API_BLOCKED·TASK_ERROR·CONSENT_GRANTED.

**비밀·개인정보 위생**(`PKL3-RP-043 ALT-04/06/07/08` 보강): 입력 텍스트의 제로폭·소프트하이픈·제어문자(`Cf`/`Cc`)를 먼저 제거·정규화한 뒤 다음을 `[REDACTED]`로 마스킹한다 — 이메일 · 국내/+82 국제·한글 인접 전화번호(모바일·지역번호) · 주민등록번호(하이픈 유무·외국인 7번째 자리 5-8 포함) · 로컬 파일 경로(Windows `C:\...`·UNC `\\...` · POSIX `/Users`·`/home`·`/var`·`/etc`·`/tmp` 등 · `%ENV%`·`~`) · `Bearer` · JWT · AWS `AKIA...` · Slack `xoxb-/xoxp-/xoxa-...` · Google `ya29.` · API 키 모양 · 40자 이상 토큰 · `password=`류 · 한국어 `비밀번호=`/`비번=`/`비밀번호는 ...`. `validate_alert_event`는 같은 정규화·패턴으로 직렬화 결과(JSON 이스케이프된 Windows 경로 포함)에 잔존 시 거부한다.

**억제 게이트(`AlertOutbox`, `VOOY1-RP-PKLVOOY002` 준용)**: 같은 코드 1시간 1건(억제 건은 타이머 미갱신) · KST 하루 최대 5건(마지막 1건 P0 예약) · 야간 22:00~08:00 KST P0 전용 · ACK/재시도/DEAD_LETTER 기록 · `sent` 항상 0.

**연결**: `BudgetGuard`(손상·역행·쓰기 실패)와 `Orchestrator._stop_outcome`·회로 차단(circuit open)이 합성 이벤트를 만들어 `Orchestrator.alert_outbox`와 `state_dir/logs/orchestrator.jsonl`(`event="alert_event"`, `sent=false`)에 남긴다. `Orchestrator.alert_snapshot()`으로 조회.

## 3. 변경 파일

- 신규: `lab/stop_state.py`, `lab/alert_events.py`, `tests/test_ops_hardening_2106.py`, `docs/OPS_HARDENING_2106.md`
- 수정: `lab/budget_state.py`, `lab/orchestrator.py`, `lab/queue_server.py`, `lab/sheets_transport.py`, `worker/backup.py`, `worker/autostart.py`, `worker/local_worker.py`, `CHANGELOG.md`
- 계약 유지: `main 9839325` 미변경, `feat/pc-assist-poc` 미변경, 보호 목록(`PROTECTED_ROOT_JSON`)·미니앱 스냅샷 스키마(`orchestrator-state/1`)·`quota-resilience/1` 기존 필드 무변경.

## 4. 검증

```bash
PYTHONPATH=. python3 -m pytest -q
PYTHONPATH=. python3 -m unittest discover -s tests
PYTHONPATH=. python3 -m unittest tests.test_security -v
```

- `pytest -q`: **573 passed, 6 subtests passed** (기존 527 + 신규 46; 3회 반복 동일).
- 신규 테스트 `tests/test_ops_hardening_2106.py` 46건:
  - STOP: 손상/디렉터리/dangling symlink STOP · stat 권한 오류 fail-closed(QueueStore/autostart/Supervisor) · 읽기전용 state_dir 대체 STOP **재시작 인지**·양쪽 마커 동시 해제 · 해제 실패 시 정지 유지 · stop_dir 기록 · **custom `stop_file`(`HALT`, 상대 하위경로, 절대경로) fail-closed·CLI `--stop/--resume`·`read_status`(4건)**
  - 원장: 같은 날 낮은 스냅샷 전체 복구 거부 · `BudgetGuard` 클램프 즉시 디스크 영속 + `LEDGER_REGRESSION` 알림 · 유효 카운터 역행 클램프·영속 · 확장 증인(blocked/paid/agent) 클램프 · 삭제 카운터 클램프·알림 1회 · 증인 쓰기 실패 fail-closed · 손상 알림 · 4스레드 동시 60회 유실 0 · schema1 하위 호환
  - 시트: read 429 Retry-After 재시도·소진·batch 429·AUTH 429 fail-closed · `coalesced_reads`/`429_retries`/`dedup_skipped_writes` 별칭
  - 알림: P0 STOP 6필드·제목·dedupe 버킷·ACK·delivery NOT_SENT · 카탈로그 17코드 검증 · 동의/철회 필드 · 비밀 마스킹 · 길이 상한(6줄 보존) · 검증기 거부 · 네트워크 import 0 · outbox 중복/1시간/야간/일 5건/P0 예약/억제 미갱신/ACK/재시도/DEAD_LETTER · Orchestrator STOP·회로 차단·역행 알림 라우팅 · **마스킹 회귀: +82/한글 인접/제로폭 전화·주민등록번호(하이픈 유무·외국인)·Windows/UNC/POSIX 경로·AWS/Slack/Google/JWT·한글 비밀번호=(5건)**
- 비밀 스캔: `tests.test_security` 2/2 OK(저장소 전체 이메일·전화·토큰·키 패턴 0건).

## 5. 미검증 / 한계 (정직)

- **실제 Windows 재시작·ACL**: POSIX 임시 폴더·`chmod`·`mock.patch` 모의만 확인. Windows `%TEMP%`·NTFS ACL에서의 대체 STOP 영속·해제는 미검증.
- **실발송·즉시 알림**: 어떤 채널로도 보내지 않았다. 부이 1 앱/푸시 수신, 즉시 알림 지연은 미검증(`delivery.live_verified=false`).
- **부이 1 `GPT-LAB-1218-21-04` 초안 원문 미확보**: 시트에 게시된 `VOOY1-RP-005-FIELDS`·`VOOY1-RP-PKLVOOY002`·`PKL3-RP-008`·`MUSE1-RP-025` 기록을 기준으로 필드를 정했다. 초안에만 있는 필드명이 있으면 `lab/alert_events.py`의 어댑터 매핑만 추가하면 된다.
- **실 Google Sheets 쿼터**: 모든 시트 테스트는 인메모리 더블(`MemorySheetsBackend`·자체 더블)이며 실제 쿼터·지연 실측이 아니다.
- **Supervisor와 state_dir 대체 STOP의 교차 인식**: `Supervisor`는 자신의 `work_dir` 기준 대체 STOP을 본다. `Orchestrator(stop_dir=...)`가 읽기전용 state_dir에 대체 STOP만 쓴 경우 Supervisor까지 자동으로 멈추게 하려면 `stop_dir`에 STOP을 쓸 수 있어야 하며(가능한 경우 기록), 별도 `state_dir` 전달 인자는 두지 않았다.
- 카운터와 증인을 **둘 다** 지우면 최초 실행으로 보는 기존 한계는 그대로다(외부 절대 기준 없음).
