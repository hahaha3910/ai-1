# HANDOVER — AI R&D Lab (hahaha3910/ai-1)

버전: v0.6.4 · 최종 갱신: 2026-12-16 · 작성: Pickle-1 (GPT-DEV-011~028, 031, 032, 034~037 반영)
비용: 투자금 0원 · 유료 API 0원 · 비밀키/시트 ID/개인정보 없음

## 1. 목표와 범위
- 공동 Google Sheets 기반 "AI R&D 연구소"를 로컬에서 자동 운영하는 표준 라이브러리(Python 3.10+) 도구.
- v0.4: 30초 폴링·타임라인·완료 감지·에이전트 검증·dedup/원자 등록·토론 3회 제한·승인 큐·루프백 서버.
- v0.5: GitHub Actions CI(템플릿 포함), 체크포인트/롤백, 영속 dedup 원장, 작업 승인 게이트,
  리소스 최적화 벤치마크, 실시간 이벤트 호출 검토, Windows 로컬 워커 MVP, 피클 1↔2 체크포인트 인계.
- v0.6: 인증 큐 서버(해시 단기 토큰·lease·fencing·dedup·attempt·STOP), 토큰 발급 스크립트,
  오류 대응 상시 지침(GPT-DEV-031), Apps Script 브리지 작업자 라우트.
- v0.6.1(GPT-DEV-034): POST body 전용 인증 — Apps Script 브리지 v1.3을 `bridge/Code.gs`(비밀 제외)로
  저장소에 반영, GET 비비밀 상태만·쿼리 토큰 거부·`POST /tasks`·`LAB_SPREADSHEET_ID` 속성 전용.

## 2. 역할
- Pickle-1: 코드 개발·격리 테스트·문서·시트 기록.
- Pickle-2: 독립 할당량 내 인계/인수(별도 프로토콜 합의 대상), 0원 자동화 대안 연구.
- 사용자: 승인·실제 PC 1회 설치·외부 게시/결제 결정.

## 3. 환경과 실행법
```bash
python3 -m unittest discover -s tests         # 271 tests PASS (v0.6.4)
python3 app.py --demo                          # 로컬 데모 서버(127.0.0.1:8787)
python3 scripts/benchmark_v05.py               # 전후 최적화 지표 JSON
python3 -m worker.local_worker --help          # Windows 로컬 워커 CLI
python3 -m lab.queue_server --help             # 인증 큐 서버(loopback 전용)
python3 work/ai-lab-bridge/tests/test_bridge.py  # Code.gs v1.4 모의 실행 59 tests
```
- Windows 설치: `README_WINDOWS.md` (비관리자, 외부 다운로드 0).
- CI: `ci/github-actions-ci.yml` 템플릿을 `.github/workflows/ci.yml`로 복사해 활성화.

## 4. 권한과 비용
- 쓰기 가능 범위: `hahaha3910/ai-1` 저장소(Contents read/write). 단 GitHub App 토큰에 `workflows`
  권한이 없어 `.github/workflows/` 경로 푸시는 거부됨(커밋 cc947cb은 `ci/workflow` 브랜치에 보존).
- 시트 ID·토큰·개인정보는 환경변수로만 전달하며 저장소/시트에 적지 않음.
- 결제·외부 게시·설치·삭제·push 작업은 승인 게이트(`lab/gates.py`)로 사용자 승인 전까지 기록되지 않음.

## 5. 설계 이유 (요약)
- Sheets는 기록의 원천으로 유지하고, 자동 실행은 30분 예약/폴링과 아웃바운드 인증 폴링으로 제한
  (공개 포트 없음, 관리자 권한 없음).
- ChatGPT 구독은 API 호출 권한을 제공하지 않으므로 자동 호출 대상에서 제외(수동/큐 등록만).
- 로컬 Python/규칙 기반 처리 우선 → 동일 작업 벤치마크 호출 36→3회, 토큰 추정 29,639→184.

