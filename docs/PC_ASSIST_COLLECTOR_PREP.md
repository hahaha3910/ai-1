# PC 화면 관찰(D) 수집기·어댑터 격리 선행 개발 (`feat/d-collector-prep-1221`)

> **기준**: `origin/main@0bddb7a` (무변경) · 격리 브랜치 `feat/d-collector-prep-1221`  
> **상태**: 합성(모의) 수집기·어댑터 경계·단위/통합 테스트만 완료. 실제 Windows PC 접근·캡처·조작·시험 실행 0, `STOP=TRUE` 유지, 외부 전송 0, 비용 0원.  
> **목적**: D-PREP-01~03(`PKL1-RP-D-PREP-01`, `PKL2-RP-044`, `PKL3-RP-052`)이 지적한 "실제 Windows UIA/OCR 수집기·`pc_assist` 진입점 부재(C-01)"의 선행 코드로, Windows 전용 호출부를 어댑터 프로토콜 뒤로 격리하고 안전 경계 핵심 로직을 순수 Python으로 완성했다.

---

## 1. 모듈 구성

| 파일 | 역할 |
| --- | --- |
| `lab/pc_assist/collector_adapters.py` | `DesktopAdapter` 프로토콜(runtime_checkable), `AdapterStatus`, `WindowDescriptor`, `AdapterCapture`, `WindowsUiaOcrAdapter`(fail-closed 스텁). 상태 코드 `OK`, `STOP_ACTIVE`, `UNAVAILABLE_OFFLINE`, `WINDOW_NOT_FOUND`, `INVALID_INPUT`. |
| `lab/pc_assist/synthetic_adapter.py` | 합성 창 이벤트 모델 `SyntheticWindowEvent`와 결정적 `ScriptedDesktopAdapter`. 프레임은 명시적 `advance()`/`set_frame()`으로만 이동하며 `is_live() is False`. |
| `lab/pc_assist/collector.py` | 순수 Python 핵심 로직: `CollectorPolicy`, `CollectorRunConfig`(재시작 `after_restart` 항상 STOP=TRUE·동의 없음), `ScreenObservationCollector`, `masked_event_fingerprint`, `sanitize_observation_text`, `is_sensitive_descriptor`, `DiscardingLocalSink`. |
| `tests/test_pc_assist_collector.py` | 단위·통합 테스트 45건. 전부 합성 입력·임시 폴더만 사용. |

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
2. **세션 게이트**: `session.validate(selected_window_id, now_ts)` — `STOP_ACTIVE` > `CONSENT_REVOKED` > `CONSENT_REQUIRED` > `INDICATOR_REQUIRED` > `INVALID_WINDOW_TITLE` > `INVALID_TTL`/`INVALID_TIMESTAMP` > `CLOCK_SKEW_BLOCKED` > `SESSION_EXPIRED` 순. STOP 재확인 1회 추가.
3. **어댑터 게이트**: `is_live()`·`availability()` 검사. `UNAVAILABLE_OFFLINE`·`STOP_ACTIVE`는 그대로 차단 사유가 된다.
4. **실시간 잠금 신호 필수(D-PREP C-04/C-10)**: `lock_checker`가 없으면 `LOCK_CHECKER_REQUIRED`. 호출 결과는 엄격 `bool`만 허용하며 `True`·비-bool·예외는 `WORKSTATION_LOCKED`. `gate`와 `deliver` 양쪽에 같은 `is_locked=False`·`lock_checker`를 넘긴다.
5. **창 필터링**: `list_windows()`에서 세션에 바인딩된 단일 `selected_window_id`만 찾는다.
   - 없음·`exists is not True` → `WINDOW_CLOSED`(+ 세션 `revoke`)
   - 제목 원문 불일치 → `WINDOW_STATE_CHANGED`
   - 민감 앱/제목/프로세스 키워드(`BLOCKED_WINDOW_KEYWORDS`, NFKC·Cf/Cc 정규화) → `SENSITIVE_WINDOW_BLOCKED`
   - 프로세스 허용목록(`CollectorPolicy.allowed_processes`) 불일치 → `PROCESS_NOT_ALLOWED`
   - 최소화 → `WINDOW_MINIMIZED`, 포커스 이탈 → `UNFOCUSED_WINDOW`, 잠금 → `WORKSTATION_LOCKED`, 오버레이 → `OVERLAY_DETECTED`
