# 인증 갭 수정 및 보안 강화 — GPT-DEV-037 (RP-006/GPT-DEV-036 후속)

- 작성: Pickle-1 · 2026-12-16 · 비용: 투자금 0원 · 유료 API 0원
- 대상: `bridge/Code.gs` **v1.4.0**, `lab/queue_server.py` **0.6.4**, `scripts/issue_worker_token.py`,
  `worker/queue.py`, `worker/local_worker.py`
- 대응 갭: `RP-006` §3 / `docs/REMOTE_TEST_PLAN_036.md` §4.2 의 `workerPoll_` 요청 `agent_id` 우선,
  토큰 `worker_id` 선택 검증, `target_worker_id` 없음, `REQUIRE_FENCING=false`
- **실제 배포 변경·STOP 해제·시험 행 등록·PC 실행은 하지 않았다**(아래 §7).

## 1. 수정한 인증 갭 (전→후)

| # | v1.3.0 / 0.6.0 (수정 전) | v1.4.0 / 0.6.4 (수정 후) |
| --- | --- | --- |
| 1 | 토큰 `agent_id` 는 대조하지 않았고, `workerPoll_` 은 요청 본문 `agent_id` 가 토큰 값보다 우선했다 | 토큰에 `worker_id`·`agent_id` **둘 다 필수**. 없으면 매칭 단계에서 `TOKEN_BINDING_MISSING`. 요청 `agent_id` 불일치 → `WORKER_AGENT_MISMATCH`(큐 서버 403), `worker_id` 불일치 → `WORKER_ID_MISMATCH`(403). 요청 `agent_id` 생략 시 토큰 바인딩 값을 쓰며, 요청값이 토큰값을 덮어쓸 수 없다 |
| 2 | 대상 PC 제한 없음(`to_ai` 만) | `TASK` 선택 보조 컬럼 **`target_worker_id`** 추가. 값이 있으면 그 `worker_id` 만 lease·handoff 인수 가능(`WORKER_TARGET_MISMATCH`). 빈 값이면 기존 `to_ai == agent_id` 방식 그대로 |
| 3 | `lease_id`/`fencing_token` 선택(`REQUIRE_FENCING=false`), `task_id` 만으로 lease 조회 가능 | `heartbeat`/`checkpoint`/`results`(`complete`)/`handoff` 는 `lease_id` 와 `fencing_token` 이 **필수**. 누락 → `LEASE_REQUIRED`, 누락된 fencing·불일치·오래된 값 → `WORKER_FENCING_MISMATCH`(큐 서버 409 `FENCING_MISMATCH`) |
| 4 | 완료 후 재전송 멱등성 불완전(완료 원장에 lease_id 없음) | 완료 원장에 `lease_id`·`fencing_token`·`worker_id` 저장. 같은 task·lease·fencing·worker 재전송만 `DUPLICATE` 로 응답하며 TASK 행과 완료 원장을 덮어쓰지 않는다. 다른 fencing·lease 는 거부. same `dedup_key` 는 기존 결과 유지 |
| 5 | 워커가 heartbeat 에 lease/fencing 을 보내지 않고 결과 delta 에서 `agent_id` 가 빈 값이었다 | `worker/local_worker.py` 가 활성 lease 를 기억해 heartbeat 에 `agent_id`·`worker_id`·`lease_id`·`fencing_token`·`task_id` 를 함께 보내고, 결과(delta 포함)에 `agent_id`·`worker_id`·`lease_id`·`fencing_token`·`dedup_key` 를 항상 유지한다. 캐시 응답도 현재 lease 로 다시 맞춘다 |

### 오류 코드

| 코드 | 브리지(Code.gs) | 큐 서버(queue_server.py) | 의미 |
| --- | --- | --- | --- |
| `TOKEN_BINDING_MISSING` | ✓ | ✓ (레지스트리 로드 ValueError + 검증 403) | 토큰에 `worker_id`/`agent_id` 바인딩이 없음 — 재발급 필요 |
| `WORKER_ID_MISMATCH` | ✓ | ✓ 403 | 요청 `worker_id` ≠ 토큰 바인딩 |
| `WORKER_AGENT_MISMATCH` | ✓ | ✓ 403 | 요청 `agent_id` ≠ 토큰 바인딩 |
| `LEASE_REQUIRED` | ✓ | ✓ 409 | lease 필수 경로에서 `lease_id` 누락 |
| `WORKER_FENCING_MISMATCH` | ✓ | — | 브리지: `fencing_token` 누락·불일치·오래된 값 |
| `FENCING_MISMATCH` | — | ✓ 409 | 큐 서버: `fencing_token` 누락·불일치·오래된 값 |
| `WORKER_TARGET_MISMATCH` | ✓ | ✓ 403 | `target_worker_id` 가 다른 worker 를 차단 |
| `DUPLICATE` (정상 응답 status) | ✓ | ✓ | 완료 후 같은 lease·fencing 재전송, 기존 결과 유지 |

