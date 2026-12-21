# Changelog

## 0.7.15
- PC 화면 관찰(D) 수집기 `PKL3-RP-063` 비차단 P3 4건 보강 및 F-05 인메모리 범위 문서화 — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/studio-mvp-04-mock-1221@2fdab09`·`lab/pc_assist/observer_poc.py` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: `lab/pc_assist/collector.py`·`lab/pc_assist/stop_markers.py`·`tests/test_pc_assist_collector.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`·`CHANGELOG.md`.
  - **P3-1 (`F04-12`) `os.PathLike` `work_dir` 정규화**: `stop_markers.normalize_work_dir`가 `os.PathLike`(`pathlib.Path` 등)를 `os.fspath`로 문자열화하고 `custom_stop_status`·`collector._stop_signal_active`가 이를 사용해 Path `work_dir`에서도 `<wd>/HALT`·`config.stop_file` 커스텀 STOP 마커를 감지한다(기본 work_dir 대체 없음). `collector.py`의 `os` 사용은 기존 `os.environ`만 유지해 정적 AST 가드를 보존했다.
  - **P3-2 (`F05-13`) 공유 limiter 원자적 슬롯 예약**: `CollectionRateLimiter.reserve()`가 락 안에서 상한 검사+예약을 원자적으로 수행하고, collector가 전달 직전에 예약한 뒤 전달 성공 시 `commit()`, 차단·실패 시 `cancel()`한다. 동시에 실행되는 두 collector가 같은 `max_per_hour=1` limiter로 둘 다 전달하던 경합을 제거했다(순차 `check()`는 비변형 유지).
  - **P3-3 (`F06-07`·`F08-09`) 가드 sticky 활성화**: 기본 정책(`require_window_binding=False`·`require_console_session=False`)에서도 첫 프레임이 신원·console 세션 필드를 제공하면 sticky 플래그를 세워, 이후 프레임이 필드를 생략하면 `WINDOW_BINDING_REQUIRED`·`REMOTE_SESSION_STATE_UNKNOWN`으로 fail-closed 차단한다.
  - **P3-4 (`F07-08`) 선택 창 `z_order` 미상 시 fail-closed**: 선택 창 `z_order=None`이어도 다른 창에 명시적 `z_order`가 있으면 비교를 생략하지 않는다. 겹치거나 기하 미상이면 `OCCLUDING_WINDOW_DETECTED`, 다른 창 `z_order`가 잘못되면 `OCCLUSION_STATE_INVALID`(겹치지 않는 다른 창만 통과).
  - **F05-12 문서화**: `docs/PC_ASSIST_COLLECTOR_PREP.md` §7.1에 `CollectionRateLimiter` 상태가 인메모리뿐임(새 limiter·비공유 collector·프로세스 재시작 시 초기화, 운영 러너 공유 주입·실제 `now_ts` 연결은 별도, 영속 저장은 미포함)을 명확히 기록했다.
  - Tests: collector **64→70 (+6)** → `unittest discover` **754/754 OK**, `tests.test_security` 2/2 OK. 원본 `probe_063_f04_f08.py`(무수정) 실측 **58 PASS·0 FAIL·6 GAP → 63 PASS·0 FAIL·1 GAP** — P3 4건(항목 5개) 전체 PASS, 남은 1 GAP은 인메모리 설계상 probe가 GAP으로 분류하는 F05-12(문서화 완료).
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, 실제 OS 창 신원·Z-order·WTS 원격 세션 획득 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.14
- PC 화면 관찰(D) 수집기 `PKL3-RP-059` 잔여 P3/GAP(`F-04`~`F-08`) 오프라인 선행 보강 — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@4e3874e`·`feat/studio-mvp-04-mock-1221@2fdab09` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: 신규 `lab/pc_assist/stop_markers.py`, 수정 `lab/pc_assist/collector.py`·`lab/pc_assist/collector_adapters.py`·`lab/pc_assist/synthetic_adapter.py`·`lab/pc_assist/collector_cli.py`·`tests/test_pc_assist_collector.py`·`tests/test_pc_assist_collector_cli.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`·`CHANGELOG.md`. `lab/pc_assist/observer_poc.py` 수정 0.
  - **F-04 (P3, R-S-04) 커스텀 `config.stop_file`·`HALT` 마커**: `lab/pc_assist/stop_markers.py`가 `<work_dir>/config.json`의 `stop_file`(절대경로 그대로·상대경로 work_dir 기준·`..` 거부, worker `resolve_stop_file` 규칙)과 2차 마커 `<work_dir>/HALT`를 검사한다. 설정 파일이 손상·과대(>64KB)·비객체·잘못된 값이면 fail-closed STOP. `collector._stop_signal_active`와 CLI `--status`/`--dry-run-synthetic`에 연결해 `HALT` 또는 `config.stop_file` 마커만으로 `STOP_ACTIVE` 차단(창 열거·캡처 0). `--status`에 `custom_stop_file_present`·`stop_file_config_present`·`stop_file_config_valid`·`stop_file_config_error`·`configured_stop_file` 노출.
  - **F-05 (P3, R-P-04) 시간당/일별 수집 상한**: `CollectorPolicy.max_per_hour`(기본 20)·`max_per_day`(기본 60, 0이면 전달 금지)와 주입 `now_ts` 기반 슬라이딩 창 `CollectionRateLimiter`(1시간 3600초·1일 86400초, 경계 strict `>`) 추가. 상한 초과 시 창 열거 전 `RATE_LIMIT_HOURLY_EXCEEDED`/`RATE_LIMIT_DAILY_EXCEEDED`로 차단·세션 철회하며, 공유 `rate_limiter`로 세션을 바꿔도 상한 우회 불가. `stats()`에 `max_per_hour`·`max_per_day`·`rate_limiter` 스냅샷 노출.
  - **F-06 (P3, R-W-09 / C-05) 창 신원 바인딩 계약·가드**: `WindowDescriptor`·`SyntheticWindowEvent`에 `pid`·`start_time`·`module_path`·`hwnd` 계약 필드, `CollectorPolicy.require_window_binding` 및 필드 제공 시 자동 활성. 유효성 검사(필수 누락 `WINDOW_BINDING_REQUIRED`, 잘못된 값 `WINDOW_BINDING_INVALID`) 후 최초 신원을 세션에 고정, 같은 창 ID·제목이라도 신원이 바뀌면 `WINDOW_IDENTITY_CHANGED`로 차단(신원 값은 결과·통계에 미출력). 실 OS 획득은 실 Windows 어댑터 전용(스텁 `hardening_capabilities().window_binding_os_acquisition: false`).
  - **F-07 (P3, R-W-11 / C-02) 타 창 Z-order 겹침 가드**: `WindowDescriptor`·`SyntheticWindowEvent`에 `z_order`·`is_occluded`·`occluders`·`bounds` 추가. `is_occluded=True`·다른 창 `occluders`·위 창(`z_order` 더 낮음)이 겹치거나 기하 미상이면 `OCCLUDING_WINDOW_DETECTED`, 잘못된 값은 `OCCLUSION_STATE_INVALID`. 실 Z-order 열거·PrintWindow 판정은 실 Windows 어댑터 전용(`z_order_occlusion_os_acquisition: false`).
  - **F-08 (P3, R-W-10 / C-04·C-09) RDP/WTS·원격제어 가드**: `WindowDescriptor`·`SyntheticWindowEvent`에 `session_type`·`session_connected`·`active_console_session`·`remote_control_active` 추가, `CollectorPolicy.require_console_session` 및 필드 제공 시 자동 활성. `console` 외 세션 `REMOTE_SESSION_BLOCKED`, 누락 `REMOTE_SESSION_STATE_UNKNOWN`, 연결 끊김·비콘솔·원격제어 `SESSION_DISCONNECTED`/`NON_CONSOLE_SESSION`/`REMOTE_CONTROL_DETECTED`. 실 WTS/SM_REMOTESESSION 조회는 실 Windows 어댑터 전용(`remote_session_os_acquisition: false`).
  - **실 어댑터 강화 기본값**: `allow_live_adapter=True`로 실 어댑터를 허용하더라도 `require_window_binding`·`require_console_session`이 모두 `True`가 아니면 `LIVE_ADAPTER_HARDENING_REQUIRED`로 차단. CLI `--status`에 `policy` 신규 필드·`hardening` 섹션·`adapter.hardening_capabilities` 추가.
  - Tests: collector **53→64 (+11)**, CLI **37→39 (+2)** → `unittest discover` **748/748 OK**, `tests.test_security` 2/2 OK. 기존 `PKL3` 적응 프로브(`probe_adapted_diagnostic.py`, 38항목) 재실행: `R-S-04`·`R-P-04`·`R-W-09`·`R-W-10`·`R-W-11` 5건 FAIL→PASS, 남은 1 FAIL은 프로브 자체의 구버전 파일 목록(`R-I-02`: 변경 파일 목록 기대값)뿐.
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, 실제 OS 창 신원·Z-order·WTS 원격 세션 획득 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.13
- PC 화면 관찰(D) 수집기 `PKL3-RP-058` 비차단 P3 선행 정리(`F-09`·`F-10`·`F-11`·`F-03`) — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: `lab/pc_assist/collector.py`·`lab/pc_assist/command_center_bridge.py`·`lab/pc_assist/collector_cli.py`·`tests/test_pc_assist_collector.py`·`tests/test_pc_assist_collector_cli.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`·`CHANGELOG.md`. `lab/pc_assist/observer_poc.py`는 파일 수정 0(sha256 `051d29a8…` 유지).
  - **F-09 (P3, R-M-10) 관제 포맷터 단독 import 퍼센트 안전 탐지**: `command_center_bridge.py`가 `collector`의 bounded 퍼센트 디코딩 마스킹(최대 4겹, 5겹 이상 잔여 `%XX`는 `[REDACTED:ENCODED]` fail-closed)과 동일한 순수 Python 헬퍼(`_percent_decode_once`·`_mask_sensitive_text_percent_safe`·`mask_sensitive_text`)를 내장하고 `contains_sensitive_pattern`이 이를 직접 호출한다. 이제 `collector`를 import하지 않은 단독 프로세스에서도 퍼센트 인코딩 이메일·전화(1~4겹)를 탐지하고 5~6겹을 차단하며, import 순서·`observer_poc.mask_sensitive_text` 리바인드에 의존하지 않는다(`urllib` import 0, 정적 가드 R-I-03/C-01 유지).
  - **F-10 (P3, R-M-11) `observer_poc` 재로드 후 퍼센트 안전 경계 유지**: `observer_poc.mask_sensitive_text`를 메모리에서만 퍼센트 안전 래퍼로 리바인드하되(with observer_poc.py 무수정), 모듈 클래스 훅(`_PercentSafeObserverPocModule`)으로 속성 접근 시 자동 재바인드하고 public 유틸 `ensure_percent_safe_mask_binding()`을 제공한다. `collect_once`·`masked_event_fingerprint`·bridge 내부 경로는 직접 래퍼 호출/재바인드 유틸로 동작해 `importlib.reload(observer_poc)` 후에도 퍼센트 인코딩 PII가 새지 않는다. 재로드 직후 collector 파이프라인은 기존대로 클래스 신원 불일치로 fail-closed를 유지한다.
  - **F-11 (P3, R-C-06) CLI dry-run `--work-dir` STOP 반영**: `collector_cli.main()`이 `--dry-run-synthetic`에도 `--work-dir`를 `run_synthetic_dry_run(work_dir=...)`로 전달한다. 지정한 디렉터리에 `STOP`이 있으면 `host_stop_signal_active: true`·`delivered 0`·전 단계 `STOP_ACTIVE`(어댑터 list/capture 0), 파일 쓰기는 0이다. `--work-dir` 미지정 시 기존대로 임시 빈 디렉터리를 쓴다.
  - **F-03 (P3, R-S-02) 환경변수 `STOP=TRUE` fail-closed**: `collector.env_stop_state()`/`env_stop_signal_active()`로 `PC_ASSIST_STOP`과 일반 `STOP` 모두를 fail-closed 인식(비어 있지 않고 `0`/`false`/`no`/`off`가 아닌 값은 STOP). 수집기 STOP 검사(수집 전·캡처 후)와 CLI 상태(`env_stop_set`·`env_stop_signal_active` 신규 필드, `host_stop_signal_active` 합산)·dry-run에 반영했다.
  - Tests: collector **49→53 (+4)**, CLI **30→37 (+7)** → `unittest discover` **735/735 OK**, `tests.test_security` 2/2 OK. 원본 `probe_real_73d2352.py` 실측: 전 45 PASS·9 FAIL·0 ERROR → 후 **49 PASS·5 FAIL·0 ERROR** — `R-S-02`·`R-M-10`·`R-M-11`·`R-C-06` 4항목 FAIL→PASS, 남은 5 FAIL은 범위 밖 기존 GAP(`R-S-04`·`R-W-09`·`R-W-10`·`R-W-11`·`R-P-04`).
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.12
- PC 화면 관찰(D) 수집기 `PKL3-RP-057` P2 보완 패치(`F-01`·`F-02`) — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@bcfe289` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: `lab/pc_assist/collector.py`·`lab/pc_assist/collector_cli.py`·`tests/test_pc_assist_collector.py`·`tests/test_pc_assist_collector_cli.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`·`CHANGELOG.md`. `lab/pc_assist/observer_poc.py`는 파일 수정 0(sha256 `051d29a8…` 유지, collector import 시 메모리에서만 `mask_sensitive_text`를 퍼센트-디코딩 래퍼로 리바인드).
  - **F-01 (P2, R-M-03/04) 다중 퍼센트 인코딩 PII 마스킹 우회 차단**: `collector.py`에 `urllib.parse.unquote`와 동등한 UTF-8 퍼센트 디코더(`_percent_decode_once`; `urllib` import는 정적 가드 R-I-03 때문에 사용하지 않음)와 **최대 4겹 bounded 반복(수렴 시 조기 종료)** 래퍼 `_mask_sensitive_text_percent_safe`를 추가했다. 각 디코딩 겹을 `observer_poc.mask_sensitive_text` 원본으로 마스킹해 PII가 드러나면 가장 깊은 겹의 마스킹 결과를 반환하고, PII가 없으면 원문 표기(`진행률 100%25 완료`)를 유지한다. 4겹 뒤에도 디코딩 가능한 잔여 `%XX`는 `[REDACTED:ENCODED]`로 fail-closed 치환한다. `sanitize_observation_text`와 수집기 전달 파이프라인(`compare_synthetic_snapshots`·`sanitize_element_value`·게이트 표시 필드) 모두 1~3겹 인코딩 이메일·전화번호·주민번호를 원문·중간 인코딩·디코딩 원문 없이 마스킹한다.
  - **F-02 (P2, R-W-06) 빈 `allowed_processes` fail-closed**: `ScreenObservationCollector._descriptor_block_reason`이 허용목록이 비어 있으면(`CollectorPolicy()` 기본 `frozenset()`·`()`·`[]`) 프로세스 이름과 무관하게 `PROCESS_NOT_ALLOWED`로 차단하고 세션을 즉시 `revoke()`한다. 기존 수집기·CLI 테스트의 정상 동작 케이스에는 `allowed_processes=("notepad.exe",)` 등 명시적 허용목록을 지정하고, 빈 허용목록은 항상 거부하는 회귀 테스트를 추가했다. `--status --json` 정책에 `allowed_processes`·`allowed_processes_empty_fail_closed: true`를 노출한다.
  - Tests: collector **45→49 (+4)**, CLI 30 유지(명시 허용목록·정책 필드 반영) → `unittest discover` **724/724 OK**, `tests.test_security` 2/2 OK. `4-probe_real_c07aa3d.py` 실측: 38항목 **23 PASS·15 FAIL·0 ERROR** — **F-01 R-M-03·R-M-04 PASS, F-02 R-W-06 PASS**(M 그룹 7/7). 남은 FAIL은 ① 고정 프로브가 기본 `CollectorPolicy()`(빈 허용목록)로 정상 동작을 기대하던 케이스들이 이번 fail-closed 수정으로 `PROCESS_NOT_ALLOWED` 차단된 것(의도된 동작) ② 기존 R-I-02(CLI 3파일 추가)·R-W-09/10/11·R-P-04·R-S-02 등 선행 P3/GAP.
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.11
- PC 화면 관찰(D) 수집기 **진단 CLI · 관제센터 전달 포맷터** 추가 — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@bcfe289` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: 신규 `lab/pc_assist/collector_cli.py`·`lab/pc_assist/command_center_bridge.py`·`tests/test_pc_assist_collector_cli.py`, 수정 `lab/pc_assist/__init__.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`. `lab/pc_assist/observer_poc.py` 수정 0.
  - **진단 CLI (`collector_cli.py`)**: `--status --json`은 `WindowsUiaOcrAdapter` fail-closed 스텁(`STOP_ACTIVE`, `is_live false`), `STOP=TRUE` 기본 잠금(`release_supported false`), 환경/의존성(`pywinauto`·`uiautomation`·`winocr`는 `importlib.util.find_spec` 존재 여부만, import 0), 원문 비보관/0원/이미지 0바이트 정책, 가드 카운터 0을 출력한다. `--dry-run-synthetic --json`은 내장 `ScriptedDesktopAdapter` 시나리오(정상 캡처 → 민감창 차단 → 디바운스 → STOP 차단 → 재시작 fail-closed)를 실행해 `delivered: 2`, `blocked: 3`, `debounced: 1`, `revoked: 3`, `cost_krw: 0`, `raw_text_retained: false`와 단계별 결과·관제 이벤트 5건(NDJSON 포함)을 출력한다. STOP 차단·재시작 단계의 창 열거/캡처 호출 0, 호스트 STOP 신호(`PC_ASSIST_STOP`·`STOP` 파일)가 있으면 전 단계 `STOP_ACTIVE`로 차단한다.
  - **실캡처 인자 fail-closed**: `--live`, `--live-capture`, `--capture`, `--allow-live`, `--release-stop`, `--no-stop`, `--stop=false`, `--unsafe` 등 실캡처·STOP 해제 요청 인자가 하나라도 있으면 다른 인자 조합과 무관하게 `STOP_ACTIVE` 거부 JSON(종료 코드 3)만 출력한다. 잘못된 인자 조합은 `INVALID_ARGS`(종료 코드 2). CLI에 실캡처를 여는 경로·STOP 해제 인자·환경변수는 없다.
  - **관제센터 전달 포맷터 (`command_center_bridge.py`)**: 순수 함수로 `ScreenObservationCollector.collect_once()`의 비식별 요약을 `COMMAND_CENTER` 이벤트(`schema`, `kind`, `source`, `event_id`, `masked_sha256`, `byte_count`, `window_label_masked`, `status`, `cost_krw: 0`, `raw_text_retained: false`)로 직렬화한다. `window_label_masked`는 창 제목의 어떤 문자도 포함하지 않는 불투명 결정적 라벨(`[WINDOW:<16 hex>]`). 정적 가드(닫힌 키 허용목록·엄격 정규식·상태 enum·공개 텍스트 PII/비밀 패턴 스캔)와 동적 가드(ASCII 전용·단일 행·크기 상한·`forbidden_tokens` 원문 토큰 1바이트 포함 시 거부)를 모든 직렬화 경로에 적용하고 위반 시 `CommandCenterGuardError`로 fail-closed. `JSON`/`NDJSON` 직렬화 제공.
  - Tests: **+30** (`tests/test_pc_assist_collector_cli.py`: CLI 서브프로세스·STOP 강제·인자 조합 거부·포맷터 원문 비유출·민감값 차단·정적 API 가드) → `unittest discover` **720/720 OK**, `tests.test_security` 2/2 OK(비밀 스캔 0건).
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.10
- PC 화면 관찰(D) 수집기·어댑터 격리 선행 개발 — 격리 브랜치 `feat/d-collector-prep-1221`, `origin/main@0bddb7a`·`feat/studio-mvp-01-ext-1220@bcfe289` 무변경, 0원·`STOP=TRUE`·실제 Windows PC 접근/캡처/조작/시험 0·외부 전송 0. 변경: 신규 `lab/pc_assist/collector_adapters.py`·`lab/pc_assist/synthetic_adapter.py`·`lab/pc_assist/collector.py`·`tests/test_pc_assist_collector.py`·`docs/PC_ASSIST_COLLECTOR_PREP.md`, 수정 `lab/pc_assist/__init__.py`.
  - **어댑터 경계**: `DesktopAdapter` runtime_checkable 프로토콜(`is_live`, `availability`, `list_windows`, `capture_window`)과 `WindowsUiaOcrAdapter` fail-closed 스텁. `pywinauto`/`uiautomation`/`winocr` import 0건, `STOP_ACTIVE`·`UNAVAILABLE_OFFLINE`(NOT_WINDOWS / MISSING_DEPENDENCY / LIVE_CAPTURE_NOT_IMPLEMENTED)만 반환.
  - **합성 수집기**: `SyntheticWindowEvent`·`ScriptedDesktopAdapter`(명시적 `advance`/`set_frame`, `is_live False`).
  - **핵심 순수 Python 로직**: 단일 선택 창 필터·민감 앱/제목/프로세스 차단·프로세스 허용목록·`WINDOW_CLOSED` 감지·텍스트 정제/마스킹(`sanitize_observation_text`, `masked_event_fingerprint`)·TTL/시계 역전·디바운스(기본 2초, 슬라이딩)·`STOP` 인터락·재시작 `CollectorRunConfig.after_restart()` 항상 STOP=TRUE·동의 없음·실시간 `lock_checker` 필수(C-04/C-10)·세션당 전달 1회(C-13)·`observe_and_prepare_egress`→`deliver_egress_payload` 단일 경로·분기 시 세션 즉시 `revoke()`·파일/네트워크/OS API 0(정적 테스트).
  - Tests: **+45** (`tests/test_pc_assist_collector.py`) → `unittest discover` **690/690 OK**, `tests.test_security` 2/2 OK(비밀 스캔 0건).
  - 미검증/유지: 실제 Windows UIA/OCR/캡처(W-01~W-12) 0, `STOP=TRUE`·D 실행 NO-GO, `main` 미변경.