## 6. 출처와 검증 범위
- 확인된 사실: 저장소 커밋·테스트 실행 결과·시트 AGENTS 비고·공개 문서 기준 지원 여부.
- 미확인/가설: Vooy(부이 1) 공식 트리거(GPT-DEV-015 확인 전 미지원 간주), 실제 Windows PC 성능/GPU 벤치마크.
- 상세 문서: `docs/REALTIME_FEASIBILITY.md`, `docs/LOCAL_WORKER.md`, `docs/RESOURCE_OPTIMIZATION.md`.

## 7. 실패와 해결
- v0.4 푸시 403 → 사용자 Pickle GitHub App 설치 후 테스트 브랜치 생성·푸시·삭제와 main 푸시로 재검증 성공.
- `.github/workflows/ci.yml` 푸시 거부(`without workflows permission`) → 동일 내용을 `ci/github-actions-ci.yml`
  템플릿으로 main에 포함하고, 워크플로 커밋은 `ci/workflow` 브랜치/번들로 보존.
- Windows PC 직접 접속 불가 → 코드·격리 테스트만 수행, 최소 1회 설치 절차를 문서화.

## 8. 테스트 증거
- `work/ai-1-v0.5-test-results.txt`: 156/156 PASS (기존 85 + 신규 71), 비밀 스캔 0건.
- v0.6: `python3 -m unittest discover -s tests` 236/236 PASS (156 + `tests/test_queue_server.py` 57 +
  `tests/test_issue_worker_token.py` 15 + `tests/test_bridge_repo.py` 6 + 기타), `tests/test_security.py` 비밀 스캔 0건.
  브리지: `test_bridge.py` 52/52 PASS(작업자 큐 15 포함), `test_openapi.py` 0 failures.
- CI: run 49747828898 (headSha 6ed3c9a) success — secret scan + unittest, GitHub Actions 실측.
- `work/ai-1-v0.5-metrics.json`: 최적화 전후 지표(호출 36→3, 토큰 추정 29,639→184, 품질 동일 1.0, 비용 0원).

