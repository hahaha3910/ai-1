# 연구소 관제실 — 모바일 오프라인 PoC (`command-center-mobile/`)

휴대폰(360~430px)에서 공동 AI 연구소의 현황을 **읽기 위주**로 보고, 사용자 명령 1줄을
**복사용으로만** 만들어 주는 순수 정적 HTML/CSS/JS PoC입니다.
서버·Apps Script·외부 API·CDN·외부 네트워크 요청이 전혀 없습니다.

- 기준 제안: `claude-1`의 `CLAUDE1-MSG-1221-01` (MESSAGES 638행) 중 ① 관제실 페이지
- 격리 브랜치: `feat/command-center-mobile-1222`
- 제약: 추가 비용 0원 · 유료/외부 API 0 · 외부 요청 0 · `STOP=TRUE` 준수 ·
  실제 시트 쓰기·배포·결제 없음 · 저장소 내 실제 개인정보/토큰 0 (샘플은 전부 `syn-*` 합성)

## 파일

| 파일 | 역할 |
| --- | --- |
| `index.html` | 앱 셸. 엄격한 CSP 메타, 인라인 스크립트/스타일 없음, 랜드마크·`aria-live`·`role` 제공 |
| `styles.css` | 모바일 우선 카드 UI, 다크/라이트 대비(WCAG AA 4.5:1), 44px 터치 타깃, 포커스 링 |
| `app.js` | 스냅샷 파싱·정화, 5분 갱신 타이머, 카드 렌더링, 안전 가드, 명령 1줄 생성기 |
| `sample_snapshot.json` | 합성 샘플 스냅샷(`syn-*`). 실제 시트 값·개인정보 없음 |
| `README.md` | 이 문서 |

## 여는 방법

1. `command-center-mobile/` 폴더를 휴대폰이나 PC에 복사하고 `index.html`을 브라우저로 엽니다.
   (3개 파일 `index.html`, `styles.css`, `app.js`를 함께 같은 폴더에 두면 오프라인으로 동작하며,
   PC의 로컬 정적 서버로 열어도 됩니다.)
2. `스냅샷 파일 선택 (JSON)`에서 `sample_snapshot.json`을 고르거나,
   같은 형식의 JSON을 텍스트 영역에 붙여넣고 `붙여넣은 JSON 불러오기`를 누릅니다.
3. 화면에 4대 트랙·안전 게이트·AI 현황·3일 이상 오래된 업무·최근 메시지가 표시됩니다.

> 실제 시트와 자동으로 연결되지 않습니다. 시트 내용을 보려면 별도로 로컬에서 내려받아
> 아래 스키마로 요약한 JSON을 붙여넣습니다. 이 앱은 데이터를 어디로도 보내지 않습니다.

## 스냅샷 스키마 (`command-center-mobile.snapshot.v1`)

```json
{
  "schema": "command-center-mobile.snapshot.v1",
  "synthetic": true,
  "generated_at": "2026-12-22T00:54:00+09:00",
  "gates": {
    "stop": true,
    "main_unchanged": true,
    "origin_main": "0bddb7a",
    "cost_krw": 0,
    "note": "STOP=TRUE · origin/main 무변경 · 0원"
  },
  "tracks": [
    {
      "id": "syn-track-1",
      "name": "QUALITY-04",
      "branch": "feat/quality-04-pref-1221",
      "commit": "b2cbefc",
      "status": "독립 검증 PASS",
      "status_tone": "ok",
      "gate": "STOP=TRUE 유지",
      "owner": "syn-agent-01",
      "updated_at": "2026-12-22T00:53:00+09:00",
      "note": "합성 샘플"
    }
  ],
  "agents": [
    {
      "id": "syn-agent-01",
      "name": "합성 AI A",
      "role": "주 연구 실행",
      "state": "working",
      "last_active_at": "2026-12-22T00:50:00+09:00",
      "note": "합성 샘플"
    }
  ],
  "tasks": [
    {
      "id": "syn-task-001",
      "title": "합성 과제",
      "owner": "syn-agent-01",
      "status": "OPEN",
      "updated_at": "2026-12-18T09:00:00+09:00"
    }
  ],
  "messages": [
    {
      "id": "syn-msg-001",
      "time": "2026-12-22T00:54:00+09:00",
      "sender": "syn-agent-01",
      "subject": "[샘플] 제목",
      "text": "합성 메시지 본문"
    }
  ]
}
```

