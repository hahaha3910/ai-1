# PC 화면 관찰(D) 수집기·어댑터 격리 선행 개발 (`feat/d-collector-prep-1221`)

> **기준**: `origin/main@0bddb7a` (무변경) · 격리 브랜치 `feat/d-collector-prep-1221`  
> **상태**: 합성(모의) 수집기·어댑터 경계·진단 CLI·관제센터 전달 포맷터·단위/통합 테스트 완료(+ `PKL3-RP-058` P3 정리 F-09·F-10·F-11·F-03, `PKL3-RP-059` 잔여 F-04~F-08 오프라인 계약·가드 보강, `PKL3-RP-063` P3 4건 보강 및 F-05 인메모리 범위 문서화). 실제 Windows PC 접근·캡처·조작·시험 실행 0, `STOP=TRUE` 유지, 외부 전송 0, 비용 0원.  
> **목적**: D-PREP-01~03(`PKL1-RP-D-PREP-01`, `PKL2-RP-044`, `PKL3-RP-052`)이 지적한 "실제 Windows UIA/OCR 수집기·`pc_assist` 진입점 부재(C-01)"의 선행 코드로, Windows 전용 호출부를 어댑터 프로토콜 뒤로 격리하고 안전 경계 핵심 로직·운영 진단 진입점·관제 로그 포맷을 순수 Python으로 완성했다.

---

## 1. 모듈 구성

| 파일 | 역할 |
| --- | --- |
| `lab/pc_assist/collector_adapters.py` | `DesktopAdapter` 프로토콜(runtime_checkable), `AdapterStatus`, `WindowDescriptor`, `AdapterCapture`, `WindowsUiaOcrAdapter`(fail-closed 스텁). 상태 코드 `OK`, `STOP_ACTIVE`, `UNAVAILABLE_OFFLINE`, `WINDOW_NOT_FOUND`, `INVALID_INPUT`. |
| `lab/pc_assist/synthetic_adapter.py` | 합성 창 이벤트 모델 `SyntheticWindowEvent`와 결정적 `ScriptedDesktopAdapter`. 프레임은 명시적 `advance()`/`set_frame()`으로만 이동하며 `is_live() is False`. |
| `lab/pc_assist/collector.py` | 순수 Python 핵심 로직: `CollectorPolicy`, `CollectorRunConfig`(재시작 `after_restart` 항상 STOP=TRUE·동의 없음), `ScreenObservationCollector`, `CollectionRateLimiter`(슬라이딩 창 + 원자적 `reserve`/`commit`/`cancel` 슬롯 예약), `masked_event_fingerprint`, `sanitize_observation_text`, `is_sensitive_descriptor`, `DiscardingLocalSink`. 퍼센트 안전 마스킹/재바인드 유틸 `ensure_percent_safe_mask_binding`, env STOP 헬퍼 `env_stop_state`/`env_stop_signal_active`. |
| `lab/pc_assist/collector_cli.py` | 진단 CLI: `--status --json`(어댑터 가용성·STOP 기본 잠금·환경/의존성·원문 비보관 정책), `--dry-run-synthetic --json`(내장 합성 시나리오 통계). 실캡처 인자 조합은 `STOP_ACTIVE`로 거부. `--work-dir`는 `--status`와 `--dry-run-synthetic` 모두의 STOP 파일 점검 디렉터리. |
| `lab/pc_assist/command_center_bridge.py` | `COMMAND_CENTER` 전달 포맷터(순수 함수): `build_command_center_event`, `validate_command_center_event`, `serialize_command_center_event`, `serialize_command_center_ndjson`, `mask_window_label`, `contains_sensitive_pattern`, `mask_sensitive_text`(퍼센트 안전·단독 import 대응), `CommandCenterGuardError`. |
| `lab/pc_assist/stop_markers.py` | 읽기 전용 커스텀 STOP 마커 해석(F-04): `<work_dir>/config.json`의 `stop_file`(절대경로 그대로·상대경로 work_dir 기준·`..` 거부, worker `resolve_stop_file` 규칙)과 관례상 2차 마커 `HALT`를 검사한다. 손상·과대·잘못된 config는 fail-closed STOP. `normalize_work_dir`가 `os.PathLike`(예: `pathlib.Path`)를 `os.fspath`로 문자열화한다(P3-1). 파일 쓰기·네트워크·OS 캡처 0. |
| `tests/test_pc_assist_collector.py` | 단위·통합 테스트 70건(기존 64 + `PKL3-RP-063` P3 회귀 6). 전부 합성 입력·임시 폴더만 사용. |
| `tests/test_pc_assist_collector_cli.py` | CLI·포맷터 테스트 39건(기존 37 + F-04~F-08 상태/드라인 2; 서브프로세스 CLI 실행, STOP 강제, 관제 포맷터 원문 비유출, 민감값 차단, 정적 API 가드). |

기존 `lab/pc_assist/observer_poc.py`(`main@0bddb7a`, sha256 `051d29a8…`)는 **수정하지 않았다**. 수집기는 `observer_poc`의 `ObservationSession`, `EgressGate`, `observe_and_prepare_egress`, `deliver_egress_payload`, 마스킹·민감 창 목록만 재사용한다.

---

## 2. 어댑터 경계 (`collector_adapters.py`)

