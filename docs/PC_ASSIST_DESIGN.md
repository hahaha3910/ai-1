# PC 관찰 및 입력 결과 안내 기능 설계 (격리 브랜치 PoC)

> **과제 ID**: `GPT-CUA-1218-01`  
> **브랜치**: `feat/pc-assist-poc` (`main` 미변경)  
> **상태**: 설계 및 100% 합성 화면 PoC 단계 (실제 PC 캡처·설치·배포·조작 없음, `STOP=TRUE` 유지)  
> **비용**: **0원** (유료 API·외부 비전 모델 호출 0건)

---

## 1. 목적과 범위
사용자가 Windows PC에서 직접 작업(또는 테스트)하는 동안, **사용자가 명시적으로 선택한 단일 창**에 한해 입력 전·후 화면 변화를 **로컬에서** 관찰(Windows UI Automation + 로컬 OCR + 로컬 창 캡처 diff)하고, 비밀/개인정보를 마스킹한 **구조화 텍스트 요약만** 안내하는 기능의 안전 설계 및 합성 화면 PoC.

- **포함 범위**:
  - 명시적 세션 동의(`consent_granted is True`), 화면 상시 표시 배지(`indicator_visible is True`), 명시적 동의 철회(`ObservationSession.revoke(reason=...)` → 즉시 `CONSENT_REVOKED` Fail-Closed 차단), 짧은 TTL 만료(`0 < ttl_sec <= 1800`, `now >= created_at_ts + ttl_sec` 만료, 시계 역전 차단), `STOP` 단일 소스 실시간 재확인(`worker.autostart.stop_present` + 환경변수 `PC_ASSIST_STOP` + 세션 플래그)
  - 사용자 선택 창(`selected_window_id` + **필수** 선택 제목 `selected_window_title`) 한정 관찰 및 민감 앱/창(공인인증서·비밀번호 관리자·뱅킹·시크릿 모드·주소창 등) 차단, 포커스 상실·화면 잠금(`WORKSTATION_LOCKED`)·오버레이·제목 변경 차단. 제목이 미설정·빈값·비문자열이거나 ASCII/전각 공백·제어문자(`Cc`)·제로폭/포맷문자(`Cf`)만으로 이루어지면 `INVALID_WINDOW_TITLE`로 Fail-Closed. 단일창 실험 전·중·후 절차와 원직 님 승인 체크리스트는 [`PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md`](./PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md)
  - UIA `is_password=True` / `control_type` / `element_id` / `name` 및 `before`/`after` 양방향 비밀 라벨 차단 + 모든 텍스트 경로(Edit 값·OCR·창 제목) 인라인 비밀번호·주민/외국인등록번호·카드(14~16자리)·계좌·전화(휴대/유선/+82)·이메일·토큰(Bearer/JWT/`sk-`/`ghp_`/`github_pat_`/`AKIA`/`ya29`)·OTP 마스킹 (유니코드 NFKC 정규화 및 `\b` 미사용으로 한글 인접 우회 차단)
  - 전/후 상태 비교(UI 요소 변경, OCR 텍스트 변경, 로컬 픽셀 diff 여부) → 페이로드 상한(`changed_elements <= 30`, `added_ocr_lines <= 40`, 문자열 300자, 전체 `<= 32KB`) 내 경량 JSON/텍스트 안내문 생성 (`untrusted_ui_text=True` 표시로 프롬프트 인젝션 방어). 관찰 결과는 깊은 읽기전용(`MappingProxyType`/tuple)으로 반환하며 `local_image_bytes` 원본 바이트는 인자로 받기만 하고 저장하지 않는다(속성·필드·repr 없음). 제목·창 ID는 마스킹 전 원문의 SHA-256 다이제스트(`window_title_sha256`, `window_id_sha256`)를 함께 남겨 게이트가 원문 기준으로 바인딩을 재확인한다.
  - **전송 경계 강제(`EgressGate`/`prepare_egress_payload`/`observe_and_prepare_egress`/`deliver_egress_payload`)**: 외부(AI/시트) 전달 직전마다 ① STOP 재확인 ② 동의 활성·미철회(`CONSENT_REVOKED`) ③ 세션 미만료/TTL·시계 역전 ④ `payload.get("session_id")` ↔ 세션 `session_id` 표시값 상수시간 대조(불일치·누락·공백 → `SESSION_MISMATCH`) ⑤ 원문 제목/창 ID 다이제스트와 표시 필드 일치 ⑥ 잠금 상태 재확인 — 제공된 모든 실시간 신호(명시 `is_locked`, 명시 `lock_checker`, 세션 `lock_checker`)를 AND 결합해 하나라도 잠금·비-bool·예외면 즉시 차단, 실시간 신호가 전혀 없을 때만 관찰 시 미잠금 근거 사용, 모두 없으면 차단 ⑦ `image_bytes is None`·`external_image_sent is False`·`cost_krw == 0`(엄격 int, `0.0`/bool 차단)·`untrusted_ui_text is True` 강제 ⑧ `json.dumps(..., ensure_ascii=False)` 실제 UTF-8 바이트 `<= 32,768` 검증 ⑨ 허용 직전 STOP·철회·잠금 재확인 후 원문 `session_id`·세션 인스턴스 `_nonce`·발급 시퀀스(`egress_seq`)에 바인딩된 1회성 HMAC 봉인(`egress_seal`) 발급 ⑩ 허용/차단 카운트·차단 사유·실측 바이트 기록(`EgressGate.stats()`). 외부 전달은 `deliver_egress_payload(session, decision, sink, ...)` 단일 chokepoint로만 가능하고 봉인 없는 compare 결과·위조 결정·다른 `ObservationSession` 인스턴스의 결정은 `INVALID_EGRESS_SEAL`, 이미 소비된 봉인의 재전송은 `EGRESS_REPLAY_BLOCKED`로 거부된다(모두 sink 호출 0회).
