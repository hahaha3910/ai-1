# AI Lab Worker Bridge — Google Apps Script 웹앱 (`bridge/Code.gs`)

공동 AI 연구소 Google Sheets(시트)와 로컬 Windows 작업자(`worker/`), ChatGPT Custom GPT Action을
연결하는 **Google Apps Script 웹앱 코드**다. 이 저장소의 `bridge/Code.gs`가 검토·배포용 원본이며,
시트 ID·API 키·작업자 토큰 같은 비밀 값은 **전부 스크립트 속성(Script Properties)에만** 둔다.

- 버전: **1.4.0** (GPT-DEV-037 — 토큰 필수 바인딩·대상 PC 제한·lease/fencing 필수·재전송 멱등성)
- 비용: 투자금 0원 · 유료 API 0원 (Apps Script·Google Sheets 무료 범위)
- 공개 포트 없음: 이 웹앱은 사용자가 직접 배포한 `/exec` URL 하나만 쓴다.
- 마이그레이션·롤백: `docs/SECURITY_HARDENING_037.md`

## 1. 이 버전에서 바뀐 점

### v1.4.0 (GPT-DEV-037) — 인증 갭 수정·보안 강화

| 항목 | v1.3.0 | v1.4.0 |
| --- | --- | --- |
| 토큰 바인딩 | `worker_id` 만 선택 검증, `agent_id` 대조 없음 | **`worker_id` + `agent_id` 둘 다 필수**. 바인딩 없는 토큰은 `TOKEN_BINDING_MISSING` |
| 요청 신원 불일치 | `worker_id` 가 둘 다 있을 때만 비교 | `worker_id` 불일치 `WORKER_ID_MISMATCH`, `agent_id` 불일치 `WORKER_AGENT_MISMATCH`. 요청 `agent_id` 생략 시 토큰 값 사용(요청값이 토큰값을 덮어쓰지 못함) |
| 대상 PC 제한 | 없음(`to_ai` 만) | TASK 선택 보조 컬럼 **`target_worker_id`**: 값이 있으면 그 `worker_id` 만 lease 가능. 비어 있으면 기존대로 `to_ai == agent_id` |
| `lease_id`·`fencing_token` | 선택(`REQUIRE_FENCING=false`) | `heartbeat`/`checkpoint`/`results`(`complete`)/`handoff` 에서 **필수**. 누락·불일치·오래된 값은 `LEASE_REQUIRED` / `WORKER_FENCING_MISMATCH` |
| 재전송 멱등성 | 부분적 | 완료 후 같은 `lease_id`·`fencing_token` 재전송은 `DUPLICATE` — TASK 행·완료 원장을 덮어쓰지 않는다 |

### v1.3.0 (GPT-DEV-034) — POST body 전용 인증

| 항목 | v1.2.0 | v1.3.0 |
| --- | --- | --- |
| `doGet` (GET 요청) | 쿼리 `api_key`로 `read`/`info` 허용, `/exec/tasks?worker_token=` 폴링 | **인증 없음** — 비비밀 상태만 반환: `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}` |
| 작업자 큐 8개 경로 | `GET /tasks`(쿼리 토큰) 허용 | **`POST` + JSON 본문 `worker_token`만** 허용 (쿼리 `worker_token` → `WORKER_TOKEN_IN_QUERY`) |
| 일반 브리지 작업 | POST 본문 `api_key` (쿼리도 병합) | POST **JSON 본문 `api_key`만** (쿼리 `api_key` 미수용) |
| 시트 ID | 코드에 하드코딩 후 속성으로 덮어쓰기 | **하드코딩 제거** — 스크립트 속성 `LAB_SPREADSHEET_ID`에서만 읽음(없으면 `SERVER_NOT_CONFIGURED`) |

### 작업자 큐 라우트 (모두 `POST` + JSON 본문 `worker_token`)

