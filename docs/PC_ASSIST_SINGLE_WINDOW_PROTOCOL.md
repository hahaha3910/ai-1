# PC 단일창 읽기전용 실험 프로토콜 및 승인 체크리스트

> **과제 ID**: `GPT-LAB-1218-21-01` ② 단일창 읽기전용 프로토콜·승인 체크리스트·합성 테스트  
> **브랜치**: `feat/pc-assist-poc` (`main 9839325` 미변경)  
> **기준 구현**: `569165c` (EgressGate·동의 철회·P0 경계 강제) + `ae056ed`(잠금 차단·창 제목 바인딩·프로토콜 문서) + `af5d6dd`(1차 잔여 P2 보강: 제목 필수화·게이트 원문 제목/창 ID 바인딩·게이트 잠금 재확인·세션 불변화·철회/STOP 경쟁 재확인·원본 바이트 비보관·단일 egress 강제경로) + 본 커밋(2차 P2/P3 보강: `egress_seal` 세션 바인딩·1회성 소비·`payload.session_id` 대조·잠금 신호 AND 결합·제어/포맷문자 제목 차단)
> **상태**: 문서·프로토콜·승인 체크리스트·합성 테스트 완료. **실제 Windows PC 창 실험은 미실행(NO-GO)** — 원직 님 별도 승인 전에는 진행하지 않는다.  
> **비용**: **0원** (유료 API·외부 비전 모델·결제 0건)  
> **공통 안전 조건**: `STOP=TRUE` 유지, 실제 PC 캡처/조작·설치·배포·실발송 금지, 격리 브랜치·합성/모의 테스트만.

---

## 1. 목적과 범위

이 문서는 Windows PC에서 **사용자가 명시적으로 선택한 단일 창 하나**를 **읽기전용**으로만 관찰(UIA + 로컬 OCR + 전/후 비교)하는 실험의 전·중·후 절차와 안전 게이트를 정의한다.

- **이번 단계에서 한 것**: 프로토콜 문서, 승인 체크리스트, 합성 스냅샷 기반 전 생명주기 테스트(37/37 PASS).
- **이번 단계에서 하지 않은 것(별도 승인 전 금지)**:
  - 실제 Windows PC 화면 캡처, UIA/OCR 실측, 마우스·키보드 입력·조작
  - 설치·배포·원격 실행·`STOP` 해제
  - 원본 스크린샷 이미지의 외부(시트·Drive·AI API) 전송
  - 유료 API·외부 모델 호출·결제

---

## 2. 코드 대응표

| 프로토콜 개념 | 구현 위치(`lab/pc_assist/observer_poc.py`) | 역할 |
| --- | --- | --- |
| 세션(동의·TTL·선택 창) | `ObservationSession` | `selected_window_id`, `selected_window_title`(필수), `consent_granted`, `indicator_visible`, `created_at_ts`, `ttl_sec`, `stop_active`, `lock_checker`, `revoke()` — 모든 필드는 `init=False`, `slots=True`, `dataclasses.replace()` 거부 |
| 세션 egress 원장 | `_EgressState` (세션 내부 `_egress`) | 세션 인스턴스별 봉인 발급 시퀀스(`egress_seq`)와 1회성 소비 기록. 세션 nonce에 바인딩된 일방향 셀로 외부 재할당·직접 초기화 불가 |
| 합성 창 스냅샷 | `SyntheticWindowSnapshot` / `SyntheticUIElement` | `window_id`, `window_title`, `elements`, `ocr_lines`, `pixel_hash`, `is_focused`, `has_overlay`, `is_locked`. 원본 이미지 바이트 인자(`local_image_bytes`)는 호환용으로만 받고 **저장하지 않음** |
| 관찰·비교 | `compare_synthetic_snapshots(session, before, after, now_ts)` | Fail-Closed 검증 → 로컬 마스킹 → 구조화 요약(깊은 불변, 원문 제목·창 ID의 SHA-256 다이제스트 포함) |
| 동의 철회 | `ObservationSession.revoke(reason)` | 되돌릴 수 없는 즉시 철회(멱등). 내부 일방향 셀은 재할당·직접 변경 불가 |
| STOP 재확인 | `is_stop_active(...)` | 세션 플래그 + `PC_ASSIST_STOP` + `worker.autostart.stop_present` |
| 민감 창 차단목록 | `BLOCKED_WINDOW_KEYWORDS`, `_is_sensitive_window` | 창 제목·앱 이름 정규화 후 차단 |
| 로컬 마스킹 | `mask_sensitive_text`, `sanitize_element_value` | 모든 텍스트 경로 선처리 |
| 원문 바인딩 다이제스트 | `window_id_sha256`, `window_title_sha256` | 마스킹·정규화 전 원문의 SHA-256. `EgressGate`가 세션의 원문 제목·창 ID와 대조 |
| 전송 경계 | `EgressGate`, `EgressGate.prepare(...)`, `prepare_egress_payload` | STOP·동의·TTL·`payload.session_id` 대조(`SESSION_MISMATCH`)·원문 제목/창 ID·잠금(제공된 모든 실시간 신호 AND)·계약·32KB 실측 후 허용/차단, 허용 시 세션 인스턴스(`session_id`·nonce·발급 시퀀스 `egress_seq`)에 바인딩된 HMAC 봉인(`egress_seal`) 발급 |
| 단일 전송 경로 | `observe_and_prepare_egress(...)`, `deliver_egress_payload(...)` | 관찰→게이트→전달을 한 경로로 묶음. 봉인 없는 compare 결과/위조 결정/다른 세션 인스턴스의 결정(`INVALID_EGRESS_SEAL`)과 이미 소비된 봉인의 재전송(`EGRESS_REPLAY_BLOCKED`)은 sink 호출 전에 거부 |
| 출력 계약 | `_enforce_output_contract` | `image_bytes=None`, `external_image_sent=False`, `cost_krw==0`, `untrusted_ui_text=True`, 다이제스트 형식 검증 |

