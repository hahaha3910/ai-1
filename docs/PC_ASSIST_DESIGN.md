# PC 관찰 및 입력 결과 안내 기능 설계 (격리 브랜치 PoC)

> **과제 ID**: `GPT-CUA-1218-01`  
> **브랜치**: `feat/pc-assist-poc` (`main` 미변경)  
> **상태**: 설계 및 100% 합성 화면 PoC 단계 (실제 PC 캡처·설치·배포·조작 없음, `STOP=TRUE` 유지)  
> **비용**: **0원** (유료 API·외부 비전 모델 호출 0건)

---

## 1. 목적과 범위
사용자가 Windows PC에서 직접 작업(또는 테스트)하는 동안, **사용자가 명시적으로 선택한 단일 창**에 한해 입력 전·후 화면 변화를 **로컬에서** 관찰(Windows UI Automation + 로컬 OCR + 로컬 창 캡처 diff)하고, 비밀/개인정보를 마스킹한 **구조화 텍스트 요약만** 안내하는 기능의 안전 설계 및 합성 화면 PoC.

- **포함 범위**:
  - 명시적 세션 동의(`consent_granted=True`), 화면 상시 표시 배지(`indicator_visible=True`), 짧은 TTL 만료(`ttl_sec`), `STOP` 우선 차단
  - 사용자 선택 창(`selected_window_id`) 한정 관찰
  - UIA `is_password=True` 컨트롤 값 차단 + 정규식 기반 개인정보/비밀정보 마스킹
  - 전/후 상태 비교(UI 요소 변경, OCR 텍스트 변경, 로컬 픽셀 diff 비율) → 경량 JSON/텍스트 안내문 생성
- **제외 범위 (별도 승인 전 금지)**:
  - 실제 PC 화면 캡처·설치·원격 실행·배포·마우스/키보드 조작
  - 스크린샷 이미지 바이트의 외부(시트·Drive·AI API) 전송

---

## 2. 실제 AI 화면 전달 가능 여부 별도 검증
| 전달 방식 | 가능 여부 | 사유 |
|---|---|---|
| **원본 스크린샷 이미지 외부 AI 전달** | **불가 (차단)** | ① 보안 원칙("화면 외부 전송 금지") 위배 ② 0원 원칙 위배(멀티모달 비전 API·이미지 업로드 호스팅 비용/쿼터 소진) ③ 화면 내 비밀번호·계좌·개인정보 노출 위험 |
| **로컬 UIA + OCR + 전/후 diff → 마스킹된 구조화 텍스트 요약 전달** | **가능 (채택)** | ① 이미지 바이트 외부 전송 0건(`image_bytes=None` 강제) ② 로컬 Windows 내장 기능(UIA, `Windows.Media.Ocr` 또는 로컬 Tesseract) 활용으로 **0원** ③ 시트 `output_ref` / `result_summary` 한도(수백~수천 바이트) 내 경량 텍스트로 AI가 정확한 결과 안내 가능 |

**결론**: AI에게 실제 화면 이미지 자체를 보내는 것은 정책·비용·보안상 불가하며, **로컬 추출 → 마스킹 → 구조화 텍스트 요약(JSON/Markdown)만 전달**하는 방식이 유일하게 0원·보안 원칙을 동시에 충족한다.

---

## 3. 보안·차단 조건 (Fail-Closed)
다음 조건 중 하나라도 어긋나면 관찰·비교를 즉시 중단하고 `BLOCKED`를 반환한다:
1. `stop_active == True` (로컬 STOP 파일 또는 서버 `stop:true`) → 즉시 차단 (`STOP_ACTIVE`)
2. `consent_granted != True` → 즉시 차단 (`CONSENT_REQUIRED`)
3. `indicator_visible != True` → 즉시 차단 (`INDICATOR_REQUIRED`)
4. `now_ts > expires_at_ts` (세션 TTL 만료) → 즉시 차단 (`SESSION_EXPIRED`)
5. `selected_window_id != target_window_id` → 즉시 차단 (`UNSELECTED_WINDOW`)

---

## 4. 마스킹 대상 (로컬 선처리)
- UIA 속성 `is_password=True` 또는 컨트롤 이름에 `password`/`비밀번호`/`pin`/`cvc` 포함 시 값 전체를 `[REDACTED:PASSWORD]` 치환
- 정규식 패턴:
  - 주민등록번호(`\d{6}-[1-4]\d{6}`) → `[REDACTED:RRN]`
  - 카드번호(`\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}`) → `[REDACTED:CARD]`
  - 전화번호(`01[016789][-\s]?\d{3,4}[-\s]?\d{4}`) → `[REDACTED:PHONE]`
  - 이메일 → `[REDACTED:EMAIL]`
  - Bearer/API 키/토큰(`sk-...`, `ghp_...`, `AIza...`, `xoxb-...`) → `[REDACTED:TOKEN]`
  - 인증번호 6자리(`인증번호[:\s]*\d{6}` 등 문맥 포함) → `[REDACTED:OTP]`

---

## 5. 다음 승인 게이트 (실사용 전환 시 필요)
1. **피클 2** 성능·지연·메모리·페이로드 검증 PASS (`PKL-PKL2-009`)
2. **피클 3** 독립 보안 검증 PASS (`PKL-PKL3-037`)
3. **원직 님 별도 승인**: 격리 브랜치 실제 PC 읽기전용 테스트(단일 선택 창 UIA+OCR 로컬 실행) 허용 여부 및 `STOP` 정책 확인