## 9. 체크포인트·버전
- v0.4: `bbd3501` (main·release/v0.4)
- v0.5: `b38161d` (main·release/v0.5, PR #1 MERGED) · CI 워크플로 전용 커밋 `cc947cb` (`ci/workflow`, 원격 푸시 대기)
- v0.6.0: `e33238a` (main) — CI run 49750826850 success (secret scan + 221 unittest, GitHub Actions 실측)
- 전달 번들/패치: `work/ai-1-v0.5.bundle`, `work/ai-1-v0.5.patch`

## 9-1. v0.6.2 — Apps Script /exec 401 수정 (GPT-DEV-035)
- 실측 증상: Windows `--once` → `queue auth failed: HTTP 401`. 같은 `/exec` 에 PowerShell
  `POST` + 본문 `action=tasks` 는 `ok=true, stop=true`.
- 원인: 워커가 `queue_url(/exec)` + `/tasks` = **`/exec/tasks`** 로 요청. Apps Script 는 `/exec`
  한 주소만 서비스하고 확장 경로는 액세스 계층에서 401/HTML(doPost 미실행). 브리지 계약은
  `POST /exec` + 본문 `action`.
- 수정: `api_style` (`auto`/`routes`/`exec`) — `/exec`·`/dev` URL 이면 자동 `exec`(설정 무수정),
  302→GET / 307·308→POST 재전송 리다이렉트 핸들러, `ok`/`code`/`stop` 검증과 서버 stop 시 안전 정지,
  poll `agent_id`·results `lease_id`/`fencing_token` 반환. 기존 로컬 큐(header/body) 호환 유지.
- 테스트 251/251 PASS(+15), 비밀 스캔 0건. 실제 `/exec` 원격 실행은 여전히 **미실행**(별도 승인).

## 9-2. v0.6.3 — 원격 단일 시험 준비 (GPT-DEV-036, 비실행)
- `docs/REMOTE_TEST_PLAN_036.md`: `win-pc-01`/`pickle-1` 대상 `safe_compute mean [1,2,6]=3.0` 단일 시험의
  비실행 계획서(실제 큐 등록·실행 없음, `LAB_WORKER_STOP=TRUE`·로컬 STOP 유지).
- 실제 큐 점검(스냅샷 2026-12-16 19:00 KST): 시트에 `WORKER_QUEUE`/`WORKER_RESULTS`/`WORKER_HANDOFFS` 탭 없음,
  워커 큐는 TASK 행 + `LAB_WORKER_*` 스크립트 속성. OPEN 7건·IN_PROGRESS 4건 중 워커 허용 task_type 0건,
  `pickle-1`/`pickle-2` 대상 워커 대기 작업 0건 → 충돌 0건.
- 정정: payload 키는 `values` 가 아니라 `numbers` (`{"op":"mean","numbers":[1,2,6]}`). 브리지에
  `max_attempts=1`·`lease_ttl_s` 필드는 없다(상수 2·600초, `dedup_key` 는 서버 계산 `task-e4dd51d6a2ccf701`).
  `WORKER_RESULTS` 탭이 없어 결과는 TASK `DONE`+`output_ref` 와 `LAB_WORKER_DONE` 에 남는다.
- 대상 제한 갭: TASK 에 `worker_id`/`target_worker_id` 컬럼이 없고 `workerPoll_` 은 요청 `agent_id` 가
  토큰 바인딩보다 우선한다. 완화: 승인 직전 `workerQueueStatus()` 로 활성 토큰이 win-pc-01/pickle-1 하나인지
  확인하고, `--once` 1회 동안만 STOP 을 해제한다. 보강(토큰 agent_id 강제 등)은 다음 작업 제안.
- 검증: unittest 256/256 PASS(신규 `RemoteTrial036Tests` 5), 비밀 스캔 0건, 브리지 모의 54/54 PASS(신규 2).
  피클 2(`MSG-GPT-036-PKL2`)와 협업 조율 진행 중(피클 2 독립 검증 회신 대기).

## 9-3. v0.6.4 — 인증 갭 수정·보안 강화 (GPT-DEV-037, 비실행)
- **토큰 필수 바인딩**: 작업자 토큰은 `worker_id` 와 `agent_id` 를 둘 다 가져야 한다(없으면 `TOKEN_BINDING_MISSING`).
  요청 `worker_id`/`agent_id` 가 토큰과 다르면 `WORKER_ID_MISMATCH` / `WORKER_AGENT_MISMATCH` 로 거부하고,
  요청 `agent_id` 생략 시 토큰 값만 사용한다(요청값이 토큰값을 덮어쓰지 못함).
- **대상 PC 제한**: `TASK` 선택 보조 컬럼 `target_worker_id`(13번째) — 값이 있으면 그 worker 만 lease·handoff 인수.
  빈 값인 기존 10/12컬럼 행은 `to_ai == agent_id` 로 그대로 동작한다.
- **lease/fencing 필수**: `heartbeat`/`checkpoint`/`results`(`complete`)/`handoff` 에서 `lease_id` 누락 → `LEASE_REQUIRED`,
  `fencing_token` 누락·불일치·오래된 값 → `WORKER_FENCING_MISMATCH`(큐 서버 409 `FENCING_MISMATCH`).
  완료 후 같은 lease·fencing 재전송은 `DUPLICATE` 로 응답하고 행·원장을 덮어쓰지 않는다.
- **워커**: 활성 lease 를 기억해 heartbeat 에 `agent_id`·`worker_id`·`lease_id`·`fencing_token`·`task_id` 를 보내고,
  결과(delta 포함)에 `agent_id`·`worker_id`·`lease_id`·`fencing_token`·`dedup_key` 를 항상 유지한다.
  캐시 응답은 현재 lease 로 다시 맞촌다. lease 없는 heartbeat 는 보내지 않는다.
- **토큰 발급**: `scripts/issue_worker_token.py` 는 `--worker-id`·`--agent-id` 가 필수다.
- 파일: `bridge/Code.gs` v1.4.0, `lab/queue_server.py` 0.6.4, `worker/*`, `scripts/issue_worker_token.py`,
  `docs/SECURITY_HARDENING_037.md`(마이그레이션·롤백·스키마 호환·오류 코드).
- 검증: unittest **271/271 PASS**(+15), 브리지 모의 **59/59 PASS**(+5, known gap 테스트는 차단 검증으로 갱신),
  OpenAPI 0 failures, 비밀 스캔 0건. CI·커밋 해시는 시트 `REPORT RP-007` 및 CHANGELOG 참조.
- **미실행**: 실제 Apps Script 배포 변경·시험 행 등록·PC 실행·STOP 해제·토큰 재발급. 비용 0원.
- 증거: 구현 커밋 `0678931`, CI run `49775007075` success(secret scan + 271 unittest).

### 9-4. GPT-DEV-038 — P0 #2~#4 + STOP fail-closed + 24시간 자동 운영 모듈 (v0.6.5, 비실행)
- 파일: `bridge/Code.gs` **v1.4.1**, `lab/queue_server.py` **0.6.5**, `worker/local_worker.py`,
  `worker/autostart.py`, `worker/backup.py`, `scripts/register_autostart.ps1`, `scripts/rotate_worker_token.py`,
  `scripts/backup_state.py`, `docs/SECURITY_HARDENING_038.md`, `docs/AUTOSTART_24H.md`.
  GPT-DEV-039: 통합 계약 `docs/OPS24H_INTEGRATION_CONTRACT_039.md`(소유권 분리·C1~C10·XML 스펙·제거/롤백·
  lock·복구·STOP·로그 마스킹·실패 주입 인터페이스-F1~F12), `worker/autostart.py` 는 살아있는 PID lock 을
  나이와 무관하게 보호하고 `ExecutionTimeLimit=PT0S` 를 쓴다(커밋 `e1de27c`·`fe42440`, CI 49784417979·49784624501).
  GPT-DEV-043: `lab/orchestrator.py` v0.7.0 — 외부 프레임워크 0개(표준 라이브러리) 통합 오케스트레이터,
  `docs/ORCHESTRATOR_043.md`(엔진 검토·재사용 매핑·어댑터 계약·미니앱 스냅샷 계약·실패 주입 F1~F15), 498 unittest PASS
  (0.7.2에서 P0 원장·예산 복구 보강 +13 → 483, 0.7.3에서 예산 상태 스키마·되돌림 방지 +15 → 498,
  0.7.4에서 PKL3-RP-002 K1~K4·저장 실패 보강 +9 → 507, 0.7.5에서 PKL3-RP-006 N1~N7 보강 +20 → 527).
- **PKL1-RP-P0-04 (v0.7.5)**: 피클 3 `REPORT PKL3-RP-006`의 N1~N7(전체 스냅샷 복구의 예산 카운터 우회·롤오버 클램프 누락·읽기전용 `state_dir`에서 STOP 미기록/`OSError` 전파·손상 증인 무시·빈 `snapshot_id`·`budget.snapshot` 실패 전파) 보강.
  검증: unittest **527/527 PASS**(+20), 비밀 스캔 0건, `work/pkl1-p0-04/probe_n1_n7.py` **0/8 → 8/8**. 구현 커밋 `114b4ea`, CI run `50009416175` success(secret scan + 527 unittest). 실제 배포·PC 실행·원격 `--once`·STOP 해제 없음(0원). 상세 `docs/ORCHESTRATOR_043.md` §12.
- **P0 #2**: 워커 실행 `task_type` 은 공용 키로 투입 불가(`WORKER_ENQUEUE_FORBIDDEN`, `LAB_ENQUEUE_API_KEY` 신설),
  TASK `update_row` 는 신원 고정 키만(`CALLER_IDENTITY_REQUIRED`), 핵심 필드 불변(`TASK_CORE_FIELD_IMMUTABLE`).
- **P0 #3**: handoff accept 가 STOP(`WORKER_STOPPED`)·종료(`WORKER_TASK_TERMINAL`)·활성 lease
  (`WORKER_ACTIVE_LEASE_EXISTS`)·만료(`WORKER_HANDOFF_EXPIRED`, 600초)·대상(`WORKER_TARGET_MISMATCH`)·
  attempt(`WORKER_ATTEMPT_EXCEEDED`)를 거부, cancel 은 발신/수신/agent 만(`WORKER_HANDOFF_FORBIDDEN`).
- **P0 #4**: `status` 필수, `lease↔task` 교차(`LEASE_TASK_MISMATCH`), 서버 dedup 강제(`DEDUP_KEY_MISMATCH`),
  delta 봉투 검증, `DUPLICATE` 는 terminal 성공만(`DUPLICATE_NOT_TERMINAL`).
- **P1**: `LAB_WORKER_STOP` 은 명시적 `FALSE` 일 때만 가동(fail-closed).
- **24시간 모듈(구현·격리 검증만)**: 비관리자 per-user Task Scheduler XML + 5분 watchdog, 단일 인스턴스 lock,
  상한 재시작 + 백오프 + circuit open(STOP), 상태 스냅샷·해시 검증·손상 자동 복원·fail-closed STOP,
  토큰 만료 점검(exit 3)·회전(`setx` 로만 원문).
- 검증: unittest **321/321 PASS**(+50), 브리지 모의 **64/64 PASS**(+5), OpenAPI 0 failures, 비밀 스캔 0건.
- **미실행**: 실제 배포·시험 행·PC 실행·STOP 해제·토큰 재발급·스케줄러 등록. 비용 0원.
- 증거: 구현 커밋 `66a06b9`, CI run `49779068553` success(secret scan + 321 unittest). 롤백 대상 `main` `255698f`(v0.6.4/v1.4.0).

## 10. 미해결과 다음 작업
0. (GPT-DEV-038, 사용자 별도 승인) `docs/SECURITY_HARDENING_038.md` §4 순서로 키 준비(`LAB_API_KEY_CHATGPT`/
   `LAB_API_KEY_PICKLE` 또는 `LAB_ENQUEUE_API_KEY`)·브리지 v1.4.1 새 버전 배포·워커 설치본 갱신 → 그 후
   `docs/AUTOSTART_24H.md` §6 순서(기준 스냅샷 → 자동 시작 등록 → `LAB_WORKER_STOP=FALSE`).
   승인 전 금지: 배포·시험 행·STOP 해제·`--once`·스케줄러 등록·토큰 회전.
1. 사용자 최소 1회(승인 후): Apps Script에 [`bridge/Code.gs`](./bridge/Code.gs) v1.4.1 붙여넣기 → 스크립트 속성
   `LAB_SPREADSHEET_ID`·`LAB_API_KEY`·`LAB_WORKER_TOKENS` 설정 → 웹앱 배포 → 토큰 발급(`scripts/issue_worker_token.py`) →
   `config.json`의 `queue_url` 에 본인 `/exec` URL, `auth_mode: "body"` 입력 → `run_worker.cmd --status` 확인.
   실제 연결 전 `--once` 금지.
2. `.github/workflows/ci.yml` 활성화 — 사용자가 직접 커밋(6ed3c9a)으로 완료, CI run 49747828898 success.
3. 피클 2와 확장 경로(`/lease`,`/checkpoint`,`/handoff`,`/handoff/accept`,`/handoff/cancel`)·선택 필드 합의 반영 완료.
4. 실제 PC에서 FFmpeg/GPU/양자화 모델 벤치마크(별도 승인).
5. 승인 대기 큐를 사용자 카드/알림으로 연결.