---

## 3. 사용자 창 선택 규칙

1. **정확히 1개 창만 선택한다.**
   - 사용자가 직접 고른 창의 **창 ID(`selected_window_id`)** 와 **선택 시점의 창 제목(`selected_window_title`)** 을 세션에 함께 바인딩한다.
   - 자동 선택, 목록 일괄 선택, 다중 창, 클래스/앱 이름만으로의 추측 선택은 허용하지 않는다.
   - `selected_window_id`가 비었거나 문자열이 아니면 `INVALID_WINDOW_ID`.
   - `selected_window_title`은 **필수**다. 미설정(`None`)·빈/공백 문자열·비문자열, 그리고 ASCII/전각 공백과 제어문자(`Cc`)·제로폭/포맷문자(`Cf`)만으로 이루어진 제목은 모두 `INVALID_WINDOW_TITLE`로 Fail-Closed 차단한다(제목 바인딩을 건너뛰는 기본값은 없다). 가시 문자가 하나라도 있으면 유효하며, 원문 코드포인트 비교는 그대로 적용된다.
2. **선택한 1개 창 이외는 모두 차단한다.**
   - 세션이 선택하지 않은 창을 대상으로 한 관찰 시도 → `UNSELECTED_WINDOW`.
   - 전/후 스냅샷의 `window_id`가 다르면(창 전환) → `WINDOW_MISMATCH`.
   - 관찰 중 창 제목이 바뀌거나(before≠after), 선택 시 바인딩한 제목과 다르면 → `WINDOW_STATE_CHANGED`. 비교는 마스킹·정규화 **전 원문 코드포인트** 기준이다(제로폭·NFC/NFD 차이도 불일치로 차단).
   - `EgressGate`도 payload의 표시용 `window_title`/`window_id`가 마스킹된 기대값과 같은지 **그리고** 원문 제목·창 ID의 SHA-256 다이제스트(`window_title_sha256`, `window_id_sha256`)가 세션의 원문 값과 같은지 대조한다. 다이제스트가 없거나 다르면 각각 `WINDOW_STATE_CHANGED` / `UNSELECTED_WINDOW`로 차단한다(마스킹·정규화로 서로 다른 원문이 같아 보이는 우회 차단).