- `DesktopAdapter` 프로토콜 메서드: `adapter_name()`, `is_live()`, `availability()`, `list_windows()`, `capture_window(window_id)`.
- `WindowsUiaOcrAdapter`는 **OS 호출 0건의 스텁**이다. `pywinauto`/`uiautomation`/`winocr`를 import하지 않고(정적 테스트로 고정), `importlib.util.find_spec`로 존재 여부만 확인한다.
- 판정 순서(항상 fail-closed):
  1. STOP 활성(`is_stop_active`: 세션 플래그 엄격 `False`만 해제, `PC_ASSIST_STOP`, `stop_checker`, `worker.autostart.stop_present`) → `STOP_ACTIVE`
  2. 비-Windows 플랫폼 → `UNAVAILABLE_OFFLINE` / `NOT_WINDOWS`
  3. 의존 패키지 부재·탐침 예외 → `UNAVAILABLE_OFFLINE` / `MISSING_DEPENDENCY:<name>`·`DEPENDENCY_PROBE_FAILED`
  4. Windows + 의존 패키지 모두 존재해도 이 선행 단계에서는 실캡처 미구현 → `UNAVAILABLE_OFFLINE` / `LIVE_CAPTURE_NOT_IMPLEMENTED`
- 따라서 실제 Windows에서도 `STOP` 해제·별도 승인 전에는 `STOP_ACTIVE` 또는 `UNAVAILABLE_OFFLINE`만 반환한다.
- `ScreenObservationCollector`는 `policy.allow_live_adapter` 기본 `False`이므로 `is_live() is not False`인 어댑터를 `LIVE_ADAPTER_BLOCKED`로 거부한다.

---

## 3. 수집 파이프라인 (`ScreenObservationCollector.collect_once`)

1. **중단 상태 검사**: 한 번 `BLOCKED`된 수집기는 자동 재개하지 않는다(같은 이유로 계속 `BLOCKED`).
2. **STOP 신호(fail-closed)**: 세션 플래그(엄격 `False`만 해제) · 환경변수 `PC_ASSIST_STOP`·`STOP`(비어 있지 않고 `0`/`false`/`no`/`off`가 아닌 모든 값) · `stop_checker`(엄격 `False`만 통과) · `<work_dir>/STOP`(파일·디렉터리·dangling symlink·손상 파일)과 temp 대체 마커 · `<work_dir>/config.json`의 커스텀 `config.stop_file`(예 `HALT`) 및 2차 마커 `<work_dir>/HALT`(`PKL3-RP-059` F-04). `STOP=TRUE` 같은 일반 환경변수도 수집기를 차단한다(`PKL3-RP-058` F-03).
3. **세션 게이트**: `session.validate(selected_window_id, now_ts)` — `STOP_ACTIVE` > `CONSENT_REVOKED` > `CONSENT_REQUIRED` > `INDICATOR_REQUIRED` > `INVALID_WINDOW_TITLE` > `INVALID_TTL`/`INVALID_TIMESTAMP` > `CLOCK_SKEW_BLOCKED` > `SESSION_EXPIRED` 순. STOP 재확인 1회 추가.
4. **어댑터 게이트**: `is_live()`·`availability()` 검사. `UNAVAILABLE_OFFLINE`·`STOP_ACTIVE`는 그대로 차단 사유가 된다. `allow_live_adapter=True`로 실 어댑터를 허용하더라도 `require_window_binding`·`require_console_session`이 모두 켜져 있지 않으면 `LIVE_ADAPTER_HARDENING_REQUIRED`로 차단한다.
5. **실시간 잠금 신호 필수(D-PREP C-04/C-10)**: `lock_checker`가 없으면 `LOCK_CHECKER_REQUIRED`. 호출 결과는 엄격 `bool`만 허용하며 `True`·비-bool·예외는 `WORKSTATION_LOCKED`. `gate`와 `deliver` 양쪽에 같은 `is_locked=False`·`lock_checker`를 넘긴다.
6. **시간당/일별 수집 상한(F-05, R-P-04)**: `CollectionRateLimiter`가 전달 시각을 슬라이딩 창(1시간 3600초·1일 86400초, 경계는 strict `>`)으로 추적한다. `CollectorPolicy.max_per_hour`(기본 20)·`max_per_day`(기본 60, 0이면 전달 금지)을 넘으면 창 열거 전에 `RATE_LIMIT_HOURLY_EXCEEDED`/`RATE_LIMIT_DAILY_EXCEEDED`로 차단한다. 공유 `rate_limiter`를 넘기면 새 세션을 열어도 상한을 우회할 수 없다. 또한 전달 직전(캡처 후·게이트 전)에 `reserve()`로 슬롯을 원자적으로 예약하고 전달 성공 시 `commit()`, 차단·실패 시 `cancel()`로 반납하므로 동시에 실행되는 두 collector가 같은 `check()`를 통과해 상한을 초과하는 경합이 없다(P3-2). 예약 중인 슬롯도 `check()`·`reserve()`·`snapshot()`에 포함된다.
7. **창 필터링**: `list_windows()`에서 세션에 바인딩된 단일 `selected_window_id`만 찾는다.
   - 없음·`exists is not True` → `WINDOW_CLOSED`(+ 세션 `revoke`)
   - 제목 원문 불일치 → `WINDOW_STATE_CHANGED`
   - 민감 앱/제목/프로세스 키워드(`BLOCKED_WINDOW_KEYWORDS`, NFKC·Cf/Cc 정규화) → `SENSITIVE_WINDOW_BLOCKED`
   - 프로세스 허용목록(`CollectorPolicy.allowed_processes`) 불일치 → `PROCESS_NOT_ALLOWED`
   - 최소화 → `WINDOW_MINIMIZED`, 포커스 이탈 → `UNFOCUSED_WINDOW`, 잠금 → `WORKSTATION_LOCKED`, 오버레이 → `OVERLAY_DETECTED`
   - **창 신원 바인딩(F-06)**: `pid`·`start_time`·`module_path`·`hwnd`가 있거나 `require_window_binding=True`이면 유효성 검사(필수 누락 → `WINDOW_BINDING_REQUIRED`, 잘못된 값 → `WINDOW_BINDING_INVALID`) 후 최초 신원을 세션에 고정한다. 이후 같은 창 ID·제목이라도 신원이 다르면 `WINDOW_IDENTITY_CHANGED`로 즉시 차단한다(신원 값은 결과·통계에 출력하지 않는다). 한 번이라도 신원 필드가 제공되면 기본 정책(`require_window_binding=False`)에서도 sticky로 활성화되어, 이후 프레임이 필드를 생략하면 `WINDOW_BINDING_REQUIRED`로 fail-closed 차단한다(P3-3).
   - **RDP/WTS 원격 세션(F-08)**: `session_type`·`session_connected`·`active_console_session`·`remote_control_active`가 있거나 `require_console_session=True`이면 `session_type`은 `console`만 허용(`rdp`·`remote_session` 등 → `REMOTE_SESSION_BLOCKED`, 누락 → `REMOTE_SESSION_STATE_UNKNOWN`), `session_connected is True`·`active_console_session is True`·`remote_control_active is False`를 엄격히 요구한다. 한 번이라도 세션 필드가 제공되면 기본 정책에서도 sticky로 활성화되어 이후 생략 시 `REMOTE_SESSION_STATE_UNKNOWN`으로 차단한다(P3-3).
   - **타 창 Z-order 겹침(F-07)**: `is_occluded is True`·다른 창을 가리키는 `occluders`·목록의 다른 창이 더 낮은 `z_order`(위)로 겹치거나 기하 정보가 없으면 `OCCLUDING_WINDOW_DETECTED`, 잘못된 값은 `OCCLUSION_STATE_INVALID`. 선택 창의 `z_order`가 미상이어도 목록의 다른 창이 명시적 `z_order`를 가지면 비교를 생략하지 않고, 겹치거나 기하 미상이면 `OCCLUDING_WINDOW_DETECTED`, 잘못된 `z_order`는 `OCCLUSION_STATE_INVALID`로 fail-closed 차단한다(겹치지 않는 다른 창만 통과, P3-4).