- **제외 범위 (별도 승인 전 금지)**:
  - 실제 PC 화면 캡처·설치·원격 실행·배포·마우스/키보드 조작
  - 스크린샷 이미지 바이트의 외부(시트·Drive·AI API) 전송 (`image_bytes=None`, `external_image_sent=False` 출력 계약 검증)

---

## 2. 실제 AI 화면 전달 가능 여부 별도 검증
| 전달 방식 | 가능 여부 | 사유 |
|---|---|---|
| **원본 스크린샷 이미지 외부 AI 전달** | **불가 (차단)** | ① 보안 원칙(**원본 화면 이미지 외부 전송 0건**) 위배 ② 0원 원칙 위배(멀티모달 비전 API·이미지 업로드 호스팅 비용/쿼터 소진) ③ 화면 내 비밀번호·계좌·개인정보 원판 노출 위험 |
| **로컬 UIA + OCR + 전/후 diff → 마스킹된 구조화 텍스트 요약 전달** | **가능 (채택)** | ① **원본 화면 이미지 외부 전송 0건**(`image_bytes=None`, `external_image_sent=False` 출력 계약 강제) ② 로컬 Windows 내장 기능(UIA, `Windows.Media.Ocr` 또는 로컬 Tesseract) 활용으로 **0원** ③ 시트 한도(`50,000자`)보다 작은 `32KB` 상한 내 경량 텍스트로 AI가 결과 안내 가능 (단, 마스킹된 텍스트 요약 자체는 외부 AI/시트로 전달되므로 `untrusted_ui_text=True`로 데이터 취급) |

**결론**: AI에게 실제 화면 이미지 자체를 보내는 것은 정책·비용·보안상 불가하며, **로컬 추출 → 마스킹 → 상한 적용 구조화 텍스트 요약(JSON)만 전달**하는 방식이 0원·이미지 외부 전송 0건 원칙을 충족한다.

---

