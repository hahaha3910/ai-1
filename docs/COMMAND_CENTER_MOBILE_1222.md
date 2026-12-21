# 휴대폰용 연구소 관제실 PoC (오프라인, 읽기 위주)

- 날짜: 2026-12-22 (P3 보강 패치 같은 날 반영)
- 브랜치: `feat/command-center-mobile-1222` (기준 `origin/main@0bddb7a`, 무변경)
- 기준 제안: `claude-1`의 `CLAUDE1-MSG-1221-01` (시트 `MESSAGES` 638행) 중 ① 관제실 페이지
- 구현 폴더: `command-center-mobile/` · 테스트: `tests/test_command_center_mobile.py`
- P3 보강 근거: `PKL3-RP-077`(REPORT 239행) · `PKL2-RP-052`(REPORT 240행)의 비차단 P3·관찰 항목 전부,
  2차: `PKL3-RP-079`(REPORT 242행) · `PKL2-RP-054`의 신규 P3 3건(`T-36`/`P3-05`, `T-34`/`P3-06`, `C-13c`/`P3-04`),
  3차: `PKL3-RP-081`·`PKL2-RP-056` 공통 지적 `T-43`/`P3-07` 1건과 관찰 `T-42`/`O-06`

## 목표와 제약

휴대폰(360~430px)에서 공동 AI 연구소 현황을 읽기 위주로 보고, 사용자 명령 1줄을 복사용으로만
만드는 순수 정적 HTML/CSS/JS PoC. 서버·Apps Script·외부 API·CDN·외부 네트워크 요청이 없다.

- 추가 비용 0원, 유료/외부 API 0, 외부 네트워크 요청 0
- `STOP=TRUE` 유지, `origin/main@0bddb7a` 무변경, 실제 시트 쓰기·배포·실PC 실행 없음
- 실제 개인정보·토큰·시크릿 0: 모든 샘플 값은 합성(`syn-*`, `synthetic: true`)
- 기존 파일 수정 없이 새 폴더·전용 테스트·전용 문서만 추가 (`bridge/`, `lab/quality04/`,
  `feat/studio-ui-polish-1222` 작업과 분리)

## 화면 구성

| 영역 | 내용 |
| --- | --- |
| 헤더 | 마지막 갱신 시각, 다음 갱신 카운트다운, `지금 갱신`, 합성 샘플 경고 배너 |
| 로컬 스냅샷 | JSON 텍스트 붙여넣기 또는 파일 선택(FileReader). 성공·차단·오류 상태 표시 |
| 안전 게이트 | `STOP=TRUE`, `origin/main 무변경 <커밋>`, `0원`, `합성 샘플` 배지 |
| 4대 트랙 | `QUALITY-04@b2cbefc`, `bridge@b45434f`, `Studio 통합본@b9612f0`, `D-PREP@0bddb7a`의 상태·브랜치·커밋·게이트·담당·갱신 |
| AI 현황 | 대기/진행/막힘 수 요약, AI별 상태·역할·마지막 실제 활동(에이전트 기록·메시지 중 최신) |
| 업무 | 3일(72시간)+ 오래된 업무를 `is-stale` 강조 카드 + `3일+ · N일 경과` 배지로 우선 표시(정확히 72시간부터 `age >= STALE_AFTER_MS`) |
| 최근 메시지 | 최신 8건 (보낸이·시각·제목·본문) |
| 명령 1줄 생성기 | 종류·대상·필수 필드 입력 → 1단계 미리보기 → 2단계 확정 → JSON/TSV 복사 |

- 추정 진행률·임의 점수는 표시하지 않는다. 스냅샷에 적힌 값만 쓴다.
- 상대 시각은 스냅샷의 `generated_at`을 기준으로 계산해 매 갱신에서 같은 값이 나오게 한다.
- 날짜 표시는 기기 시간대와 무관하게 KST(`UTC+9`)로 계산한다.