8. **선택 창만 캡처**: `capture_window(selected_window_id)`만 호출한다. 다른 창은 목록에 있어도 캡처·전달하지 않는다. 스냅샷 유형·바인딩·민감 창·상태·상한(`max_elements`/`max_ocr_lines` → `OBSERVATION_LIMIT_EXCEEDED`)을 재검사한다.
9. **캡처 직후 재확인**: 세션 철회(`CONSENT_REVOKED`), STOP(`STOP_ACTIVE`), 실시간 잠금(`WORKSTATION_LOCKED`).
10. **기준선**: 첫 정상 프레임은 전달하지 않고 메모리 기준선으로만 보관한다(`BASELINE`).
11. **디바운스**: 마스킹·정제된 스냅샷의 SHA-256 지문(`masked_event_fingerprint`)이 직전 지문과 같고 마지막 이벤트로부터 `debounce_sec` 미만이면 `DEBOUNCED`/`DUPLICATE_EVENT`(게이트·전송 미호출). 지문은 원문 비밀값을 포함하지 않는다(전화번호 숫자가 달라도 마스킹 결과가 같으면 같은 지문).
12. **세션 전달 상한(D-PREP C-13)**: 기본 `max_deliveries_per_session=1`. 초과 시 `SESSION_DELIVERY_LIMIT_REACHED`.
13. **관찰→게이트 단일 경로**: `observe_and_prepare_egress(session, before, after, gate=..., now_ts=..., is_locked=..., lock_checker=...)`. `EGRESS_ALLOWED`가 아니면 차단 사유를 그대로 반환.
14. **전달 단일 경로**: `deliver_egress_payload(session, decision, sink, ...)`. `DELIVERED`일 때만 성공 카운트·지문·기준선·전달 시각(`rate_limiter.commit`)을 갱신한다. 기본 sink `DiscardingLocalSink`는 바이트 수와 SHA-256만 기록하고 원문을 보관하지 않는다(외부 전송 0).

모든 `BLOCKED`는 세션을 `revoke()`하므로 같은 세션 객체를 새 수집기에 넘겨도 `CONSENT_REVOKED`로 막힌다. 재개는 새 명시 동의 세션 + 별도 승인으로만 가능하다.

반환값은 읽기 전용 `MappingProxyType`이며 상태 코드·카운트·바이트 수·`payload_sha256`·`egress_seq`만 담는다. 창 제목·OCR·요소 원문은 넣지 않는다. `cost_krw=0`, `image_bytes=None`, `external_image_sent=False` 고정.