## 0.7.9
- HARDEN-01 (`GPT-LAB-1220-HARDEN-01`) 코드 보강 — 격리 브랜치 `feat/harden-1220`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경. 변경: `lab/alert_events.py`, `lab/pc_assist/observer_poc.py`, `tests/test_pc_assist_poc.py`, `tests/test_harden_1220.py`.
  - **P3 개인정보 마스킹 — hex 예외를 검증된 해시 전용 필드로 제한**: `sanitize_alert_text(field=...)`/`validate_alert_event`가 `sha256`·`commit`(40/64 hex)·`digest`(32/40/64/96/128)·`etag`(32/40/64)·`md5`·`sha1`·`sha512` 및 ``sha256:<hex>`` 같은 라벨 문맥과 생성형 `alr-<16 hex>` `event_id`에만 hex 예외를 준다. 임의 자유 텍스트·일반 ID·비정형 해시 필드 값에 삽입된 합성 전화/RRN을 엄격 검사로 탐지하고, 40자 이상 해시 모양 토큰(커밋 SHA·sha256 등)은 `_LONG_TOKEN_RE` 과차단에서 제외해 정상 해시 과마스킹 0건을 회귀 테스트로 고정했다.
  - **중첩 인코딩 5~6겹+·공백/제어문자·형식 앵커**: 퍼센트 디코딩·이스케이프 반복 한도를 8회로 올리고 한도 후에도 인코딩 잔존 시 `[REDACTED]`/`unresolved_encoding`으로 fail-closed. 숫자 그룹 사이 공백·공백 `Cc`(탭/개행/제어문자/전각공백 등)를 제거한 변형으로 전화/RRN을 추가 검사. 이벤트 구조는 반복 순회로 바꾸고 컨테이너 깊이 4 초과·노드 5,000 초과·문자 100,000 초과·입력 100,000자 초과 시 fail-closed. `CODE_RE`·`EVENT_ID_RE`·`_DEDUPE_SUFFIX_RE`·`HEX64_RE` 앵커를 `\Z`/fullmatch로 엄격화해 후행 개행·공백을 거부.
  - **누락 37건 unittest 이식**: `tests/test_pc_assist_poc.py`의 pytest 전용 37개 함수를 `unittest.TestCase`(`PcAssistPocTests`) 기반 동등 37개 메서드로 이식(pytest import·skip·shim 없음, `tmp_path`→`tempfile`+`addCleanup`, `monkeypatch`→`os.environ`+`unittest.mock.patch`). `python3 -m unittest discover`가 실제 수집·실행.
  - **장시간 안정성**: `AlertOutbox`의 `_emitted_keys`(TTL dict)·`_emitted_today`·`_emitted_this_hour`·`_last_emit_by_code`·`_digests`에 TTL/상한 정리(`_prune_state`)를 추가하고, 활성 항목은 새 항목을 위해 버리지 않고 새 발행을 `SUPPRESSED_STATE_CAP`으로 fail-closed. `snapshot()`에 `state_sizes`·`state_caps`·`pruned`를 노출. `_EgressState`에 `threading.Lock`을 두어 발급 시퀀스와 seal 1회 소비를 원자화하고(`EgressGate` 카운터도 락), 다중 스레드에서 동일 seal 중복 `DELIVERED` 0건을 검증.
  - Tests: **+17** (`tests/test_harden_1220.py`) + 이식 37건 → `unittest discover`·`pytest` 모두 **645 passed**, `tests.test_security` 2/2 OK. 원시 로그 `work/harden-1220-unittest.txt`, `work/harden-1220-pytest.txt`, `work/harden-1220-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows PC·시트 쓰기·Google Drive 접촉 0, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.8
- B·E 알림 마스킹·유실 **2차 보강**(`PKL2-RP-039`·`PKL3-RP-045` 잔여 P2 2건 + 핵심 P3 회귀) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경. 변경: `lab/alert_events.py`, `tests/test_ops_hardening_2106.py`, `docs/OPS_HARDENING_2106.md`.
  - **B9 (P2) 무작위 `event_id` 자기 거부 0.5% 알림 유실 해소**: 16진 `event_id`(`alr-<16 hex>`)·`dedupe_key`의 숫자 창이 전화/RRN 정규식에 우연 매칭돼 정상 합성 이벤트가 `validate_alert_event`에서 자기 거부되고 `AlertOutbox.submit` `ValueError`로 유실되던 결함(실측 5,000건 중 25건). `_hex_digest_false_positive()` 가드로 전화/RRN 히트가 **순수 숫자**이면서 a-f 글자를 포함한 **연속 16자 이상 16진 런**(해시) 안에 있을 때만 오탐으로 무시한다(구분자 있는 전화·구분자 없는 순수 숫자 전화/RRN은 계속 검출). `event_id`는 `[A-Za-z0-9][A-Za-z0-9_-]{2,63}`, `dedupe_key`는 `alert:<CODE>:<YYYYMMDDTHH>`로 엄격 형식 검증을 추가해 구조 필드에 자유 텍스트가 들어갈 수 없다. 무작위 `event_id` **5,000건 자기검증 실패 0건**(같은 표본 중 34건이 원시 정규식에 히트해 가드 경로가 실제 실행됨). 40자 커밋 SHA의 13자리 숫자 오탐도 함께 줄었다(40자 이상 토큰 규칙은 유지).
  - **AMN-22 (P2) 다중 퍼센트 인코딩·전각·중첩 이스케이프**: `_decode_percent_rounds()`/`_mask_percent_tokens()`가 **NFKC → 퍼센트 디코딩 → NFC/제어문자 정리** 순서로 수렴할 때까지 **최대 4회** 반복 디코딩하고, validator `_escape_variants()`도 NFKC·퍼센트 디코딩·JSON 언이스케이프를 단독·조합으로 **최대 3회** 반복해 모든 변형을 검사한다. `%252F`(이중)·`%25252F`(삼중)·`％２Ｆ`(전각)·`C%253A%255C…`·`%5Cn`/`%255Cn`·이중 백슬래시 모두 마스킹·차단, 정상 `100%25` 표기는 그대로 유지.
  - **AMN-02 (P3 회귀) 해소**: 비공백 `Cc`(예 `chr(7)`)를 공백으로 치환하던 것을 **삭제**로 바꿨다(공백류 `Cc`만 구분자 공백). `010-12<Cc>34-5678`이 숫자 그룹이 이어진 정상 전화번호 모양이 되어 `[REDACTED]`로 마스킹되고 validator에서도 거부된다.
  - **P3 `_records` 메모리 상한**: `AlertOutbox._records`도 `max_records`를 준수하도록 `_order`에서 밀려난 오래된 레코드를 함께 제거한다.
  - Tests: **+7** (`tests/test_ops_hardening_2106.py` 57→64: `AlertMaskingRound2Tests` 7건) → 전체 **591 passed, 6 subtests passed**, `unittest discover` 591 OK, `tests.test_security` 2/2 OK. 원시 로그 `work/ai-1-ops2106-pytest.txt`, `work/ai-1-ops2106-unittest.txt`, `work/ai-1-ops2106-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows/시트 쿼터 미검증, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.7