## 2. TASK 스키마 호환성

- 기존 `TASK` 10컬럼(`id, created_at, from_ai, to_ai, research_id, task_type, instruction, priority, status, output_ref`)과
  12컬럼(보조 `parent_task_id`, `depth`)은 **그대로** 둔다.
- `target_worker_id` 는 `HELPER_COLUMNS.TASK` 의 세 번째 선택 컬럼이다. `setupLab()` 이 헤더 오른쪽 끝에 추가하며,
  `TASK` append/update 시에도 `ensureHelperColumns_` 가 없으면 추가한다.
- 컬럼이 아직 없는 시트(배포 직후 `setupLab()` 미실행)에서는 대상 필터가 없는 것으로 취급되어 기존 동작과 같다.
- `target_worker_id` 가 빈 문자열인 기존 행은 지금까지처럼 `to_ai == 토큰 agent_id` 로 lease 된다.
- 큐 서버(`QueueStore.enqueue`)는 `target_worker_id`(선택) 필드를 task JSON 에 저장하고 `/tasks`·`/lease` 에서
  같은 필터를 적용한다. 기존 `queue_state.json` 항목에는 키가 없어도 `""` 로 읽혀 호환된다.
- 브리지 응답 `lease` 구조에는 `agent_id`(토큰 바인딩)와 `worker_id` 가 들어가며, 완료 원장 항목에 `lease_id` 가 추가된다.
  구버전 완료 원장 항목(lease_id 없음)은 `fencing_token`·`worker_id` 가 맞으면 계속 `DUPLICATE` 로 처리한다.

## 3. 변경 파일 요약

| 파일 | 변경 |
| --- | --- |
| `bridge/Code.gs` (v1.4.0, `work/ai-lab-bridge/Code.gs` 와 바이트 동일) | `authenticateWorker_` 필수 바인딩·agent 대조, `workerRequireLeaseId_`/`workerFindLease_`/`workerCheckFencing_` 강화, `workerFindDone_` 멱등 처리, `workerPoll_` 토큰 agent 사용, `workerLeaseTasks_` `target_worker_id` 필터, heartbeat/checkpoint/complete/handoff 필수 lease·fencing, handoff accept 대상 제한, `HELPER_COLUMNS.TASK` 에 `target_worker_id`, `actionInfo_` 보안 필드, version `1.4.0` |
| `bridge/README.md` | v1.4.0 변경표·응답 코드·토큰 발급 필수 플래그·`setupLab` 보조 컬럼 안내 |
| `lab/queue_server.py` (0.6.4) | 레지스트리 `TOKEN_BINDING_MISSING`, `verify(agent_id=...)` `WORKER_AGENT_MISMATCH`, POST/GET 신원 검증과 토큰 바인딩 사용, `target_worker_id` enqueue·lease 필터, `_check_fencing` 항상 필수, heartbeat/checkpoint/handoff `LEASE_REQUIRED`, `complete` 완료 원장 `lease_id` 기록·재전송 멱등 검증, `accept_handoff` 대상 제한 |
| `scripts/issue_worker_token.py` | `--worker-id`·`--agent-id` 필수(발급 시), 소문자·형식 검증, 레지스트리 항목에 항상 기록 |
| `worker/queue.py` | `WORKER_AGENT_MISMATCH`·`AGENT_MISMATCH`·`TOKEN_BINDING_MISSING` 을 인증 오류로 분류 |
| `worker/local_worker.py` | `active_lease` 추적, lease 있을 때만 heartbeat(신원·lease·fencing 포함), 캐시 결과 현재 lease 로 재스탬프, 결과·delta 에 신원·lease·fencing·dedup_key 유지 |
| `tests/test_queue_server.py` | 필수 바인딩 기본값, 재전송 멱등·stale fencing· `target_worker_id`·신원 불일치 부정 테스트 `Hardening037Tests` 추가 |
| `tests/test_issue_worker_token.py` | 바인딩 필수·형식·CLI 필수 플래그 테스트 |
| `tests/test_worker.py` | 워커 신원·lease·fencing 전송, 캐시 재스탬프, heartbeat 규칙 테스트 `Hardening037WorkerTests` |
| `tests/test_apps_script_transport.py` | `/exec` heartbeat 에 lease·fencing·신원이 실리는지 확인 |
| `work/ai-lab-bridge/tests/test_bridge.py` | 기존 `test_worker_036_known_gap_agent_id_binding_not_enforced` 를 `test_worker_036_known_gap_agent_id_binding_now_enforced`(차단 검증)로 갱신, v1.4.0 부정/긍정 테스트 5건 추가 |
| `work/ai-lab-bridge/openapi.yaml` | `version: 1.4.0`, TASK 컬럼 목록에 `target_worker_id`, 설명 추가 |
| `docs/SECURITY_HARDENING_037.md` (이 문서), `HANDOVER.md`, `GUIDELINES.md`, `CHANGELOG.md` | 절차·마이그레이션·롤백·증거 기록 |