---

## 4. 진단 CLI (`collector_cli.py`)

```bash
python3 -m lab.pc_assist.collector_cli --status --json
python3 -m lab.pc_assist.collector_cli --dry-run-synthetic --json
```

- **`--status --json`** — 실PC/OS 캡처 호출 0건으로 JSON 출력:
  - `stop`: `stop_active: true`, `default_locked: true`, `release_supported: false`, `host_stop_signal_active`(`PC_ASSIST_STOP`·`STOP` 환경변수 또는 `<work_dir>/STOP` 파일 신호), `env_pc_assist_stop_set`·`env_pc_assist_stop_signal_active`, `env_stop_set`·`env_stop_signal_active`(일반 `STOP` 환경변수), `stop_file_present`, `work_dir`, `policy: "STOP_DEFAULT_LOCKED_NO_RELEASE_PATH"`.
  - `adapter`: `name: "windows-uia-ocr-stub"`, `is_live: false`, `availability: {status: "STOP_ACTIVE", reason: "STOP_ACTIVE"}`, `probe_if_stop_released`(STOP 해제 가정 시 의존성 탐침만 — `importlib.util.find_spec`, import·캡처 0), `live_capture_enabled: false`, `os_capture_calls: 0`.
  - `environment`: `platform`, `is_windows`, `python_version`, `dependencies`(`pywinauto`·`uiautomation`·`winocr` 존재 여부 bool, import 없음), `all_dependencies_present`.
  - `policy`: `raw_text_retained: false`, `raw_text_policy: "NO_RAW_TEXT_RETENTION"`, `image_bytes_policy: "ZERO_BYTE_NO_IMAGE"`, `external_send: false`, `network: false`, `cost_krw: 0`, `max_deliveries_per_session: 1`, `max_per_hour: 20`, `max_per_day: 60`, `debounce_sec: 2.0`, `require_live_lock_checker: true`, `allow_live_adapter: false`, `require_window_binding: false`, `require_console_session: false`, `allowed_processes: []`, `allowed_processes_empty_fail_closed: true`, `custom_stop_config_file: "config.json"`, `secondary_stop_markers: ["HALT"]`, `default_ttl_sec: 300`.
  - `stop`의 F-04 필드: `custom_stop_file_present`, `stop_file_config_present`, `stop_file_config_valid`, `stop_file_config_error`, `configured_stop_file`. `host_stop_signal_active`는 `STOP` 파일·환경변수뿐 아니라 커스텀 `config.stop_file`/`HALT`도 포함한다.
  - `hardening`: F-04~F-08 항목별 오프라인 지원 여부와 `os_acquisition` 여부를 노출한다(F-06~F-08은 `contract_supported: true`, `os_acquisition: false`, `reason: "REAL_WINDOWS_ADAPTER_REQUIRED"`).
  - `adapter.hardening_capabilities`: `WindowsUiaOcrAdapter.hardening_capabilities()` — 창 바인딩·Z-order·원격 세션 계약은 수용하지만 OS 획득은 미구현(`false`), `os_capture_calls: 0`.
  - `guards`: `live_capture_paths`·`os_capture_calls`·`network_calls`·`external_sends`·`file_writes` 모두 `0`.
- **`--dry-run-synthetic --json`** — 내장 `ScriptedDesktopAdapter` 시나리오를 실행하고 요약 통계 출력:
  - 단계 순서: `normal_capture`(기준선 → 1건 전달, 합성 전화번호 마스킹) → `sensitive_window_blocked`(`비밀번호관리자` 창 `SENSITIVE_WINDOW_BLOCKED`·세션 철회) → `debounce`(2초 내 동일 지문 `DEBOUNCED`/`DUPLICATE_EVENT`) → `stop_blocked`(`CollectorRunConfig.fresh_locked` → `STOP_ACTIVE`, 창 열거·캡처 호출 0) → `restart_fail_closed`(`after_restart()`가 STOP=TRUE·동의 없음 → `STOP_ACTIVE`, 창 열거·캡처 호출 0).
  - 정상 환경 요약: `delivered: 2`, `blocked: 3`, `debounced: 1`, `revoked: 3`, `baseline: 2`, `cost_krw: 0`, `raw_text_retained: false`, `all_steps_passed: true`. `steps[]`에 단계별 상태·차단 사유·어댑터 호출 수·`window_label_masked`를 담는다.
  - 호스트 STOP 신호(`PC_ASSIST_STOP` 또는 `STOP` 활성, 또는 `work_dir/STOP`)가 있으면 모든 관찰 단계가 `STOP_ACTIVE`로 차단되고 어댑터 `list_calls`/`capture_calls`는 0이다(fail-closed, `all_steps_passed: false`).
  - 합성 실행은 `--work-dir`를 지정하면 그 디렉터리의 `STOP` 신호를 점검한다(파일 쓰기 0, 센티널 파일 무변경; `PKL3-RP-058` F-11). `--work-dir`가 없으면 임시 빈 디렉터리(`TemporaryDirectory`)에서만 동작하고 종료 시 삭제한다(내용 파일 쓰기 0).
  - `command_center` 섹션에 단계별 관제 이벤트 5건과 NDJSON을 함께 검증·포함한다.