- B·E 보강(원직님 승인 B/E — `PKL3-RP-044` P2 5건 + `VOOY1-MSG-GPT-LAB-21-04-SYN` 알림 정책 통일) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건·`main` 미변경.
  - **B. 알림 마스킹 정규화**(`lab/alert_events.py`): 마스킹 전 **NFKC→NFC** 정규화(전각 `０１０-…`→ASCII, NFD 분해 한글 `비밀번호` 재결합)와 제어문자 `Cc`(`\n`·`\t`·`\r` 포함) 단일 공백 접기·연속 공백 축약을 적용해 `010-\n1234-5678` 우회를 닫았다(`AMN-03/06/08`). 전화·주민번호 정규식이 공백 둘레 하이픈·점·슬래시·유니코드 대시·전각하이픈 구분자 열을 허용(`AMN-15`)하고, `%XX` 퍼센트 인코딩 토큰은 디코딩 후 재마스킹한다(`AMN-22`, 표준 라이브러리만·네트워크 import 0). 선두 `0` 없는 `1[016789]` 모바일은 구분자가 있을 때만 매칭해 `alr-1051442186…` 같은 16진 `event_id` 과마스킹을 막았다. `validate_alert_event`는 중첩 dict/list 포함 모든 문자열과 직렬화 JSON을 원문/JSON 언이스케이프(`\uXXXX`·`\n`·`\t`·`\\`)/퍼센트 디코딩 변형으로 검사한다.
  - **E. 알림 정책 통일**(`AlertOutbox`): `VOOY1-MSG-GPT-LAB-21-04-SYN`(시간당 5건 + 묶음 요약, CRITICAL 예외, 시간 경계 리셋, `dedup 3600s`)과 `VOOY1-RP-PKLVOOY002`(일별 상한·P0 예약 1·야간 P0 전용·억제 미갱신)를 2계층으로 통일했다. 순서는 ⓐ 같은 코드 1시간 dedup(3600s) → ⓑ 야간 P0만 → ⓒ **시간당 상한 `max_per_hour=5`(비P0만, P0 예외)** 초과 시 `SUPPRESSED_HOURLY_CAP` + 같은 KST 시간 버킷에 `ALERT_DIGEST` 묶음 요약 1건 생성·누적 갱신 → ⓓ **일별 외곽 상한 `max_per_day=20`·`p0_reserve=1`** → ⓔ `EMIT`. 일별 기본값 5는 비P0 4건에서 예약에 막혀 시간당 상한이 발동할 수 없어(충돌) 외곽 상한을 20으로 조정했고 `max_per_day=5` 명시 시 기존 거동을 유지한다. `ALERT_DIGEST`도 `delivery.sent=false`·`live_verified=false`·`NOT_SENT`이고 `digests()`/`get_digest()`/`snapshot()["hourly_digests"]`·`snapshot()["policy"]`로 조회한다. Orchestrator `_handle_alert`는 시간당 상한 억제 시 `logs/orchestrator.jsonl`에 `event="alert_digest"`(`sent=false`)를 남긴다.
  - Tests: **+11** (`tests/test_ops_hardening_2106.py` 46→57: 마스킹 7·정책 4) → 전체 **584 passed, 6 subtests passed**, `unittest discover` 584 OK, `tests.test_security` 2/2 OK(비밀 스캔 0건). 원시 로그 `work/ai-1-ops2106-pytest.txt`, `work/ai-1-ops2106-unittest.txt`, `work/ai-1-ops2106-secret.txt`.
  - 미검증/유지: 실발송·즉시 알림 수신 0(`live_verified=false`), 실제 Windows/시트 쿼터 미검증, `STOP=TRUE`·`main` 미변경 유지.

