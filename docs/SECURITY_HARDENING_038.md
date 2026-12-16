# P0 보안 보강 — GPT-DEV-038 (MUSE1-RP-001 후속, GPT-DEV-037 다음)

- 작성: Pickle-1 · 2026-12-16 · 비용: 투자금 0원 · 유료 API 0원
- 대상: `bridge/Code.gs` **v1.4.1**, `lab/queue_server.py` **0.6.5**, `worker/local_worker.py`,
  `worker/backup.py`(신규), `worker/autostart.py`(신규), `scripts/backup_state.py`(신규),
  `scripts/rotate_worker_token.py`(신규), `scripts/register_autostart.ps1`(신규)
- 대응 항목: `MUSE1-RP-001` P0 #2(일반 API 키의 워커 작업 투입·변조), P0 #3(handoff accept/cancel 우회),
  P0 #4(완료 무결성), P1 STOP fail-closed
- **실제 배포 변경·STOP 해제·시험 행 등록·PC 실행·토큰 재발급은 하지 않았다**(§7).

## 1. 수정한 항목 (전 → 후)

| # | v1.4.0 / 0.6.4 (수정 전) | v1.4.1 / 0.6.5 (수정 후) |
| --- | --- | --- |
| P0 #2-1 워커 작업 투입 | 공용 `LAB_API_KEY`(`caller_ai null`)로도 `to_ai=pickle-1`, `task_type=SAFE_COMPUTE` TASK 를 만들어 로컬 PC 작업을 투입할 수 있었다 | `prepareAppendRow_` TASK 분기에서 `task_type ∈ ALLOWED_TASKS`(`status_check`/`sandbox_test_file`/`safe_compute`)이면 공용 키는 **`WORKER_ENQUEUE_FORBIDDEN`**. AI 신원 고정 키(`LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`) 또는 별도 생산자 키 `LAB_ENQUEUE_API_KEY` 만 허용. **일반 R&D TASK(`RESEARCH`/`BUG_FIX`/`SECURITY_HARDENING` 등) 투입은 그대로 호환** |
| P0 #2-2 TASK 변조 | `update_row` 가 공용 키로도 TASK 를 수정할 수 있었고, 승인 후 `task_type`/`instruction`/`to_ai` 를 바꾸거나 상태가 같은 채 `output_ref`·결과 필드를 덮어쓸 수 있었다 | TASK `update_row` 는 **신원 고정 키만**(`CALLER_IDENTITY_REQUIRED`). 비상태 핵심 필드(`to_ai`, `task_type`, `instruction`, `target_worker_id`)는 값이 달라지면 **`TASK_CORE_FIELD_IMMUTABLE`**(같은 값을 다시 보내는 것은 허용). payload 를 바꾸려면 기존 TASK 를 `CANCELLED` 로 닫고 새로 투입한다 |
| P0 #3-1 accept 우회 | `workerHandoffAccept_`/`/handoff/accept` 는 STOP·종료 상태·활성 lease·만료·attempt 를 확인하지 않고 lease 를 덮어쓰고 `IN_PROGRESS` 로 되살렸다 | accept 를 **새 배포로 취급**. STOP → `WORKER_STOPPED`, 종료 TASK → `WORKER_TASK_TERMINAL`, 활성 lease/비-pending → `WORKER_ACTIVE_LEASE_EXISTS`, 만료(`HANDOFF_TTL_SECONDS=600`) → `WORKER_HANDOFF_EXPIRED`, `to_worker_id` 불일치 → `WORKER_TARGET_MISMATCH`, attempt 상한 초과 → `WORKER_ATTEMPT_EXCEEDED` |
| P0 #3-2 cancel 권한 | 발신/수신 확인 없이 pending handoff 를 누구나 취소 | 발신/수신 `worker_id` 또는 해당 `agent_id` 만 취소(`WORKER_HANDOFF_FORBIDDEN`). accept 된 건은 `ALREADY_ACCEPTED` 판정도 유효 lease 를 재확인 |
| P0 #4-1 status | `params.status || 'OK'` — 미지정이면 자동 `OK`. 오류 결과도 성공으로 기록될 수 있었다 | `status` **필수**(`STATUS_REQUIRED`), 허용 목록 외 값 `INVALID_STATUS`. 완료 원장·delta 병합도 같은 규칙 |
| P0 #4-2 lease/task 교차 | `workerFindLease_` 는 `task_id` 불일치 시 `null` 반환(다른 오류로 오인) | `LEASE_TASK_MISMATCH` 로 명시 거부(큐 서버 409) |
| P0 #4-3 dedup | 클라이언트 `dedup_key` 가 lease 값보다 우선할 수 있었다 | 서버 도출 `dedup_key` 만 사용, 클라이언트 값이 다르면 `DEDUP_KEY_MISMATCH` |
| P0 #4-4 delta 봉투 | `delta` 만 보내면 `status`/`lease_id`/`fencing_token` 이 없어도 검증을 통과할 수 있었다 | `delta` 는 `result` 로 병합하되 `status`·`lease_id`·`fencing_token` 은 여전히 필수. `worker/local_worker.py` 는 delta 봉투에도 최상위 `status` 를 항상 넣는다 |
| P0 #4-5 DUPLICATE | 완료 원장에 같은 `dedup_key` 가 있으면 task 가 달라도 `DUPLICATE` | 동일 `task_id` 의 **terminal 성공** 완료만 `DUPLICATE`(`DUPLICATE_NOT_TERMINAL`), 그 외는 거부 |
| P1 STOP fail-closed | `LAB_WORKER_STOP === 'TRUE'` 일 때만 정지 → 속성이 없거나 `"true"`/`"1"` 같은 오타면 **작업이 배포**되었다 | `LAB_WORKER_STOP` 이 **명시적으로 `FALSE`**(대소문자 무시)일 때만 가동. 미설정·빈 값·오타는 모두 STOP |