## 3. 보안·차단 조건 (Fail-Closed)
다음 조건 중 하나라도 어긋나면 관찰·비교·전송을 즉시 중단하고 `BLOCKED`를 반환한다 (`bool` 엄격 검사 `is True`/`is False` 적용, 관찰 시작 전·반환 직전·전송 직전 `STOP` 재확인):
1. `stop_active`가 엄격한 `False`가 아니거나, `PC_ASSIST_STOP` 환경변수 또는 `worker.autostart.stop_present(work_dir)`가 활성/오류 상태 → `STOP_ACTIVE`
2. 동의 철회(`revoke()`) 상태 → `CONSENT_REVOKED` (만료·기타 조건보다 우선 적용)
3. `consent_granted is not True` → `CONSENT_REQUIRED`
4. `indicator_visible is not True` → `INDICATOR_REQUIRED`
5. `ttl_sec`가 `0 < ttl_sec <= 1800` 유한수가 아님 → `INVALID_TTL`
6. `now_ts < created_at_ts` (시계 역전) → `CLOCK_SKEW_BLOCKED`
7. `now_ts >= created_at_ts + ttl_sec` (만료 경계 포함) → `SESSION_EXPIRED`
8. `selected_window_id != target_window_id` 또는 빈 ID → `UNSELECTED_WINDOW` / `INVALID_WINDOW_ID`; `selected_window_title` 미설정·빈값·비문자열 또는 제어문자(`Cc`)·제로폭/포맷문자(`Cf`)만 남는 제목 → `INVALID_WINDOW_TITLE`; `payload.session_id` 불일치·누락 → `SESSION_MISMATCH`
9. 민감 앱/창 차단목록 매칭 → `SENSITIVE_WINDOW_BLOCKED`
10. 창 제목 변경 / 포커스 상실 / 화면 잠금 / 오버레이 감지 → `WINDOW_STATE_CHANGED` / `UNFOCUSED_WINDOW` / `WORKSTATION_LOCKED` / `OVERLAY_DETECTED`; 게이트의 원문 다이제스트 불일치·누락 → `WINDOW_STATE_CHANGED` / `UNSELECTED_WINDOW`; 게이트 잠금(제공된 실시간 신호 AND, 하나라도 비-`False`·예외·비호출 또는 신호·근거 부재) → `WORKSTATION_LOCKED`
11. 비정상/`None` 입력 또는 출력 계약/페이로드 상한 위반 → `INVALID_INPUT` / `INVALID_OUTPUT_SCHEMA` / `PAYLOAD_LIMIT_EXCEEDED`
12. 전송 계약 위반 → `EGRESS_POLICY_VIOLATION` / `IMAGE_EGRESS_BLOCKED` / `COST_POLICY_VIOLATION` (필수 키 누락·타입 위반·`untrusted_ui_text is not True`·허용 외 키·다이제스트 형식 위반은 `INVALID_OUTPUT_SCHEMA`); 봉인 없는 전달 → `EGRESS_NOT_ALLOWED`; 위조·변조·다른 세션 인스턴스의 봉인 → `INVALID_EGRESS_SEAL`; 이미 소비된 봉인 재전송 → `EGRESS_REPLAY_BLOCKED`

---

## 4. 마스킹 대상 (로컬 선처리)
- NFKC 전각/대시 정규화 후 `\b` 대신 ASCII/숫자 경계 룩어라운드(`(?<!\d)`, `(?<![A-Za-z0-9_-])` 등)를 적용해 한글 인접 우회 차단
- UIA `is_password=True` 또는 `name`/`control_type`/`element_id`에 비밀 키워드(`pin` 부분문자열 오탐 방지 포함) 매칭 시 `before`/`after` 양쪽 모두 `[REDACTED:PASSWORD]` 치환 + OCR/Edit/창 제목 인라인 비밀번호(`비밀번호: ...`, `보안문자 ...`) 마스킹
- 주민/외국인등록번호(`[REDACTED:RRN]`), 카드 14~16자리(`[REDACTED:CARD]`), 계좌 문맥(`[REDACTED:ACCOUNT]`), 유선·휴대·`+82` 전화(`[REDACTED:PHONE]`), 이메일(`[REDACTED:EMAIL]`), `Bearer`/JWT/`sk-`/`ghp_`/`github_pat_`/`AKIA`/`ya29`/`AIza`/`xox*` 토큰(`[REDACTED:TOKEN]`), 공백·한글·영문 OTP(`[REDACTED:OTP]`)

---