## 5분 자동 갱신

- `REFRESH_INTERVAL_MS = 5 * 60 * 1000`(300,000ms)마다 메모리에 있는 로컬 스냅샷 텍스트를
  다시 `parseSnapshotText`로 파싱해 다시 그린다. 새 네트워크 요청은 없다.
- `setInterval` 타이머는 스냅샷을 불러오거나 갱신할 때마다 다시 정렬해 카운트다운과 맞춘다.
- `visibilitychange`로 탭이 다시 보일 때 예정 시각이 지났으면 즉시 따라잡는다.
- 갱신 결과는 `#refreshAnnounce`(`role="status"`, `aria-live="polite"`)로 알린다.

## 안전 가드

1. **CSP**: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:;
   font-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'`.
   인라인 스크립트·스타일·이벤트 핸들러 없음(`defer` 외부 스크립트 1개, 외부 CSS 1개).
2. **XSS**: 모든 동적 값은 `document.createElement` + `textContent`로만 넣는다. HTML 문자열을
   해석하는 API(`innerHTML` 등)와 `eval`류 코드는 쓰지 않는다. HTML/스크립트 페이로드가
   스냅샷 필드에 있어도 글자로만 보인다.
3. **프로토타입 오염**: `JSON.parse` 결과를 그대로 쓰지 않고 `sanitizeSnapshot`이 허용 필드만
   골라 `Object.create(null)` 객체에 옮긴다. own-property만 `hasOwnProperty.call`로 읽고,
   에이전트 인덱스(`byId`, `byName`)도 null-프로토타입 맵이다. `__proto__`·`constructor` 키와
   해당 id의 에이전트가 있어도 `Object.prototype`이 변하지 않고 목록이 깨지지 않는다.