## 0.7.6
- ③ 운영 하드닝(`PKL1-RP-OPS-001`, `GPT-LAB-1218-21-06`) — 격리 브랜치 `feat/ops-hardening-2106`, 0원·`STOP=TRUE`·실제 PC/배포/실발송 0건. 기존 P0 보강(`114b4ea`)·QUOTA-RESILIENCE 위에 남은 gap만 보강했다(상세 `docs/OPS_HARDENING_2106.md`).
  - **STOP 재시작 영속·fail-closed** (신규 `lab/stop_state.py`): 읽기전용 state_dir에서 temp 대체 STOP(`ai-lab-STOP-<hash>.json`)만 쓰고 재시작하면 잊히던 fail-open을 닫았다. `stop_present()`가 `<work_dir>/STOP`과 temp 대체 STOP을 함께 보고, `os.lstat` 오류(`PermissionError` 등)·`NotADirectoryError`는 STOP(fail-closed), 손상된 STOP 내용·디렉터리·dangling symlink도 STOP으로 센다. `clear_stop_markers()`/`QueueStore.set_stop(False)`/`worker.resume()`은 state-dir STOP·stop_dir STOP·temp 대체 STOP을 함께 지우고 제거 실패는 `STOP_CLEAR_FAILED`로 알린다. Orchestrator halt는 `stop_dir`에도 STOP을 쓴다.
  - **사용량 원장 단조 비감소**: 고수위 증인을 `total_calls`만에서 `blocked_calls`·`paid_api_blocked`·`calls_by_agent`까지 확장(schema 2, schema 1 하위 호환). `witness_regressions()`가 같은 날짜 역행 필드를 이름 붙이고 `restore_candidate_reason(..., require_no_decrease=True)`가 전체 스냅샷 복구에서 낮은 후보를 거부한다. `BudgetGuard`는 복구·역행 클램프를 **잠금 안에서 즉시 디스크에 영속화**(`_finish_reload`, `_load`도 잠금 안)하고 `LEDGER_REGRESSION` 알림 이벤트를 만든다. 증인 쓰기 실패는 `BUDGET_STATE_UNWRITABLE` fail-closed. 손상·잠금 실패·쓰기 실패도 표준 알림 이벤트 생성.
  - **시트 read 429·metrics**: `BatchReader(retry_policy=...)`로 읽기(`batch_get_values`/`get_values`)에도 `RetryPolicy`를 배선(Retry-After 우선·지수 백오프, 시도 횟수 정직 누적). 모니터링 별칭 메트릭 `coalesced_reads`·`429_retries`·`dedup_skipped_writes`를 최상위·섹션에 추가(기존 필드·schema 유지).
  - **알림 스키마 연계** (신규 `lab/alert_events.py`): `lab-alert-event/1` 빌더·검증기·직렬화기와 인메모리 `AlertOutbox`(동일 코드 1시간·KST 하루 5건/P0 1건 예약·야간 22~08 P0만·억제 미갱신·ACK·재시도/DEAD_LETTER). `VOOY1-RP-005-FIELDS` 6필드 본문·제목, `PKL3-RP-008` `dedupe_key=alert:<CODE>:<YYYYMMDDTHH>`, `MUSE1-RP-025` 상태 문구, 동의/철회 `consent` 필드, `delivery.sent=false`·`live_verified=false` 고정. 이메일·전화·토큰·키 모양 마스킹. Orchestrator STOP/회로 차단/BudgetGuard 손상·역행이 합성 이벤트를 outbox와 `logs/orchestrator.jsonl`에 남긴다(실발송 0).
  - **PKL3-RP-043 P1/P2 보강(`PKL1-RP-OPS-002`)**: ① `STOP-17` — `LocalWorker.is_stopped()`·`request_stop()`·`resume()`·`read_status()`·CLI `--stop/--resume`가 `config.stop_file`(예 `HALT`; 상대경로는 `work_dir` 기준, 절대경로 그대로) 마커도 `stop_present(extra_markers=...)`로 fail-closed 검사한다(dangling symlink·디렉터리·손상 내용·stat 오류 STOP, `FileNotFoundError`만 없음). ② 알림 마스킹 확대 — `+82` 국제번호·한글 인접·제로폭/소프트하이픈(`Cf`/`Cc` 정규화) 전화(`ALT-04`), 주민등록번호 하이픈 유무·외국인 포함(`ALT-07`), Windows/UNC/POSIX/환경변수 파일 경로(`ALT-08`), AWS `AKIA...`·Slack `xox?-`·Google `ya29.`·JWT 전체·한글 `비밀번호=`/`비번=`/`비밀번호는 ...`(`ALT-06`). `validate_alert_event`도 같은 정규화·패턴 검사를 수행한다.
  - Tests: **+37** (`tests/test_ops_hardening_2106.py`) → 전체 **564 passed, 6 subtests passed**, `tests.test_security` 2/2 OK. 미검증: 실제 Windows 재시작/ACL, 실발송·즉시 알림 수신, 부이 1 `GPT-LAB-1218-21-04` 초안 원문(시트 기록 기준 매핑), 실 Google 쿼터. (`PKL1-RP-OPS-002` 보강 후 **+9 = 46건**, 전체 **573 passed, 6 subtests passed**)