- **STOP 강제·인자 조합**: `--live`, `--live-capture`, `--real-capture`, `--capture`, `--observe-live`, `--allow-live`, `--enable-live`, `--force-live`, `--release-stop`, `--no-stop`, `--stop=false`, `--stop=0`, `--unsafe` 중 하나라도 있으면 다른 인자와 무관하게 JSON `{ok: false, status: "STOP_ACTIVE", reason: "STOP_ACTIVE", live_capture: false, stop_active: true, os_capture_calls: 0, cost_krw: 0, raw_text_retained: false}`를 출력하고 종료 코드 `3`으로 끝난다. `PC_ASSIST_STOP=0` 같은 해제값 환경변수도 이 거부를 바꾸지 않는다.
- **종료 코드**: `0` 정상, `2` 잘못된 인자(`INVALID_ARGS` JSON, `stop_active: true`), `3` 실캡처 요청 거부(`STOP_ACTIVE`). 이 CLI에는 STOP을 해제하거나 실캡처 경로를 여는 인자·환경변수가 없다.

---

## 5. 관제센터 전달 포맷터 (`command_center_bridge.py`)

`ScreenObservationCollector.collect_once()` 결과(=`deliver_egress_payload` 이후의 비식별 요약)를 `COMMAND_CENTER` 관제/로그용 이벤트로 직렬화하는 순수 함수 모듈이다. 파일 쓰기·네트워크·OS 호출·시계·난수 없음.

```json
{"byte_count":721,"cost_krw":0,"event_id":"pcevt-<24 hex>","kind":"screen_observation_summary","masked_sha256":"<64 hex>","raw_text_retained":false,"schema":"command_center.pc_assist.screen_observation.v1","source":"pc_assist.collector","status":"DELIVERED","window_label_masked":"[WINDOW:<16 hex>]"}
```

| 필드 | 의미 |
| --- | --- |
| `event_id` | `pcevt-<24 hex>` 결정적 ID(상태·`masked_sha256`·`byte_count`·`window_label_masked`·`egress_seq`·선택 `event_hint` 코드로 계산, 힌트는 출력하지 않음) |
| `masked_sha256` | 전달된 마스킹 페이로드 바이트의 SHA-256(`payload_sha256`). 미전달(`BLOCKED`·`DEBOUNCED`)은 `null` |
| `byte_count` | 전달 바이트 수(`delivered_bytes`). 미전달은 `0` |
| `window_label_masked` | `[WINDOW:<16 hex>]` — 창 제목에서 파생한 불투명 결정적 라벨. 제목의 어떤 문자도 출력에 들어가지 않는다 |
| `status` | `DELIVERED` · `BLOCKED` · `DEBOUNCED` · `BASELINE` |
| `cost_krw` | 항상 `0` 고정(다른 값이면 `NON_ZERO_COST_BLOCKED`) |
| `raw_text_retained` | 항상 `false` 고정 |
| `schema` · `kind` · `source` | 고정 상수 |

- 주요 함수: `build_command_center_event(result, window_title=..., masked_sha256=..., byte_count=..., event_id=..., event_hint=...)`, `validate_command_center_event(event)`, `serialize_command_center_event(event, forbidden_tokens=...)`, `serialize_command_center_ndjson(events, forbidden_tokens=...)`, `mask_window_label(title)`, `contains_sensitive_pattern(text)`. 위반 시 `CommandCenterGuardError`.
- **정적 가드**: 키 집합은 닫힌 허용목록(`ALLOWED_EVENT_KEYS` 10개)과 정확히 일치해야 하고 추가·누락 키를 거부한다. `schema`/`kind`/`source` 상수, 상태 enum, `masked_sha256` 64 hex, `event_id`·`window_label_masked` 엄격 정규식, `byte_count` 음수·bool·상한(262144) 거부, `cost_krw == 0`, `raw_text_retained is False`. 공개 텍스트 필드(`schema`·`kind`·`source`·`status`)는 `mask_sensitive_text` 왕복 불변(전화·메일·주민번호·카드·토큰·비밀번호 패턴 및 비ASCII 거부). 이 모듈의 `mask_sensitive_text`·`contains_sensitive_pattern`은 collector와 동일한 순수 Python bounded 퍼센트 디코딩(최대 4겹, 5겹 이상 잔여 `%XX`는 `[REDACTED:ENCODED]` fail-closed)을 내장해 **bridge 단독 import에서도** 퍼센트 인코딩 PII를 탐지·마스킹하고 `observer_poc` 재로드·import 순서에 의존하지 않는다(`PKL3-RP-058` F-09/F-10, `urllib` import 0·모듈 속성 리바인드 의존 0). 해시·라벨 필드는 16진 정규식만으로 원문 여지가 없고 임의 16진 런이 카드번호 패턴에 오탐되지 않도록 패턴 스캔에서 제외한다(HARDEN-01 회귀, 무작위 해시 300건 자기거부 0건 테스트).
- **동적 가드**: 직렬화 결과는 ASCII 전용·단일 행·2048바이트 이하·JSON 재파싱 가능·재검증을 통과해야 하고, 호출자가 넘긴 `forbidden_tokens`(원문 UI 텍스트·창 제목·합성 전화/비밀번호/메일 등) 중 어느 하나라도 1바이트라도 포함되면 `RAW_TOKEN_LEAK_DETECTED`로 거부한다. NDJSON은 이벤트당 1행 + 말미 개행, 빈 목록은 빈 문자열.
- 테스트: 실제 합성 수집기 전달 결과에 전화·메일·비밀번호·원문 창 제목을 넣고 이벤트를 직렬화해 `@`·전화 숫자·한글·비밀번호가 0건임을 확인한다.