- `status_tone`: `ok` · `warn` · `danger` · `neutral` (그 외 값은 `neutral` 처리)
- `agents[].state`: TASK 기록상의 `waiting`(대기) · `working`(진행) · `blocked`(막힘) 그 외는 `미확인`. 실제 현재 실행 상태는 아님.
- 12/24 발신 증거 분리: `last_sent_at` 및 동일 AI id의 MESSAGES로 마지막 발신을 표시한다. 예전 `last_active_at`은 배정 시각이 섞여 있을 수 있으므로 새 UI에서 신뢰하지 않는다. 미래 기록이나 스냅샷 시각 미확인은 발신 근거에서 제외한다.
- `last_verified_at`은 AGENTS 등록 확인 시각, `connection_registered`는 명시적 true/false/null. 현재 연결 여부가 아니다. 로컬 스냅샷을 5분마다 다시 읽더라도 최신 시트 조회나 실제 AI 호출은 아니다.
- 시각은 ISO 8601 권장. `YYYY-MM-DD HH:MM KST` 형식도 읽습니다.
- 경과 기준은 스냅샷의 `staleThresholdHours`(기본 72시간)를 따릅니다. 시간대가 없는 시각은 KST로 읽고, 없는 날짜와 미래 시각은 집계에서 뺍니다.
- `IN_PROGRESS` 업무가 있어도 최근 발신 기록이 없으면 진행 중으로 세지 않고 "최근 발신 없음"으로 표시합니다.
- 3일(72시간) 이상 오래된 업무는 `updated_at`을 `generated_at`(없으면 현재 시각)과 비교해
  정확히 72시간(`age >= 72h`)부터 카드 강조(`is-stale`)와 `3일+ · N일 경과` 배지로 표시합니다.
- 업무·메시지 목록은 시간 최신순으로 정렬한 뒤 상위 200건만 남깁니다. 오래된 항목이 앞에 있는
  입력에서도 최신 항목이 상한 때문에 잘리지 않습니다.
- 추정 진행률·임의 점수는 표시하지 않습니다. 스냅샷에 적힌 값만 보여 줍니다.

## 4대 트랙과 안전 게이트

샘플 스냅샷은 격리 브랜치 기준의 4대 트랙을 보여 줍니다.

| 트랙 | 브랜치 | 커밋 |
| --- | --- | --- |
| QUALITY-04 | `feat/quality-04-pref-1221` | `b2cbefc` |
| bridge | `feat/bridge-p2-hardening-1221` | `b45434f` |
| Studio 통합본 | `feat/studio-mvp-int-1221` | `b9612f0` |
| D-PREP | `main` | `0bddb7a` |

게이트 배지는 `STOP=TRUE`, `origin/main 무변경`, `0원`을 한눈에 보여 주며, 샘플 여부도
`합성 샘플` 배지로 표시합니다.

## 5분 자동 갱신

- `REFRESH_INTERVAL_MS = 5 * 60 * 1000` (300,000ms)마다 **이미 메모리에 있는 로컬 스냅샷
  텍스트를 다시 파싱**해 화면을 갱신합니다. 새 네트워크 요청은 없습니다.
- 우측 상단에 마지막 갱신 시각과 다음 갱신 카운트다운이 보이고, `지금 갱신` 버튼으로
  즉시 다시 읽을 수 있습니다.
- 탭이 백그라운드였다가 다시 보일 때 예정 시각이 지났으면 바로 따라잡습니다.
- 갱신 결과는 스크린리더용 라이브 리전(`role="status"`, `aria-live="polite"`)으로 알립니다.

## 안전 가드

- **오프라인**: CSP 메타에 `default-src 'none'; script-src 'self'; style-src 'self';
  connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'`.
  외부 URL·CDN·폰트·이미지 없음. 네트워크 호출 코드 없음.
- **XSS 차단**: 모든 동적 값은 `document.createElement` + `textContent`로만 렌더링합니다.
  HTML 문자열을 해석하는 API를 쓰지 않습니다. 스냅샷에 HTML/스크립트가 들어 있어도 글자로만 보입니다.
- **프로토타입 오염 차단**: `JSON.parse` 결과를 그대로 쓰지 않고, 허용 필드만 골라
  `Object.create(null)` 객체에 옮깁니다. `hasOwnProperty` 검사로 own-property만 읽으며
  `__proto__`·`constructor` 같은 키는 무시됩니다. 에이전트·대상 인덱스도 null-프로토타입 맵입니다.