## 0.7.5
- 피클 3 독립 교차검증(`REPORT PKL3-RP-006`)의 신규 결함 N1~N7 보강(`PKL1-RP-P0-04`). 범위는 지적 7건과 그 수정에 필요한 테스트뿐이며 실제 배포·PC 실행·원격 `--once`·`STOP` 해제·유료 API는 하지 않았다(0원).
  - **N1 전체 스냅샷 복구가 예산 카운터를 되돌리던 문제(중요)**: `worker.backup.recover()`/`restore_snapshot()`과 `scripts/backup_state.py` 기본 패스가 `orchestrator_budget.json`까지 증인·스키마 검증 없이 복원해 `BudgetGuard`의 K2를 우회했다. 이제 전체 복구에서도 카운터를 별도 보호한다 — 유효한 라이브 카운터는 항상 보존하고, 없거나 손상된 경우에만 후보가 스키마·미래 날짜·고수위 증인 규칙을 모두 통과해야 복원한다(`lab/budget_state.restore_candidate_reason`). 거부되면 `protected_skipped`에 이유를 남기고 판단은 `BudgetGuard`에 넘긴다(불통과 시 복구 제외). 보호를 끄는 CLI 플래그는 두지 않았다.
  - **N2 날짜 롤오버 클램프**: 카운터가 어제 · 증인이 오늘(180회)인 상황에서 롤오버가 빈 카운터를 만들어 첫 `check()`가 상한 전액을 보고하던 문제를 닫았다. `_reload`의 롤오버와 `_roll` 모두 `_apply_high_water()`로 클램프하고(`rollover_clamped` 기록), `_reload`의 롤오버는 다음 쓰기에서 파일로 영속화된다. 실측: `remaining=200` → `20`.
  - **N3/N4 읽기전용 `state_dir`**: ① `STOP` 기록이 같은 디렉터리에 쓰려다 실패해 `stop_files=[]`이던 문제 → `tempfile.gettempdir()`의 `ai-lab-STOP-<hash>.json` 대체 경로에 `intended_path`·`state_dir`를 남기고, 중지 사실을 인스턴스 메모리에도 보존(`is_stopped()` 참조). ② `QueueStore.lease_tasks` 저장·`state_adapter.export`의 `OSError`가 `tick`/`run` 밖으로 전파되던 문제 → `stopped_state_unwritable`(`STATE_UNWRITABLE`) STOP으로 종료하고 `tick` 전체를 안전망으로 감쌈.
  - **N5 손상/미래 증인**: 유효 카운터 옆 증인이 손상·미래 날짜면 조용히 무시하지 않고 `BUDGET_STATE_CORRUPT`로 fail-closed.
  - **N6 복구 거부 추적**: `restore_file(..., skipped_sink=)`를 추가해 후보가 모두 거부되어 `None`을 돌려줄 때도 `restore_skipped[].snapshot_id`가 실제 스냅샷 폴더명을 담는다(기존에는 빈 문자열).
  - **N7 스냅샷 내성**: `_export_snapshot`이 `budget.snapshot()` 예외를 `budget.error`로 기록하고 계속 내보내며(아니면 상태 파일을 읽지 못함), 큐 status 실패도 같은 방식으로 기록한다.
  - Tests: **+20** (`tests/test_orchestrator.py` 12: N2 3·N5 2·N6 1·N7 2·읽기전용 디렉터리 1·lease·export·run 3, `tests/test_backup.py` 8: N1 5·skipped_sink·STOP 대체·CLI) → 전체 **527/527 PASS**, 비밀 스캔 0건.
  - 격리 재현: `work/pkl1-p0-04/probe_n1_n7.py` — `0074287`에서 **0/8** → 보강 후 **8/8**.
  - 문서: `docs/ORCHESTRATOR_043.md` §12 추가, README 버전·테스트 수, HANDOVER 증거 갱신. 039~043 계약·보호 목록 무변경.
  - 정리: 예산 스키마·증인·되돌림 규칙을 `lab/budget_state.py`로 옮겨 `BudgetGuard`와 `worker/backup.py`가 같은 코드를 쓴다(규칙 이중 구현 해소). `lab/orchestrator.py`의 기존 공개 이름은 그대로 유지.
  - 남은 것(정직): 실제 배포·PC 실행·원격 `--once`·`STOP` 해제·유료 API 없음(0원). `PKL3-RP-002` LOW 나머지와 `GAP-043-03`·`04`는 그대로다. 카운터와 증인을 **둘 다** 지우면 최초 실행으로 보는 한계도 그대로다.

## 0.7.4
- 피클 3 독립 교차검증(`PKL3-RP-002`)이 `0e84a6c`에서 재현한 예산 카운터 잔여 결함 K1~K4와 저장 실패 `OSError` 1건을 fail-closed로 닫았다(`PKL1-RP-P0-03`). 범위는 지적 5건 + 문서 잔재 1건이며 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API는 없음(0원).
  - **K1 카운터 파일만 삭제**: `_load()`의 missing 조기 반환이 `_apply_high_water()`를 건너뛰어 상한을 전액 다시 주고 증인까지 오염시키던 경로를 닫았다. 이제 카운터가 없어도 같은 날짜 증인이 있으면 그 값으로 클램프하고(삭제 후 추가 소비 180→10), 증인이 손상이면 fail-closed.
  - **K2 증인 파일 삭제**: 증인이 "파싱 불가"가 아니라 "없음"일 때 복구를 통과시켜 이전 날짜 스냅샷 복구 → 날짜 롤오버로 상한이 재개되던 fail-open을 닫았다. 증인 부재는 되돌림 없음을 증명할 수 없으므로 복구본으로 인정하지 않고 `BUDGET_STATE_CORRUPT` + `STOP`. 거부 사유는 `state_recovery.restore_skipped`에 남긴다.
  - **K3 날짜 검증**: 정규식만 보던 것을 `date.fromisoformat` + isoformat 왕복 + `date > today` 손상 판정으로 바꿨다(`2026-13-45`, `2026-12-20` 차단). 미래 날짜 파일은 `_roll`이 빈 카운터로 갈아 상한을 되살리지 못한다(손상 파일 보존).
  - **K4 파일 잠금**: `fcntl.flock`(POSIX)/`msvcrt.locking`(Windows) 기반 `_BudgetStateLock`을 두고 `check()`·`consume()`·`snapshot()`의 읽기→판정→증가→쓰기를 한 임계구역으로 묶었다. 소비 직전 디스크를 다시 읽어(`_sync_from_disk`) 다른 인스턴스의 증가분을 덮어쓰지 않는다. 잠금 획득은 5초 상한, 실패 시 `BUDGET_STATE_LOCKED`.
  - **저장 실패 `OSError`**: `_save()`가 `OSError`를 `BUDGET_STATE_UNWRITABLE`로 감싸고, `tick()`/`run()`이 `STOP`을 쓴 뒤 `stopped_budget_state_unwritable`로 멈춘다(기존에는 예외로 루프가 그냥 끝났다).
  - Tests: **+9** (`tests/test_orchestrator.py` 9: K1 2·K2 1·K3 2·K4 1·저장 실패 1·poll 정지 2) → 전체 **507/507 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §11 추가, `HANDOVER.md`의 `388 unittest PASS` 잔재를 최신 수치로 정리, README 버전·테스트 수 갱신. 039~043 계약·보호 목록·`restore_file` 계약 무변경.
  - 남긴 것(정직): `PKL3-RP-002`의 LOW 나머지 5건(fail-closed 스냅샷의 `remaining` 표시, 같은 시계 복구 시 pre-restore 덮임, `calls_by_agent` 합계 vs `total_calls` 불일치 허용, `DEFAULT_DAILY_CALL_LIMIT=200`의 사용자 몫 강제 없음, validator `True` 반환 수용·dangling symlink)는 이번 범위 밖이다.

## 0.7.3
- P0 잔여 위험 3건 보강 — 예산 상태 스키마·되돌림 방지·복구본 스키마 검증 (`PKL1-RP-P0-02`, ChatGPT 독립 검증 `GPT-TEST-1217-15`). 범위는 지적된 3건만이며 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원).
  - **① 빈/불완전 예산 상태**: `{}`, 필수 키 누락, 문자열·`bool`·소수 카운터가 정상 통과해 상한이 새로 발급되던 경로를 닫았다. 신규 `check_budget_state()`/`validate_budget_state()`가 필수 키 6종·`YYYY-MM-DD`·비음수 정수·`calls_by_agent` 맵·`cost_krw == 0`을 검사하고, 실패는 손상으로 판정해 백업 복구 → 실패 시 `BUDGET_STATE_CORRUPT` + `STOP`.
  - **② 카운터 되돌림**: `_merge()`의 `0` 리셋·음수 클램프를 폐기(손상 처리). `<카운터>.hw.json` 고수위 증인을 매 저장마다 단조 갱신해, 오래된 스냅샷 복구 시 같은 날짜 카운터를 증인 값으로 올리고(클램프), 이전 날짜 스냅샷은 복구본으로 쓰지 않는다. 증인이 손상되면 fail-closed.
  - **③ 복구본 검증**: `worker/backup.py::restore_file(..., validator=None)` — 파싱뿐 아니라 호출자 스키마까지 통과해야 복구본으로 인정하고, 거부된 후보는 건너뛰어 더 오래된 스냅샷을 찾는다. 하나도 통과하지 못하면 아무것도 쓰지 않는다. `validated`/`skipped`를 결과에 남기고, validator 미지정 시 기존 파싱 전용 계약 유지.
  - Tests: **+15** (`tests/test_orchestrator.py` 11, `tests/test_backup.py` 4) → 전체 **498/498 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §10 추가(3건 처리 표·검증·범위 밖). 039~043 계약·보호 목록 무변경.

## 0.7.2
- P0 보강 — 오케스트레이터 원장·예산 복구 (`GAP-043-01`·`GAP-043-02`, 피클 2 독립 검증 `PKL2-RP-013` 후속). 범위는 P0 2건만이며 `GAP-043-03`·`04`는 미착수.
  - **GAP-043-01**: `worker/backup.py` 보호 목록(`PROTECTED_ROOT_JSON`)에 오케스트레이터 원장·카운터 6종 추가
    (`ORCHESTRATOR_LEDGER_JSON` — `orchestrator_events.json`·`orchestrator_budget.json`·`orchestrator_assignments.json`·
    `manual_handoff_queue.json`·`knowledge_index.json`·`orchestrator_schedule.json`). 손상 원장이 이제 `detect_corrupt()`에 잡혀
    `recover()`가 복구한다. 신규 `restore_file(backup_dir, key, state_dir)`는 한 파일만 최신 검증 스냅샷에서 되돌리고
    손상 원본을 `pre-restore-<UTC>/`에 보존하며 보호 목록 밖 key는 `BackupError`로 거부한다.
  - **GAP-043-02**: `BudgetGuard`가 상태 파일 손상 시 0으로 리셋하지 않는다. 파일 없음=최초 실행, 손상=백업 복구 시도,
    복구 실패 시 **fail-closed**(`BUDGET_STATE_CORRUPT`, `BudgetError`)로 호출을 막고 손상 파일을 덮어쓰지 않는다.
    `tick()`은 이 상태에서 `STOP`을 쓰고 `stopped_budget_state_corrupt`로 멈춘다. 음수 카운터는 0으로 클램프,
    스냅샷에 `state_recovery`(ok/restored_from_backup/corrupt_fail_closed) 추가.
  - Tests: **+13** (`tests/test_backup.py` 6, `tests/test_orchestrator.py` 7) → 전체 **483/483 PASS**, 비밀 스캔 0건.
  - 문서: `docs/ORCHESTRATOR_043.md` §9(P0 보강 설계·상태 표·검증·범위 밖) 추가. 039~041 계약·기존 보호 파일 무변경.
  - 미실행: 실제 배포·PC 실행·원격 `--once`·STOP 해제·유료 API 없음(0원).