3. **민감 창은 선택 단계에서부터 거부한다.**
   - 창 제목 + 앱 이름을 NFKC 정규화·소문자화·공백 제거 후 `BLOCKED_WINDOW_KEYWORDS`와 대조해 하나라도 걸리면 `SENSITIVE_WINDOW_BLOCKED`.
   - 차단목록 범주(코드 `BLOCKED_WINDOW_KEYWORDS`):
     - 인증서: 공인인증서, 공동인증서, 금융인증서, 금융결제원, 인증서암호
     - 비밀번호 관리자: 1password, bitwarden, keepass, lastpass, 비밀번호관리자, passwordmanager
     - 사설/민감 UI: inprivate, incognito, 시크릿모드, 주소창, addressbar
     - 뱅킹·금융: 인터넷뱅킹, 스마트뱅킹, 모바일뱅킹, 국민은행, kb스타뱅킹, 신한은행, 신한sol, 하나은행, 우리은행, 농협은행, 농협, nh올원, 기업은행, ibk, 키움증권, 영웅문, 삼성증권, 미래에셋, 카카오뱅크, 토스뱅크, 카카오페이, kakaopay, 토스페이, 토스송금, shinhansol, kbstar
   - 차단목록은 세션별로 완화·재정의할 수 없다. 추가 보강은 허용, 축소는 별도 보안 검증 후에만.
   - 전/후 스냅샷 **양쪽 모두** 민감 창 여부를 검사한다.

---

## 4. 명시적 동의와 즉시 철회

- 세션은 다음 두 값이 **엄격한 `True`**(`is True`, 문자열 `"true"`·정수 `1` 불허)일 때만 관찰을 허용한다.
  - `consent_granted is True` — 아니면 `CONSENT_REQUIRED`
  - `indicator_visible is True` — 화면 상시 표시 배지가 보이지 않으면 `INDICATOR_REQUIRED`
- **즉시 철회**: `ObservationSession.revoke(reason=...)`
  - 호출 즉시 세션의 모든 관찰(`compare_synthetic_snapshots`)과 외부 전달(`EgressGate.prepare`)이 `CONSENT_REVOKED`로 차단된다.
  - 되돌릴 수 없으며(멱등), 두 번째 호출은 최초 사유를 유지한다. 사유 문자열은 마스킹·200자 절단 후 보관하고 `revoked_at_ts`를 기록한다.
  - 철회 상태는 세션 내부의 일방향 셀에만 저장되며 필드를 다시 쓰거나 `dataclasses.replace(session, _revocation={})`로 해제할 수 없다. 세션 필드는 모두 `init=False`·`slots=True`라 `dataclasses.replace()`로 새 세션을 재발급하거나 철회·TTL을 우회할 수 없다(변경 지정 시 `ValueError`, 무변경 시 필수 인자 누락 `TypeError`).
  - 우선순위: `STOP_ACTIVE` 다음으로 `CONSENT_REVOKED`가 동의·배지·TTL·만료 등 다른 조건보다 먼저 적용된다.
  - 철회·STOP은 관찰·게이트 반환 직전에도 다시 확인하므로, 처리 도중 `revoke()`가 일어나면 결과는 `CONSENT_REVOKED`로 차단된다.

```python
session = ObservationSession(
    session_id="sess-001",
    selected_window_id="win-notepad-1",
    selected_window_title="업무 메모 - 메모장",
    consent_granted=True,
    indicator_visible=True,
    created_at_ts=1000.0,
    ttl_sec=300,
    stop_active=False,  # 기본값은 True(Fail-Closed); 해제는 별도 승인 후에만
    work_dir=None,
)
session.revoke(reason="사용자 철회")  # 이후 관찰·전송 모두 CONSENT_REVOKED
```

---

## 5. TTL(최대 1800초)과 자동 만료

| 항목 | 규칙 | 차단 사유 |
| --- | --- | --- |
| TTL 범위 | `0 < ttl_sec <= 1800` 인 유한수(엄격: `bool`·`NaN`·`inf` 불허). 기본값 300초 | `INVALID_TTL` |
| 시각 값 | `created_at_ts`, `now_ts`는 유한수(비-bool) | `INVALID_TIMESTAMP` |
| 시계 역전 | `now_ts < created_at_ts` | `CLOCK_SKEW_BLOCKED` |
| 만료 | `now_ts >= created_at_ts + ttl_sec` (경계 포함) | `SESSION_EXPIRED` |

- 만료는 관찰과 `EgressGate` 전달 양쪽에서 **자동 차단**된다.
- 만료된 세션은 제자리에서 연장할 수 없다. `ttl_sec`·`created_at_ts`는 `init=False` 필드라 `dataclasses.replace(session, ttl_sec=...)` 등으로 연장하려 하면 `ValueError`로 거부된다. 재개는 새 명시적 동의 세션으로만 가능하다.
- 실험용 권장 TTL은 300초이며, 어떤 경우에도 1800초를 넘기지 않는다.