| 라우트(`action=` 또는 `/exec/<path>`) | 필요 scope | 용도 |
| --- | --- | --- |
| `tasks` | `worker:poll` | 작업 받기(lease) — `GET /tasks`는 더 이상 작업을 주지 않는다 |
| `lease` | `worker:poll` | `tasks`와 같은 응답(`leases` 키 포함) |
| `heartbeat` | `worker:poll` | lease 연장 (`lease_id` + `fencing_token` 필수) |
| `checkpoint` | `worker:poll` | 진행 체크포인트 저장 (`lease_id` + `fencing_token` 필수) |
| `results` (`complete` 별칭) | `worker:report` | 결과 보고 (`lease_id` + `fencing_token` 필수) |
| `handoff` | `worker:report` | 다른 작업자에게 인계 (`lease_id` + `fencing_token` 필수) |
| `handoff/accept` | `worker:poll` | 인계 수락 (`target_worker_id` 가 있으면 그 worker 만) |
| `handoff/cancel` | `worker:report` | 인계 취소 |

모든 경로에서 토큰의 **`expires_at` 만료**, **scope(`worker:poll` / `worker:report`)**, **`worker_id`·`agent_id` 필수 바인딩**을
검증한다. 요청 본문의 `worker_id`/`agent_id` 가 토큰 바인딩과 다르면 각각 `WORKER_ID_MISMATCH` /
`WORKER_AGENT_MISMATCH` 로 거부한다. 토큰은 서버에 SHA-256 해시로만 저장하며(`LAB_WORKER_TOKENS`), 원문은
사용자 PC의 환경변수 `AI_LAB_WORKER_TOKEN`에만 둔다.

> Apps Script는 요청 헤더(`Authorization` 등)를 읽을 수 없고 HTTP 상태코드도 설정할 수 없다.
> 그래서 인증은 본문으로만 받고, 성공/실패는 HTTP 200 + JSON `ok`/`code`로 판별한다.

## 2. 배포 절차 (사용자 승인 후에만 실행)

> **중요:** 이 문서는 절차만 설명한다. 실제 웹앱 배포(공개 접근 가능한 `/exec` 생성)와 실제 원격 실행은
> **검토 후 사용자 승인을 받은 뒤** 본인이 직접 진행한다. 이 저장소에는 배포된 URL·시트 ID·키·토큰을 적지 않는다.

### 2-1. Apps Script 프로젝트 만들기

1. <https://script.google.com> 에서 새 프로젝트를 만든다. (예: 프로젝트 이름 `AI Lab Worker Bridge`)
2. 편집기의 `Code.gs` 내용을 지우고 이 저장소의 [`bridge/Code.gs`](./Code.gs) **전체**를 붙여넣고 저장한다.

### 2-2. 스크립트 속성(Script Properties) 설정

Apps Script 편집기 왼쪽 톱니바퀴 **프로젝트 설정 > 스크립트 속성 > 스크립트 속성 추가**에서 아래를 넣는다.
값은 이 저장소·문서·채팅에 남기지 않는다.

| 속성 이름 | 필수 | 값 | 설명 |
| --- | --- | --- | --- |
| `LAB_SPREADSHEET_ID` | **필수** | 공동 AI 연구소 스프레드시트 ID | 코드에 하드코딩되어 있지 않다. 비어 있으면 모든 시트 접근이 `SERVER_NOT_CONFIGURED`로 거부된다 |
| `LAB_API_KEY` | **필수** | 임의의 긴 공용 키 | 일반 브리지 작업(`read`/`info`/`append`/`update_row`/`promote_to_knowledge`)의 `api_key` |
| `LAB_API_KEY_CHATGPT` | 선택 | ChatGPT 전용 키 | 있으면 `caller_ai`가 ChatGPT로 고정된다 |
| `LAB_API_KEY_PICKLE` | 선택 | Pickle 전용 키 | 있으면 `caller_ai`가 Pickle로 고정된다 |
| `LAB_WORKER_TOKENS` | 작업자 큐 사용 시 필수 | 해시 레지스트리 JSON | `python scripts/issue_worker_token.py --print-gas-json` 출력값(원문 토큰 없음, SHA-256 해시·만료·scope·바인딩만) |
| `LAB_WORKER_STOP` | 선택 | `TRUE` / `FALSE` | `TRUE`면 새 작업 배포를 멈춘다(이미 받은 작업의 결과 보고는 허용). 편집기 함수 `setWorkerStop(true/false)`로도 바꿀 수 있다 |