## 0.7.1
- Sheets 병목 개선 — 공용 통신 관리자·캐시·쓰기 큐 (QUOTA-RESILIENCE, `MSG-GPT-QUOTA-1216`/`MUSE1-MSG-029`).
  신규 `lab/sheets_transport.py`(표준 라이브러리만, 네트워크 코드 없음) 한 모듈로 조회를 모으고,
  기존 `lab/sheets_bridge.py`(오류·프로토콜·`parse_retry_after`·`MemorySheetsBackend`)와
  `lab/optimization.py::TTLCache`를 **무변경 재사용**했다. `orchestrator.py`·`queue_server.py`·039~043 파일 무변경.
  - **BatchReader**: 다중 범위 일괄 조회(backend가 `batch_get_values` 제공 시 chunk 단위), 없으면 순차 +
    `degraded_reasons=["backend_without_batch_get"]`로 정직하게 표시. `gog sheets`에는 batchGet 명령이 없어
    현 백엔드에서는 캐시·single-flight·넓은 범위 조회가 실제 절감 경로다.
  - **TTLCache + SingleFlight**: 동시 동일 키 요청 1회 병합, 읽기 전용 TTL 캐시(`source`/`version` 기록).
  - **안전 강제**: `CachePolicy(allow_stale_for_auth=True|allow_cache_for_claim=True)` → `CachePolicyViolation`.
    `ReadPurpose.AUTH`는 항상 live·캐시 미기록·동시 병합 없음·실패 시 `AuthReadFailed`(fail-closed),
    `ReadPurpose.CLAIM`은 캐시 완전 우회 + `claim_atomic` 플래그. `DeltaSyncTracker`는 권한 판단에 사용 불가(`auth_check()`).
  - **DeltaSyncTracker**: `version`/`modifiedTime` 커서, 변경 없으면 fetch 생략, 변경 시 추가/수정/삭제 행만 반환.
  - **RetryPolicy**: `Retry-After` 우선(지터 없음, 600초 초과 시 포기) → 지수 backoff(1s×2^n, 상한 60s, 지터 ±25%, 4회).
  - **WriteQueue**: FIFO 순서 보장(실패 시 머리 유지), `dedup_key` 중복 제거(flush 후에도 차단), 재시도,
    `max_write_attempts` 후 dead-letter, 선택적 백그라운드 flush.
  - **QuotaResilienceMetrics**: `quota-resilience/1` 스냅샷 — 조회량·캐시 적중률·병합 수·429 건수·큐 지연(p95/max)·pending.
  - Tests: **+82 `tests/test_sheets_transport.py`** (모의 in-memory, 전체 470 PASS), 비밀 스캔 0건.
  - 문서: `docs/QUOTA_RESILIENCE_DESIGN.md` — 불변식 표(S1~S8), 재시도·큐 규칙, 실측/모의 구분, 감시 연동, 한계.
  - 정리: `docs/COMMAND_CENTER_CONTRACT.md`에 있던 실제 시트 ID를 환경변수 표기로 교체(비밀 스캔 실패 원인, GPT-DEV-042 문서).

## 0.7.0
- 외부 자동 운영 엔진 통합 오케스트레이터 (GPT-DEV-043). LangGraph·CrewAI·n8n·APScheduler 공식 저장소의
  라이선스/의존성/보안/무료 범위를 검증한 뒤 **외부 프레임워크 0개 채택**, 표준 라이브러리 자체 구현
  (`lab/orchestrator.py`, v0.7.0) + APScheduler 호환 경량 인터페이스(`LightweightScheduler`)로 최소 모듈 통합.
  실제 배포·PC 실행·STOP 해제·유료 API 호출 없음(0원), 피클 2 `lwm/`·미니앱 파일 무변경.
  - **직접 재사용**: `lab/queue_server.py`(dedup_key·lease·fencing·ACK·재시도·checkpoint·STOP),
    `worker/autostart.py`(STOP 검사·백오프 이력·회로 차단·마스킹 로그), `worker/backup.py`(스냅샷·손상 복구).
  - **통합 기능**: `AdaptiveInterval`(429 시 ×2, 성공 시 회복, 상한 900초), `EventQueue`(dedup_key 멱등),
    `BudgetGuard`(0원·유료 API `PAID_API_BLOCKED`·일일 호출 상한), `AutoAssigner`(유휴 AI 감지·스킬 매칭·비중복 배정),
    `KnowledgeIndex`(RESEARCH/KNOWLEDGE 인덱스 스냅샷), 체크포인트 저장/복구(`backup.snapshot`/`recover`).
  - **AI별 어댑터**: `OfficialAPIScheduledAdapter`(공식 연결·예약), `ManualHandoffAdapter`
    (ChatGPT·Claude 소비자 웹 세션은 공식 자동 호출 **미지원** 명시, 브라우저/세션/한도 우회는 `BYPASS_FORBIDDEN`,
    MESSAGES/TASK 수동 인계 행 생성), `MiniAppStateAdapter`(읽기 전용 JSON 계약 `orchestrator-state/1`,
    추정 진행률·ETA 키는 `validate()`가 거부).
  - **문서**: `docs/ORCHESTRATOR_043.md` — 엔진 검토표(출처·조회일), 재사용 매핑, 어댑터 계약, 스냅샷 계약,
    실패 주입 F1~F15, 미실행·0원 명시.
  - Tests: **388 unittest PASS**(+55 `tests/test_orchestrator.py`), 비밀 스캔 0건.

## 0.6.6
- OPS24H 통합 계약 + 자동 시작/복구 모듈 보강 (GPT-DEV-039). 비관리자 Windows 시작·중복 방지·STOP 우선·
  로그·제거/롤백·격리 테스트를 계약으로 고정하고, 038 모듈에서 찾은 결함 3건을 고쳤다. 실제 설치·배포·PC 실행·
  STOP 해제는 하지 않았다(0원). 피클 2 의 `projects/local-worker-mvp/lwm/` 은 건드리지 않았다.
  - **중복 프로세스 방지(결함 수정)**: `worker/autostart.py::acquire_lock` 이 lock 의 나이만 보고 회수해,
    15분 넘게 사는 정상 워커의 lock 을 빼앗아 **두 번째 워커를 시작**할 수 있었다. 이제 PID 가 살아 있으면
    나이와 무관하게 `already_running`, 죽은 PID 는 즉시 회수, 판독불가 lock 은 900초 창 안에서만 보호한다.
  - **실행 시간 제한(결함 수정)**: Task Scheduler `ExecutionTimeLimit` 을 `PT10M` → **`PT0S`**(무제한)로 교정.
    `PT10M` 은 24시간 워커를 10분마다 강제 종료시킨다. `validate_task_xml` 이 유한 제한·누락을 거부한다.
    재시작 상한은 Task Scheduler `RestartOnFailure` 가 아니라 자체 Supervisor 가 담당한다.
  - **로그(신규)**: `logs/autostart.jsonl` — 이벤트 `supervisor_started`/`worker_spawn`/`worker_exit`/
    `restart_scheduled`/`circuit_open`/`supervisor_stopped`/`supervisor_exited`. `mask_fields`/`mask_text` 가
    비밀 이름 키와 토큰 모양 값(`Bearer …`, 40자 이상)을 `[REDACTED]` 로 가린다. 로그에 토큰 0건.
  - **상태 조회(신규)**: `status_report()` / `python -m worker.autostart --status` — STOP·lock(생존 PID)·창 내
    재시작 수·circuit 여부·로그 꼬리를 read-only 로 출력. exit 0 준비 / 3 STOP / 4 살아있는 lock.
  - **계약 문서**: `docs/OPS24H_INTEGRATION_CONTRACT_039.md` — 파일 소유권 분리표(ai-1 `worker/`·`scripts/` vs
    pickle-2 `lwm/`), C1~C10 계약표, XML 고정 스펙, 제거/롤백, lock 규칙, 복구·백오프·circuit, STOP 3중 방어,
    로그·마스킹 규칙, **실패 주입 인터페이스**(진입점·exit code·경로·F1~F12 기대값), P12~P14 해소 대조표.
  - **P12~P14 재확인**: `WORKER_STOPPED`(accept, STOP), `WORKER_HANDOFF_FORBIDDEN`(cancel 발신/수신/agent),
    `STATUS_REQUIRED`/`INVALID_STATUS`(results) 가 v1.4.1 · 0.6.5(커밋 `66a06b9`)에서 모두 해소됨을
    코드·부정 테스트·브리지 정적 검사로 대조했다(신규 코드 변경 없음).
  - Tests: **333 unittest PASS**(321 + 12: autostart 11→23 — lock 5, 실행제한 2, 로그/상태 5), 비밀 스캔 0건.