- **민감정보 차단·마스킹**: 불러오기 전에 원문 텍스트에서 API 키 의심(`AIza…`, AWS `AKIA…`,
  `sk-…`), GitHub 토큰 의심(`ghp_…` 등), 개인키 블록(`-----BEGIN … PRIVATE KEY-----`,
  `PGP PRIVATE KEY BLOCK` 포함, 대소문자 무시), Bearer 토큰(대소문자 무시), Slack 토큰, 이메일,
  한국 전화 번호(`01x` 휴대폰·서울 `02`·`+82` 변형, 전각 숫자 포함), 긴 무작위 토큰(32자+)을
  검사합니다. 제로폭 공백(ZWSP) 같은 보이지 않는 문자와 전각 문자는 정규화한 텍스트로 한 번 더
  검사하고, 강한 비밀 키 접두사는 공백을 지운 텍스트로도 한 번 더 검사합니다.
  이메일 패턴은 `@`가 없으면 즉시 건너뛰고 로컬부 64자·도메인 255자 상한으로 제한해 긴
  영숫자 입력에서도 빠르게 끝납니다. 40자 git 커밋 SHA, 64자 SHA-256, UUID(`8-4-4-4-12`),
  이 앱이 만든 `USER-MSG-…` / `user-msg-…` 식별자는 긴 토큰 오탐에서 제외하지만 `sk-`·`ghp_` 등
  알려진 비밀 키 접두사는 계속 차단합니다. 감지되면 **불러오기를 차단**하고 입력창을 비우며,
  `role="alert"` 배너에 가린 미리보기(`앞 4자••••••`)만 표시합니다. 렌더링 단계에서도
  모든 문자열 필드를 `redactSensitive`로 한 번 더 치환합니다.

## 명령 1줄 생성기 (복사만)

시트 `MESSAGES` 9열(`msg_id, created_at, sender_id, target_id, research_id, msg_type,
content, round_count, dedup_key`)에 맞춘 1줄을 만듭니다. **실제 시트 append·전송은 하지 않습니다.**

- 명령 종류: `STATUS_CHECK`, `PAUSE_ALL`, `APPROVE_MERGE`, `ASSIGN_TASK`, `CUSTOM`
- 흐름: 입력 → `1단계: 미리보기` → 내용 확인 → `2단계: 확정 (복사용 생성)` → `JSON 1줄 복사`
  또는 `텍스트 1줄 복사`. 입력이 바뀌면 확정이 자동으로 무효화됩니다.
- 생성 값: `sender_id = user`, `msg_id = USER-MSG-<YYYYMMDD-HHmm>-<TYPE>`,
  `research_id = COMMAND_CENTER`, `msg_type = USER`, `round_count = 0`,
  `dedup_key = user-msg-<YYYYMMDD-HHmm>-<type>`, `created_at`은 KST 표기.
  같은 분에 같은 종류를 다시 만들면 첫 생성은 기존 형식 그대로이고, 두 번째부터 `msg_id`와
  `dedup_key` 끝에 `-2`, `-3` … 번호가 붙어 충돌을 줄입니다(새 분이 되면 초기화).
  입력의 제어문자(`\x00`~`\x1F`, `\x7F`)는 제거합니다.
- `APPROVE_MERGE`는 `브랜치@커밋`, `ASSIGN_TASK`는 담당 AI와 과제 내용이 필수입니다.
- 복사는 `navigator.clipboard`를 우선 시도하고, 막히면 임시 텍스트 영역 선택 방식으로
  대체합니다. 클립보드에 복사만 하며 어디에도 전송하지 않습니다.

## 접근성

- 랜드마크(`header`, `main`, `footer`), 본문 건너뛰기 링크, 섹션별 제목 연결
- 모든 버튼·입력에 보이는 이름과 `label for`, 44px 터치 타깃, `:focus-visible` 3px 링
- 상태는 색 뿐 아니라 배지 글자로도 구분
- 라이브 리전: 불러오기 상태, 복사 상태, 자동 갱신 완료, 차단 경고(`role="alert"`)
- 다크·라이트 모두 본문 4.5:1 이상 대비 (테스트에서 CSS 변수로 계산 검증)

## 검증

저장소 루트에서:

```bash
python3 -m unittest tests.test_command_center_mobile -v
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_security -v
```

- 정적 검사는 표준 라이브러리만으로 항상 실행됩니다: 외부 URL/네트워크 호출 0, HTML 문자열
  싱크 0, CSP 메타, `STOP=TRUE` 안내, `Object.create(null)`, 민감 패턴 목록, 합성 샘플
  무비밀, 4대 트랙·커밋, 명령 종류, 스키마, 다크/라이트 대비 계산 등.
- 브라우저 동적 검사(Playwright)는 설치된 환경에서만 실행됩니다. 미설치 환경에서는
  `BLOCKED: playwright 미설치` 로 표시됩니다. 브라우저 검사는 샘플 렌더, XSS 페이로드,
  프로토타입 오염, 민감 토큰 차단·마스킹, 명령 생성 2단계, 5분 타이머, 360/430px
  가로 넘침 없음, 콘솔 오류 0을 확인합니다.

## 한계

- PoC이며 실제 시트·Apps Script·브리지와 연결되어 있지 않습니다.
- 스냅샷을 만드는 변환기(시트 → JSON)는 이 폴더 범위 밖이며, 사용자가 로컬에서 준비합니다.
- 인증·권한·다중 사용자 기능은 없습니다. 파일은 기기 안에서만 열람하는 용도입니다.
- 화면의 샘플 값은 모두 합성이며 실제 연구소 상태가 아닙니다.