---

## 6. `STOP` 영구 우선과 실행 전/중/후 재확인

`STOP`은 어떤 세션·동의·TTL보다 우선하며, 아래 중 하나라도 STOP이면 `STOP_ACTIVE`로 차단한다(Fail-Closed).

| 소스 | STOP으로 간주 | 허용(해제) 조건 |
| --- | --- | --- |
| 세션 플래그 `stop_active` | 엄격한 `False`가 아닌 모든 값(기본값 `True`) | `stop_active is False` |
| 환경변수 `PC_ASSIST_STOP` | 비어 있지 않은 값 중 해제값 외 전부 | `0` / `false` / `no` / `off`(대소문자 무시) 또는 미설정 |
| STOP 파일 | `work_dir`의 `STOP` 파일이 존재 | 파일 없음 |
| 오류/모듈 부재 | `worker.autostart.stop_present` import 실패, 판독 예외, `stop_checker()` 예외·비-False | 정상 판독 시 `False` |

- `work_dir` 미지정 시 `_get_default_work_dir()`가 `AI_LAB_WORK_DIR` → `LOCALAPPDATA\AiLabWorker` → `worker.local_worker.default_work_dir()` → `~/.ai-lab-worker` 순으로 결정하며, 공백만 있는 환경변수는 무시한다.
- **3중 재확인(실행 전·중·후)**:
  1. **실행 전**: `compare_synthetic_snapshots` 진입 시 `session.validate()` → `is_stop_active`
  2. **실행 중/반환 직전**: 요약 생성 후 반환 직전과 계약 처리 후 `is_stop_active`·`revoked` 재확인(TOCTOU 방지)
  3. **실행 후/외부 전달 직전**: `EgressGate.prepare()`가 시작 시와 허용 직전에 `session.validate()`·`is_stop_active`·`revoked`·잠금을 다시 확인하고, `deliver_egress_payload()`가 sink 호출 직전에 한 번 더 확인
- `STOP`은 세션 철회·만료·종료로 자동 해제되지 않는다. `STOP` 해제는 **원직 님 별도 승인**으로만 가능하며, 이번 작업에서도 `STOP=TRUE`를 유지했다.

---

## 7. 즉시 `BLOCKED` 조건

다음 중 하나라도 감지되면 요약을 만들지 않고 **즉시 `BLOCKED`**(깊은 불변 매핑)를 반환한다. `bool` 필드는 `is True`/`is False` 엄격 비교로 비-bool 값도 Fail-Closed 처리한다.

| 상황 | 감지 필드/조건 | 차단 사유 |
| --- | --- | --- |
| 창 전환(대상 불일치) | `target_window_id != selected_window_id` | `UNSELECTED_WINDOW` |
| 창 전환(before/after 불일치) | `before.window_id != after.window_id` | `WINDOW_MISMATCH` |
| 창 제목 변경 | `before.window_title != after.window_title` 또는 바인딩 제목 불일치 | `WINDOW_STATE_CHANGED` |
| 포커스 이탈 | `before.is_focused is not True` 또는 `after.is_focused is not True` | `UNFOCUSED_WINDOW` |
| **화면 잠금(관찰)** | `before.is_locked is not False` 또는 `after.is_locked is not False` | `WORKSTATION_LOCKED` |
| **화면 잠금(전송 직전)** | 제공된 실시간 신호(명시 `is_locked`, 명시 `lock_checker`, 세션 `lock_checker`) 중 하나라도 엄격한 `False`가 아니거나 비호출·예외, 또는 실시간 신호가 전혀 없고 관찰 근거도 없을 때 | `WORKSTATION_LOCKED` |
| 창 제목·창 ID 원문 불일치 | 게이트의 `window_title_sha256`/`window_id_sha256` 또는 표시 필드 불일치·누락 | `WINDOW_STATE_CHANGED` / `UNSELECTED_WINDOW` |
| 세션 불일치 | `payload.get("session_id")`가 세션의 `session_id` 표시값(마스킹·120자 절단)과 다르거나 누락·비문자열·세션 ID 공백 | `SESSION_MISMATCH` |
| 봉인 세션 불일치 | 다른 `ObservationSession` 인스턴스(관찰 0회 새 세션, 만료 후 새 세션 포함)에 발급된 결정을 전달 시도 | `INVALID_EGRESS_SEAL` |
| 봉인 재전송 | 동일 세션에서 이미 소비된 `egress_seal`/결정을 다시 전달 시도 | `EGRESS_REPLAY_BLOCKED` |
| 오버레이 감지 | `before.has_overlay is not False` 또는 `after.has_overlay is not False` | `OVERLAY_DETECTED` |
| 민감 창 | 제목·앱 이름이 `BLOCKED_WINDOW_KEYWORDS`에 매칭 | `SENSITIVE_WINDOW_BLOCKED` |
| 입력 이상 | `None`·비정형 스냅샷·인코딩 불가 문자열 | `INVALID_INPUT` |
| 출력 계약 위반 | 키 누락·허용 외 키·타입 위반·`untrusted_ui_text` 비-TRUE | `INVALID_OUTPUT_SCHEMA` |
| 페이로드 상한 초과 | `json.dumps(..., ensure_ascii=False)` UTF-8 > 32,768B | `PAYLOAD_LIMIT_EXCEEDED` |
| 전송 정책 위반 | 이미지 전송·비용 ≠ 0 등 | `EGRESS_POLICY_VIOLATION` / `IMAGE_EGRESS_BLOCKED` / `COST_POLICY_VIOLATION` |