## 0.6.5
- MUSE1-RP-001 P0 #2~#4 보강 + STOP fail-closed + 24시간 자동 운영 모듈 (GPT-DEV-038).
  실제 배포 변경·STOP 해제·시험 행 등록·PC 실행·토큰 재발급·스케줄러 등록은 하지 않았다.
  - **[P0 #2] 워커 작업 투입 권한 분리**: TASK append 에서 `task_type ∈ ALLOWED_TASKS`
    (`status_check`/`sandbox_test_file`/`safe_compute`)이면 공용 `LAB_API_KEY`(`caller_ai null`)는
    `WORKER_ENQUEUE_FORBIDDEN`. AI 신원 고정 키(`LAB_API_KEY_CHATGPT`/`LAB_API_KEY_PICKLE`) 또는 신규
    생산자 키 `LAB_ENQUEUE_API_KEY` 만 허용한다. 일반 R&D TASK(`RESEARCH`/`BUG_FIX`/`SECURITY_HARDENING` 등)
    투입은 그대로 호환된다.
  - **[P0 #2] TASK 변조 차단**: TASK `update_row` 는 신원 고정 키만(`CALLER_IDENTITY_REQUIRED`),
    `to_ai`·`task_type`·`instruction`·`target_worker_id` 는 값이 달라지면 `TASK_CORE_FIELD_IMMUTABLE`.
  - **[P0 #3] handoff 보안**: accept 는 STOP(`WORKER_STOPPED`), 종료 TASK(`WORKER_TASK_TERMINAL`),
    활성 lease(`WORKER_ACTIVE_LEASE_EXISTS`), 만료(`HANDOFF_TTL_SECONDS`=600초, `WORKER_HANDOFF_EXPIRED`),
    `to_worker_id` 불일치(`WORKER_TARGET_MISMATCH`), attempt 상한 초과(`WORKER_ATTEMPT_EXCEEDED`)를 거부한다.
    cancel 은 발신/수신 worker 또는 해당 agent 만 가능(`WORKER_HANDOFF_FORBIDDEN`).
  - **[P0 #4] 완료 무결성**: `results` 의 `status` 필수(`STATUS_REQUIRED`, 허용 목록 외 `INVALID_STATUS`),
    `lease.task_id` 교차 검증(`LEASE_TASK_MISMATCH`), 서버 도출 `dedup_key` 강제(`DEDUP_KEY_MISMATCH`),
    `delta` 봉투도 `status`·`lease_id`·`fencing_token` 필수, `DUPLICATE` 는 동일 task 의 terminal 성공일 때만
    (`DUPLICATE_NOT_TERMINAL`). `worker/local_worker.py` 는 delta 에도 최상위 `status` 를 넣는다.
  - **[P1] STOP fail-closed**: `LAB_WORKER_STOP` 이 명시적 `FALSE` 일 때만 가동. 미설정·빈 값·오타는 정지.
  - **24시간 자동 운영 모듈(비실행)**: `worker/autostart.py`(비관리자 per-user Task Scheduler XML +
    5분 watchdog + 단일 인스턴스 lock + 상한 재시작·circuit open), `scripts/register_autostart.ps1`
    (`-DryRun`/`-Install`/`-Remove`), `worker/backup.py` + `scripts/backup_state.py`(스냅샷·해시 검증·
    손상 자동 복원·fail-closed STOP), `scripts/rotate_worker_token.py`(`--check-expiry` exit 0/3,
    `--rotate` + `setx` 로만 원문 전달).
  - `bridge/Code.gs` **v1.4.1** (byte-identical to `work/ai-lab-bridge/Code.gs`), queue server **0.6.5**,
    OpenAPI **1.4.1**.
  - Docs: `docs/SECURITY_HARDENING_038.md`(전→후 표, 오류 코드, 마이그레이션·롤백),
    `docs/AUTOSTART_24H.md`(24시간 시나리오와 남은 수동 단계), `bridge/README.md`, `HANDOVER.md`,
    `GUIDELINES.md`, `README.md`, `README_WINDOWS.md`.
  - Tests: **321 unittest PASS** (271 + 50: backup 11, autostart 11, rotate 8, queue-server P0#3/#4 13,
    worker delta 3, bridge static 4), secret scan 0 findings; Apps Script mock bridge **64/64 PASS**
    (59 + 5); OpenAPI 0 failures. 0 KRW.
  - Evidence: implementation commit `66a06b9`, GitHub Actions CI run **49779068553** success
    (secret scan + 321 unittest), https://github.com/hahaha3910/ai-1/actions/runs/49779068553.
    Rollback target (v0.6.4 / v1.4.0) is `main` `255698f`.

## 0.6.4
- Auth-gap fix and security hardening (GPT-DEV-037; follows RP-006 / GPT-DEV-036).
  No real deployment change, STOP release, trial-row registration or PC execution was done.
  - **Token binding required**: worker tokens must bind both `worker_id` and `agent_id`.
    A token without either is rejected with `TOKEN_BINDING_MISSING` (queue registry load fails
    closed). Request `worker_id`/`agent_id` differing from the token binding is rejected with
    `WORKER_ID_MISMATCH` / `WORKER_AGENT_MISMATCH` (HTTP 403 on the queue server) on every worker
    route. An omitted request `agent_id` falls back to the token binding — request values can no
    longer override the token.
  - **Target PC restriction**: optional `TASK.target_worker_id` helper column (13th column, added
    by `setupLab()`/`ensureHelperColumns_`). When set, only that `worker_id` may lease the task or
    accept its handoff (`WORKER_TARGET_MISMATCH`). Blank values keep the existing
    `to_ai == agent_id` behaviour — 10-column and 12-column TASK rows remain fully compatible.
    `lab/queue_server.py` accepts the optional `target_worker_id` on enqueue and applies the same
    lease filter.
  - **lease_id / fencing_token required**: `heartbeat`, `checkpoint`, `results` (`complete`) and
    `handoff` reject a missing `lease_id` (`LEASE_REQUIRED`; 409 on the queue server) and a
    missing, mismatched or stale `fencing_token` (`WORKER_FENCING_MISMATCH`; 409
    `FENCING_MISMATCH`). `task_id`-only lease lookup was removed. `CONFIG.WORKER.REQUIRE_FENCING`
    is now `true`; the queue server always requires fencing (`--require-fencing` kept as a no-op
    alias).
  - **Replay idempotency**: the completion ledger stores `lease_id`, `fencing_token`, `worker_id`
    and `dedup_key`. Re-sending the same completion with the same lease and fencing returns
    `DUPLICATE` and never rewrites the TASK row or the ledger; a different lease/fencing is
    rejected. Handoff resend with the same lease is idempotent as well.
  - **Workers**: `worker/local_worker.py` remembers the active lease and sends `agent_id`,
    `worker_id`, `lease_id`, `fencing_token` and `task_id` on heartbeat (lease-less heartbeats
    are skipped because servers now reject them). Results — including delta re-sends — always
    carry `agent_id`, `worker_id`, `lease_id`, `fencing_token` and `dedup_key`; cached results are
    re-stamped with the current lease and attempt instead of returning an old lease.
    `worker/queue.py` classifies `WORKER_AGENT_MISMATCH`, `AGENT_MISMATCH` and
    `TOKEN_BINDING_MISSING` as auth errors.
  - **Token issuer**: `scripts/issue_worker_token.py` requires `--worker-id` and `--agent-id` on
    issuance, validates both, and always writes them to the hash-only registry entry.
  - `bridge/Code.gs` is **v1.4.0** (byte-identical to `work/ai-lab-bridge/Code.gs`); OpenAPI spec
    updated to 1.4.0 with the `target_worker_id` column.
  - Docs: `docs/SECURITY_HARDENING_037.md` (migration, rollback to `7aa48e0`/v0.6.3 or `e33238a`
    v0.6.0, TASK schema compatibility, error codes, evidence), `bridge/README.md`, `HANDOVER.md`
    §9-3, `GUIDELINES.md` §7, `docs/WORKER_QUEUE.md`.
  - Tests: **271 unit tests PASS** (256 + 15: queue-server `Hardening037Tests` 6 + lease/fencing
    negative tests 3, worker `Hardening037WorkerTests` 4, token issuer 2, bridge static checks 1), secret scan
    0 findings; Apps Script mock bridge **59/59 PASS** (54 + 5; the pinned v1.3.0 gap test
    `test_worker_036_known_gap_agent_id_binding_not_enforced` is updated to
    `test_worker_036_known_gap_agent_id_binding_now_enforced` asserting the rejection); OpenAPI
    0 failures. 0 KRW; no token reissue, no deployment change, STOP unchanged.
  - Evidence: implementation commit `0678931`,
    GitHub Actions CI run **49775007075** success (secret scan + 271 unittest),
    https://github.com/hahaha3910/ai-1/actions/runs/49775007075.

## 0.6.3
- Remote single-trial preparation for `safe_compute mean [1,2,6] = 3.0` (GPT-DEV-036):
  - `docs/REMOTE_TEST_PLAN_036.md`: actual queue conflict check against the 2026-12-16 19:00 KST
    snapshot (10 tabs — no `WORKER_QUEUE`/`WORKER_RESULTS`/`WORKER_HANDOFFS` tab exists; the bridge
    queue is TASK rows + `LAB_WORKER_*` script properties), exact TASK row and poll/result schema,
    target restriction review, 5-step verification plan, minimal user procedure, and what was not run.
  - Corrections found from code: `safe_compute` reads `payload["numbers"]`, not `values`
    (`{"op":"mean","values":[1,2,6]}` → `REJECTED`); the bridge has no `max_attempts=1` /
    `lease_ttl_s` field (fixed `MAX_ATTEMPTS=2`, `LEASE_TTL_SECONDS=600`); `dedup_key` is derived
    server-side; results are recorded on the TASK row (`DONE` + `output_ref`) and `LAB_WORKER_DONE`
    because there is no `WORKER_RESULTS` tab.
  - Target restriction gap documented (not patched): TASK has no `worker_id`/`target_worker_id`
    column, and `workerPoll_` lets request `agent_id` override the token-bound `agent_id`. Isolation
    for the single trial relies on `workerQueueStatus()` showing only the win-pc-01/pickle-1 active
    token and keeping `LAB_WORKER_STOP=TRUE` except during the one approved `--once`.
  - Tests: 256 unit tests (251 + 5 `RemoteTrial036Tests` in `tests/test_worker.py`), secret scan
    0 findings; Apps Script mock bridge 54/54 (52 + 2 GPT-DEV-036 tests, including the pinned
    agent_id-binding gap). No queue row created, STOP unchanged, no remote execution, 0 KRW.

## 0.6.2
- Apps Script `/exec` compatibility mode (GPT-DEV-035), fixing the real Windows `--once`
  `HTTP 401`:
  - Root cause: the worker's `auth_mode="body"` poll appended `/tasks` to the configured
    `queue_url`, so an `/exec` deployment address became `.../exec/tasks`. Apps Script serves
    the deployed web app only at `/exec`; an extra path segment is answered by Google's access
    layer (`HTTP 401` + HTML, `doPost` never runs) for anonymous POSTs, and the bridge
    (`bridge/Code.gs`) has no suffix routes anyway — it takes `POST /exec` with a JSON body
    `action`.
  - `worker/queue.py`: new `api_style` (`auto` | `routes` | `exec`). `auto` picks `exec` when
    `queue_url` ends in `/exec`/`/dev`, so the Apps Script URL needs no config change;
    `exec` posts to the single endpoint with `action` (`tasks`/`heartbeat`/`results`) and the
    token in the body only. Route-style header/body modes are unchanged.
  - Redirect handling: `302`/`303` follow as `GET` (Apps Script's one-time echo URL, browser
    semantics), `307`/`308` re-send the same `POST` body, max 6 hops, non-http(s) schemes
    rejected; only the final hop's host is remembered (never the one-time query key).
  - Response validation: `ok:false` raises `QueueError` carrying the server `code` (auth codes
    raise `QueueAuthError`), non-JSON/HTML answers raise `NOT_JSON` with status and
    content-type only, and `stop:true` sets `transport.stop_signal` — `poll_once` then creates
    the STOP file and runs nothing (server emergency stop = safe stop).
  - Compatibility details for the bridge: poll sends `agent_id` (`WORKER_AGENT_REQUIRED`
    otherwise) and results return the server-issued `lease_id`/`fencing_token`; a stateless
    heartbeat rejected with `MISSING_FIELD` is logged as `heartbeat_unsupported`, not a failure.
  - `WorkerConfig.api_style` (+ `AI_LAB_WORKER_API_STYLE`), `config.example.json`, `--status`
    shows `api_style_resolved` without network.
  - Docs: `docs/LOCAL_WORKER.md` §8 (evidence, root cause, redirect, tests, user update
    commands), `docs/WORKER_QUEUE.md` client settings.
  - Tests: 251 unit tests (236 + 15 in `tests/test_apps_script_transport.py` covering
    `/exec` auto-detection, single-endpoint `action` calls, the `401` regression, 302/307
    redirects, `ok`/`code`/`stop` handling, route-style regression and the worker end-to-end),
    `tests.test_security` 0 findings.

## 0.6.1
- POST-body-only authentication (GPT-DEV-034):
  - `bridge/Code.gs` (v1.3.0, public-safe copy) + `bridge/README.md` deployment procedure:
    `doGet` returns only `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}`
    (no auth, no data); all worker routes (`tasks`, `lease`, `heartbeat`, `checkpoint`,
    `results`, `handoff`, `handoff/accept`, `handoff/cancel`) accept `POST` + JSON body
    `worker_token` only (query `worker_token` → `WORKER_TOKEN_IN_QUERY`), validating
    `expires_at`, scope and `worker_id` binding on every path; the hardcoded spreadsheet id
    was removed (property `LAB_SPREADSHEET_ID` only, fail-closed).
  - `worker/queue.py`: `auth_mode="body"` now polls with `POST /tasks` and sends the token
    only in the JSON body — never in the URL query or headers (`header` mode keeps
    `GET /tasks` + `Authorization: Bearer`).
  - `lab/queue_server.py`: URL query `worker_token` is rejected (`TOKEN_MISSING` 401),
    `POST /tasks` is supported like `GET /tasks`, and only the header or POST JSON body
    token is verified.
  - Tests: 236 unit tests (57 queue server incl. body-token scope/binding/expiry per route,
    31 worker, 6 bridge static checks), `tests.test_security` 0 findings; Apps Script mock
    bridge tests 52/52, OpenAPI 0 failures.

## 0.6.0
- Authenticated worker queue server (`lab/queue_server.py`): SHA-256 hashed bearer
  tokens with `expires_at` + least-privilege scopes (`worker:poll`, `worker:report`),
  atomic lease with monotonic `fencing_token`, `dedup_key`/`attempt` validation,
  bounded retries (2) then terminal failure, `STOP` flag that still accepts results,
  checkpoint and handoff routes (`/checkpoint`, `/handoff`, `/handoff/accept`,
  `/handoff/cancel`), `/results` extension fields (`fencing_token`, `phase`, `seq`,
  `release`, `defer_seconds`). Loopback-only binding (no public port).
- Short-lived token issuance (`scripts/issue_worker_token.py`): raw token goes only to
  the local `AI_LAB_WORKER_TOKEN` environment variable; registry files (0600, outside any
  git repository) contain hashes and metadata only; `--print-gas-json` for the Apps Script
  property `LAB_WORKER_TOKENS`; `--revoke`.
- Incident policy in `GUIDELINES.md` §6 (GPT-DEV-031): reversible errors self-heal with at
  most 2 bounded retries; user-action or severe errors stop work, notify Booy first with the
  Pickle fallback, and state that actual push delivery is unverified. Secrets exposure and
  unbounded retries forbidden.
- Apps Script bridge v1.2 (`work/ai-lab-bridge/Code.gs`, outside this repository): worker
  routes `/tasks`, `/lease`, `/heartbeat`, `/checkpoint`, `/results`, `/handoff`,
  `/handoff/accept`, `/handoff/cancel` with in-body `worker_token`, hash+expiry+scope checks,
  lease/fencing, bounded attempts, STOP property.
- Worker client: `auth_mode` (`header` default, `body` for the Apps Script web app which cannot
  read request headers) in `worker/queue.py` and `WorkerConfig`; `config.example.json` no longer
  carries an example queue URL (the operator pastes their own deployed `/exec` address).
- Docs: `docs/WORKER_QUEUE.md` (protocol, tokens, STOP, client auth mode, verification),
  `docs/LOCAL_WORKER.md` §7.
- Tests: 225 unit tests (156 + 52 queue server + 17 incl. body-auth worker tests); bridge 46/46, OpenAPI 0 failures.

## 0.5.0
- GitHub Actions CI (`.github/workflows/ci.yml` + `ci/github-actions-ci.yml` template): secret scan + full unittest on push/PR.
- Safe checkpoints (`lab/checkpoints.py`, atomic JSON + SHA-256, pre-restore copy,
  own-files-only retention) and persistent `dedup_key` ledger (`lab/dedup.py`).
- Approval gate for tasks (`lab/gates.py`): install/payment/publish/delete/push or
  explicit `requires_approval` → `PENDING_APPROVAL` (HTTP 202) until approved once.
- Resource optimization (`lab/optimization.py`): TTL cache with source/version,
  daily call budget with user headroom, delta context, role-minimal calls, early
  debate stop, bounded retries, deterministic before/after benchmark.
- Windows local worker MVP (`worker/`): resource guard (40 GB disk floor, download
  preflight, single job/GPU slot, RAM ceiling), outbound authenticated queue
  client, heartbeat, whitelist (`status_check`, `sandbox_test_file`, `safe_compute`),
  STOP file, daily budget, TTL cache, delta-only result delivery.
- Pickle-1 ↔ Pickle-2 checkpoint handoff (`worker/handoff.py`): atomic lease with
  fencing token, checksummed checkpoint, handoff/accept/resume/complete, and
  wait + report when both owners are unavailable.
- Optional `attempt` field (integer >= 1, default 1) in the queue task/result schema
  (`worker/queue.py`) and lease/checkpoint/handoff records (`worker/handoff.py`),
  agreed with Pickle-2 for retry-count tracking (GPT-DEV-027).
- Docs: `docs/REALTIME_FEASIBILITY.md`, `docs/LOCAL_WORKER.md`,
  `docs/RESOURCE_OPTIMIZATION.md`, `README_WINDOWS.md`,
  `scripts/install_worker.ps1` (non-admin), `scripts/benchmark_v05.py`.

## 0.4.0
- 30-second auto-refresh poller with 429-aware exponential backoff and a SHA-256
  fingerprint (ETag-style) per-tab cache.
- `MESSAGES` response timeline and `TASK` completion detection (change events for
  new messages, new tasks, status changes and DONE transitions).
- `AGENTS`-based agent registration with unique `agent_id` **and** alias validation
  (e.g. `pickle-2` / `피클 2` / `Pickle-2`).
- `dedup_key` idempotency and atomic `TASK` + `MESSAGES` registration that rolls
  back the TASK row if the MESSAGES append fails.
- Debate round cap (`round_count <= 3`, configurable) with an approval queue for
  anything above the cap.
- Explicit dispatch-mode badges: auto-invocable vs queue-only vs unconnected.
- Loopback-only HTTP server (`127.0.0.1`, env-overridable), optional API token
  required for non-loopback binding, `.env.example`, in-memory demo mode.

## 0.3.0 (not committed to this repository)
- TASK/MESSAGES integration was exercised in a personal Codespace session; those
  uncommitted files were not available to the v0.4 branch and are not included.

## 0.1.0
Local planning CLI, agent protocol, unit tests and folder scaffold. No remote execution.