6. **선택 창만 캡처**: `capture_window(selected_window_id)`만 호출한다. 다른 창은 목록에 있어도 캡처·전달하지 않는다. 스냅샷 유형·바인딩·민감 창·상태·상한(`max_elements`/`max_ocr_lines` → `OBSERVATION_LIMIT_EXCEEDED`)을 재검사한다.
7. **캡처 직후 재확인**: 세션 철회(`CONSENT_REVOKED`), STOP(`STOP_ACTIVE`), 실시간 잠금(`WORKSTATION_LOCKED`).
8. **기준선**: 첫 정상 프레임은 전달하지 않고 메모리 기준선으로만 보관한다(`BASELINE`).
9. **디바운스**: 마스킹·정제된 스냅샷의 SHA-256 지문(`masked_event_fingerprint`)이 직전 지문과 같고 마지막 이벤트로부터 `debounce_sec` 미만이면 `DEBOUNCED`/`DUPLICATE_EVENT`(게이트·전송 미호출). 지문은 원문 비밀값을 포함하지 않는다(전화번호 숫자가 달라도 마스킹 결과가 같으면 같은 지문).
10. **세션 전달 상한(D-PREP C-13)**: 기본 `max_deliveries_per_session=1`. 초과 시 `SESSION_DELIVERY_LIMIT_REACHED`.
11. **관찰→게이트 단일 경로**: `observe_and_prepare_egress(session, before, after, gate=..., now_ts=..., is_locked=..., lock_checker=...)`. `EGRESS_ALLOWED`가 아니면 차단 사유를 그대로 반환.
12. **전달 단일 경로**: `deliver_egress_payload(session, decision, sink, ...)`. `DELIVERED`일 때만 성공 카운트·지문·기준선을 갱신한다. 기본 sink `DiscardingLocalSink`는 바이트 수와 SHA-256만 기록하고 원문을 보관하지 않는다(외부 전송 0).

모든 `BLOCKED`는 세션을 `revoke()`하므로 같은 세션 객체를 새 수집기에 넘겨도 `CONSENT_REVOKED`로 막힌다. 재개는 새 명시 동의 세션 + 별도 승인으로만 가능하다.

반환값은 읽기 전용 `MappingProxyType`이며 상태 코드·카운트·바이트 수·`payload_sha256`·`egress_seq`만 담는다. 창 제목·OCR·요소 원문은 넣지 않는다. `cost_krw=0`, `image_bytes=None`, `external_image_sent=False` 고정.

---

## 4. D-PREP 안전 경계 대응

| 요구 경계 | 구현 |
| --- | --- |
| `STOP=TRUE` fail-closed | `ObservationSession.stop_active` 기본 `True`, `CollectorRunConfig` 기본 `True`, `WindowsUiaOcrAdapter(stop_active=True)` 기본, 수집 전/캡처 후/게이트/전달 재확인 |
| 민감 창·다른 창 차단 | `is_sensitive_descriptor` + `observer_poc` 목록, `list_windows`에서 바인딩 창 1개만 처리·캡처 |
| 원문/비밀 마스킹 | `observer_poc.mask_sensitive_text`/`sanitize_element_value` 재사용 + `sanitize_observation_text`, 지문도 마스킹 후 계산 |
| 중복 전달 방지 | 마스킹 지문 디바운스 + 세션당 `max_deliveries_per_session=1` + `egress_seal` 1회 소비 |
| 철회·잠금·TTL | 관찰 시 TTL 300초·`now >= created+ttl` 경계 차단, 게이트/전달 재확인, 블록 시 세션 즉시 `revoke()` |
| 재시작 fail-closed | `CollectorRunConfig.after_restart()`가 항상 `stop_active=True`·`consent_granted=False`·`indicator_visible=False` 반환. 블록된 세션은 새 수집기에서도 재사용 불가 |
| 원본 비보관·임시 정리 | 합성 이벤트·수집기 모듈에 파일 쓰기·네트워크·OS 캡처 API 0(정적 테스트), 이미지 바이트 필드 없음 |
| 실시간 잠금 필수(C-04/C-10) | `lock_checker` 미제공 시 `LOCK_CHECKER_REQUIRED` |
| 프로세스 허용목록(C-05) | `CollectorPolicy.allowed_processes`(대소문자·경로 정규화) |
| 창 종료 감지(C-06) | `exists is not True`·목록 부재·캡처 `WINDOW_NOT_FOUND` → `WINDOW_CLOSED`, 즉시 `revoke` |
| 사각형 전체 화면 캡처 금지(C-02) | 어댑터는 대상 창 스냅샷만 반환하도록 설계. 실제 Win 캡처 코드는 이 단계에 없음 |

---

## 5. 남은 한계 (실제 D 전 별도 승인·후속)

- 실제 Windows UIA/OCR/캡처 구현과 W-01~W-12 실증은 **미수행(NO-GO)** — 이 선행 단계는 합성 어댑터만 검증한다.
- `WindowsUiaOcrAdapter`는 영구 스텁이 아니라, 후속 승인 과제에서 내부 호출부를 채울 자리다. 채우기 전까지 어떤 경로로도 실캡처는 일어나지 않는다(어댑터 `availability`가 항상 `UNAVAILABLE_OFFLINE`/`STOP_ACTIVE`).
- 콘솔·스케줄러·`worker.local_worker` 진입점 연결은 하지 않았다(운영 변경 0).
- D 실험 승인 체크리스트(`docs/PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md` §10)는 그대로 비어 있다. `STOP` 해제는 별도 승인 사안이다.

---

## 6. 재현

```bash
cd <repo>
python3 -m unittest tests.test_pc_assist_collector -v     # 45 tests OK
python3 -m unittest discover -s tests -p "test_*.py"       # 전체 690 tests OK
python3 -m unittest tests.test_security -v                 # 2 tests OK (비밀 스캔 0)
```