- 잠금·포커스 이탈·오버레이·창 전환·제목 변경 시 자동 재시도·자동 재개하지 않는다. 사용자가 상태를 확인하고 새 세션 동의를 하기 전까지 관찰하지 않는다.
- **게이트 잠금 재확인(L-06 보강, AND 결합)**: `EgressGate.prepare(session, payload, now_ts=..., is_locked=..., lock_checker=...)`와 `prepare_egress_payload`/`observe_and_prepare_egress`/`deliver_egress_payload`가 잠금 상태를 받는다. 제공된 모든 실시간 잠금 신호를 **AND**로 결합한다: ① 명시 `is_locked` (제공 시 엄격한 `False`만 허용) ② 명시 `lock_checker()` ③ 세션의 `lock_checker`. 하나라도 잠금(`is True`), 비-bool, 비호출 가능, 예외 발생이면 즉시 `WORKSTATION_LOCKED`로 차단한다 — 명시 `is_locked=False`가 `lock_checker`의 `True` 판정을 덮어쓰지 않는다. 실시간 신호가 **하나도 없을 때만** 관찰 시 기록한 미잠금 근거(같은 원문 다이제스트에 한함)를 사용하고, 근거도 없으면 Fail-Closed로 차단한다. 게이트 시작 시와 허용 직전, 전달 시 sink 호출 직전에 확인한다.
  - **명시적 한계**: `is_locked`/`lock_checker`를 주지 않으면 게이트는 마지막으로 잠금 해제 상태에서 성공한 관찰 근거만 볼 수 있고, **관찰 이후 전송 전에 발생한 잠금은 감지하지 못한다**. 실제 실험에서는 반드시 실시간 잠금 확인 함수를 `lock_checker`로 전달해야 하며(필수), 근거가 없는 세션·payload는 Fail-Closed로 차단된다.

---

## 8. 로컬 마스킹 · 원본 이미지 비보관 · 전송 기본 차단

1. **로컬 마스킹(외부로 나가기 전 선처리)**
   - 모든 텍스트 경로(UI 요소 값, OCR 줄, 창 제목, 요소 메타데이터)에 `mask_sensitive_text` 적용(NFKC·대시 정규화, 유니코드 Cf/제어문자 제거, 한글 인접 우회 방지).
   - UIA `is_password`가 `False`가 아니거나 이름·control_type·element_id가 비밀 키워드에 걸리면 before/after 양쪽 값을 `[REDACTED:PASSWORD]`.
   - 마스킹 대상: 인라인 비밀번호/보안문자, 주민·외국인등록번호(`[REDACTED:RRN]`), 카드 14~16자리(`[REDACTED:CARD]`), 계좌(`[REDACTED:ACCOUNT]`), 전화(`[REDACTED:PHONE]`), 이메일(`[REDACTED:EMAIL]`), 토큰(`[REDACTED:TOKEN]`), OTP(`[REDACTED:OTP]`).
   - 상한: 변경 요소 30개·추가 OCR 40줄·문자열 300자·전체 JSON UTF-8 32,768B. 초과분은 절단하며 `truncated_*_count`로 기록.
   - UI/OCR 텍스트는 `untrusted_ui_text=True`로 표시해 하류 AI가 데이터가 아닌 명령으로 해석하지 않게 한다.