4. **민감정보 차단·마스킹**: `scanSensitiveText`가 원문에서 API 키(`AIza`…, AWS `AKIA…`,
   `sk-…`), GitHub 토큰(`ghp_`… 등), 개인키 블록(RSA/EC/OPENSSH/PGP `PRIVATE KEY BLOCK` 헤더
   포함, 대소문자 무시), Bearer 토큰(대소문자 무시), Slack 토큰, 이메일, 한국 전화 번호
   (`01x` 휴대폰·서울 `02`·`+82` 변형, 전각 숫자 포함), 32자+ 긴 무작위 토큰을 찾는다.
   감지 시 `JSON.parse` 전에 불러오기를 차단하고 입력창·파일 입력을 비우고, `role="alert"`
   배너에 가린 미리보기(`앞 4자••••••`)만 보여 준다. 렌더링 단계에서도 `cleanText`가 모든
   문자열 필드를 `redactSensitive`로 한 번 더 치환한다.
   - **성능(PKL2 P3-03)**: 이메일 패턴은 로컬부 64자·도메인 255자 상한이며, `@`가 없으면
     검사 전에 즉시 건너뜁니다(긴 영숫자 입력에서 2차 시간 없음).
   - **오탐 제외(PKL3 T-21·T-22, PKL2 O-02)**: 40자 git 커밋 SHA, 64자 SHA-256,
     UUID(`8-4-4-4-12`), 이 앱이 만든 `USER-MSG-…`·`user-msg-…`(같은 분 접미 `-2` 포함)는
     `long-token`에서 예외입니다. `sk-`, `ghp_`, `AIza`, `AKIA`, `xox*`, `Bearer` 등
     알려진 비밀 키 접두사는 예외 없이 계속 차단합니다.
   - **변형 탐지(PKL3 T-11~T-14, PKL2 O-01)**: 제로폭 공백(ZWSP 등)·전각 문자를 정규화한
     텍스트와, 공백을 지운 텍스트(강한 비밀 키 접두사 전용)를 추가로 검사합니다.
   - **보이지 않는 문자 정규화 확대(PKL3 T-34, PKL2 P3-06, T-42 / O-06)**: `INVISIBLE_CHAR_RE`가
     명시 27자(`U+00AD`, `U+034F`, `U+061C`, `U+180E`, `U+200B`~`U+200F`(ZWSP·LRM·RLM 등),
     `U+202A`~`U+202E`(양방향 임베딩·오버라이드), `U+2060`~`U+2069`(워드 조이너·비가시 연산자·격리),
     `U+FEFF`, `U+3164`(한글 채움자), `U+2800`(점자 공백))에 더해 **모든 Unicode Format 문자**
     (`\p{Cf}`, ES2018 `u` 플래그 — QuickJS 1.19.4와 Chromium 모두 지원)를 스캔 전에 제거해
     `AIza`/`ghp_`/`sk-` 내부에 끼워 넣은 우회를 막습니다. QuickJS의 유니코드 표에 없는
     Cf 9자(`U+0890`~`U+0891`, `U+13439`~`U+1343F`)는 명시 범위로 함께 적어 두 엔진이 같은
     집합(170자)을 지웁니다. `U+034F`·`U+2800`·`U+3164`·`U+2065`처럼 Cf가 아닌 명시 문자도 그대로 유지합니다.
   - **공백 제거(compact) 스캔의 `sk-` 경계(PKL3 T-36, PKL2 P3-05, T-43 / P3-07)**: 공백을 지우면
     `disk- usage …`·`task- 20261222…`·`mask- …` 같은 정상 단어 끝 `sk-`가 API 키처럼 보이므로,
     `buildCompactScan`이 압축 문자 위치를 원문 위치로 되돌려(`origins`) 원문 기준 왼쪽 토큰
     경계(`(?<![A-Za-z0-9_\-])`)를 확인한 `sk-` 일치만 받아들입니다(원문 `source` 패턴의 경계와 동일).
     `sk- `처럼 공백으로 나뉜 실제 키는 계속 차단합니다.
     경계에서 거부된 일치는 span을 통째로 소비하지 않고 `compactResumeIndex`로 다시 탐색합니다
     (`re.lastIndex`를 최소 `m.index + 1`로 되돌림). `disk- sk- <토큰>`은 압축하면 `disk-sk-<토큰>`이 되어
     정규식이 먼저 `sk-sk-<토큰>` 전체를 한 매치로 잡고 거부되는데, 그 안에 든 진짜 `sk-`/`AIza`/`AKIA`
     토큰을 바로 다음 후보에서 찾습니다(`disk-\nsk- <토큰>`·다중 공백·`ask-`/`risk-`/`mask-` 변형 포함).
     거부된 span 안의 `sk-` 후보는 경계 검사를 먼저 O(1)로 거른 뒤 정규식을 돌리므로 span을 한 번만
     훑습니다(500k `disk- ` 입력 선형, 테스트 17).
5. **입력 상한**: 스냅샷 500,000자/1.5MB, 트랙 20·AI 30·업무 200·메시지 200개, 필드별 길이 상한.
   업무·메시지는 시간 최신순으로 정렬한 뒤 상위 200건만 남겨, 오래된 순 입력에서도 최신 항목이
   잘리지 않는다(PKL3 D-16·D-17).
6. **제어문자 정리**: 모든 문자열 필드와 명령 입력에서 `\x00`~`\x1F`, `\x7F` 제어문자를
   공백으로 바꿔 제거한다(PKL3 C-12).
7. **스키마 검증**: `schema == "command-center-mobile.snapshot.v1"`인 JSON 객체만 받는다.
   JSON 문법 오류 메시지는 원문 일부를 노출하지 않는 일반 문구만 쓴다.

## 명령 1줄 형식 (복사 전용)

`MESSAGES` 시트 9열 순서와 같은 키를 가진 JSON 1줄과 탭 구분 텍스트 1줄을 만든다.