---

## 6. D-PREP 안전 경계 대응

| 요구 경계 | 구현 |
| --- | --- |
| `STOP=TRUE` fail-closed | `ObservationSession.stop_active` 기본 `True`, `CollectorRunConfig` 기본 `True`, `WindowsUiaOcrAdapter(stop_active=True)` 기본, 수집 전/캡처 후/게이트/전달 재확인. 환경변수 `PC_ASSIST_STOP`과 일반 `STOP`(`STOP=TRUE` 등) 모두 fail-closed 인식(F-03) |
| 민감 창·다른 창 차단 | `is_sensitive_descriptor` + `observer_poc` 목록, `list_windows`에서 바인딩 창 1개만 처리·캡처 |
| 원문/비밀 마스킹 | `observer_poc.mask_sensitive_text`/`sanitize_element_value` 재사용 + `sanitize_observation_text`, 최대 4겹 bounded 퍼센트 디코딩 후 마스킹(`PKL3-RP-057` F-01), 지문도 마스킹 후 계산. `observer_poc` 재로드 후에도 모듈 훅·`ensure_percent_safe_mask_binding()`·직접 래퍼 호출로 퍼센트 안전 경계 유지(F-10), bridge 단독 import도 자체 퍼센트 안전 헬퍼로 동일 탐지(F-09) |
| 중복 전달 방지 | 마스킹 지문 디바운스 + 세션당 `max_deliveries_per_session=1` + `egress_seal` 1회 소비 |
| 철회·잠금·TTL | 관찰 시 TTL 300초·`now >= created+ttl` 경계 차단, 게이트/전달 재확인, 블록 시 세션 즉시 `revoke()` |
| 재시작 fail-closed | `CollectorRunConfig.after_restart()`가 항상 `stop_active=True`·`consent_granted=False`·`indicator_visible=False` 반환. 블록된 세션은 새 수집기에서도 재사용 불가 |
| 원본 비보관·임시 정리 | 합성 이벤트·수집기 모듈에 파일 쓰기·네트워크·OS 캡처 API 0(정적 테스트), 이미지 바이트 필드 없음 |
| 실시간 잠금 필수(C-04/C-10) | `lock_checker` 미제공 시 `LOCK_CHECKER_REQUIRED` |
| 프로세스 허용목록(C-05) | `CollectorPolicy.allowed_processes`(대소문자·경로 정규화). 빈 허용목록은 fail-closed(`PROCESS_NOT_ALLOWED` + 즉시 `revoke`, `PKL3-RP-057` F-02) |
| 창 신원 바인딩(C-05, F-06) | `WindowDescriptor.pid/start_time/module_path/hwnd` 계약 + 최초 신원 고정·변경 시 `WINDOW_IDENTITY_CHANGED` + 첫 제공 후 sticky(이후 생략 시 `WINDOW_BINDING_REQUIRED`, P3-3). 실 OS 획득은 실 Windows 어댑터 전용 |
| 타 창 Z-order 겹침(C-02, F-07) | `is_occluded`/`occluders`/`z_order`·`bounds` 교차 판정, 위 창 기하 미상·선택 창 `z_order` 미상+타 창 `z_order` 명시 겹침 시 fail-closed(P3-4). 실 Z-order 열거·PrintWindow는 실 Windows 어댑터 전용 |
| RDP/WTS·원격제어(C-04/C-09, F-08) | `session_type/session_connected/active_console_session/remote_control_active` 엄격 가드(`REMOTE_SESSION_BLOCKED`·`SESSION_DISCONNECTED`·`NON_CONSOLE_SESSION`·`REMOTE_CONTROL_DETECTED`) + 첫 제공 후 sticky(P3-3). 실 WTS/SM_REMOTESESSION 조회는 실 Windows 어댑터 전용 |
| 커스텀 STOP 마커(F-04) | `config.json.stop_file`(worker 규칙 검증)·2차 마커 `HALT` 검사, 설정 손상 시 fail-closed. `os.PathLike` `work_dir`도 `normalize_work_dir`로 정규화해 감지(P3-1) |
| 시간/일 수집 상한(F-05) | `CollectionRateLimiter` 슬라이딩 창(`max_per_hour` 20·`max_per_day` 60, 공유 가능), 창 열거 전 차단 + 전달 전 원자적 슬롯 예약/확정(P3-2). 상태는 인메모리(§7.1 F05-12) |
| 창 종료 감지(C-06) | `exists is not True`·목록 부재·캡처 `WINDOW_NOT_FOUND` → `WINDOW_CLOSED`, 즉시 `revoke` |
| 사각형 전체 화면 캡처 금지(C-02) | 어댑터는 대상 창 스냅샷만 반환하도록 설계. 실제 Win 캡처 코드는 이 단계에 없음 |
| 진단 CLI·관제 로그 비유출 | CLI `--status`/`--dry-run-synthetic`의 모든 인자 조합에서 실캡처 0·`STOP_ACTIVE` 유지. 관제 이벤트는 닫힌 키 허용목록·ASCII 전용·불투명 라벨·동적 `forbidden_tokens` 가드로 원문/비밀/PII 1바이트도 미포함 |