## 5. 전송 경계(`EgressGate`)와 동의 철회
- 관찰 결과(`compare_synthetic_snapshots` 반환값)는 깊은 불변 구조(`MappingProxyType` + tuple)이며, 호출자가 필드를 바꾸려 하면 `TypeError`로 막힌다. 내부 이미지 바이트(`local_image_bytes`)는 저장되지 않고 결과 어디에도 나타나지 않는다. 제목·창 ID 원문의 SHA-256 다이제스트 두 키(`window_title_sha256`, `window_id_sha256`)가 포함된다.
- 외부(AI/시트) 전달 직전에는 반드시 `EgressGate.prepare(session, payload, now_ts=..., is_locked=..., lock_checker=...)`(또는 `prepare_egress_payload`/`observe_and_prepare_egress`)를 통과하고, 그 허용 결정을 `deliver_egress_payload(session, decision, sink, ...)`로 전달한다. 허용 시 `status="EGRESS_ALLOWED"`, 차단 시 `status="BLOCKED"`와 사유를 반환하며, `EgressGate.stats()`에 `allowed_count`, `blocked_count`, `attempts`, `allowed_bytes_total`, `last_allowed_bytes`, `max_allowed_bytes`, `measured_count`, `last_attempt_bytes`, `max_attempt_bytes`, `block_reasons`를 기록한다. 허용 결정에는 직렬화 바이트의 `payload_sha256`, 발급 시퀀스 `egress_seq`, 그리고 payload 바이트 + 원문 `session_id` + 세션 인스턴스 `_nonce` + `egress_seq`에 바인딩된 HMAC `egress_seal`이 포함된다. 게이트와 전달 경로는 `payload.get("session_id")`를 세션 표시값과 상수시간 대조하고(`SESSION_MISMATCH`), 다이제스트 비교에는 `hmac.compare_digest`를 쓴다. `deliver_egress_payload`는 검증을 통과한 봉인을 세션 내부 egress 원장(`_EgressState`)에서 sink 호출 직전에 1회성으로 소비하므로, 같은 세션에서 같은 결정을 다시 전달하면 `EGRESS_REPLAY_BLOCKED`로 차단된다(다른 세션 인스턴스에 넘기면 `INVALID_EGRESS_SEAL`).
- `ObservationSession.revoke(reason=...)`는 되돌릴 수 없으며(멱등), 호출 즉시 같은 세션의 모든 관찰·비교·전송 시도가 `CONSENT_REVOKED`로 차단된다. 사유 문자열은 마스킹·절단 후 보관한다. 세션은 `init=False`·`slots=True` 필드로 구성되어 `dataclasses.replace()`로 철회를 지우거나 TTL을 연장할 수 없고, 내부 철회 셀은 외부에서 속성을 바꿀 수 없다. 비교·게이트·전달은 반환/호출 직전에 STOP과 철회를 다시 확인한다.
- 잠금 재확인(L-06, AND 결합): 게이트와 전달 경로는 제공된 모든 실시간 잠금 신호 — 명시 `is_locked`(엄격 bool), 명시 `lock_checker()`, 세션 `lock_checker` — 를 모두 확인해 하나라도 잠금(`is True`)·비-bool·예외·비호출이면 즉시 `WORKSTATION_LOCKED`로 차단한다. `is_locked=False`가 `lock_checker`의 `True`를 덮어쓰지 않는다. 실시간 신호가 하나도 없을 때만 같은 원문 다이제스트의 관찰 시 미잠금 근거를 사용하며, 모두 없으면 차단한다. 명시적 한계: 실시간 잠금 입력을 주지 않으면 게이트는 마지막으로 잠금 해제 상태에서 성공한 관찰 근거만 볼 수 있어 관찰 이후 전송 전에 발생한 잠금을 감지하지 못한다(실제 실험은 반드시 live `lock_checker` 전달, 근거 없는 세션은 차단).
- `_get_default_work_dir()`는 `AI_LAB_WORK_DIR`·`LOCALAPPDATA`의 공백만 있는 값을 무시하고, `worker.local_worker` import가 실패해도 유효한 `LOCALAPPDATA`가 있으면 `%LOCALAPPDATA%\AiLabWorker`를 참조한다. 직렬화는 `json.dumps(..., ensure_ascii=False)` UTF-8 바이트 기준으로 32,768B 상한을 검증한다.

---

## 6. 다음 승인 게이트 (실사용 전환 시 필요)
1. **피클 2** 성능·지연·메모리·페이로드 상한 가드 검증 PASS (`PKL-PKL2-009` / 후속 확인)
2. **피클 3** 독립 보안 검증 PASS (`PKL-PKL3-037` 결함 수정 후 재검증)
3. **원직 님 별도 승인**: 격리 브랜치 실제 PC 읽기전용 테스트(단일 선택 창 UIA+OCR 로컬 실행) 허용 여부 및 `STOP` 정책 확인 — 승인 전 확인표는 [`PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md`](./PC_ASSIST_SINGLE_WINDOW_PROTOCOL.md) §10