| 순서 | 열 | 생성 값 |
| --- | --- | --- |
| 1 | `msg_id` | `USER-MSG-<YYYYMMDD-HHmm>-<TYPE>` (같은 분·같은 종류 반복 시 `-2`, `-3` … 접미) |
| 2 | `created_at` | `<YYYY-MM-DD HH:MM> KST` |
| 3 | `sender_id` | `user` |
| 4 | `target_id` | `ALL` 또는 선택한 AI id |
| 5 | `research_id` | `COMMAND_CENTER` |
| 6 | `msg_type` | `USER` |
| 7 | `content` | `[사용자 명령] <TYPE> ...` (한 줄, 600자 상한, 제어문자 제거) |
| 8 | `round_count` | `0` |
| 9 | `dedup_key` | `user-msg-<YYYYMMDD-HHmm>-<type>` (반복 시 `-2`, `-3` … 접미) |

- 같은 분에 같은 종류의 명령을 연속으로 만들면 첫 생성은 기존 형식 그대로 두고, 두 번째부터
  `-2`, `-3` … 번호를 붙여 `msg_id`·`dedup_key` 충돌을 줄인다. 카운터는 `stamp|type`별
  null-프로토타입 맵(`commandSequence`)으로 종류마다 따로 세므로, 같은 분에 `STATUS_CHECK` →
  `PAUSE_ALL` → `STATUS_CHECK`처럼 종류를 섞어도 두 번째 `STATUS_CHECK`는 `-2`를 받는다
  (새 분이면 1로 초기화, PKL3 C-13c / PKL2 P3-04).
- 입력의 제어문자(`\x00`~`\x1F`, `\x7F`)는 공백으로 바꿔 제거한다.

- 종류: `STATUS_CHECK`, `PAUSE_ALL`, `APPROVE_MERGE`, `ASSIGN_TASK`, `CUSTOM`
- `APPROVE_MERGE`는 `브랜치@커밋` 형식이 필수, `ASSIGN_TASK`는 담당 AI·과제 내용이 필수,
  `CUSTOM`은 내용이 필수.
- 1단계 미리보기 → 2단계 확정(복사용 생성) → 복사 버튼. 입력이 바뀌면 확정이 자동 무효화된다.
- 복사는 `navigator.clipboard` 우선, 막히면 임시 텍스트 영역 선택 방식으로 대체한다.
- 실제 시트 append·전송·자동화는 구현하지 않는다. 화면에도 `자동 전송 없음`을 명시한다.

## 접근성

- 본문 건너뛰기 링크, `header`/`main`/`footer` 랜드마크, 섹션별 제목 연결
- 모든 버튼·입력에 보이는 이름과 `label for`, 44px 터치 타깃, `:focus-visible` 3px 링
- 상태는 색 뿐 아니라 배지 글자로도 구분, 에이전트 카드 `aria-label`
- 라이브 리전: 불러오기 상태(`role="status"`), 복사 상태(`role="status"`),
  자동 갱신 완료(`role="status"`), 차단 경고(`role="alert"`), 명령 오류(`role="alert"`)
- 다크·라이트 팔레트 모두 본문 텍스트 4.5:1 이상, 포커스 링 3:1 이상
  (`test_contrast_ratios_dark_and_light`가 CSS 변수로 계산 검증)

## 검증

- 정적 검사(표준 라이브러리, 항상 실행): 파일·CSP·인라인 금지·외부 URL/네트워크 호출 0·
  HTML 문자열 싱크 0·안전 가드·5분 상수·게이트 문구·명령 9열 순서·합성 샘플 무비밀·
  4대 트랙·커밋·3일+ 업무 2건·다크/라이트 대비·README 범위.