- `LAB_WORKER_TOKENS`에 `token`·`raw`·`secret` 같은 원문 필드가 하나라도 있으면 서버가 설정 오류로 거부한다(fail-closed).
- 토큰 발급·폐기·회전은 저장소의 `scripts/issue_worker_token.py`를 쓴다. 원문 토큰은 화면에 출력되지 않고
  Windows 사용자 환경변수 `AI_LAB_WORKER_TOKEN`에만 들어간다.

### 2-3. 시트 준비

편집기에서 `setupLab` 함수를 한 번 실행한다. 10개 탭(`RESEARCH`, `DATA`, `DEBATE`, `EXPERIMENT`, `ERROR LOG`,
`KNOWLEDGE`, `TASK`, `REPORT`, `AGENTS`, `MESSAGES`)의 헤더와 `TASK` 보조 컬럼(`parent_task_id`, `depth`,
`target_worker_id`)을 확인/생성한다. `target_worker_id` 는 선택 컬럼이며 비어 있으면 기존 TASK 행(10·12컬럼)과
100% 같게 동작한다. 스크립트 실행 계정에 해당 시트의 편집 권한이 있어야 한다.

### 2-4. 웹앱 배포 (사용자 승인 후)

1. 편집기 오른쪽 위 **배포 > 새 배포** → 유형 **웹 앱**.
2. 설명(예: `worker-bridge v1.4.0`), 실행 계정 **나**, 액세스 **모든 사용자(Anyone)** 로 설정한다.
   (ChatGPT Action과 로컬 작업자가 로그인 없이 호출하려면 Anyone이어야 한다. URL은 공개될 수 있으므로
   위 시크릿 값 검증이 유일한 관문이다.)
3. 배포 후 나오는 **웹 앱 URL(`.../exec`)** 을 복사해 본인 PC의 작업자 설정에만 넣는다.
   - 이 URL 자체를 저장소·시트 공개 칸·채팅에 남기지 않는다.
4. 코드를 고칠 때는 **배포 관리 > 수정 > 버전: 새 버전**으로 다시 배포해야 반영된다.

### 2-5. 작업자 클라이언트 설정 (Windows PC, 저장소 폴더)

1. 단기 토큰 발급(원문 미출력, **v1.4.0부터 `--worker-id`·`--agent-id` 필수**):
   ```
   python scripts\issue_worker_token.py --scope worker:poll --scope worker:report --ttl-hours 12 --worker-id win-pc-01 --agent-id pickle-1 --set-env
   python scripts\issue_worker_token.py --print-gas-json
   ```
   두 번째 출력(해시만)을 스크립트 속성 `LAB_WORKER_TOKENS`에 붙여넣는다. 기존 토큰에 `worker_id`/`agent_id`
   바인딩이 없으면 서버가 `TOKEN_BINDING_MISSING` 으로 거부하므로 새 토큰으로 교체해야 한다(같은 PC의
   `worker_id`·`agent_id`·scope·만료를 유지해 재발급).
2. `%LOCALAPPDATA%\AiLabWorker\config.json`의 `queue_url`에 2-4에서 복사한 **본인 `/exec` URL**,
   `auth_mode`는 `"body"`, `worker_id`·`agent_id`를 넣는다.
   - `auth_mode: "body"`는 `POST /tasks` JSON 본문에 `worker_token`을 넣고 URL 쿼리·Authorization 헤더에는
     토큰을 넣지 않는다.
3. 오프라인 확인만 할 때: `run_worker.cmd --status` (또는 `python -m worker.local_worker --config … --status`).
4. **실제 연결(`--once`)은 사용자 승인 후에만** 실행한다.