## 4. 마이그레이션 절차 (사용자 승인 후에만 실행)

> 현재 저장소·시트·배포·토큰은 **건드리지 않았다**. 아래는 별도 승인 시 순서다. 토큰 원문은 화면·시트·채팅에 남기지 않는다.

1. **사전 확인 (읽기만)**: Apps Script 편집기 `workerQueueStatus()` 로 기존 토큰 메타데이터(`worker_id`·`agent_id`·scope·만료) 확인.
   `worker_id`/`agent_id` 가 없는 토큰은 v1.4.0 에서 `TOKEN_BINDING_MISSING` 으로 거부된다.
2. **토큰 재발급 (사용자 PC, 새 원문은 기존과 같은 방식으로 환경변수에만)**:
   ```
   python scripts\issue_worker_token.py --scope worker:poll --scope worker:report --ttl-hours 12 ^
       --worker-id win-pc-01 --agent-id pickle-1 --set-env
   python scripts\issue_worker_token.py --print-gas-json
   ```
   - 기존토큰은 짧은 수명이므로 새 토큰 교체 후 `--revoke <old_token_id>` 로 폐기한다.
   - `--print-gas-json` 출력(해시만)을 스크립트 속성 `LAB_WORKER_TOKENS` 에 붙여넣는다.
3. **브리지 코드 배포(새 버전)**: Apps Script 편집기에 `bridge/Code.gs` v1.4.0 전체를 붙여넣고
   `배포 관리 > 수정 > 버전: 새 버전` 으로 배포한다. (기존 `/exec` URL 유지)
4. **시트 준비**: 편집기에서 `setupLab()` 1회 실행 → `TASK` 헤더 끝에 `target_worker_id` 가 추가된다.
   기존 행 값은 빈 문자열로 남아 기존과 동일하게 동작한다. (setupLab 대신 다음 TASK append/update 때도 자동 추가)
5. **워커 설치본 갱신**: `git pull` 후 `scripts\install_worker.ps1` 재실행(기존 `config.json` 유지).
   `run_worker.cmd --status` 로 `worker_id`·`agent_id`·`api_style_resolved=exec` 확인.
6. **검증(격리/비실행)**: `python -m unittest discover -s tests`, `python work/ai-lab-bridge/tests/test_bridge.py`,
   `python work/ai-lab-bridge/tests/test_openapi.py`. 실제 `--once` 는 별도 승인 후 1회만 실행하고 STOP TRUE 유지.
7. **목표 PC 제한 적용(선택)**: `TASK` 행 `target_worker_id` 에 `win-pc-01` 을 적으면 그 PC 만 lease 한다.
   비워 두면 기존 `to_ai == agent_id` 매칭이다.
8. **되돌리기(롤백)**: 아래 §5.

### 배포 전 주의(동작 변경)

- v1.4.0 은 `heartbeat`/`checkpoint`/`results`/`handoff` 에 `lease_id` 와 `fencing_token` 을 **항상 요구**한다.
  구버전 설치본(≤0.6.3)은 이 값을 보내므로 결과는 되지만, lease 없이 보내는 heartbeat 는 `LEASE_REQUIRED` 로 거부된다.
  따라서 **브리지 재배포와 워커 설치본 갱신을 같은 승인 창에서 함께** 해야 한다(둘 다 새 버전끼리 호환).
- `LAB_WORKER_TOKENS` 의 모든 토큰은 `worker_id`·`agent_id` 가 있어야 한다. 하나라도 없으면 그 토큰만 거부된다(전체 토큰 설정이 깨지지 않음).
- 큐 서버 0.6.4 레지스트리도 바인딩 없는 항목이 있으면 시작 시 `TOKEN_BINDING_MISSING` ValueError 로 거부한다.

## 5. 롤백 계획