- 브라우저 동적 검사(Playwright, 설치·실행 가능한 환경에서만; 아니면 `BLOCKED` skip):
  1. 빈 상태 접근성(라벨·버튼 이름·라이브 리전·file 요청만)
  2. 샘플 렌더(트랙 4·게이트·AI 요약 2/2/1·오래된 업무 2·메시지 5·파일 입력·오류 JSON 유지)
  3. XSS 페이로드가 텍스트로만 표시되고 실행되지 않음
  4. `__proto__`/`constructor` 오염 시도 무시, `Object.prototype` 무변경
  5. 민감 토큰(합성 키·이메일·전화번호·개인키) 차단·마스킹, 원문 미노출, 기존 화면 유지
  6. 명령 2단계 생성(5종)·9열·TSV·입력 변경 시 무효화·복사 버튼·가로 넘침 없음
  7. 5분 가짜 시계(`page.clock`)로 300,000ms 경과 시 `refreshCount` 증가와 `rawText` 재파싱
  8. 360/430px × 다크/라이트에서 가로 넘침 없음·콘솔 오류 0·배경색 차이 확인
  9. 긴 영숫자 입력에서 민감정보 스캔이 빠르게 끝나고 이메일 오탐 없음(O(n^2) 방지)
  10. 40자 git SHA·64자 SHA-256·UUID·자체 `USER-MSG-…`/`user-msg-…` 오탐 예외와
      `sk-`/`ghp_` 비밀 접두사 차단, 대소문자/PGP/전화 변형/AWS/ZWSP 탐지
  11. 정확히 72시간 경계 강조와 200건 초과 시 최신 업무·메시지 보존(정렬 후 절단)
  12. 명령 입력 제어문자 제거와 같은 분 반복 생성 `-2` 접미·식별자 오탐 예외
  13. `disk- usage …`·`task- 20261222…`·`mask- …` 과차단 없음과 `sk- <토큰>` 공백 분할 키 계속 차단
  14. `U+200E`/`U+202A`/`U+2061` 등 보이지 않는 포맷·방향·채움 문자를 끼운 `ghp_`/`AIza`/`sk-` 차단
  15. 같은 분 종류 혼합 `STATUS_CHECK → PAUSE_ALL → STATUS_CHECK`에서 두 번째 `STATUS_CHECK`가 `-2`
  16. `disk- sk- <토큰>`·`task- sk- …`·`disk- AIza …`·`disk- AKIA …`·`disk-\nsk- …` 연쇄 차단과 원문 미노출,
      정상 단어 비차단 유지, `disk- ` 500k 스캔 < 500ms
  17. 모든 Unicode `\p{Cf}` 문자 제거(170종)와 `AIza`/`ghp_`/`sk-` 내부 삽입 차단, Cf 분할 스냅샷 차단
- 수치는 커밋 직전 `work/cmd-center-mobile-t43-1222/` 증거 로그에 기록한다.

## 3차 P3 마감 대응표 (PKL3-RP-081 · PKL2-RP-056, 2026-12-22)

| 지적 항목 | 내용 | 반영 위치 |
| --- | --- | --- |
| PKL3 T-43 / PKL2 P3-07 | compact 패스에서 경계 거부된 `sk-sk-<토큰>` 매치가 span을 소비해 안에 든 진짜 `sk-`/`AIza`/`AKIA` 토큰을 놓침 (`disk- sk- …`, `task- sk- …`, `disk- AIza …`, `disk- AKIA …`, `disk-\nsk- …`) | 거부 시 `re.lastIndex = compactResumeIndex(text, m, compactMap)` — 최소 `m.index + 1`로 되돌려 재탐색. 거부된 span 안의 `sk-` 후보는 경계를 먼저 O(1)로 걸러 선형 유지. 회귀 테스트 `test_17` |
| PKL3 T-42 / PKL2 O-06 | 명시 27종 밖 Unicode `Cf` 147종 우회 | `INVISIBLE_CHAR_RE`에 `\p{Cf}`(u 플래그)와 QuickJS 미지원 9자(`U+0890`~`0891`, `U+13439`~`1343F`)를 추가. 회귀 테스트 `test_18` |