2. **원본 이미지 비보관**
   - 합성 스냅샷의 `local_image_bytes` 인자는 호환용으로만 받고 **즉시 버린다**. 스냅샷 객체에 해당 속성·dataclass 필드·repr 항목이 존재하지 않으며 결과·전송 페이로드에도 포함되지 않는다.
   - 출력 계약: `image_bytes is None`, `external_image_sent is False`, `cost_krw == 0`(엄격 int, `0.0`·`bool` 불허), `untrusted_ui_text is True`, 허용 키 외 금지. `window_title_sha256`·`window_id_sha256`은 선택 키이며 64자 소문자 hex만 통과한다.
   - 반환값은 `MappingProxyType` + tuple의 깊은 불변 구조라 호출자가 변조할 수 없다. 세션 상태(철회 셀·관찰 근거)도 읽기 전용 속성으로만 노출되며 내부에는 원문 제목·화면 내용을 저장하지 않는다(다이제스트만).
   - 프로토콜은 스크린샷·임시 이미지 파일을 디스크에 쓰지 않는다.
3. **전송 기본 차단(`EgressGate`)과 단일 강제경로**
   - 외부(AI/시트) 전달 직전에는 반드시 `EgressGate.prepare(session, payload, now_ts=..., is_locked=..., lock_checker=...)` 또는 `prepare_egress_payload(...)`/`observe_and_prepare_egress(...)`를 통과해야 한다.
   - `status == "EGRESS_ALLOWED"`와 `allowed is True`인 경우에만 전달한다. `BLOCKED`이면 **외부 전달 금지**(전달 시도 0건).
   - 게이트는 STOP·동의/철회·표시 배지·TTL/만료·`payload.session_id` 대조·원문 창 제목/창 ID·잠금(실시간 신호 AND)·출력 계약·실측 32KB를 모두 재검증하고, 허용/차단 횟수·사유별 카운트·실측 바이트를 `EgressGate.stats()`에 기록한다.
   - **세션 ID 대조(R-04/R-06)**: `EgressGate.prepare`, `observe_and_prepare_egress`, `deliver_egress_payload`는 `payload.get("session_id")`가 해당 세션의 `session_id` 표시값(`_truncate_text(mask_sensitive_text(session_id), 120)`, 일반 ID는 `session.session_id`와 동일)과 일치하는지 상수시간 비교(`hmac.compare_digest`, UTF-8 바이트)로 엄격 대조한다. 불일치·누락·세션 ID 공백은 `SESSION_MISMATCH`로 차단한다.
   - **세션 바인딩 봉인과 단일 경로 강제**: 게이트는 허용 시 정확한 직렬화 바이트에 대한 HMAC 봉인(`egress_seal`)과 `payload_sha256`, 발급 시퀀스(`egress_seq`)를 발급한다. HMAC 입력에는 payload 바이트뿐 아니라 원문 `session_id`, 세션 인스턴스별 `_nonce`, 발급 시퀀스가 함께 들어가므로, 다른 `ObservationSession` 인스턴스(관찰 0회 새 세션, 만료 후 새 세션 포함)에 A의 결정을 넘기면 `INVALID_EGRESS_SEAL`로 차단된다(sink 호출 0회). 외부 전달은 모듈의 단일 chokepoint인 `deliver_egress_payload(session, decision, sink, ...)`로만 할 수 있으며, 봉인이 없거나 변조·타세션·타인스턴스 결정은 sink 호출 전에 거부한다.
   - **1회성 소비(R-05)**: 세션 내부 egress 원장(`_EgressState`)이 발급 시퀀스와 소비된 봉인을 기록한다. `deliver_egress_payload`가 검증을 모두 통과해 sink를 호출하기 직전에 봉인을 소비하며, 같은 세션에서 이미 전달(소비)된 결정을 다시 전달하면 `EGRESS_REPLAY_BLOCKED`로 차단한다(sink 호출 0회). 잠금·철회·만료 등으로 검증 단계에서 차단된 시도는 봉인을 소비하지 않는다. 새 게이트 승인은 새 시퀀스·새 봉인을 받는다. `compare_synthetic_snapshots` 결과에는 봉인이 없으므로 그것을 직접 전달 경로에 넣을 수 없다. `observe_and_prepare_egress(...)`는 관찰→게이트를 한 번에 수행하는 진입점이다.
   - 현재 PoC에는 실제 외부 전송 코드 경로가 없으며, 합성 테스트에서도 외부 호출 0건이다.