### 2-6. ChatGPT Custom GPT Action (선택)

GPT 편집기의 Actions 인증은 **None**으로 두고, 요청 본문(JSON)의 `api_key` 필드에 `LAB_API_KEY` 값을 넣도록
Instructions에 적는다. 스키마는 작업 공간의 `work/ai-lab-bridge/openapi.yaml`(v1.4.0)을 쓴다.

## 3. 확인 방법 (배포 없이 로컬에서)

```bash
# 저장소 테스트(큐 서버·워커 클라이언트·비밀 스캔 포함)
python3 -m unittest discover -s tests

# 비밀 스캔만
python3 -m unittest tests.test_security -v
```

- `tests/test_security.py`가 이 저장소의 모든 텍스트 파일에서 이메일·전화번호·API 키·긴 불투명 ID(시트 ID 포함)를
  스캔해 0건이어야 통과한다.
- Apps Script 모의 실행 테스트(`gas_mocks.js` + `test_bridge.py`, `test_openapi.py`)는 실제 시트 ID가 들어간
  테스트 전용 파일이 필요해 이 저장소 밖(작업 공간 `work/ai-lab-bridge/tests/`)에만 둔다.

### 응답 코드 요약

| `code` | 의미 |
| --- | --- |
| `WORKER_TOKEN_REQUIRED` | POST JSON 본문에 `worker_token`이 없음 |
| `WORKER_TOKEN_IN_QUERY` | URL 쿼리로 `worker_token`을 보냄 — 거부 (경로·본문으로만) |
| `WORKER_TOKEN_INVALID` / `WORKER_TOKEN_REVOKED` / `WORKER_TOKEN_EXPIRED` | 토큰 불일치·폐기·만료 |
| `WORKER_SCOPE_DENIED` | 그 경로에 필요한 scope(`worker:poll` 또는 `worker:report`)가 없음 |
| `WORKER_ID_MISMATCH` | 토큰에 묶인 `worker_id`와 요청 `worker_id`가 다름 |
| `WORKER_AGENT_MISMATCH` | 토큰에 묶인 `agent_id`와 요청 `agent_id`가 다름 |
| `TOKEN_BINDING_MISSING` | 토큰 항목에 `worker_id` 또는 `agent_id` 바인딩이 없음 — 새 토큰 발급 필요 |
| `LEASE_REQUIRED` | `lease_id` 없이 `heartbeat`/`checkpoint`/`results`/`handoff` 를 호출함 |
| `WORKER_FENCING_MISMATCH` | `fencing_token` 누락·현재 lease 와 불일치·완료된 lease 와 다름(오래된 값) |
| `WORKER_TARGET_MISMATCH` | TASK 에 `target_worker_id` 가 있는데 다른 worker 가 인수 시도 |
| `SERVER_NOT_CONFIGURED` | `LAB_SPREADSHEET_ID`·`LAB_API_KEY`·`LAB_WORKER_TOKENS` 등 필수 속성이 없음 |
| `UNAUTHORIZED` | 일반 브리지 작업의 `api_key`가 없거나 틀림 |

## 4. 보안 주의사항

- 시트 ID, `LAB_API_KEY`, `LAB_WORKER_TOKENS`의 해시가 아닌 원문, 토큰 원문, 배포된 `/exec` URL을 커밋·문서·시트에
  적지 않는다. 이 저장소의 `bridge/Code.gs`에는 시트 ID도 들어 있지 않다.
- `GET`은 어떤 쿼리(`worker_token`, `api_key`)가 와도 데이터를 반환하지 않는다.
- 토큰은 짧게 발급하고(`--ttl-hours`, 최대 168시간) 유출 의심 시 `--revoke`로 폐기한 뒤 새로 발급한다.
- 긴급 정지: 스크립트 속성 `LAB_WORKER_STOP=TRUE` (또는 `setWorkerStop(true)`). 이미 받은 작업의 결과 보고는 계속 받는다.