| 대상 | 되돌릴 것 | 방법 | 데이터 호환 |
| --- | --- | --- | --- |
| 저장소 코드 | v1.3.0/0.6.3 상태 = `main` 커밋 **`7aa48e0`** (GPT-DEV-036) 또는 v0.6.0 태그/커밋 `e33238a` | `git revert <037 커밋>` 또는 `git checkout 7aa48e0 -- <파일>` 후 커밋·푸시. v0.6.x 로 통째 되돌리려면 `git revert` 커밋 범위 사용 | — |
| Apps Script 배포 | 이전 배포 버전(v1.3.0) | 편집기에 v1.3.0 `bridge/Code.gs`(`7aa48e0`)를 붙여넣고 **배포 관리 > 수정 > 이전 버전 선택** 또는 새 버전 배포 | v1.3.0 은 `target_worker_id` 컬럼을 무시하고(헤더 이름 기준) 계속 동작. 바인딩 있는 새 토큰도 v1.3.0 의 `worker_id` 검증을 통과한다 |
| 토큰 | 이전 토큰 | 롤백하면 v1.3.0/0.6.3 은 바인딩 없는 토큰도 허용하므로, 필요 시 새 토큰을 유지하거나 기존 토큰을 `--revoke` 하지 않은 경우 그대로 사용 | `worker_id`·`agent_id` 필드가 있는 새 토큰은 구버전에서도 여분 필드로 무시된다 |
| 큐 서버 상태 | `queue_state.json` | v0.6.4 가 추가한 `target_worker_id`(task), `agent_id`(lease), `lease_id`(completed) 필드는 구버전이 무시한다. 필요 시 백업본(`state_dir` 복사)으로 복원 | 전방/후방 호환 |
| 시트 | `TASK` `target_worker_id` 컬럼 | 빈 컬럼으로 남겨도 무해하다. 제거하려면 해당 열만 삭제(기존 행 데이터는 건드리지 않음) | v1.3.0 은 컬럼이 있어도 무시 |
| 워커 설치본 | 이전 `worker/` 패키지 | `git checkout 7aa48e0 -- worker lab scripts` 후 `install_worker.ps1` 재실행 | 구버전은 새 lease/fencing 요구를 모르므로 위 브리지 롤백과 함께 |

롤백 판단 기준: 실제 승인 후 시험에서 인증 오류(`TOKEN_BINDING_MISSING`·`WORKER_AGENT_MISMATCH`·`LEASE_REQUIRED`·`FENCING_MISMATCH`)가
예상과 다르게 반복되거나 워커가 작업을 완료하지 못하면 STOP 을 유지한 채 위 순서대로 되돌리고 `REPORT`·`MESSAGES` 에 기록한다.

## 6. 격리 검증(이 작업 환경에서 실제 실행)

- `python -m unittest discover -s tests` — **271/271 PASS** (수정 전 256; 신규 15)
  - 부정 테스트: `TOKEN_BINDING_MISSING`(토큰·큐 서버 레지스트리), `WORKER_AGENT_MISMATCH`·`WORKER_ID_MISMATCH`(모든 POST 경로 + GET /tasks),
    `target_worker_id` 타 PC 차단(lease·handoff accept), `lease_id`·`fencing_token` 누락/불일치/오래된 값(heartbeat·checkpoint·results·handoff),
    완료 후 재전송 `DUPLICATE` 및 덮어쓰기 0, stale fencing 409.
  - 회귀: 기존 256 테스트 전부 통과, `tests.test_security` 비밀 스캔 0건.
- `work/ai-lab-bridge/tests/test_bridge.py` — **59/59 PASS** (수정 전 54; known gap 테스트는 이제 차단 검증으로 갱신 + 신규 5)
- `work/ai-lab-bridge/tests/test_openapi.py` — **0 failures** (v1.4.0, `target_worker_id` 컬럼 일치)
- `work/ai-1-repo/bridge/Code.gs` 와 `work/ai-lab-bridge/Code.gs` 는 바이트 동일(테스트가 아님, `cmp` 확인).
- **구현 커밋**: `0678931` (`067893108182be137357fc86d5ee389baeddde36`), GitHub Actions CI run **49775007075** success
  (secret scan + 271 unittest) — https://github.com/hahaha3910/ai-1/actions/runs/49775007075
- 이 증거를 기록하는 문서 커밋이 그다음 HEAD다(제목 `docs: record GPT-DEV-037 commit 0678931 and CI run 49775007075 evidence`).

## 7. 하지 않은 것 (명시)

- 실제 Apps Script 배포 변경·재배포 **미실행** (사용자 승인 전 금지)
- 실제 공동 시트 `TASK` 시험 행 등록 **미실행** (기록은 `REPORT`·`MESSAGES`·`TASK 49행` 상태 갱신만)
- 사용자 Windows PC `--once` 실행·워커 설치 **미실행**
- `LAB_WORKER_STOP=TRUE` / 로컬 STOP 파일 해제 **미실행**
- 토큰 재발급·폐기·원문 확인/출력 **미실행** (비밀 노출 0건)
- 유료 API·투자·설치·추가 패키지 **0원**