---

## 9. 실험 종료 및 복구 절차

### 9.1 종료 트리거

- 사용자 철회(`ObservationSession.revoke`)
- TTL 만료(`SESSION_EXPIRED`)
- `STOP` 활성(`STOP_ACTIVE`)
- 창 전환·제목 변경·포커스 이탈·잠금·오버레이·민감 창(`BLOCKED`)
- 예외 또는 입력 이상(`INVALID_INPUT` 등)

### 9.2 종료·복구 체크 순서

| 단계 | 조치 | 확인 방법 | 통과 기준 |
| --- | --- | --- | --- |
| 1. 즉시 중단 | 관찰·비교·전송 중단, 철회 또는 만료 확인 | 해당 세션으로 `compare_synthetic_snapshots`·`EgressGate.prepare` 재시도 | 각각 `CONSENT_REVOKED` 또는 `SESSION_EXPIRED`로 차단 |
| 2. `STOP` 유지 | STOP 파일·`PC_ASSIST_STOP`·세션 기본값 유지 | `is_stop_active(...)` 및 STOP 파일 존재 확인 | STOP 활성(`True`) 유지, 자동 해제 없음 |
| 3. 잔여 임시 파일 0 | 로컬 작업 폴더에 `pc_assist*`·`pc-assist*` 파일/이미지가 없는지 확인 | 아래 PowerShell 확인 명령 | 결과 개수 **0** |
| 4. 기록 | 세션 ID, 시작/종료 시각, 종료 사유, 허용/차단 카운트, 실측 바이트, 비용 0원을 보고서에 기록 | `EgressGate.stats()`·리포트 | 증빙 남김 |
| 5. 재개 | 새 실험은 **새 명시적 동의 세션**과 **원직 님 별도 승인**으로만 시작 | 이전 세션 객체 재사용 시도 | 이전 철회·만료 세션은 계속 차단 |

```powershell
$work = if ($env:AI_LAB_WORK_DIR) { $env:AI_LAB_WORK_DIR } else { Join-Path $env:LOCALAPPDATA 'AiLabWorker' }
(Get-ChildItem -LiteralPath $work -Force -ErrorAction SilentlyContinue |
  Where-Object { $_.Name -like 'pc_assist*' -or $_.Name -like 'pc-assist*' }).Count
# 기대값: 0
```

- 철회는 멱등·불가역이며, 만료 세션의 TTL은 불변이다. 이전 세션 객체를 다시 쓰는 어떤 시도도 `CONSENT_REVOKED`/`SESSION_EXPIRED`로 차단된다.
- 프로토콜 자체는 합성 테스트에서 임시 파일을 생성하지 않는다(실행 후 작업 폴더 파일 0 확인).

---

## 10. 원직 님 별도 승인 체크리스트 (실제 읽기전용 단일창 실험 진입 전)

> **현재 상태: 미승인 · NO-GO.** 아래 항목이 모두 확인되고 원직 님이 별도로 승인하기 전까지 실제 Windows PC 단일창 실험(캡처·UIA·OCR 포함)은 진행하지 않으며 `STOP=TRUE`를 유지한다.