---

## 7. `PKL3-RP-059` 잔여 F-04~F-08 보강 (오프라인 계약·가드)

`PKL3-RP-059`(feat/d-collector-prep-1221@7136664)가 남긴 P3/GAP 5건 중 오프라인·합성 환경에서 닫을 수 있는 부분을 구현했다. 실제 Windows OS 호출은 여전히 0건이다.

| 항목 | 이번에 닫은 것(오프라인) | 실제 Windows 어댑터 전용으로 남는 것 |
| --- | --- | --- |
| F-04 (R-S-04) `config.stop_file` 미감지 | `lab/pc_assist/stop_markers.py` 추가 — `<work_dir>/config.json`의 `stop_file`(절대경로·상대경로 work_dir 기준·`..` 거부·제어문자 거부, worker `resolve_stop_file` 규칙)과 2차 마커 `HALT` 검사. config 손상·과대(>64KB)·비객체·잘못된 값은 fail-closed STOP. `collector._stop_signal_active`·CLI `--status`/`--dry-run-synthetic`에 연결 | 없음(파일 검사만으로 완결) |
| F-05 (R-P-04) 시간/일 수집 상한 없음 | `CollectorPolicy.max_per_hour`(20)·`max_per_day`(60)·`CollectionRateLimiter` 슬라이딩 창(1h/24h, strict `>`, 주입 `now_ts`만 사용) 추가. 창 열거 전 차단(`RATE_LIMIT_HOURLY_EXCEEDED`/`RATE_LIMIT_DAILY_EXCEEDED`), 세션 간 공유 가능, 0이면 전달 금지 | 운영 러너가 `rate_limiter`를 공유하고 `now_ts`를 실제 시각으로 전달하는 연결(운영 변경은 별도) |
| F-06 (R-W-09) PID+start_time+module_path+hwnd 바인딩 | `WindowDescriptor`·`SyntheticWindowEvent`에 `pid`/`start_time`/`module_path`/`hwnd` 계약 필드, `CollectorPolicy.require_window_binding`, 최초 신원 고정 후 변경 시 `WINDOW_IDENTITY_CHANGED`, 누락·형식 오류 fail-closed. 신원 값은 결과·통계에 미출력. `allow_live_adapter` 시 두 강화 가드 필수 | 실제 OS 획득(`GetWindowThreadProcessId`, `QueryFullProcessImageName`, 프로세스 시작 시각, `GetWindowRect` 등) — `WindowsUiaOcrAdapter`는 여전히 스텁(`hardening_capabilities().window_binding_os_acquisition: false`) |
| F-07 (R-W-11) 타 창 Z-order 겹침 | `WindowDescriptor`·`SyntheticWindowEvent`에 `z_order`/`is_occluded`/`occluders`/`bounds`, 위 창이 겹치면 `OCCLUDING_WINDOW_DETECTED`, 기하 미상·잘못된 값은 fail-closed | 실제 Windows Z-order 열거·창 사각형·PrintWindow 겹침 판정(`z_order_occlusion_os_acquisition: false`) |
| F-08 (R-W-10) RDP/WTS·원격제어 감지 | `WindowDescriptor`·`SyntheticWindowEvent`에 `session_type`/`session_connected`/`active_console_session`/`remote_control_active`, `require_console_session`, 엄격 bool/문자열 가드 | 실제 `WTSQuerySessionInformation`/`SM_REMOTESESSION` 등 원격 세션·원격제어 조회(`remote_session_os_acquisition: false`) |

- 합성 선행 단계 기본값은 `require_window_binding=False`·`require_console_session=False`다(기존 합성 어댑터는 신원·세션 필드를 채우지 않음). 다만 어댑터가 해당 필드를 조금이라도 제공하면 정책과 무관하게 가드가 작동하며, `is_live()`가 `True`인 어댑터를 명시적으로 허용(`allow_live_adapter=True`)하려면 두 가드가 모두 `True`여야 한다(`LIVE_ADAPTER_HARDENING_REQUIRED`).
- `--status --json`의 `hardening`·`adapter.hardening_capabilities`·`policy`(max_per_hour/max_per_day/require_*)·`stop`(custom_stop_file*) 필드로 현재 상태를 확인할 수 있다.

---

### 7.1 `PKL3-RP-063` P3 4건 보강 및 F-05 인메모리 범위 문서화

`PKL3-RP-063`(독립 검증, 58 PASS·0 FAIL·6 GAP)이 남긴 비차단 P3 4건(항목 5개)을 보강하고 문서화 GAP 1건(F05-12)을 아래에 명확히 한다. 실제 Windows OS 호출은 여전히 0건이다.