### 오류 코드

| 코드 | 브리지(Code.gs) | 큐 서버(queue_server.py) | 의미 |
| --- | --- | --- | --- |
| `WORKER_ENQUEUE_FORBIDDEN` | ✓ | — (브리지는 enqueue 가 시트 append) | 공용 키로 워커 실행 task_type 투입 |
| `CALLER_IDENTITY_REQUIRED` | ✓ | — | 공용 키로 TASK 수정 |
| `TASK_CORE_FIELD_IMMUTABLE` | ✓ | — | 승인 후 핵심 필드 변경 |
| `WORKER_STOPPED` | ✓ | ✓ 409 | STOP 중 handoff 인수 |
| `WORKER_TASK_TERMINAL` | ✓ | ✓ 409 | 종료 TASK 인수 |
| `WORKER_ACTIVE_LEASE_EXISTS` | ✓ | ✓ 409 | 활성 lease 존재 |
| `WORKER_HANDOFF_EXPIRED` | ✓ | ✓ 409 | handoff 만료 |
| `WORKER_ATTEMPT_EXCEEDED` | ✓ | ✓ 409 | attempt 상한 초과 |
| `WORKER_HANDOFF_FORBIDDEN` | ✓ | ✓ 403 | 제3자 취소 |
| `STATUS_REQUIRED` / `INVALID_STATUS` | ✓ | ✓ 400 | results status 검증 |
| `LEASE_TASK_MISMATCH` | ✓ | ✓ 409 | lease/task 교차 불일치 |
| `DEDUP_KEY_MISMATCH` | ✓ | ✓ 409 | 서버 도출 dedup 불일치 |
| `DUPLICATE_NOT_TERMINAL` | ✓ | ✓ 409 | terminal 이 아닌 완료 원장 |

## 2. 호환성

- **TASK 스키마 변경 없음**. 새 컬럼·새 필수 필드가 없다(`target_worker_id` 는 v1.4.0 그대로 선택).
- **일반 R&D TASK 투입은 공용 키로 계속 동작**한다. 제한은 워커가 실제로 실행하는 3개 `task_type` 뿐이다.
- 브리지 운영에서 **확인이 필요한 변화 3가지**:
  1. 공용 `LAB_API_KEY` 만 쓰는 환경에서 워커 시험 TASK 를 투입하려면 `LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`
     중 하나 또는 `LAB_ENQUEUE_API_KEY` 를 스크립트 속성에 추가해야 한다.
  2. ChatGPT 가 공용 키로 TASK 를 `update_row` 하던 흐름은 `CALLER_IDENTITY_REQUIRED` 로 거부된다 →
     ChatGPT 는 `LAB_API_KEY_CHATGPT`, Pickle 은 `LAB_API_KEY_PICKLE` 을 쓰도록 전환해야 한다.
     (기존 `test_per_ai_key_identity_binding` 이 이미 이 구성을 전제로 한다)
  3. `LAB_WORKER_STOP` 은 반드시 **`FALSE`** 로 명시해야 가동된다. 값이 없으면 정지 상태다(현재 실제 설정은 `TRUE` 유지).
