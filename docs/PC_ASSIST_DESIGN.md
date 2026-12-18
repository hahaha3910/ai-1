# PC 관찰 및 입력 결과 안내 기능 설계 (격리 브랜치 PoC)

> **과제 ID**: `GPT-CUA-1218-01`  
> **브랜치**: `feat/pc-assist-poc` (`main` 미변경)  
> **상태**: 설계 및 100% 합성 화면 PoC 단계 (실제 PC 캡처·설치·배포·조작 없음, `STOP=TRUE` 유지)  
> **비용**: **0원** (유료 API·외부 비전 모델 호출 0건)

---

## 1. 목적과 범위
사용자가 Windows PC에서 직접 작업(또는 테스트)하는 동안, **사용자가 명시적으로 선택한 단일 창**에 한해 입력 전·후 화면 변화를 **로컬에서** 관찰(Windows UI Automation + 로컬 OCR + 로컬 창 캡처 diff)하고, 비밀/개인정보를 마스킹한 **구조화 텍스트 요약만** 안내하는 기능의 안전 설계 및 합성 화면 PoC.

- **포함 범위**:
  - 명시적 세션 동의(`consent_granted is True`), 화면 상시 표시 배지(`indicator_visible is True`), 짧은 TTL 만료(`0 < ttl_sec <= 1800`, `now >= created_at_ts + ttl_sec` 만료, 시계 역전 차단), `STOP` 단일 소스 실시간 재확인(`worker.autostart.stop_present` + 환경변수 `PC_ASSIST_STOP` + 세션 플래그)
  - 사용자 선택 창(`selected_window_id`) 한정 관찰 및 민감 앱/창(공인인증서·비밀번호 관리자·뱅킹·시크릿 모드·주소창 등) 차단, 포커스 상실·오버레이·제목 변경 차단
  - UIA `is_password=True` / `control_type` / `element_id` / `name` 및 `before`/`after` 양방향 비밀 라벨 차단 + 모든 텍스트 경로(Edit 값·OCR·창 제목) 인라인 비밀번호·주민/외국인등록번호·카드(14~16자리)·계좌·전화(휴대/유선/+82)·이메일·토큰(Bearer/JWT/`sk-`/`ghp_`/`github_pat_`/`AKIA`/`ya29`)·OTP 마스킹 (유니코드 NFKC 정규화 및 `\b` 미사용으로 한글 인접 우회 차단)
  - 전/후 상태 비교(UI 요소 변경, OCR 텍스트 변경, 로컬 픽셀 diff 여부) → 페이로드 상한(`changed_elements <= 30`, `added_ocr_lines <= 40`, 문자열 300자, 전체 `<= 32KB`) 내 경량 JSON/텍스트 안내문 생성 (`untrusted_ui_text=True` 표시로 프롬프트 인젝션 방어)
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
다음 조건 중 하나라도 어긋나면 관찰·비교를 즉시 중단하고 `BLOCKED`를 반환한다 (`bool` 엄격 검사 `is True`/`is False` 적용, 관찰 시작 전·반환 직전 `STOP` 2회 재확인):
1. `stop_active`가 엄격한 `False`가 아니거나, `PC_ASSIST_STOP` 환경변수 또는 `worker.autostart.stop_present(work_dir)`가 활성/오류 상태 → `STOP_ACTIVE`
2. `consent_granted is not True` → `CONSENT_REQUIRED`
3. `indicator_visible is not True` → `INDICATOR_REQUIRED`
4. `ttl_sec`가 `0 < ttl_sec <= 1800` 유한수가 아님 → `INVALID_TTL`
5. `now_ts < created_at_ts` (시계 역전) → `CLOCK_SKEW_BLOCKED`
6. `now_ts >= created_at_ts + ttl_sec` (만료 경계 포함) → `SESSION_EXPIRED`
7. `selected_window_id != target_window_id` 또는 빈 ID → `UNSELECTED_WINDOW` / `INVALID_WINDOW_ID`
8. 민감 앱/창 차단목록 매칭 → `SENSITIVE_WINDOW_BLOCKED`
9. 창 제목 변경 / 포커스 상실 / 오버레이 감지 → `WINDOW_STATE_CHANGED` / `UNFOCUSED_WINDOW` / `OVERLAY_DETECTED`
10. 비정상/`None` 입력 또는 출력 계약/페이로드 상한 위반 → `INVALID_INPUT` / `PAYLOAD_LIMIT_EXCEEDED`

---

## 4. 마스킹 대상 (로컬 선처리)
- NFKC 전각/대시 정규화 후 `\b` 대신 ASCII/숫자 경계 룩어라운드(`(?<!\d)`, `(?<![A-Za-z0-9_-])` 등)를 적용해 한글 인접 우회 차단
- UIA `is_password=True` 또는 `name`/`control_type`/`element_id`에 비밀 키워드(`pin` 부분문자열 오탐 방지 포함) 매칭 시 `before`/`after` 양쪽 모두 `[REDACTED:PASSWORD]` 치환 + OCR/Edit/창 제목 인라인 비밀번호(`비밀번호: ...`, `보안문자 ...`) 마스킹
- 주민/외국인등록번호(`[REDACTED:RRN]`), 카드 14~16자리(`[REDACTED:CARD]`), 계좌 문맥(`[REDACTED:ACCOUNT]`), 유선·휴대·`+82` 전화(`[REDACTED:PHONE]`), 이메일(`[REDACTED:EMAIL]`), `Bearer`/JWT/`sk-`/`ghp_`/`github_pat_`/`AKIA`/`ya29`/`AIza`/`xox*` 토큰(`[REDACTED:TOKEN]`), 공백·한글·영문 OTP(`[REDACTED:OTP]`)

---

## 5. 다음 승인 게이트 (실사용 전환 시 필요)
1. **피클 2** 성능·지연·메모리·페이로드 상한 가드 검증 PASS (`PKL-PKL2-009` / 후속 확인)
2. **피클 3** 독립 보안 검증 PASS (`PKL-PKL3-037` 결함 수정 후 재검증)
3. **원직 님 별도 승인**: 격리 브랜치 실제 PC 읽기전용 테스트(단일 선택 창 UIA+OCR 로컬 실행) 허용 여부 및 `STOP` 정책 확인