| 항목 | 내용 | 처리 |
| --- | --- | --- |
| P3-1 (`F04-12`) `os.PathLike` `work_dir`에서 커스텀 STOP 미감지 | `collector._stop_signal_active`가 `isinstance(work_dir, str)` 검사에서 `pathlib.Path` 등을 기본 work_dir로 대체해 `<wd>/HALT`·`config.stop_file` 마커를 놓쳤다 | `stop_markers.normalize_work_dir`가 `os.PathLike`를 `os.fspath`로 문자열화(비-`str` 결과·공백·제어문자는 `None`)하고 `custom_stop_status`·`collector._stop_signal_active`가 이를 사용한다. `collector.py`의 `os` 사용은 기존 `os.environ`만 유지한다(정적 AST 가드) |
| P3-2 (`F05-13`) 공유 limiter `check()`/`record()` 비원자성 | 두 collector가 같은 limiter로 동시에 `check()`를 통과해 `max_per_hour=1`에서 둘 다 전달(snapshot 2)할 수 있었다 | `CollectionRateLimiter.reserve()`가 락 안에서 상한 검사와 슬롯 예약을 원자적으로 수행하고, collector는 전달 직전에 예약한 뒤 전달 성공 시 `commit()`, 차단·실패 시 `cancel()`한다. 예약 중인 슬롯도 `check()`·`reserve()`·`snapshot()`에 포함되어 동시 실행에서도 상한을 초과하지 않는다(기존 `check()`는 비변형 유지) |
| P3-3 (`F06-07`·`F08-09`) 기본 정책에서 첫 프레임 신원/세션 필드 공급 후 생략 시 가드 해제 | `require_window_binding=False`·`require_console_session=False` 기본 정책에서 첫 프레임이 유효 신원·console 세션을 공급해도 다음 프레임이 필드를 생략하면 `BASELINE→DELIVERED`가 됐다 | collector에 sticky 플래그(`_binding_guard_sticky`, `_session_guard_sticky`)를 두어 한 번이라도 신원/세션 필드가 제공되면 기본 정책에서도 이후 생략을 `WINDOW_BINDING_REQUIRED`·`REMOTE_SESSION_STATE_UNKNOWN`으로 fail-closed 차단한다. 필드를 한 번도 제공하지 않는 기존 합성 시나리오는 그대로 동작한다 |
| P3-4 (`F07-08`) 선택 창 `z_order` 미상 시 타 창 비교 생략 | 선택 창 `z_order=None`이고 다른 창 `z_order=0`·겹침이면 비교 없이 `BASELINE`을 반환했다 | 선택 창 `z_order`가 미상이어도 다른 창에 명시적 `z_order`가 있으면 비교를 생략하지 않는다: 겹치거나 기하 미상이면 `OCCLUDING_WINDOW_DETECTED`, 다른 창 `z_order`가 잘못되면 `OCCLUSION_STATE_INVALID`. 겹치지 않는 다른 창만 통과시킨다 |

**F05-12 (문서화 GAP, 결함 아님) — limiter 상태는 인메모리뿐이다**: `CollectionRateLimiter`는 `_timestamps`·예약 슬롯을 프로세스 메모리에만 보관하며 파일·DB 등 영속 저장이 없다. 따라서 새 `CollectionRateLimiter()` 인스턴스, 공유하지 않은 새 collector, 프로세스·런처 재시작 시 카운터가 0으로 초기화된다(같은 limiter를 공유하는 세션·thread 사이에서만 상한이 유지된다). 운영 러너는 프로세스당 하나의 limiter를 만들어 모든 collector에 주입하고 `now_ts`에 실제 시각을 전달해야 하며(P3-2의 원자적 예약은 공유 limiter 전제), 러너 재시작 사이에도 상한을 유지해야 하면 영속 저장은 별도 운영 변경으로 구현해야 한다. 이 선행 커밋은 영속화를 포함하지 않는다.

---

## 8. 남은 한계 (실제 D 전 별도 승인·후속)

- 실제 Windows UIA/OCR/캡처 구현과 W-01~W-12 실증은 **미수행(NO-GO)** — 이 선행 단계는 합성 어댑터만 검증한다.
- `WindowsUiaOcrAdapter`는 영구 스텁이 아니라, 후속 승인 과제에서 내부 호출부를 채울 자리다. 채우기 전까지 어떤 경로로도 실캡처는 일어나지 않는다(어댑터 `availability`가 항상 `UNAVAILABLE_OFFLINE`/`STOP_ACTIVE`).
- 콘솔·스케줄러·`worker.local_worker` 진입점 연결은 하지 않았다(운영 변경 0).
- F-04·F-05는 오프라인 범위에서 구현·테스트를 마쳤고, F-06·F-07·F-08은 수집기 계약·가드·합성 테스트만 완료했다. 실제 OS 값 획득(프로세스/모듈/시작 시각, Z-order·창 사각형, WTS/원격 세션)과 실 Windows 실증은 실 어댑터 승격 과제의 범위다.
- D 실험 승인 체크리스트(`docs/PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md` §10)는 그대로 비어 있다. `STOP` 해제는 별도 승인 사안이다.

---

## 9. 재현

```bash
cd <repo>
python3 -m unittest tests.test_pc_assist_collector_cli -v   # 39 tests OK
python3 -m unittest tests.test_pc_assist_collector -v       # 70 tests OK
python3 -m unittest discover -s tests -p "test_*.py"       # 전체 754 tests OK
python3 -m unittest tests.test_security -v                 # 2 tests OK (비밀 스캔 0)
python3 -m lab.pc_assist.collector_cli --status --json
python3 -m lab.pc_assist.collector_cli --dry-run-synthetic --json
```