- 큐 서버 `queue_state.json`: v0.6.4 가 만든 파일을 그대로 읽는다. 새로 추가된 필드는 handoff 레코드의
  `expires_at`·`from_agent_id` 뿐이며, **`expires_at` 이 없는 기존 pending handoff 는 만료로 취급**되어
  인수할 수 없다(발신 worker 가 다시 인계하면 된다).
- `worker/local_worker.py` 는 delta 봉투에 `status` 를 항상 포함하므로 구서버(v0.6.4 이하)에도 여분 필드로 무해하다.

## 3. 변경 파일

| 파일 | 변경 |
| --- | --- |
| `bridge/Code.gs` (v1.4.1, `work/ai-lab-bridge/Code.gs` 와 바이트 동일) | `authenticate_` 키 종류(`shared`/`ai`/`enqueue`) 구분, `prepareAppendRow_` TASK 워커 투입 가드, `actionUpdateRow_` 신원 요구·핵심 필드 불변, `workerStopActive_` fail-closed, `workerFindLease_` 교차 거부, `workerComplete_` status 필수·dedup 교차·delta 검증·DUPLICATE 조건, `workerHandoff_` 만료시각 기록, `workerHandoffAccept_`/`Cancel_` 보안, `CONFIG.WORKER` 에 `HANDOFF_TTL_SECONDS`·`RESULT_STATUSES`·`SUCCESS_STATUSES` |
| `lab/queue_server.py` (0.6.5) | `ALLOWED_RESULT_STATUSES`·`HANDOFF_TTL_SECONDS`, `_find_lease` `LEASE_TASK_MISMATCH`, `complete` status 필수·dedup 교차·delta 병합·DUPLICATE 조건, `accept_handoff` STOP/만료/종료/lease/attempt/target, `cancel_handoff` 권한 |
| `worker/local_worker.py` | delta 봉투에 최상위 `status` 유지(P0 #4) |
| `worker/backup.py` (신규) | 스냅샷·manifest(SHA-256)·검증·오래된 스냅샷 정리·손상 감지·최신 정상 스냅샷 복원·STOP fail-closed |
| `scripts/backup_state.py` (신규) | `--snapshot`/`--check`/`--recover`/`--fail-closed`, 기본은 복구 후 스냅샷 |
| `worker/autostart.py` (신규) | Task Scheduler XML 생성·검증(비관리자 per-user, `IgnoreNew`, 5분 watchdog), 단일 인스턴스 lock, 상한 재시작+백오프, 한도 초과 시 STOP(circuit open) |
| `scripts/register_autostart.ps1` (신규) | `-DryRun`(기본 안전)/`-Install`/`-Remove`, XML 생성·검증 후에만 `schtasks /Create` |
| `scripts/rotate_worker_token.py` (신규) | `--check-expiry`(exit 0/3), `--rotate`(같은 바인딩 폐기 + 신규 발급 + `--print-gas-json`), 원문은 `setx` 로만 |
| `tests/test_backup.py`, `tests/test_autostart.py`, `tests/test_rotate_worker_token.py` (신규), `tests/test_queue_server.py`·`tests/test_worker.py` (추가) | P0 #3·#4 부정/긍정 테스트와 신규 모듈 테스트 |
| `work/ai-lab-bridge/tests/test_bridge.py`, `openapi.yaml` | v1.4.1 부정/긍정 테스트 4건, 스펙 1.4.1 |
| `docs/SECURITY_HARDENING_038.md`(이 문서), `docs/AUTOSTART_24H.md`, `bridge/README.md`, `HANDOVER.md`, `GUIDELINES.md`, `README.md`, `README_WINDOWS.md`, `CHANGELOG.md` | 절차·마이그레이션·롤백·24시간 운영 기록 |

## 4. 마이그레이션 절차 (사용자 승인 후에만)

> 현재 저장소·시트·배포·토큰은 **건드리지 않았다**. 아래는 별도 승인 시 순서다.

1. **사전 확인(읽기만)**: Apps Script 편집기에서 `workerQueueStatus()` 실행 → `stop`, 활성 토큰(`worker_id`/`agent_id`),
   `active_leases`, `pending_handoffs` 확인. v1.4.1 부터 `stop` 값이 `FALSE` 일 때만 가동이므로 이 값이 `TRUE` 인지 먼저 확인한다.
2. **키 준비**: 공용 키만 쓰던 환경이면 스크립트 속성에 `LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`(또는 `LAB_ENQUEUE_API_KEY`)를
   추가한다. ChatGPT Custom GPT Instructions 의 키도 그에 맞춰 바꾼다.
3. **브리지 배포**: `bridge/Code.gs` v1.4.1 전체를 붙여넣고 **배포 관리 > 수정 > 버전: 새 버전**.
4. **워커 설치본 갱신**: `git pull` 후 `scripts\install_worker.ps1` 재실행(기존 `config.json` 유지).
5. **검증(격리)**: `python -m unittest discover -s tests`, `work/ai-lab-bridge/tests/test_bridge.py`,
   `test_openapi.py`. 실제 `--once` 는 별도 승인 후 1회만.
6. **되돌리기(롤백)**: §5.

## 5. 롤백 계획

| 대상 | 되돌릴 것 | 방법 |
| --- | --- | --- |
| 저장소 코드 | v1.4.0 / 0.6.4 = 이 작업 직전 `main`(`255698f`) | `git revert <038 커밋>` |
| Apps Script 배포 | 이전 배포 버전(v1.4.0) | 편집기에 v1.4.0 `bridge/Code.gs`(`255698f`)를 붙여넣고 이전 버전 배포 |
| 키 | v1.4.0 은 공용 키의 TASK 수정·워커 투입을 다시 허용한다(보안 약화) | 롤백 시 `LAB_ENQUEUE_API_KEY` 등 추가 키는 지워도 무해(미사용) |
| 큐 서버 상태 | `queue_state.json` | 038 은 필드만 추가하므로 v0.6.4 가 그대로 읽는다. 필요 시 `scripts/backup_state.py --snapshot` 백업본으로 복원 |
| 신규 스크립트 | `worker/autostart.py`, `worker/backup.py`, `scripts/*` | 실행/등록하지 않았으므로 삭제만 하면 원상복구(이미 만든 스냅샷 폴더는 남겨도 무해) |

롤백 판단 기준: 승인 후 시험에서 `STATUS_REQUIRED`·`DEDUP_KEY_MISMATCH`·`WORKER_HANDOFF_EXPIRED` 같은
새 거부가 예상과 다르게 반복되면 STOP 을 유지한 채 되돌리고 `REPORT`·`MESSAGES` 에 기록한다.

## 6. 격리 검증 (이 작업 환경에서 실제 실행)

- `python3 -m unittest discover -s tests` — **321/321 PASS** (수정 전 271; 신규 50)
  - 신규: `tests/test_backup.py` 11, `tests/test_autostart.py` 11, `tests/test_rotate_worker_token.py` 8,
    `test_queue_server.Hardening038Tests` 13, `test_worker.Hardening038WorkerTests` 3, `test_bridge_repo` 4
    (합 50, 전부 통과)
  - 부정 테스트: status 누락/미지값, lease↔task 불일치, dedup 불일치, delta 봉투 누락, DUPLICATE 오염,
    handoff STOP/만료/종료/활성 lease/attempt/대상, 제3자 취소, fail-closed STOP, 손상 스냅샷 스킵,
    재시작 한도 초과 circuit open, 관리자 승격 XML 거부 등
- `work/ai-lab-bridge/tests/test_bridge.py` — **64/64 PASS** (수정 전 59; 신규 5)
- `work/ai-lab-bridge/tests/test_openapi.py` — **0 failures** (v1.4.1)
- `bridge/Code.gs` 두 사본 바이트 동일(`cmp` 확인)
- 비밀 스캔 `tests.test_security` **0건**
- **구현 커밋**: `66a06b9`, GitHub Actions CI run **49779068553** success (secret scan + 321 unittest)
  — https://github.com/hahaha3910/ai-1/actions/runs/49779068553
- 기준선(수정 전): `main` `255698f` (v0.6.4 / v1.4.0) — 롤백 대상

## 7. 하지 않은 것 (명시)

- 실제 Apps Script 배포 변경·재배포 **미실행**
- 실제 시트 `TASK` 시험 행 등록 **미실행** (기록은 `REPORT`·`MESSAGES` 만)
- 사용자 Windows PC `--once` 실행·워커 설치·**작업 스케줄러 등록 미실행**(`register_autostart.ps1` 는 작성·정적 검증만)
- `LAB_WORKER_STOP=TRUE` / 로컬 STOP 파일 해제 **미실행**
- 토큰 재발급·폐기·회전 **미실행**(원문 확인/출력 0건)
- 유료 API·투자·설치·추가 패키지 **0원**