| # | 확인 항목 | 통과 기준(증빙) | 확인(☐) |
| --- | --- | --- | --- |
| 1 | 비용 0원 원칙 | 유료 API·외부 모델·결제 0건, `cost_krw == 0` 계약 테스트 PASS | ☐ |
| 2 | `STOP=TRUE` 유지 | 실제 실험 전후 STOP 파일 존재·STOP 활성 확인, 해제는 별도 승인 | ☐ |
| 3 | 실제 실험 대상 PC·계정 명시 | 실험할 Windows PC·사용자 계정 확인 | ☐ |
| 4 | 실험할 **단일 창** 명시 | 창 ID·창 제목·앱 이름을 하나만 지정(예: 민감정보 없는 빈 메모장 창). 다중·자동 선택 금지 | ☐ |
| 5 | 민감 창 차단목록 확인 | 인증서·비밀번호 관리자·뱅킹·시크릿 모드·주소창 등 목록 미포함, 그 외 민감 창 없음 | ☐ |
| 6 | 창 제목 바인딩 | `selected_window_id` + `selected_window_title` 모두 지정, 관찰 중 제목 변경 시 `WINDOW_STATE_CHANGED` 차단 확인 | ☐ |
| 7 | 명시적 동의·상시 표시 배지 | `consent_granted=True`, `indicator_visible=True` 확인, 배지 없으면 관찰 불가 | ☐ |
| 8 | 즉시 철회 절차 | 철회 버튼/단축키 위치와 동작 확인, 철회 즉시 `CONSENT_REVOKED` 관찰·전송 차단 확인 | ☐ |
| 9 | TTL 승인값 | 세션 TTL ≤ 1800초(권장 300초), 만료 경계 자동 차단 확인 | ☐ |
| 10 | 실행 전/중/후 STOP 재확인 | 3중 재확인 경로(관찰 전·반환 직전·전송 전) 합성 테스트 PASS | ☐ |
| 11 | 상태 이탈 차단 | 창 전환·제목 변경·포커스 이탈·화면 잠금·오버레이 시 즉시 `BLOCKED` 합성 테스트 PASS | ☐ |
| 12 | 로컬 마스킹 | 비밀번호 필드·주민번호·카드·전화·이메일·토큰·OTP 마스킹 합성 테스트 PASS | ☐ |
| 13 | 원본 이미지 비보관 | `local_image_bytes` 출력 미포함, `image_bytes=None`, `external_image_sent=False`, 스크린샷 파일 0 | ☐ |
| 14 | 전송 기본 차단 | `EgressGate` 미허용(`BLOCKED`) 시 외부(AI/시트) 전달 0건, 32KB 상한 확인 | ☐ |
| 15 | 종료·복구 절차 | 세션 만료·철회·STOP 유지·잔여 임시 파일 0 확인, 이전 세션 재사용 불가 | ☐ |
| 16 | 독립 검증 완료 | 피클 2 성능·메모리·32KB 검증 PASS, 피클 3 독립 보안 검증 P0/P1=0(또는 잔여 위험 원직 님 확인) | ☐ |

### 승인 기록란

- 검토·승인: 원직 님 (`이원직`)
- 승인 일시: `____년 __월 __일 __시 __분 (KST)`
- 결정: ☐ 실제 읽기전용 단일창 실험 진행 승인 ☐ 보류 ☐ 거절
- 승인 범위(창 ID·제목·앱): `________________________________`
- 승인 TTL(초): `______` (최대 1800)
- `STOP` 해제 승인: ☐ 별도 승인(승인 전 `STOP=TRUE` 유지)

---

## 11. 검증·재현 명령 및 현재 결과

```bash
cd work/ai-1-repo
git checkout feat/pc-assist-poc
PYTHONPATH=. python3 -m pytest -v tests/test_pc_assist_poc.py
PYTHONPATH=. python3 -m pytest -q
```

- `tests/test_pc_assist_poc.py`: **37 passed** (기존 31 + 2차 보강 신규 6: `payload.session_id` 대조·`observe_and_prepare_egress` 세션 불일치 차단, `egress_seal` 세션 인스턴스 바인딩·1회성 소비(재전송 차단), 잠금 신호 AND 결합(L-06), 제어/포맷문자 전용 제목 차단, `deliver_egress_payload` 다이제스트 `hmac.compare_digest` 검증)
- 전체: **564 passed, 6 subtests passed** (`python3 -m unittest discover -s tests`: 527 tests OK — pytest 스타일 함수 37건은 unittest 수집 대상 외)
- 신규 합성 테스트 전 항목 PASS: 창 선택 → 동의 → 관찰 허용(마스킹·이미지 비보관) → `EgressGate` 통과 → 창 전환/제목 변경/포커스 이탈/잠금/오버레이 차단 → TTL 만료 → 철회 → 종료·복구 후 재사용 불가·STOP 유지·임시 파일 0.
- **미검증(별도 승인 후에만)**: 실제 Windows PC UIA/OCR 실측, 실제 창 전환·잠금·오버레이 감지, 실제 32KB 직렬화·성능 실측, 실제 외부 전달 경로.