## 2차 P3 보강 대응표 (PKL3-RP-079 · PKL2-RP-054, 2026-12-22)

| 지적 항목 | 내용 | 반영 위치 |
| --- | --- | --- |
| PKL3 T-36 / PKL2 P3-05 | 공백 제거 compact 스캔에서 `disk-`/`task-`/`mask-` 정상 단어 오차단 | `buildCompactScan` 원문 위치 맵 + `isCompactTokenBoundary`로 `sk-` 왼쪽 토큰 경계 확인(원문 `(?<![A-Za-z0-9_\-])`와 동일), `sk- <토큰>` 공백 분할 키는 계속 차단 |
| PKL3 T-34 / PKL2 P3-06 | 보이지 않는 문자 정규화가 6종 한정(`U+200E/202A/2061/2066/180E/034F/3164/2800` 우회) | `INVISIBLE_CHAR_RE`를 `[\u00AD\u034F\u061C\u180E\u200B-\u200F\u202A-\u202E\u2060-\u2069\u3164\u2800\uFEFF]`로 확대 |
| PKL3 C-13c / PKL2 P3-04 | 같은 분 `A→B→A` 혼합 시 단일 슬롯 카운터 리셋으로 ID 중복 | `commandSequence`를 `Object.create(null)` 기반 `stamp|type` 카운터 맵으로 변경 |

## P3 보강 대응표 (2026-12-22)

| 지적 항목 | 내용 | 반영 위치 |
| --- | --- | --- |
| PKL2 P3-03 | email 정규식 O(n^2) | `scanSensitiveText` `@` 빠른 탈출(`requires: '@'`), 로컬부 64자·도메인 255자 상한 |
| PKL3 T-21·T-22, PKL2 O-02 | 40자 SHA·64자 SHA-256·UUID·자체 ID 과차단 | `long-token` `allowIdentifier` + `ALLOWED_IDENTIFIER_PATTERNS` (비밀 키 접두사는 계속 차단) |
| PKL3 T-11~T-14, PKL2 O-01 | 대소문자·PGP·전화 변형·AWS·ZWSP | `flags: 'gi'`, PGP 헤더, `+82`/`02`/전각 전화, `AKIA…`/`sk-…`, `normalizeForScan`·compact 보조 검사 |
| PKL2 P3-01, PKL3 D-15 | 72시간 경계 `>` | `age >= STALE_AFTER_MS` (세 곳: 정렬·집계·배지) |
| PKL3 D-16·D-17 | `MAX_ITEMS` 절단이 정렬 전 | `sortNewestFirst` 후 `slice(0, MAX_ITEMS.tasks/messages)` |
| PKL3 C-12 | 제어문자 잔존 | `CONTROL_CHAR_RE`(`\x00`~`\x1F`, `\x7F`)를 `cleanText`에서 공백 처리 |
| PKL3 C-13 | 같은 분 동일 ID | `nextCommandSuffix`로 첫 생성은 기존 형식, 반복 생성은 `-2`, `-3` … 접미 |
| PKL2 P3-02 | README “파일 하나만” 문구 | `command-center-mobile/README.md`: 3개 파일(`index.html`, `styles.css`, `app.js`) 안내로 정정 |

## 한계

- PoC이며 실제 시트·Apps Script·브리지와 연결되어 있지 않다. 시트 → 스냅샷 JSON 변환기는
  이 폴더 범위 밖이다.
- 인증·다중 사용자·서버 저장 기능은 없다.
- 기기 안에서 로컬 파일만 읽는다.
- 샘플 값은 모두 합성이며 실제 연구소 상태가 아니다.
- `\p{Cf}`가 아닌 희귀 비가시 문자(`U+115F`·`U+FE0F`·`U+180B`~`180D` 등 Mn/Lo 범주)는
  토큰 사이에 끼우면 여전히 탐지를 피할 수 있다(PKL2 O-06 잔여, 비차단 관찰).
