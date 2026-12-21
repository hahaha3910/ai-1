/**
 * ============================================================================
 *  AI LAB BRIDGE — Google Apps Script 웹앱 (Code.gs)  v1.4.2
 *  공동 AI 연구소 (Pickle × ChatGPT) Google Sheets 브리지 (Worker Bridge)
 * ----------------------------------------------------------------------------
 *  구조
 *    ChatGPT(Custom GPT Action) / Pickle / 테스트 스크립트
 *        └─ POST https://script.google.com/macros/s/<DEPLOY_ID>/exec
 *              body: { "api_key": "...", "action": "read|info|append|update_row|promote_to_knowledge", ... }
 *        └─ Apps Script(doPost) → 이 코드 → 공동 연구소 스프레드시트
 *
 *  ★ v1.2.0 추가 — 작업자 큐 (GPT-DEV-032)
 *    로컬 Windows 작업자가 무료 HTTPS 경로로 바로 쓰도록 다음 라우트를 추가했다.
 *      GET  /exec/tasks?worker_id=&limit=   (또는 action=worker_poll)  scope worker:poll
 *      POST /exec/lease                     (worker_poll 과 같은 응답, leases 키 포함)
 *      POST /exec/heartbeat                 scope worker:poll
 *      POST /exec/checkpoint                scope worker:poll
 *      POST /exec/results                   scope worker:report
 *      POST /exec/handoff                   scope worker:report
 *      POST /exec/handoff/accept            scope worker:poll
 *      POST /exec/handoff/cancel            scope worker:report
 *    인증은 짧은 수명의 작업자 토큰이며, 서버에는 SHA-256 해시·만료·scope 만 둔다
 *    (스크립트 속성 LAB_WORKER_TOKENS). 헤더를 읽을 수 없으므로 토큰은 본문의
 *    worker_token 필드로 받는다. 긴급 정지는 스크립트 속성 LAB_WORKER_STOP=TRUE.
 *    실제 HTTPS 엔드포인트는 사용자가 직접 배포한 이 웹앱의 /exec URL 이다
 *    (예시 URL 을 코드/문서에 적지 않는다).
 *
 *  ★ v1.3.0 변경 — POST body 전용 인증 (GPT-DEV-034)
 *    - doGet 등 GET 요청은 어떤 인증도 받지 않고 비비밀 상태
 *      {"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"} 만 반환한다.
 *      (URL 쿼리로 worker_token/api_key 를 보내는 경로를 완전히 없앤다)
 *    - 작업자 큐 8개 경로(tasks, lease, heartbeat, checkpoint, results, handoff,
 *      handoff/accept, handoff/cancel)는 POST 요청 + JSON 본문(worker_token)으로만 인증한다.
 *      쿼리 worker_token 은 WORKER_TOKEN_IN_QUERY 로 거부한다.
 *      모든 경로에서 expires_at · scope(worker:poll/worker:report) · worker_id 바인딩을 검증한다.
 *    - 스프레드시트 ID 는 코드에 하드코딩하지 않고 스크립트 속성 LAB_SPREADSHEET_ID 에서만 읽는다.
 *
 *  ★ v1.4.2 변경 — 클로드 1 P2 4건 보강 (CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001)
 *    - (a) workerPropMap_ fail-closed: LEASES/DONE/ATTEMPTS 등 작업자 상태 JSON 파싱 실패·
 *      비객체 값 시 빈 맵 {} 로 대체하지 않고 STATE_CORRUPT 오류 + LAB_WORKER_STOP=TRUE 전환.
 *      (활성 lease·완료 원장 소실로 인한 중복 실행 차단)
 *    - (b) saveWorkerPropMaps_: 상태 맵 저장 전 UTF-8 바이트 크기(8KB 상한)를 전부 검사해
 *      하나라도 넘거나 쓰기 실패 시 아무것도 남기지 않는다(전부 성공/전부 거부 + 롤백 + 읽기 검증).
 *      크기 초과·저장 실패 시 LAB_WORKER_STOP=TRUE 로 fail-closed.
 *    - (c) bumpWriteBudget_: LockService 스크립트 잠금 안에서 get→put 을 원자적으로 수행하고
 *      CacheService 장애 시 WRITE_BUDGET_UNAVAILABLE 로 fail-closed (기존 fail-open 제거).
 *    - (d) authenticate_/authenticateWorker_: 인증 실패 횟수를 CacheService 로 카운트해
 *      10분 내 10회 초과 시 AUTH_RATE_LIMITED 로 일시 거부(종류별 API 키/작업자 토큰 분리).
 *      성공/실패 감사 로그는 키 종류·사유 코드만 남기고 키/토큰/해시 값은 절대 남기지 않는다.
 *
 *  ★ v1.4.2-fix 변경 — PKL3-RP-073 (F-01 P2·F-02·F-03) / PKL2-RP-049 P3 보강
 *    - [F-01] trimWorkerLedgerMap_: DONE·HANDOFFS·CHECKPOINTS 원장 맵을 saveWorkerPropMaps_ 직전에
 *      엔트리 수 상한과 UTF-8 바이트 예산(MAX_STATE_PROP_TRIM_BYTES=7200) 안으로 오래된 것부터 정리한다.
 *      정상 완료 40~65건 이상에서 8KB 가드가 먼저 걸려 WORKER_STATE_TOO_LARGE + STOP 이 되던 문제 해결.
 *      마지막 1건은 지우지 않므로 단일 엔트리 초과·LEASES/ATTEMPTS 는 기존처럼 fail-closed.
 *    - [F-02] assertCheckpointSize_/assertLedgerEntrySize_: checkpoint(≤4,096B)·원장 단일 엔트리(≤6,144B)
 *      를 입력 단계에서 UTF-8 바이트로 검사해 TOO_LARGE+STOP 대신 FIELD_TOO_LONG 으로 사전 거부.
 *    - [F-03] ownGet_/toNullProtoMap_: 상태 맵·rowById 를 Object.create(null) 로 돌리고 라우트·전이 맵
 *      조회를 own property 로 제한해 "__proto__"/"constructor"/"toString" 키로 INTERNAL_ERROR 가 나지 않는다.
 *    - [P3] retry_after_seconds 1~600 클램프, WORKER_STATE_UNSERIALIZABLE 도 STOP 전환.
 *
 *  ★ v1.4.2-fix2 변경 — PKL3-RP-074 F-07 / PKL2-RP-050 E-30(X-14) 보강
 *    - [F-07] trimWorkerLedgerMap_ 의 JSON.stringify 를 try 안으로 넣고, 직렬화 불가(순환 참조 등)는
 *      workerStateUnserializable_ 로 serializeWorkerState_ 와 똑같이 WORKER_STATE_UNSERIALIZABLE +
 *      LAB_WORKER_STOP=TRUE fail-closed 처리한다(둘째 맵 이후 순환 참조도 all-or-nothing + STOP 유지).
 *    - [E-30/X-14] CHECKPOINTS 엔트리 수 상한(20) 트림도 Object.keys 순서가 아니라 seq 오름차순으로
 *      정렬한 뒤 오래된 것부터 지운다 — 정수형 task_id 가 새 seq여도 먼저 지워지지 않는다.
 *      workerCheckpoint_ 의 인라인 트림도 같은 trimWorkerLedgerMap_ 을 거친다.
 *
 *  ★ v1.4.1 변경 — P0 #2~#4 보강·STOP fail-closed (GPT-DEV-038 / MUSE1-RP-001)
 *    - [P0 #2] 일반 API 키의 워커 작업 투입 차단: TASK append 에서 task_type 이
 *      ALLOWED_TASKS(status_check/sandbox_test_file/safe_compute)이면 공용 LAB_API_KEY
 *      (caller_ai null)는 WORKER_ENQUEUE_FORBIDDEN 으로 거부한다. AI 신원 고정 키
 *      (LAB_API_KEY_CHATGPT/PICKLE) 또는 별도 생산자 키 LAB_ENQUEUE_API_KEY 만 허용.
 *      일반 R&D TASK(RESEARCH, BUG_FIX, SECURITY_HARDENING 등) 투입은 100% 호환 유지.
 *    - [P0 #2] TASK update_row 는 신원 고정 키(caller_ai)만 허용(CALLER_IDENTITY_REQUIRED),
 *      to_ai/task_type/instruction/target_worker_id 변경은 TASK_CORE_FIELD_IMMUTABLE 로 거부.
 *    - [P0 #3] handoff/accept: STOP 시 WORKER_STOPPED, 종료 TASK 는 WORKER_TASK_TERMINAL,
 *      활성 lease 존재 시 WORKER_ACTIVE_LEASE_EXISTS, 만료(WORKER_HANDOFF_EXPIRED),
 *      to_worker_id 불일치 WORKER_TARGET_MISMATCH, attempt 상한 초과 WORKER_ATTEMPT_EXCEEDED.
 *      handoff/cancel 은 발신/수신 worker 또는 발신 agent 만 허용(WORKER_HANDOFF_FORBIDDEN).
 *    - [P0 #4] results(complete): status 필수(STATUS_REQUIRED)·허용 목록 외 INVALID_STATUS,
 *      lease.task_id 교차 검증(LEASE_TASK_MISMATCH), 서버 도출 dedup_key 불일치
 *      DEDUP_KEY_MISMATCH, delta 봉투도 status·lease_id·fencing_token 필수,
 *      DUPLICATE 는 동일 task_id 의 terminal 완료 상태일 때만 반환.
 *    - [P1] STOP fail-closed: LAB_WORKER_STOP 이 명시적으로 "FALSE" 일 때만 가동.
 *      미설정·빈 값·오타는 모두 STOP=true 로 간주한다.
 *
 *  ★ v1.4.0 변경 — 인증 갭 수정·보안 강화 (GPT-DEV-037)
 *    - 작업자 토큰은 worker_id 와 agent_id 를 **둘 다 필수**로 바인딩한다.
 *      바인딩이 없는 토큰은 매칭 단계에서 TOKEN_BINDING_MISSING 으로 거부한다.
 *    - 모든 작업자 경로에서 요청 worker_id 가 토큰과 다르면 WORKER_ID_MISMATCH,
 *      요청 agent_id 가 토큰과 다르면 WORKER_AGENT_MISMATCH 로 거부한다.
 *      요청 agent_id 를 생략하면 토큰 바인딩 agent_id 를 쓰며, 요청값이 토큰값을 덮어쓸 수 없다.
 *    - TASK 시트 선택 보조 컬럼 target_worker_id: 값이 있으면 그 worker_id 만 lease 할 수 있다.
 *      빈 값인 기존 행은 to_ai == 토큰 agent_id 조건으로 그대로 동작한다(10/12컬럼 호환).
 *    - heartbeat / checkpoint / results(complete) / handoff 는 lease_id 와 fencing_token 이
 *      **필수**다(누락·불일치·오래된 값 거부: LEASE_REQUIRED / WORKER_FENCING_MISMATCH).
 *    - 완료 후 같은 lease_id·fencing_token 재전송은 DUPLICATE 로 응답하고 행·원장을 덮어쓰지 않는다.
 *
 *  ★ 중요한 Apps Script 제약 (이 코드의 보안 설계에 직접 반영됨)
 *    1) doGet(e)/doPost(e) 의 e 에는 HTTP 요청 헤더가 없다.
 *       (Authorization, X-API-Key 같은 헤더는 Apps Script 코드가 읽을 수 없음)
 *       → API 키는 "POST JSON 본문의 api_key 필드" 로 받아 검증한다.
 *       (GET 요청은 비비밀 상태만 반환 — 인증·데이터 접근 없음. 쿼리 api_key 도 받지 않는다)
 *    2) ContentService 는 HTTP 상태코드(401/409 등)나 사용자 응답 헤더를 설정할 수 없다.
 *       → 모든 응답은 HTTP 200 이고, 성공/실패는 JSON 본문의 ok:true/false 와 code 로 판별한다.
 *    3) 웹앱 배포는 "실행: 나 / 액세스: 모든 사용자(Anyone)" 여야 ChatGPT 가 호출할 수 있다.
 *       → URL 자체는 공개될 수 있으므로, 이 코드의 api_key 검증이 유일한 관문이다.
 *         LAB_API_KEY 가 스크립트 속성에 없으면 모든 데이터 요청을 거부한다(fail-closed).
 *
 *  ★ 인증키는 절대 코드/시트에 하드코딩하지 않는다.
 *       PropertiesService.getScriptProperties().getProperty('LAB_API_KEY')
 *
 *  ★ 시트 스키마 (8개 탭)
 *       RESEARCH, DATA, DEBATE, EXPERIMENT, ERROR LOG, KNOWLEDGE, TASK, REPORT
 *    TASK 탭에는 선택 보조 컬럼 2개(parent_task_id, depth)를 setupLab() 이 자동 추가한다.
 *    (기존 A~J 컬럼은 변경하지 않는다)
 *
 *  ★ 공동 연구 주제 기본값
 *       "실물 연계 포켓몬 카드 NFT와 실물 농구 카드 차익 거래"
 *  ★ 시범 단계 규칙
 *       EXPERIMENT/REPORT 의 투자금·유료 API 비용은 0원만 허용 (0 초과 시 거부)
 *  ★ KNOWLEDGE 승격 규칙
 *       KNOWLEDGE 시트에는 append 로 직접 쓸 수 없고, 반대편 AI가 완료한
 *       PROMOTE_TO_KNOWLEDGE TASK(status=DONE, output_ref="VERIFIED: ...") 가 있을 때만
 *       promote_to_knowledge 로 승격된다.
 * ============================================================================
 */

const CONFIG = {
  VERSION: '1.4.2',
  SERVICE: 'ai-lab-worker-bridge',

  // 공동 AI 연구소 스프레드시트 ID 는 스크립트 속성 LAB_SPREADSHEET_ID 에서만 읽는다.
  // (코드·저장소에 시트 ID 를 하드코딩하지 않는다 — 비어 있으면 fail-closed)
  SPREADSHEET_ID: '',

  // 스크립트 속성(PropertiesService) 이름
  PROPS: {
    API_KEY: 'LAB_API_KEY',              // 필수 공용 키
    API_KEY_CHATGPT: 'LAB_API_KEY_CHATGPT', // 선택: ChatGPT 신원 고정 키
    API_KEY_PICKLE: 'LAB_API_KEY_PICKLE',   // 선택: Pickle 신원 고정 키
    ENQUEUE_API_KEY: 'LAB_ENQUEUE_API_KEY',  // v1.4.1: 워커 작업 투입 전용 생산자 키(선택)
    SPREADSHEET_ID: 'LAB_SPREADSHEET_ID',    // 필수: 공동 연구소 시트 ID
    WORKER_TOKENS: 'LAB_WORKER_TOKENS',      // v1.2: 작업자 토큰 해시 레지스트리(JSON)
    WORKER_STOP: 'LAB_WORKER_STOP'           // v1.2: TRUE 면 작업 배포 중지
  },

  // v1.2 작업자 큐 (0원 · 공개 포트 없음 · 최소권한)
  WORKER: {
    ALLOWED_TASKS: ['status_check', 'sandbox_test_file', 'safe_compute'],
    LEASE_TTL_SECONDS: 600,
    MAX_ATTEMPTS: 2,
    MAX_POLL_LIMIT: 3,
    MAX_COMPLETE_BYTES: 64 * 1024,
    REQUIRE_FENCING: true,
    TOKEN_MIN_LENGTH: 24,
    HANDOFF_TTL_SECONDS: 600,
    SUCCESS_STATUSES: ['OK', 'CACHED', 'DONE', 'SUCCESS'],
    RESULT_STATUSES: ['OK', 'CACHED', 'DONE', 'SUCCESS', 'ERROR', 'FAILED', 'REJECTED', 'DENIED',
      'STOPPED', 'WAITING_BUDGET', 'DUPLICATE', 'RUNNING', 'PROGRESS'],
    KNOWN_SCOPES: ['worker:poll', 'worker:report'],
    LEASES_PROP: 'LAB_WORKER_LEASES',
    ATTEMPTS_PROP: 'LAB_WORKER_ATTEMPTS',
    DONE_PROP: 'LAB_WORKER_DONE',
    HANDOFFS_PROP: 'LAB_WORKER_HANDOFFS',
    CHECKPOINTS_PROP: 'LAB_WORKER_CHECKPOINTS',
    FENCE_PROP: 'LAB_WORKER_FENCE',
    CKPT_SEQ_PROP: 'LAB_WORKER_CKPT_SEQ',
    MAX_DONE_ENTRIES: 60,
    MAX_HANDOFFS: 20,
    MAX_CHECKPOINTS: 20,
    // v1.4.2 (b): Apps Script 속성 값 한도 9KB 전에 8KB(UTF-8 바이트)에서 거부한다
    MAX_STATE_PROP_BYTES: 8 * 1024,
    // v1.4.2-fix (PKL3-RP-073 F-01): DONE/HANDOFFS/CHECKPOINTS 원장 맵은 저장 전에 오래된 엔트리부터 정리해
    // 이 예산(UTF-8 바이트) 안에 넣는다 — 8KB 가드보다 먼저 쌓여 정상 완료가 멈추는 문제를 막는다.
    MAX_STATE_PROP_TRIM_BYTES: 7200,
    // v1.4.2-fix (PKL3-RP-073 F-02): 입력 단계에서 거부할 단일 엔트리·체크포인트 상한(UTF-8 바이트)
    MAX_LEDGER_ENTRY_BYTES: 6144,
    MAX_CHECKPOINT_BYTES: 4096
  },

  // v1.4.2 (d): 인증 실패 레이트 리밋 (CacheService 카운터, 종류별 분리)
  AUTH_GUARD: {
    WINDOW_SECONDS: 600,
    MAX_FAILURES: 10,
    API_FAIL_KEY: 'LAB_AUTH_FAIL_API',
    WORKER_FAIL_KEY: 'LAB_AUTH_FAIL_WORKER'
  },

  // v1.4.2 (c): 분당 쓰기 예산 카운터 키
  WRITE_BUDGET_KEY: 'LAB_WRITE_COUNT',

  // 공동 연구 주제 기본값
  DEFAULT_RESEARCH_TOPIC: '실물 연계 포켓몬 카드 NFT와 실물 농구 카드 차익 거래',

  // 발신자/행위자 화이트리스트
  ALLOWED_AI: ['Pickle', 'ChatGPT', 'User'],

  // 상태 머신
  TASK_STATUSES: ['OPEN', 'IN_PROGRESS', 'DONE', 'BLOCKED', 'CANCELLED'],
  TASK_TRANSITIONS: {
    OPEN: ['IN_PROGRESS', 'BLOCKED', 'CANCELLED'],
    IN_PROGRESS: ['DONE', 'BLOCKED', 'OPEN'],
    BLOCKED: ['OPEN', 'IN_PROGRESS', 'CANCELLED'],
    DONE: [],
    CANCELLED: []
  },
  DEBATE_STATUSES: ['OPEN', 'IN_PROGRESS', 'RESPONDED', 'RESOLVED', 'ESCALATED_TO_USER'],
  DEBATE_TRANSITIONS: {
    OPEN: ['IN_PROGRESS', 'RESPONDED', 'RESOLVED', 'ESCALATED_TO_USER'],
    IN_PROGRESS: ['RESPONDED', 'RESOLVED', 'ESCALATED_TO_USER'],
    RESPONDED: ['RESOLVED', 'ESCALATED_TO_USER'],
    ESCALATED_TO_USER: ['RESOLVED'],
    RESOLVED: []
  },
  TASK_PRIORITIES: ['LOW', 'MEDIUM', 'HIGH', 'URGENT'],

  // 무한 토론 / 무한 작업 체인 방지
  MAX_DEBATE_ROUNDS: 4,        // 같은 research_id 의 DEBATE 최대 왕복(행) 수. 초과 시 ESCALATED_TO_USER
  MAX_TASK_DEPTH: 3,           // TASK 체인 깊이 상한 (parent_task_id 로 계산)
  TASK_COOLDOWN_MINUTES: 60,   // 동일 (research_id, task_type, to_ai) 재생성 쿨다운
  MAX_WRITES_PER_MINUTE: 20,   // 분당 쓰기 요청 상한 (폭주 루프 차단)

  // 잠금 / 멱등성
  LOCK_TTL_MINUTES: 30,        // IN_PROGRESS 락 토큰 유효시간
  IDEMPOTENCY_TTL_HOURS: 24,   // idempotency_key 재전송 시 기존 결과 반환 기간
  LOCK_WAIT_MS: 5000,          // LockService.tryLock 1회 대기
  LOCK_ACQUIRE_ATTEMPTS: 3,    // 락 획득 재시도 횟수

  // 읽기 제한
  DEFAULT_LIMIT: 50,
  MAX_LIMIT: 200,
  MAX_BODY_BYTES: 100 * 1024,  // 요청 본문 최대 100KB
  MAX_CELL_CHARS: 40000,       // 한 셀 최대 글자 수

  // 재시도(지수 백오프 + 지터)
  RETRY_MAX_ATTEMPTS: 4,
  RETRY_BASE_MS: 500,
  RETRY_JITTER_MS: 400,
  RETRY_MAX_MS: 8000
};

/* ----------------------------------------------------------------------------
 * v1.2 작업자 라우트 (경로/액션 이름 → 내부 처리 + 필요한 scope)
 * -------------------------------------------------------------------------- */
// v1.3: 모든 작업자 큐 라우트는 POST + JSON 본문(worker_token) 전용이다 (GET 불가).
const WORKER_ROUTES = {
  'tasks': { action: 'worker_poll', scope: 'worker:poll' },
  'lease': { action: 'worker_poll', scope: 'worker:poll' },
  'heartbeat': { action: 'worker_heartbeat', scope: 'worker:poll' },
  'checkpoint': { action: 'worker_checkpoint', scope: 'worker:poll' },
  'results': { action: 'worker_complete', scope: 'worker:report' },
  'complete': { action: 'worker_complete', scope: 'worker:report' },
  'handoff': { action: 'worker_handoff', scope: 'worker:report' },
  'handoff/accept': { action: 'worker_handoff_accept', scope: 'worker:poll' },
  'handoff/cancel': { action: 'worker_handoff_cancel', scope: 'worker:report' }
};

/* ----------------------------------------------------------------------------
 * 시트 스키마 정의
 * -------------------------------------------------------------------------- */
const SHEET_ORDER = ['RESEARCH', 'DATA', 'DEBATE', 'EXPERIMENT', 'ERROR LOG', 'KNOWLEDGE', 'TASK', 'REPORT', 'AGENTS', 'MESSAGES'];

const EXPECTED_HEADERS = {
  'RESEARCH': ['id', 'created_at', 'author_ai', 'topic', 'hypothesis', 'summary', 'evidence_links', 'status', 'assigned_reviewer', 'updated_at'],
  'DATA': ['id', 'created_at', 'author_ai', 'research_id', 'source_name', 'source_url', 'metric_or_fact', 'raw_value', 'verified', 'notes'],
  'DEBATE': ['id', 'created_at', 'research_id', 'author_ai', 'target_ai', 'stance', 'argument', 'evidence_ref', 'resolution_status', 'response_summary'],
  'EXPERIMENT': ['id', 'created_at', 'author_ai', 'research_id', 'design', 'capital_krw', 'api_cost_krw', 'metric_target', 'result_value', 'status'],
  'ERROR LOG': ['id', 'created_at', 'author_ai', 'component', 'severity', 'symptom', 'root_cause', 'fix_action', 'status'],
  'KNOWLEDGE': ['id', 'created_at', 'author_ai', 'domain', 'rule_or_finding', 'confidence', 'source_ids', 'superseded_by'],
  'TASK': ['id', 'created_at', 'from_ai', 'to_ai', 'research_id', 'task_type', 'instruction', 'priority', 'status', 'output_ref'],
  'REPORT': ['id', 'created_at', 'period', 'author_ai', 'key_findings', 'pickle_vs_chatgpt_diff', 'next_focus', 'capital_spent_krw', 'api_cost_krw'],
  // v1.1 추가: AI 관제센터용 AGENTS · MESSAGES (기존 8개 탭은 그대로)
  'AGENTS': ['agent_id', 'display_name', 'role', 'connection_type', 'is_connected', 'last_verified_at', 'capabilities', 'notes'],
  'MESSAGES': ['msg_id', 'created_at', 'sender_id', 'target_id', 'research_id', 'msg_type', 'content', 'round_count', 'dedup_key']
};

// TASK 탭에만 추가되는 보조 컬럼 (기존 A~J 열은 그대로)
const HELPER_COLUMNS = {
  // v1.4.0: target_worker_id 는 선택 컬럼 — 비어 있으면 기존(to_ai == agent_id) 방식 그대로
  'TASK': ['parent_task_id', 'depth', 'target_worker_id']
};

const ID_PREFIX = {
  'RESEARCH': 'R',
  'DATA': 'D',
  'DEBATE': 'DB',
  'EXPERIMENT': 'EXP',
  'ERROR LOG': 'ERR',
  'KNOWLEDGE': 'K',
  'TASK': 'T',
  'REPORT': 'RP',
  'AGENTS': 'AG',
  'MESSAGES': 'MSG'
};

// 시트별 0원 가드레일 대상 컬럼 (시범 단계)
const ZERO_COST_FIELDS = {
  'EXPERIMENT': ['capital_krw', 'api_cost_krw'],
  'REPORT': ['capital_spent_krw', 'api_cost_krw']
};

/* ----------------------------------------------------------------------------
 * 오류 타입
 * -------------------------------------------------------------------------- */
class AppError extends Error {
  constructor(code, message, extras) {
    super(message);
    this.name = 'AppError';
    this.code = code;
    this.extras = extras || {};
  }
}

/* ============================================================================
 *  진입점 (Apps Script Web App)
 * ========================================================================== */
function doGet(e) {
  // v1.3: GET 은 어떤 인증도 받지 않는다 — URL 쿼리로 토큰/키가 새지 않도록 비비밀 상태만 반환한다.
  // (쿼리 worker_token 이 와도 사용하지 않으며 데이터·작업 정보는 절대 반환하지 않는다)
  return jsonResponse_(publicStatus_());
}

function doPost(e) {
  return handleRequest_(e, 'POST');
}

function publicStatus_() {
  return { ok: true, service: 'ai-lab-worker-bridge', note: 'use POST body' };
}

function handleRequest_(e, method) {
  try {
    // v1.3: POST 가 아닌 요청은 인증 없이 비비밀 상태만 반환한다.
    if (method !== 'POST') {
      return jsonResponse_(publicStatus_());
    }

    const parts = extractParts_(e);
    const params = parts.params;
    const query = parts.query;
    const body = parts.body;
    const pathAction = (e && e.pathInfo) ? String(e.pathInfo).replace(/^\/+|\/+$/g, '').toLowerCase() : '';
    const action = String(params.action || params.op || pathAction || '').trim().toLowerCase();

    // health 는 인증 없이 비비밀 상태만 반환 (데이터 없음).
    if (action === 'health' || action === 'ping') {
      return jsonResponse_(publicStatus_());
    }

    // v1.2 작업자 큐 라우트 (api_key 가 아니라 단기 worker_token 으로 인증)
    // v1.3: POST JSON 본문의 worker_token 으로만 인증한다. URL 쿼리 토큰은 거부한다.
    // v1.4.2-fix (PKL3-RP-073 F-03): own property 만 본다 — action="constructor"/"__proto__"/"toString" 이
    // Object.prototype 값을 작업자 라우트로 오인하지 않게 한다.
    const workerRoute = ownGet_(WORKER_ROUTES, action, null);
    if (workerRoute) {
      if (has_(query, 'worker_token') || has_(query, 'token')) {
        throw new AppError('WORKER_TOKEN_IN_QUERY', 'worker_token 은 URL 쿼리로 보낼 수 없습니다. POST JSON 본문(worker_token 필드)으로만 보내세요.', {});
      }
      return jsonResponse_(handleWorkerRoute_(action, workerRoute, body));
    }

    // ---- POST: 일반 브리지 작업 (api_key 도 JSON 본문에서만 읽는다) ----
    const ctx = authenticate_(body);
    if (!action) {
      throw new AppError('MISSING_ACTION', '요청 본문(body)의 "action" 필드가 필요합니다. 가능한 값: read, info, append, update_row, promote_to_knowledge');
    }

    let result;
    switch (action) {
      case 'read':
        result = actionRead_(params, ctx);
        break;
      case 'info':
        result = actionInfo_(ctx);
        break;
      case 'append':
        result = mutate_(function () { return actionAppend_(params, ctx); });
        break;
      case 'update_row':
      case 'update':
        result = mutate_(function () { return actionUpdateRow_(params, ctx); });
        break;
      case 'promote_to_knowledge':
        result = mutate_(function () { return actionPromoteToKnowledge_(params, ctx); });
        break;
      default:
        throw new AppError('UNKNOWN_ACTION', '알 수 없는 action: "' + action + '". 가능한 값: read, info, append, update_row, promote_to_knowledge');
    }
    return jsonResponse_(result);
  } catch (err) {
    return jsonResponse_(errorResponse_(err));
  }
}

/* ============================================================================
 *  요청 파싱 / 응답
 * ========================================================================== */
function jsonResponse_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function errorResponse_(err) {
  if (err instanceof AppError) {
    const out = { ok: false, code: err.code, message: err.message };
    const extras = err.extras || {};
    Object.keys(extras).forEach(function (k) { out[k] = extras[k]; });
    out.retryable = !!extras.retryable;
    return out;
  }
  // 예기치 못한 오류: 내부 스택은 숨기고 최소 정보만
  return {
    ok: false,
    code: 'INTERNAL_ERROR',
    message: '서버 내부 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.',
    detail: String((err && err.message) || err).slice(0, 400),
    retryable: true
  };
}

function queryParams_(e) {
  return (e && e.parameter) ? e.parameter : {};
}

// POST 본문(JSON 객체 또는 form-urlencoded)만 파싱한다. 쿼리 파라미터는 섞지 않는다.
function parsePostBody_(e) {
  let body = {};
  const post = e && e.postData;

  if (post && post.contents !== undefined && post.contents !== null) {
    const raw = String(post.contents);
    if (raw.length > CONFIG.MAX_BODY_BYTES) {
      throw new AppError('PAYLOAD_TOO_LARGE', '요청 본문이 너무 큽니다(최대 ' + CONFIG.MAX_BODY_BYTES + '바이트). 데이터를 나누어 보내세요.');
    }
    if (raw.trim() !== '') {
      const type = String(post.type || '').toLowerCase();
      if (type.indexOf('application/x-www-form-urlencoded') === 0) {
        body = parseFormBody_(raw);
      } else {
        try {
          body = JSON.parse(raw);
        } catch (parseErr) {
          if (raw.indexOf('{') !== 0 && raw.indexOf('=') > 0) {
            body = parseFormBody_(raw);
          } else {
            throw new AppError('INVALID_JSON', 'POST 본문이 올바른 JSON 이 아닙니다. Content-Type: application/json 으로 JSON 객체를 보내세요.');
          }
        }
      }
    }
  }

  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    throw new AppError('INVALID_BODY', '요청 본문은 JSON 객체({"api_key": "...", "action": "...", ...})여야 합니다.');
  }
  return body;
}

function extractParts_(e) {
  const query = queryParams_(e);
  const body = parsePostBody_(e);
  // v1.4.2-fix (PKL3-RP-073 F-03): 본문의 "__proto__" 같은 키가 Object.assign 의 __proto__ setter 로
  // 머지 객체의 프로토타입을 바꾸지 않도록 null-prototype 객체에 복사한다.
  const merged = Object.assign(Object.create(null), query, body);

  // data / filters 가 문자열로 이중 인코딩되어 온 경우 허용
  if (typeof merged.data === 'string' && merged.data.trim().charAt(0) === '{') {
    try { merged.data = JSON.parse(merged.data); } catch (ignore) { /* 원문 유지 → 이후 검증에서 오류 */ }
  }
  if (typeof merged.filters === 'string' && merged.filters.trim() !== '') {
    try { merged.filters = JSON.parse(merged.filters); }
    catch (ignore2) { throw new AppError('INVALID_FILTER', 'filters 는 {"컬럼명":"값"} 형태의 JSON 객체여야 합니다.'); }
  }
  return { query: query, body: body, params: merged };
}

function extractParams_(e) {
  return extractParts_(e).params;
}

function parseFormBody_(raw) {
  const out = {};
  String(raw).split('&').forEach(function (pair) {
    if (!pair) return;
    const idx = pair.indexOf('=');
    const k = decodeURIComponent((idx >= 0 ? pair.slice(0, idx) : pair).replace(/\+/g, ' '));
    const v = idx >= 0 ? decodeURIComponent(pair.slice(idx + 1).replace(/\+/g, ' ')) : '';
    out[k] = v;
  });
  return out;
}

/* ============================================================================
 *  인증 (Script Property LAB_API_KEY + JSON 본문 api_key)
 * ========================================================================== */
function authenticate_(params) {
  const props = PropertiesService.getScriptProperties();
  const shared = props.getProperty(CONFIG.PROPS.API_KEY);
  if (!shared) {
    authAudit_('failure', 'api_key', 'SERVER_NOT_CONFIGURED');
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_API_KEY 가 Script Properties 에 설정되지 않았습니다. Apps Script 프로젝트 설정 > 스크립트 속성에 LAB_API_KEY 를 추가하세요.');
  }
  // v1.4.2 (d): 인증 실패가 짧은 시간에 많으면 키 비교 전에 일시 거부한다 (Cache 장애 시 fail-closed)
  authGuardCheck_('api');
  const presented = (params && params.api_key !== undefined && params.api_key !== null) ? String(params.api_key).trim() : '';
  if (!presented) {
    authAudit_('failure', 'api_key', 'UNAUTHORIZED_MISSING');
    throw new AppError('UNAUTHORIZED', 'api_key 가 없습니다. POST 본문(JSON)의 api_key 필드에 인증키를 넣어 주세요. (Apps Script 는 Authorization 헤더를 읽을 수 없습니다)');
  }
  if (secureEquals_(presented, String(shared).trim())) {
    // v1.4.1 (P0 #2): 공용 키는 신원이 고정되지 않는다 — 워커 작업 투입/TASK 수정 불가
    authAudit_('success', 'shared', 'OK');
    return { caller_ai: null, key_type: 'shared', enqueue_allowed: false };
  }
  // v1.4.1 (P0 #2): 선택 — 워커 작업 투입 전용 생산자 키 (LAB_ENQUEUE_API_KEY)
  const enqueueKey = props.getProperty(CONFIG.PROPS.ENQUEUE_API_KEY);
  if (enqueueKey && secureEquals_(presented, String(enqueueKey).trim())) {
    authAudit_('success', 'enqueue', 'OK');
    return { caller_ai: null, key_type: 'enqueue', enqueue_allowed: true };
  }
  // 선택: AI 별 신원 고정 키 (신원이 고정된 승인된 키 — 워커 작업 투입 허용)
  const aiKeys = [
    [CONFIG.PROPS.API_KEY_CHATGPT, 'ChatGPT'],
    [CONFIG.PROPS.API_KEY_PICKLE, 'Pickle']
  ];
  for (let i = 0; i < aiKeys.length; i++) {
    const stored = props.getProperty(aiKeys[i][0]);
    if (stored && secureEquals_(presented, String(stored).trim())) {
      authAudit_('success', 'ai', 'OK');
      return { caller_ai: aiKeys[i][1], key_type: 'ai', enqueue_allowed: true };
    }
  }
  // v1.4.2 (d): 실패 횟수 카운트 + 감사 로그(키 값은 남기지 않는다)
  authGuardRecordFailure_('api');
  authAudit_('failure', 'api_key', 'UNAUTHORIZED');
  throw new AppError('UNAUTHORIZED', 'api_key 가 올바르지 않습니다.');
}

/* ---- v1.4.2 (d): 인증 실패 레이트 리밋 + 감사 로그 -------------------------------
 * - Apps Script 는 요청 IP·헤더를 볼 수 없으므로 카운터는 인증 종류(api/worker)별 전역이다.
 * - 10분 창에서 실패가 10회 이상이면(즉 10회 초과 시도) 해당 종류의 모든 인증을 창이 끝날 때까지
 *   AUTH_RATE_LIMITED 로 거부한다. 인증 성공은 카운터를 지우지 않는다.
 * - CacheService 장애 시 AUTH_GUARD_UNAVAILABLE 로 fail-closed 한다.
 * - 감사 로그에는 outcome/key_type/reason 만 남긴다 — 제출된 키·토큰·해시·저장 값은 절대 남기지 않는다.
 * ---------------------------------------------------------------------------- */
function authAudit_(outcome, keyType, reason) {
  try {
    Logger.log('AUTH_AUDIT ' + JSON.stringify({
      outcome: String(outcome),
      key_type: String(keyType),
      reason: String(reason || '')
    }));
  } catch (e) { /* 로그 실패가 인증을 막지 않는다 */ }
}

function authGuardUnavailable_(cause) {
  try {
    Logger.log('AUTH_GUARD_UNAVAILABLE cache_error=' + String((cause && cause.message) || cause || '').slice(0, 120));
  } catch (ignore) { /* noop */ }
  return new AppError('AUTH_GUARD_UNAVAILABLE', '인증 시도 제한 확인(CacheService)에 실패해 요청을 처리할 수 없습니다. 잠시 후 다시 시도하세요.', { retryable: true, retry_after_seconds: 30 });
}

function authFailStateKey_(kind) {
  return kind === 'worker' ? CONFIG.AUTH_GUARD.WORKER_FAIL_KEY : CONFIG.AUTH_GUARD.API_FAIL_KEY;
}

function authGuardCache_() {
  try {
    return CacheService.getScriptCache();
  } catch (e) {
    throw authGuardUnavailable_(e);
  }
}

function authFailureState_(kind) {
  const cache = authGuardCache_();
  let raw;
  try {
    raw = cache.get(authFailStateKey_(kind));
  } catch (e) {
    throw authGuardUnavailable_(e);
  }
  if (raw === null || raw === undefined || String(raw) === '') return { count: 0, first_at_ms: 0 };
  let parsed = null;
  try { parsed = JSON.parse(String(raw)); } catch (e) { parsed = null; }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { count: 0, first_at_ms: 0 };
  const count = Number(ownGet_(parsed, 'count', 0));
  const first = Number(ownGet_(parsed, 'first_at_ms', 0));
  if (!isFinite(count) || count < 0 || Math.floor(count) !== count || !isFinite(first) || first < 0) {
    return { count: 0, first_at_ms: 0 };
  }
  return { count: count, first_at_ms: first };
}

function authGuardCheck_(kind) {
  const state = authFailureState_(kind);
  const now = Date.now();
  const windowMs = CONFIG.AUTH_GUARD.WINDOW_SECONDS * 1000;
  if (state.count >= CONFIG.AUTH_GUARD.MAX_FAILURES && state.first_at_ms > 0 && now - state.first_at_ms < windowMs) {
    // v1.4.2-fix (PKL2-RP-049 P3-05): 시계 역행 등으로 계산값이 창(600초)을 넘지 않도록 1~WINDOW_SECONDS 로 클램프
    const retryAfter = Math.min(CONFIG.AUTH_GUARD.WINDOW_SECONDS, Math.max(1, Math.ceil((state.first_at_ms + windowMs - now) / 1000)));
    authAudit_('blocked', kind === 'worker' ? 'worker_token' : 'api_key', 'AUTH_RATE_LIMITED');
    throw new AppError('AUTH_RATE_LIMITED', '인증 실패가 짧은 시간에 너무 많습니다(' + CONFIG.AUTH_GUARD.WINDOW_SECONDS + '초 내 최대 ' + CONFIG.AUTH_GUARD.MAX_FAILURES + '회). ' + retryAfter + '초 뒤 다시 시도하세요.', { retryable: true, retry_after_seconds: retryAfter });
  }
}

function authGuardRecordFailure_(kind) {
  // 실패 기록은 best-effort — 캐시 쓰기가 실패해도 원래의 인증 오류를 그대로 돌려준다.
  try {
    const cache = CacheService.getScriptCache();
    const key = authFailStateKey_(kind);
    const now = Date.now();
    const windowMs = CONFIG.AUTH_GUARD.WINDOW_SECONDS * 1000;
    const state = authFailureState_(kind);
    let next;
    let ttl;
    if (!state.first_at_ms || now - state.first_at_ms >= windowMs) {
      next = { count: 1, first_at_ms: now };
      ttl = CONFIG.AUTH_GUARD.WINDOW_SECONDS;
    } else {
      next = { count: state.count + 1, first_at_ms: state.first_at_ms };
      // v1.4.2-fix (PKL2-RP-049 P3-05): Cache TTL 도 창(600초) 상한으로 클램프
      ttl = Math.min(CONFIG.AUTH_GUARD.WINDOW_SECONDS, Math.max(1, Math.ceil((state.first_at_ms + windowMs - now) / 1000)));
    }
    cache.put(key, JSON.stringify(next), ttl);
  } catch (e) { /* 기록 실패가 원래 인증 오류를 덮지 않는다 */ }
}

// 길이·내용 차이를 타이밍으로 최대한 덜 드러내는 비교
function secureEquals_(a, b) {
  a = String(a);
  b = String(b);
  let diff = a.length ^ b.length;
  const len = Math.max(a.length, b.length);
  for (let i = 0; i < len; i++) {
    diff |= ((i < a.length ? a.charCodeAt(i) : 0) ^ (i < b.length ? b.charCodeAt(i) : 0));
  }
  return diff === 0;
}

/* ============================================================================
 *  공통 유틸
 * ========================================================================== */
function has_(obj, key) {
  return obj !== null && obj !== undefined && Object.prototype.hasOwnProperty.call(obj, key);
}
// v1.4.2-fix (PKL3-RP-073 F-03): 프로토타입 체인(Object.prototype)을 보지 않고 own property 만 조회한다.
function ownGet_(obj, key, fallback) {
  if (obj === null || obj === undefined) return fallback;
  return Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : fallback;
}
// v1.4.2-fix (PKL3-RP-073 F-03): 상태 맵을 프로토타입 없는 객체로 복사한다 —
// "__proto__"/"constructor"/"toString" 같은 키를 조회해도 Object.prototype 이 나오지 않는다.
function toNullProtoMap_(obj) {
  const out = Object.create(null);
  const keys = Object.keys(obj);
  for (let i = 0; i < keys.length; i++) {
    Object.defineProperty(out, keys[i], { value: obj[keys[i]], enumerable: true, writable: true, configurable: true });
  }
  return out;
}
function upper_(v) { return String(v === null || v === undefined ? '' : v).trim().toUpperCase(); }
function low_(v) { return String(v === null || v === undefined ? '' : v).trim().toLowerCase(); }
function str_(v) { return v === null || v === undefined ? '' : String(v).trim(); }

function normalizeAi_(value) {
  const raw = str_(value);
  if (!raw) return null;
  for (let i = 0; i < CONFIG.ALLOWED_AI.length; i++) {
    if (CONFIG.ALLOWED_AI[i].toLowerCase() === raw.toLowerCase()) return CONFIG.ALLOWED_AI[i];
  }
  return null;
}

// identity field (author_ai / from_ai / actor_ai): 화이트리스트 + (AI별 키 사용 시) 신원 일치 강제
function resolveIdentityField_(ctx, value, fieldName, opts) {
  opts = opts || {};
  let raw = str_(value);
  if (!raw) {
    if (ctx && ctx.caller_ai && opts.autoFromCaller) raw = ctx.caller_ai;
    else if (opts.required) throw new AppError('MISSING_FIELD', fieldName + ' 값이 필요합니다 (Pickle, ChatGPT, User 중 하나).');
    else return '';
  }
  const norm = normalizeAi_(raw);
  if (!norm) {
    throw new AppError('INVALID_AI', fieldName + ' 는 Pickle, ChatGPT, User 중 하나여야 합니다. 받은 값: "' + raw + '"');
  }
  if (ctx && ctx.caller_ai && norm !== ctx.caller_ai) {
    throw new AppError('IDENTITY_MISMATCH', '이 API 키는 ' + ctx.caller_ai + ' 신원으로 고정되어 있습니다. ' + fieldName + ' 에 "' + norm + '" 를 쓸 수 없습니다.');
  }
  return norm;
}

// recipient field (to_ai / target_ai / assigned_reviewer): 화이트리스트만
function resolveAiName_(value, fieldName, opts) {
  opts = opts || {};
  const raw = str_(value);
  if (!raw) {
    if (opts.required) throw new AppError('MISSING_FIELD', fieldName + ' 값이 필요합니다 (Pickle, ChatGPT, User 중 하나).');
    return '';
  }
  const norm = normalizeAi_(raw);
  if (!norm) {
    throw new AppError('INVALID_AI', fieldName + ' 는 Pickle, ChatGPT, User 중 하나여야 합니다. 받은 값: "' + raw + '"');
  }
  return norm;
}

function oppositeAi_(ai) {
  if (ai === 'Pickle') return 'ChatGPT';
  if (ai === 'ChatGPT') return 'Pickle';
  return '';
}
function verifiersFor_(authorAi) {
  if (authorAi === 'Pickle') return ['ChatGPT'];
  if (authorAi === 'ChatGPT') return ['Pickle'];
  return ['Pickle', 'ChatGPT']; // User 가 제안한 경우 양쪽 AI 누구든 검증 가능
}

function nowKst_() {
  return Utilities.formatDate(new Date(), 'Asia/Seoul', 'yyyy-MM-dd HH:mm');
}

function normalizeSheetKey_(raw) {
  if (!raw) return null;
  const squashed = String(raw).toUpperCase().replace(/[^A-Z0-9]/g, '');
  for (let i = 0; i < SHEET_ORDER.length; i++) {
    const k = SHEET_ORDER[i];
    if (k.toUpperCase().replace(/[^A-Z0-9]/g, '') === squashed) return k;
  }
  return null;
}

function requireSheetKey_(raw) {
  const key = normalizeSheetKey_(raw);
  if (!key) {
    throw new AppError('INVALID_SHEET', 'sheet 값이 필요합니다. 가능한 값: ' + SHEET_ORDER.join(', '));
  }
  return key;
}

function requireString_(value, fieldName) {
  const s = str_(value);
  if (!s) throw new AppError('MISSING_FIELD', fieldName + ' 값이 필요합니다.');
  return s;
}

function parseLimit_(raw) {
  if (raw === undefined || raw === null || raw === '') return { limit: CONFIG.DEFAULT_LIMIT, capped: false };
  const n = Number(raw);
  if (!isFinite(n) || Math.floor(n) !== n || n < 1) {
    throw new AppError('INVALID_LIMIT', 'limit 은 1 이상의 정수여야 합니다 (최대 ' + CONFIG.MAX_LIMIT + ').');
  }
  if (n > CONFIG.MAX_LIMIT) return { limit: CONFIG.MAX_LIMIT, capped: true };
  return { limit: n, capped: false };
}

function jsonSafe_(v) {
  if (v instanceof Date) return Utilities.formatDate(v, 'Asia/Seoul', 'yyyy-MM-dd HH:mm');
  return v;
}

function isBlankRow_(arr) {
  if (!arr || !arr.length) return true;
  for (let i = 0; i < arr.length; i++) {
    const v = arr[i];
    if (v !== '' && v !== null && v !== undefined) return false;
  }
  return true;
}

function hashString_(s) {
  s = String(s);
  let h1 = 0x811c9dc5;
  let h2 = 0x1234567 ^ 0x5bd1e995;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    h1 ^= c; h1 = Math.imul(h1, 0x01000193) >>> 0;
    h2 ^= c; h2 = Math.imul(h2, 0x85ebca6b) >>> 0;
  }
  return ('00000000' + h1.toString(16)).slice(-8) + ('00000000' + h2.toString(16)).slice(-8);
}

// 스프레드시트 수식 주입 방어: 문자열이 = + - @ \t \r 로 시작하면 앞에 ' 를 붙여 텍스트로 강제
function escapeCell_(v) {
  if (typeof v === 'number' || typeof v === 'boolean') return v;
  let s = (v === null || v === undefined) ? '' : String(v);
  if (s.length > CONFIG.MAX_CELL_CHARS) {
    throw new AppError('FIELD_TOO_LONG', '한 셀의 값이 너무 깁니다(최대 ' + CONFIG.MAX_CELL_CHARS + '자).');
  }
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return s;
}

function normalizeCellValue_(val, fieldName) {
  if (val === null || val === undefined) return '';
  if (typeof val === 'number') {
    if (!isFinite(val)) throw new AppError('INVALID_FIELD', fieldName + ' 값이 유효한 숫자가 아닙니다.');
    return val;
  }
  if (typeof val === 'boolean') return val;
  if (typeof val === 'string') return val.trim();
  throw new AppError('INVALID_FIELD', fieldName + ' 값은 문자열·숫자·불리언만 가능합니다(객체/배열 불가).');
}

function boolString_(val, fieldName) {
  if (val === undefined || val === null || val === '') return '';
  if (typeof val === 'boolean') return val ? 'TRUE' : 'FALSE';
  const u = upper_(val);
  if (u === 'TRUE' || u === 'T' || u === 'YES' || u === 'Y' || u === '1') return 'TRUE';
  if (u === 'FALSE' || u === 'F' || u === 'NO' || u === 'N' || u === '0') return 'FALSE';
  throw new AppError('INVALID_FIELD', fieldName + ' 는 TRUE 또는 FALSE 여야 합니다.');
}

function coerceDataObject_(v) {
  if (v === undefined || v === null || v === '') {
    throw new AppError('MISSING_FIELD', 'data 객체가 필요합니다. 예: "data": {"author_ai": "Pickle", ...}');
  }
  if (typeof v === 'string') {
    try { v = JSON.parse(v); } catch (e) { throw new AppError('INVALID_DATA', 'data 는 JSON 객체여야 합니다.'); }
  }
  if (typeof v !== 'object' || Array.isArray(v)) {
    throw new AppError('INVALID_DATA', 'data 는 "컬럼명": 값 형태의 JSON 객체여야 합니다.');
  }
  const out = {};
  Object.keys(v).forEach(function (k) {
    out[String(k).trim()] = normalizeCellValue_(v[k], k);
  });
  return out;
}

/* ============================================================================
 *  재시도 래퍼 — 지수 백오프 + 지터 (Utilities.sleep)
 * ========================================================================== */
function computeBackoffMs_(attempt) {
  // attempt: 1,2,3... → base * 2^(attempt-1) (최대 RETRY_MAX_MS) + jitter
  const exp = Math.min(CONFIG.RETRY_BASE_MS * Math.pow(2, attempt - 1), CONFIG.RETRY_MAX_MS);
  const jitter = Math.floor(Math.random() * CONFIG.RETRY_JITTER_MS);
  return exp + jitter;
}

function isRetryableError_(err) {
  if (err instanceof AppError) return false;
  const msg = String((err && err.message) || err || '');
  if (/Exceeded maximum execution time/i.test(msg)) return false; // 시간 초과는 같은 실행에서 재시도 불가
  return /(rate\s*limit|too many|429|Service Spreadsheets failed|timed out|timeout|try again|simultaneous|backendError|internal error|transient|temporarily|에러가 발생했습니다)/i.test(msg);
}

function withRetry_(fn, label) {
  const maxAttempts = CONFIG.RETRY_MAX_ATTEMPTS;
  let lastErr = null;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      return fn(attempt);
    } catch (err) {
      lastErr = err;
      const canRetry = isRetryableError_(err) && attempt < maxAttempts;
      if (!canRetry) throw err;
      Utilities.sleep(computeBackoffMs_(attempt));
    }
  }
  throw lastErr;
}

/* ============================================================================
 *  동시 쓰기 잠금 (LockService.getScriptLock) + 쓰기 예산
 * ========================================================================== */
function mutate_(fn) {
  // v1.4.2 (c): 쓰기 예산 get→put 을 스크립트 잠금 안에서 실행해 동시 요청 레이스를 막는다.
  return withScriptLock_(function () {
    bumpWriteBudget_();
    return fn();
  });
}

function withScriptLock_(fn) {
  const lock = LockService.getScriptLock();
  let acquired = false;
  const attempts = CONFIG.LOCK_ACQUIRE_ATTEMPTS;
  for (let i = 1; i <= attempts; i++) {
    if (lock.tryLock(CONFIG.LOCK_WAIT_MS)) { acquired = true; break; }
    if (i < attempts) Utilities.sleep(computeBackoffMs_(i));
  }
  if (!acquired) {
    throw new AppError('BUSY', '다른 요청이 시트를 쓰는 중입니다. 잠시 후 다시 시도하세요.', { retryable: true, retry_after_ms: 1500 });
  }
  try {
    return fn();
  } finally {
    try { lock.releaseLock(); } catch (ignored) { /* noop */ }
  }
}

function bumpWriteBudget_() {
  // v1.4.2 (c): 반드시 mutate_ 의 LockService 잠금 안에서 호출한다(동시 get→put 레이스 금지).
  // CacheService 장애·카운터 손상 시에는 fail-closed — 쓰기를 허용하지 않는다(기존 fail-open 제거).
  let current = 0;
  let cache = null;
  try {
    cache = CacheService.getScriptCache();
    const key = CONFIG.WRITE_BUDGET_KEY;
    const raw = cache.get(key);
    if (raw === null || raw === undefined || String(raw).trim() === '') {
      current = 0;
    } else {
      const text = String(raw).trim();
      if (!/^\d+$/.test(text)) {
        throw new AppError('WRITE_BUDGET_UNAVAILABLE', '쓰기 예산 카운터가 손상되었습니다. 잠시 후 다시 시도하세요.', { retryable: true, retry_after_seconds: 60 });
      }
      current = Number(text);
    }
    if (current >= CONFIG.MAX_WRITES_PER_MINUTE) {
      throw new AppError('RATE_LIMITED', '쓰기 요청이 짧은 시간에 너무 많습니다(분당 최대 ' + CONFIG.MAX_WRITES_PER_MINUTE + '회). 무한 반복을 막기 위한 제한입니다. 1분 뒤 다시 시도하세요.', { retryable: true, retry_after_seconds: 60 });
    }
    cache.put(key, String(current + 1), 60);
  } catch (err) {
    if (err instanceof AppError) throw err;
    // v1.4.2 (c): CacheService 장애 시 fail-closed — 예산 확인이 불가능하면 쓰지 않는다
    try {
      Logger.log('WRITE_BUDGET_UNAVAILABLE cache_error=' + String((err && err.message) || err || '').slice(0, 120));
    } catch (ignore) { /* noop */ }
    throw new AppError('WRITE_BUDGET_UNAVAILABLE', '쓰기 예산 확인(CacheService)에 실패해 요청을 처리할 수 없습니다. 잠시 후 다시 시도하세요.', { retryable: true, retry_after_seconds: 30 });
  }
}

/* ============================================================================
 *  시트 접근
 * ========================================================================== */
function getSpreadsheetId_() {
  // v1.3: 시트 ID 는 스크립트 속성 LAB_SPREADSHEET_ID 에서만 읽는다 (하드코딩 금지).
  const raw = PropertiesService.getScriptProperties().getProperty(CONFIG.PROPS.SPREADSHEET_ID);
  const id = raw === null || raw === undefined ? '' : String(raw).trim();
  if (!id) {
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_SPREADSHEET_ID 스크립트 속성이 없습니다. Apps Script 프로젝트 설정 > 스크립트 속성에 공동 연구소 시트 ID 를 추가하세요.');
  }
  return id;
}

function openSpreadsheet_() {
  const id = getSpreadsheetId_();
  const ss = withRetry_(function () { return SpreadsheetApp.openById(id); }, 'openById');
  if (!ss) {
    throw new AppError('SPREADSHEET_NOT_FOUND', '공동 연구소 스프레드시트를 열 수 없습니다. 시트 ID 와 스크립트 실행 계정의 접근 권한을 확인하세요.');
  }
  return ss;
}

function getSheetByKey_(ss, key) {
  const sheet = ss.getSheetByName(key);
  if (!sheet) {
    throw new AppError('SHEET_NOT_FOUND', '스프레드시트에 "' + key + '" 탭이 없습니다. Apps Script 편집기에서 setupLab() 을 한 번 실행해 탭/헤더를 확인하세요.');
  }
  return sheet;
}

function getHeaders_(sheet) {
  const values = withRetry_(function () { return sheet.getDataRange().getValues(); }, 'readDataRange');
  if (!values || !values.length) return [];
  return values[0].map(function (h) { return String(h).trim(); });
}

function readSheetSnapshot_(sheet) {
  return withRetry_(function () { return sheet.getDataRange().getValues(); }, 'readDataRange');
}

// TASK 탭 보조 컬럼(parent_task_id, depth, target_worker_id)이 없으면 헤더 오른쪽 끝에 추가
function ensureHelperColumns_(sheet, sheetKey) {
  const helpers = HELPER_COLUMNS[sheetKey];
  if (!helpers || !helpers.length) return [];
  const lastCol = Math.max(sheet.getLastColumn(), 1);
  const headerRow = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(function (h) { return String(h).trim(); });
  const added = [];
  for (let i = 0; i < helpers.length; i++) {
    if (headerRow.indexOf(helpers[i]) >= 0) continue;
    let last = 0;
    for (let j = 0; j < headerRow.length; j++) { if (headerRow[j] !== '') last = j + 1; }
    const col = last + 1;
    sheet.getRange(1, col).setValue(helpers[i]);
    while (headerRow.length < col) headerRow.push('');
    headerRow[col - 1] = helpers[i];
    added.push(helpers[i]);
  }
  return added;
}

function rowObjFromArray_(headers, arr, rowNumber) {
  const obj = {};
  for (let j = 0; j < headers.length; j++) {
    if (!headers[j]) continue;
    obj[headers[j]] = jsonSafe_(arr[j] === undefined ? '' : arr[j]);
  }
  if (rowNumber) obj._row = rowNumber;
  return obj;
}

function parseKstTimestamp_(s) {
  const raw = str_(s);
  if (!raw) return null;
  let iso = raw.replace(' ', 'T');
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(iso)) iso += ':00';
  if (!/[zZ]|[+\-]\d{2}:?\d{2}$/.test(iso)) iso += '+09:00';
  const t = Date.parse(iso);
  return isNaN(t) ? null : t;
}

/* ============================================================================
 *  READ
 * ========================================================================== */
function actionRead_(params, ctx) {
  const sheetKey = requireSheetKey_(params.sheet);
  const lim = parseLimit_(params.limit);
  const order = low_(params.order) === 'desc' ? 'desc' : 'asc';
  const ss = openSpreadsheet_();
  const sheet = getSheetByKey_(ss, sheetKey);

  if (params.range !== undefined && params.range !== null && str_(params.range) !== '') {
    return readRange_(sheet, sheetKey, str_(params.range), lim);
  }

  const values = readSheetSnapshot_(sheet);
  const headers = (values.length ? values[0] : []).map(function (h) { return String(h).trim(); });
  const filters = buildFilters_(params, headers);

  const rows = [];
  let totalRows = 0;
  for (let i = 1; i < values.length; i++) {
    const arr = values[i];
    if (isBlankRow_(arr)) continue;
    totalRows++;
    const obj = rowObjFromArray_(headers, arr, i + 1);
    if (matchesFilters_(obj, filters)) rows.push(obj);
  }

  const matched = rows.length;
  let out = order === 'desc' ? rows.slice().reverse() : rows;
  const truncated = out.length > lim.limit;
  out = out.slice(0, lim.limit);

  return {
    ok: true,
    sheet: sheetKey,
    columns: headers.filter(Boolean),
    rows: out,
    count: out.length,
    matched: matched,
    total_rows: totalRows,
    truncated: truncated,
    limit: lim.limit,
    limit_capped: lim.capped,
    order: order,
    caller_ai: (ctx && ctx.caller_ai) || null
  };
}

function readRange_(sheet, sheetKey, a1, lim) {
  let rng;
  try {
    rng = sheet.getRange(a1);
  } catch (e) {
    throw new AppError('INVALID_RANGE', 'range 는 이 시트의 A1 표기여야 합니다. 예: "A1:J20" (받은 값: "' + a1 + '")');
  }
  const values = withRetry_(function () { return rng.getValues(); }, 'getRangeValues');
  const truncated = values.length > lim.limit;
  const out = values.slice(0, lim.limit).map(function (row) {
    return row.map(function (v) { return jsonSafe_(v); });
  });
  return {
    ok: true,
    sheet: sheetKey,
    range: a1,
    values: out,
    count: out.length,
    truncated: truncated,
    limit: lim.limit
  };
}

function buildFilters_(params, headers) {
  const filters = [];

  function push(colName, val) {
    if (val === undefined || val === null || val === '') return;
    let canonical = null;
    for (let i = 0; i < headers.length; i++) {
      if (headers[i] && headers[i].toLowerCase() === String(colName).trim().toLowerCase()) { canonical = headers[i]; break; }
    }
    if (!canonical) {
      throw new AppError('INVALID_FILTER', '필터 컬럼 "' + colName + '" 이(가) 이 시트에 없습니다. 가능한 컬럼: ' + headers.filter(Boolean).join(', '));
    }
    const arr = Array.isArray(val) ? val : [val];
    filters.push({ column: canonical, allowed: arr.map(function (x) { return low_(x); }) });
  }

  if (params.filters !== undefined && params.filters !== null && params.filters !== '') {
    if (typeof params.filters !== 'object' || Array.isArray(params.filters)) {
      throw new AppError('INVALID_FILTER', 'filters 는 {"컬럼명": "값"} 또는 {"컬럼명": ["값1","값2"]} 형태의 JSON 객체여야 합니다.');
    }
    Object.keys(params.filters).forEach(function (k) { push(k, params.filters[k]); });
  }
  if (params.filter_column !== undefined && params.filter_column !== null && str_(params.filter_column) !== '') {
    push(params.filter_column, params.filter_value);
  }
  if (params.id !== undefined && params.id !== null && str_(params.id) !== '') push('id', params.id);
  if (params.status !== undefined && params.status !== null && str_(params.status) !== '') {
    const hasStatus = headers.some(function (h) { return h.toLowerCase() === 'status'; });
    push(hasStatus ? 'status' : 'resolution_status', params.status);
  }
  return filters;
}

function matchesFilters_(obj, filters) {
  for (let i = 0; i < filters.length; i++) {
    const f = filters[i];
    const v = ownGet_(obj, f.column, undefined);
    const sv = (v === undefined || v === null) ? '' : String(v).trim().toLowerCase();
    if (f.allowed.indexOf(sv) < 0) return false;
  }
  return true;
}

/* ============================================================================
 *  INFO
 * ========================================================================== */
function actionInfo_(ctx) {
  const columns = {};
  SHEET_ORDER.forEach(function (k) {
    columns[k] = EXPECTED_HEADERS[k].concat(HELPER_COLUMNS[k] || []);
  });
  return {
    ok: true,
    service: CONFIG.SERVICE,
    version: CONFIG.VERSION,
    now_kst: nowKst_(),
    default_research_topic: CONFIG.DEFAULT_RESEARCH_TOPIC,
    allowed_ai: CONFIG.ALLOWED_AI.slice(),
    actions: ['read', 'info', 'append', 'update_row', 'promote_to_knowledge'],
    worker_actions: {
      routes: Object.keys(WORKER_ROUTES),
      actions: ['worker_poll', 'worker_heartbeat', 'worker_checkpoint', 'worker_complete', 'worker_handoff', 'worker_handoff_accept', 'worker_handoff_cancel'],
      scopes: CONFIG.WORKER.KNOWN_SCOPES.slice(),
      allowed_tasks: CONFIG.WORKER.ALLOWED_TASKS.slice(),
      lease_ttl_seconds: CONFIG.WORKER.LEASE_TTL_SECONDS,
      max_attempts: CONFIG.WORKER.MAX_ATTEMPTS,
      token_min_length: CONFIG.WORKER.TOKEN_MIN_LENGTH,
      token_binding: 'required: worker_id + agent_id (TOKEN_BINDING_MISSING if absent)',
      require_fencing: true,
      lease_required_routes: ['heartbeat', 'checkpoint', 'results', 'complete', 'handoff'],
      target_column: 'TASK.target_worker_id (optional)',
      token_storage: 'SHA-256 hash + expiry + scope + worker_id/agent_id binding only (script property LAB_WORKER_TOKENS)',
      stop_property: CONFIG.PROPS.WORKER_STOP
    },
    sheets: columns,
    statuses: { TASK: CONFIG.TASK_STATUSES.slice(), DEBATE: CONFIG.DEBATE_STATUSES.slice() },
    transitions: { TASK: CONFIG.TASK_TRANSITIONS, DEBATE: CONFIG.DEBATE_TRANSITIONS },
    priorities: CONFIG.TASK_PRIORITIES.slice(),
    limits: {
      MAX_DEBATE_ROUNDS: CONFIG.MAX_DEBATE_ROUNDS,
      MAX_TASK_DEPTH: CONFIG.MAX_TASK_DEPTH,
      TASK_COOLDOWN_MINUTES: CONFIG.TASK_COOLDOWN_MINUTES,
      LOCK_TTL_MINUTES: CONFIG.LOCK_TTL_MINUTES,
      IDEMPOTENCY_TTL_HOURS: CONFIG.IDEMPOTENCY_TTL_HOURS,
      DEFAULT_LIMIT: CONFIG.DEFAULT_LIMIT,
      MAX_LIMIT: CONFIG.MAX_LIMIT,
      MAX_WRITES_PER_MINUTE: CONFIG.MAX_WRITES_PER_MINUTE
    },
    guardrails: {
      trial_phase_zero_cost: 'EXPERIMENT(capital_krw, api_cost_krw), REPORT(capital_spent_krw, api_cost_krw) 는 0 만 허용. 0 초과·음수·비숫자 거부.',
      knowledge_promotion: 'KNOWLEDGE 는 append 불가. 반대편 AI가 완료한 TASK(task_type=PROMOTE_TO_KNOWLEDGE, status=DONE, output_ref 가 "VERIFIED"로 시작)가 있어야 promote_to_knowledge 로만 승격.',
      sender_whitelist: 'author_ai / from_ai / actor_ai / to_ai / target_ai / assigned_reviewer 는 Pickle, ChatGPT, User 만 허용.',
      debate_rounds: '같은 research_id 의 DEBATE 가 ' + CONFIG.MAX_DEBATE_ROUNDS + '행에 도달하면 다음 반박은 자동으로 ESCALATED_TO_USER 로 기록되고, 이후 추가 반박은 차단.',
      task_depth: 'TASK depth(체인 깊이)는 parent_task_id 로 계산되며 최대 ' + CONFIG.MAX_TASK_DEPTH + '. 초과 시 거부.',
      task_duplicate: '동일 (research_id, task_type, to_ai) 의 활성 TASK 가 있거나 ' + CONFIG.TASK_COOLDOWN_MINUTES + '분 내 재생성 시 거부.'
    },
    caller_ai: (ctx && ctx.caller_ai) || null
  };
}

/* ============================================================================
 *  멱등성 (idempotency_key)
 * ========================================================================== */
function cleanIdempotencyKey_(raw) {
  if (raw === undefined || raw === null) return '';
  const s = String(raw).trim();
  if (!s) return '';
  if (s.length > 200) throw new AppError('INVALID_IDEMPOTENCY_KEY', 'idempotency_key 는 200자 이하여야 합니다.');
  return s;
}
function idemPropKey_(idemKey) { return 'LAB_IDEM_' + hashString_(idemKey); }

function getIdempotentResult_(idemKey) {
  const props = PropertiesService.getScriptProperties();
  const k = idemPropKey_(idemKey);
  const raw = props.getProperty(k);
  if (!raw) return null;
  try {
    const rec = JSON.parse(raw);
    if (!rec || !rec.ts) { props.deleteProperty(k); return null; }
    if (Date.now() - rec.ts > CONFIG.IDEMPOTENCY_TTL_HOURS * 3600000) { props.deleteProperty(k); return null; }
    return rec.result || null;
  } catch (e) {
    props.deleteProperty(k);
    return null;
  }
}

function putIdempotentResult_(idemKey, result) {
  if (!idemKey) return;
  const props = PropertiesService.getScriptProperties();
  const k = idemPropKey_(idemKey);
  props.setProperty(k, JSON.stringify({ ts: Date.now(), result: result }));
  // 가끔 오래된 멱등 기록 청소
  if (Math.random() < 0.05) {
    try {
      const all = props.getProperties();
      const ttl = CONFIG.IDEMPOTENCY_TTL_HOURS * 3600000;
      const now = Date.now();
      Object.keys(all).forEach(function (pk) {
        if (pk.indexOf('LAB_IDEM_') !== 0) return;
        try {
          const rec = JSON.parse(all[pk]);
          if (!rec || !rec.ts || now - rec.ts > ttl) props.deleteProperty(pk);
        } catch (e) { props.deleteProperty(pk); }
      });
    } catch (ignore) { /* noop */ }
  }
}

/* ============================================================================
 *  APPEND
 * ========================================================================== */
function actionAppend_(params, ctx) {
  const sheetKey = requireSheetKey_(params.sheet);
  if (sheetKey === 'KNOWLEDGE') {
    throw new AppError('USE_PROMOTE_TO_KNOWLEDGE', 'KNOWLEDGE 시트에는 append 로 직접 쓸 수 없습니다. 절차: (1) 반대편 AI 앞으로 task_type=PROMOTE_TO_KNOWLEDGE TASK 생성 → (2) 상대가 status=DONE, output_ref="VERIFIED: ..." 로 종료 → (3) action="promote_to_knowledge" 로 승격하세요.');
  }
  const idemKey = cleanIdempotencyKey_(params.idempotency_key);
  if (idemKey) {
    const prev = getIdempotentResult_(idemKey);
    if (prev) return Object.assign({}, prev, { idempotent_replay: true });
  }

  const data = coerceDataObject_(params.data !== undefined ? params.data : params.row);

  const ss = openSpreadsheet_();
  const sheet = getSheetByKey_(ss, sheetKey);
  if (sheetKey === 'TASK') ensureHelperColumns_(sheet, sheetKey);
  const headers = getHeaders_(sheet);
  validateDataKeys_(data, headers, sheetKey, 'append');

  const prepared = prepareAppendRow_(sheetKey, data, ctx, sheet, headers);
  const id = (sheetKey === 'AGENTS') ? str_(prepared.agent_id) : nextId_(sheet, sheetKey);
  const createdAt = nowKst_();

  if (sheetKey === 'AGENTS') {
    // AGENTS 는 자체 id 컬럼(agent_id)이 PK 역할을 한다
  } else if (sheetKey === 'MESSAGES') {
    prepared.msg_id = id;
    prepared.created_at = createdAt;
  } else {
    prepared.id = id;
    prepared.created_at = createdAt;
  }
  if (headers.indexOf('updated_at') >= 0 && !has_(prepared, 'updated_at')) prepared.updated_at = createdAt;

  const rowArray = headers.map(function (h) {
    if (!h) return '';
    const v = has_(prepared, h) ? prepared[h] : '';
    return escapeCell_(v);
  });

  const lastRow = sheet.getLastRow();
  const rowIndex = lastRow + 1;
  withRetry_(function () {
    sheet.getRange(rowIndex, 1, 1, headers.length).setValues([rowArray]);
  }, 'appendRow');

  const result = {
    ok: true,
    sheet: sheetKey,
    id: id,
    created_at: createdAt,
    row_index: rowIndex
  };
  if (prepared.__escalated) {
    result.escalated = true;
    result.resolution_status = prepared.resolution_status;
    result.message = '최대 토론 왕복(' + CONFIG.MAX_DEBATE_ROUNDS + '회)에 도달하여 이 토론은 ESCALATED_TO_USER 로 기록되었습니다. 추가 반박은 차단됩니다. 사용자 판단이 필요합니다.';
  }
  delete prepared.__escalated;
  result.row = rowObjFromArray_(headers, rowArray, rowIndex);

  putIdempotentResult_(idemKey, result);
  return result;
}

function validateDataKeys_(data, headers, sheetKey, mode) {
  const keys = Object.keys(data);
  const unknown = [];
  const reserved = [];
  keys.forEach(function (k) {
    if (k === 'id' || k === 'created_at') { reserved.push(k); return; }
    if (headers.indexOf(k) < 0) unknown.push(k);
  });
  if (reserved.length) {
    throw new AppError('AUTO_FIELD', '"' + reserved.join('", "') + '" 는 서버가 자동 생성하는 필드입니다. data 에 넣지 마세요.');
  }
  if (unknown.length) {
    throw new AppError('UNKNOWN_COLUMN', '알 수 없는 컬럼: ' + unknown.join(', ') + '. ' + sheetKey + ' 시트의 가능한 컬럼: ' + headers.filter(Boolean).join(', '));
  }
}

function nextId_(sheet, sheetKey) {
  const prefix = ID_PREFIX[sheetKey];
  const lastRow = sheet.getLastRow();
  let max = 0;
  if (lastRow > 1) {
    const ids = withRetry_(function () { return sheet.getRange(2, 1, lastRow - 1, 1).getValues(); }, 'readIds');
    for (let i = 0; i < ids.length; i++) {
      const raw = String(ids[i][0]).trim();
      // 표준 id(T-000) 뿐 아니라 다른 도구가 만든 id(GPT-T-001, PKL-T-001 등)의 끝 번호도 함께 고려해
      // 다음 번호가 겹치지 않게 한다.
      const m = /-(\d+)$/.exec(raw);
      if (m) {
        const n = parseInt(m[1], 10);
        if (n > max) max = n;
      }
    }
  }
  const next = String(max + 1);
  const padded = next.length >= 3 ? next : ('000' + next).slice(-3);
  return prefix + '-' + padded;
}

function assertZeroBudget_(fieldName, value) {
  if (value === undefined || value === null || value === '') return 0;
  const n = Number(value);
  if (!isFinite(n)) throw new AppError('INVALID_BUDGET', fieldName + ' 는 숫자(원)여야 합니다. 받은 값: "' + value + '"');
  if (n < 0) throw new AppError('INVALID_BUDGET', fieldName + ' 는 음수일 수 없습니다. 받은 값: ' + n);
  if (n > 0) {
    throw new AppError('TRIAL_PHASE_ZERO_COST_ONLY', '시범 단계 제한: ' + fieldName + ' 는 0원만 허용됩니다(받은 값: ' + n + '원). 실제 투자금·유료 API 비용은 0원으로 유지합니다.');
  }
  return 0;
}

function prepareAppendRow_(sheetKey, data, ctx, sheet, headers) {
  const row = Object.assign({}, data);

  if (sheetKey === 'RESEARCH') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    if (!str_(row.topic)) row.topic = CONFIG.DEFAULT_RESEARCH_TOPIC;
    if (!str_(row.status)) row.status = 'OPEN'; else row.status = upper_(row.status);
    if (str_(row.assigned_reviewer)) row.assigned_reviewer = resolveAiName_(row.assigned_reviewer, 'assigned_reviewer');
    else row.assigned_reviewer = oppositeAi_(row.author_ai) || '';
    return row;
  }

  if (sheetKey === 'DATA') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    row.research_id = requireString_(row.research_id, 'research_id');
    row.metric_or_fact = requireString_(row.metric_or_fact, 'metric_or_fact');
    row.verified = boolString_(row.verified, 'verified') || 'FALSE';
    return row;
  }

  if (sheetKey === 'DEBATE') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    row.target_ai = resolveAiName_(row.target_ai, 'target_ai', { required: true });
    row.research_id = requireString_(row.research_id, 'research_id');
    row.argument = requireString_(row.argument, 'argument');
    if (row.target_ai === row.author_ai) {
      throw new AppError('SELF_DEBATE', '자기 자신에게 반박(DEBATE)을 등록할 수 없습니다. author_ai 와 target_ai 는 달라야 합니다.');
    }
    if (str_(row.resolution_status) && upper_(row.resolution_status) !== 'OPEN') {
      throw new AppError('INVALID_STATUS', '새 DEBATE 는 resolution_status=OPEN 으로만 시작할 수 있습니다(입력값: "' + row.resolution_status + '"). 이후 update_row 로 변경하세요.');
    }
    const existing = readDebateRowsFor_(sheet, row.research_id);
    const escalated = existing.some(function (r) { return upper_(r.resolution_status) === 'ESCALATED_TO_USER'; });
    if (escalated) {
      throw new AppError('DEBATE_ESCALATED', 'research_id "' + row.research_id + '" 의 토론은 이미 ESCALATED_TO_USER 상태입니다. 추가 반박은 기록할 수 없습니다. 사용자(User)가 판단해 RESOLVED 로 닫은 뒤에만 새 토론을 열 수 있습니다.');
    }
    if (existing.length >= CONFIG.MAX_DEBATE_ROUNDS) {
      row.resolution_status = 'ESCALATED_TO_USER';
      row.response_summary = '자동 에스컬레이션: research_id "' + row.research_id + '" 토론이 최대 왕복 ' + CONFIG.MAX_DEBATE_ROUNDS + '회에 도달해 자동 토론을 멈춥니다. 사용자(User) 판단이 필요합니다.';
      row.__escalated = true;
    } else {
      row.resolution_status = 'OPEN';
      if (!has_(row, 'response_summary')) row.response_summary = '';
    }
    if (!has_(row, 'stance')) row.stance = '';
    if (!has_(row, 'evidence_ref')) row.evidence_ref = '';
    return row;
  }

  if (sheetKey === 'EXPERIMENT') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    row.research_id = requireString_(row.research_id, 'research_id');
    row.design = requireString_(row.design, 'design');
    row.capital_krw = assertZeroBudget_('capital_krw', row.capital_krw);
    row.api_cost_krw = assertZeroBudget_('api_cost_krw', row.api_cost_krw);
    row.status = str_(row.status) ? upper_(row.status) : 'OPEN';
    row.metric_target = str_(row.metric_target);
    row.result_value = has_(row, 'result_value') ? row.result_value : '';
    return row;
  }

  if (sheetKey === 'ERROR LOG') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    row.component = requireString_(row.component, 'component');
    row.symptom = requireString_(row.symptom, 'symptom');
    row.severity = str_(row.severity) ? upper_(row.severity) : 'MEDIUM';
    row.status = str_(row.status) ? upper_(row.status) : 'OPEN';
    if (!has_(row, 'root_cause')) row.root_cause = '';
    if (!has_(row, 'fix_action')) row.fix_action = '';
    return row;
  }

  if (sheetKey === 'TASK') {
    row.from_ai = resolveIdentityField_(ctx, row.from_ai, 'from_ai', { required: true, autoFromCaller: true });
    const rawToAi = str_(row.to_ai);
    if (normalizeAi_(rawToAi)) {
      row.to_ai = resolveAiName_(rawToAi, 'to_ai', { required: true });
    } else {
      // v1.1: AGENTS 시트에 등록된 agent_id 도 담당자로 허용 (예: pickle-2, vooy)
      let agentOk = false;
      try {
        const agentsSheet = openSpreadsheet_().getSheetByName('AGENTS');
        if (agentsSheet) {
          const av = readSheetSnapshot_(agentsSheet);
          for (let ai = 1; ai < av.length; ai++) {
            if (str_(av[ai][0]).toLowerCase() === rawToAi.toLowerCase()) { agentOk = true; row.to_ai = str_(av[ai][0]); break; }
          }
        }
      } catch (e) { agentOk = false; }
      if (!agentOk) {
        throw new AppError('INVALID_AI', 'to_ai 는 Pickle, ChatGPT, User 또는 AGENTS 시트에 등록된 agent_id 여야 합니다. 받은 값: "' + rawToAi + '"');
      }
      row.to_ai = str_(row.to_ai).toLowerCase();
    }
    if (row.from_ai === row.to_ai) {
      throw new AppError('SELF_TASK', 'from_ai 와 to_ai 가 같습니다. TASK 는 다른 발신자에게 보내야 합니다.');
    }
    if (!str_(row.research_id)) row.research_id = 'GENERAL';
    row.task_type = upper_(row.task_type);
    if (!/^[A-Z0-9_]{2,40}$/.test(row.task_type)) {
      throw new AppError('INVALID_FIELD', 'task_type 은 영문 대문자/숫자/밑줄 2~40자여야 합니다. 예: VERIFY_RW, PROMOTE_TO_KNOWLEDGE. 받은 값: "' + row.task_type + '"');
    }
    // v1.4.1 (GPT-DEV-038 / P0 #2): 워커 실행 작업 투입 권한 분리
    //   공용 LAB_API_KEY(caller_ai null, key_type 'shared')로는 워커가 실제로 실행하는
    //   task_type(ALLOWED_TASKS)을 투입할 수 없다. AI 신원 고정 키나 별도 LAB_ENQUEUE_API_KEY 만 허용.
    //   일반 R&D TASK(RESEARCH, BUG_FIX, SECURITY_HARDENING 등) 투입은 그대로 호환된다.
    if (CONFIG.WORKER.ALLOWED_TASKS.indexOf(low_(row.task_type)) >= 0) {
      const enqueueAllowed = !!(ctx && (ctx.caller_ai || ctx.key_type === 'enqueue' || ctx.enqueue_allowed === true));
      if (!enqueueAllowed) {
        throw new AppError('WORKER_ENQUEUE_FORBIDDEN', '워커 실행 작업(' + CONFIG.WORKER.ALLOWED_TASKS.join(', ') + ')은 공용 LAB_API_KEY 로 투입할 수 없습니다. AI 신원 고정 키(LAB_API_KEY_CHATGPT / LAB_API_KEY_PICKLE) 또는 별도 생산자 키 LAB_ENQUEUE_API_KEY 로만 투입할 수 있습니다.', { task_type: row.task_type });
      }
    }
    row.instruction = requireString_(row.instruction, 'instruction');
    row.priority = str_(row.priority) ? upper_(row.priority) : 'MEDIUM';
    if (CONFIG.TASK_PRIORITIES.indexOf(row.priority) < 0) {
      throw new AppError('INVALID_FIELD', 'priority 는 ' + CONFIG.TASK_PRIORITIES.join(', ') + ' 중 하나여야 합니다.');
    }
    if (str_(row.status) && upper_(row.status) !== 'OPEN') {
      throw new AppError('NEW_TASK_MUST_START_OPEN', '새 TASK 는 status=OPEN 으로만 시작할 수 있습니다(입력값: "' + row.status + '").');
    }
    row.status = 'OPEN';
    if (!has_(row, 'output_ref')) row.output_ref = '';
    // v1.4.0: 선택 대상 PC 제한 — 빈 값이면 기존처럼 to_ai(agent_id) 매칭만 사용
    const targetWorker = low_(row.target_worker_id);
    if (targetWorker) {
      if (!/^[a-z0-9][a-z0-9._-]{1,31}$/.test(targetWorker)) {
        throw new AppError('INVALID_FIELD', 'target_worker_id 는 소문자/숫자/._- 2~32자여야 합니다. 받은 값: "' + str_(row.target_worker_id) + '"');
      }
      row.target_worker_id = targetWorker;
    } else {
      row.target_worker_id = '';
    }

    if (row.task_type === 'PROMOTE_TO_KNOWLEDGE') {
      const allowedVerifiers = verifiersFor_(row.from_ai);
      if (allowedVerifiers.indexOf(row.to_ai) < 0) {
        throw new AppError('INVALID_VERIFIER', 'PROMOTE_TO_KNOWLEDGE 검증 TASK 는 반대편 AI 에게만 보내야 합니다. from_ai=' + row.from_ai + ' → 가능한 to_ai: ' + allowedVerifiers.join(', '));
      }
    }

    // --- 체인 깊이(depth) ---
    const parentId = str_(row.parent_task_id);
    let depth = 1;
    if (parentId) {
      const parent = findRowById_(sheet, parentId);
      if (!parent) throw new AppError('PARENT_NOT_FOUND', 'parent_task_id "' + parentId + '" 를 TASK 시트에서 찾을 수 없습니다.');
      depth = (Number(parent.depth) || 1) + 1;
      if (depth > CONFIG.MAX_TASK_DEPTH) {
        throw new AppError('TASK_DEPTH_EXCEEDED', 'TASK 체인 깊이 최대 ' + CONFIG.MAX_TASK_DEPTH + '단계를 초과했습니다(depth=' + depth + '). 새 TASK 를 만들지 말고 사용자(User)에게 보고·에스컬레이션하세요.');
      }
    } else if (str_(row.depth) !== '') {
      throw new AppError('DEPTH_IS_DERIVED', 'depth 는 서버가 parent_task_id 로부터 자동 계산합니다. depth 필드를 보내지 말고 parent_task_id 만 보내세요.');
    }
    row.parent_task_id = parentId;
    row.depth = depth;

    // --- 동일 (research_id, task_type, to_ai) 중복/쿨다운 차단 ---
    const tasks = readTasksFor_(sheet, row.research_id);
    const same = tasks.filter(function (t) {
      return upper_(t.research_id) === upper_(row.research_id) &&
        upper_(t.task_type) === row.task_type &&
        upper_(t.to_ai) === upper_(row.to_ai);
    });
    for (let i = 0; i < same.length; i++) {
      const st = upper_(same[i].status);
      if (st === 'OPEN' || st === 'IN_PROGRESS') {
        throw new AppError('DUPLICATE_ACTIVE_TASK', '같은 (research_id, task_type, to_ai) 의 진행 중 TASK 가 이미 있습니다: ' + same[i].id + ' (' + st + '). 새로 만들지 말고 그 TASK 를 처리하세요.', { existing_id: same[i].id, existing_status: st });
      }
    }
    const nowMs = Date.now();
    for (let j = 0; j < same.length; j++) {
      const t = parseKstTimestamp_(same[j].created_at);
      if (t && (nowMs - t) >= 0 && (nowMs - t) < CONFIG.TASK_COOLDOWN_MINUTES * 60000) {
        throw new AppError('TASK_COOLDOWN', '쿨다운: 같은 (research_id, task_type, to_ai) TASK 가 ' + CONFIG.TASK_COOLDOWN_MINUTES + '분 이내에 이미 생성되었습니다(' + same[j].id + '). 중복 생성하지 마세요.', { existing_id: same[j].id, cooldown_minutes: CONFIG.TASK_COOLDOWN_MINUTES });
      }
    }
    return row;
  }

  if (sheetKey === 'AGENTS') {
    const aid = str_(row.agent_id).toLowerCase();
    if (!/^[a-z][a-z0-9-]{1,23}$/.test(aid)) {
      throw new AppError('INVALID_FIELD', 'agent_id 는 소문자로 시작하는 영문 소문자·숫자·하이픈 2~24자여야 합니다. 받은 값: "' + str_(row.agent_id) + '"');
    }
    row.agent_id = aid;
    row.display_name = requireString_(row.display_name, 'display_name');
    const connRaw = upper_(row.is_connected);
    if (['TRUE', 'PARTIAL', 'FALSE'].indexOf(connRaw) < 0) {
      throw new AppError('INVALID_FIELD', 'is_connected 는 TRUE / PARTIAL / FALSE 중 하나여야 합니다. 받은 값: "' + str_(row.is_connected) + '"');
    }
    row.is_connected = connRaw;
    row.role = str_(row.role || '');
    row.connection_type = str_(row.connection_type || '') || 'None';
    row.capabilities = str_(row.capabilities || '');
    row.notes = str_(row.notes || '');
    if (connRaw === 'FALSE' && row.notes.indexOf('미연결') < 0) {
      row.notes = (row.notes ? row.notes + ' · ' : '') + '미연결(수동 전달 필요)';
    }
    row.last_verified_at = str_(row.last_verified_at || '') || nowKst_();
    const av = readSheetSnapshot_(sheet);
    for (let i = 1; i < av.length; i++) {
      if (str_(av[i][0]).toLowerCase() === aid) {
        throw new AppError('DUPLICATE_AGENT_ID', 'AGENTS 시트에 이미 있는 agent_id 입니다: ' + aid);
      }
    }
    return row;
  }

  if (sheetKey === 'MESSAGES') {
    row.sender_id = str_(row.sender_id || '') || 'user';
    if (row.sender_id !== 'user' && !normalizeAi_(row.sender_id)) {
      throw new AppError('INVALID_FIELD', 'sender_id 는 user(또는 Pickle/ChatGPT/User)여야 합니다. 받은 값: "' + str_(row.sender_id) + '"');
    }
    row.target_id = requireString_(row.target_id, 'target_id');
    if (!/^[A-Za-z0-9_-]{1,32}$/.test(row.target_id)) {
      throw new AppError('INVALID_FIELD', 'target_id 형식이 올바르지 않습니다: "' + row.target_id + '"');
    }
    row.research_id = str_(row.research_id || '') || 'COMMAND_CENTER';
    row.msg_type = str_(row.msg_type || '') ? upper_(row.msg_type) : 'USER';
    if (['USER', 'SYSTEM', 'DEBATE', 'REPORT', 'INFO'].indexOf(row.msg_type) < 0) row.msg_type = 'USER';
    row.content = requireString_(row.content, 'content');
    if (row.content.length > 2000) throw new AppError('INVALID_FIELD', 'content 는 2000자 이하만 기록할 수 있습니다.');
    const dd = str_(row.dedup_key || '');
    if (dd && !/^[A-Za-z0-9_.:-]{6,80}$/.test(dd)) {
      throw new AppError('INVALID_FIELD', 'dedup_key 는 6~80자 영문·숫자·_.:- 만 허용합니다.');
    }
    row.dedup_key = dd;
    // 중복 방지: 동일 dedup_key / 직전 동일 (sender_id,target_id,content)
    const mv = readSheetSnapshot_(sheet);
    const mh = (mv.length ? mv[0] : []).map(function (h) { return String(h).trim(); });
    const cur = [];
    for (let i = 1; i < mv.length; i++) {
      if (isBlankRow_(mv[i])) continue;
      cur.push(rowObjFromArray_(mh, mv[i], i + 1));
    }
    if (dd) {
      for (let i = 0; i < cur.length; i++) {
        if (str_(cur[i].dedup_key) === dd) {
          throw new AppError('DUPLICATE_DEDUP_KEY', '동일한 dedup_key 로 이미 기록된 메시지가 있습니다: ' + str_(cur[i].msg_id));
        }
      }
    }
    if (cur.length) {
      const last = cur[cur.length - 1];
      if (str_(last.sender_id) === row.sender_id && str_(last.target_id) === row.target_id && str_(last.content) === row.content) {
        throw new AppError('DUPLICATE_RECENT', '직전 메시지와 동일한 (발신자·대상·내용)입니다. 중복 전송을 차단했습니다: ' + str_(last.msg_id));
      }
    }
    // 최대 토론 3회 제한
    let rd = 0;
    if (row.msg_type === 'DEBATE') {
      let used = 0;
      for (let i = 0; i < cur.length; i++) {
        if (str_(cur[i].research_id) === row.research_id && upper_(cur[i].msg_type) === 'DEBATE') {
          const n = Number(cur[i].round_count) || 0;
          if (n > used) used = n;
        }
      }
      if (used >= 3) {
        throw new AppError('DEBATE_LIMIT', '최대 토론 3회 제한: research_id "' + row.research_id + '" 의 토론이 이미 ' + used + '/3 라운드에 도달해 추가 토론 메시지를 차단했습니다.');
      }
      rd = used + 1;
    }
    row.round_count = rd;
    return row;
  }

  if (sheetKey === 'REPORT') {
    row.author_ai = resolveIdentityField_(ctx, row.author_ai, 'author_ai', { required: true, autoFromCaller: true });
    row.period = requireString_(row.period, 'period');
    row.key_findings = requireString_(row.key_findings, 'key_findings');
    row.capital_spent_krw = assertZeroBudget_('capital_spent_krw', row.capital_spent_krw);
    row.api_cost_krw = assertZeroBudget_('api_cost_krw', row.api_cost_krw);
    if (!has_(row, 'pickle_vs_chatgpt_diff')) row.pickle_vs_chatgpt_diff = '';
    if (!has_(row, 'next_focus')) row.next_focus = '';
    return row;
  }

  throw new AppError('INVALID_SHEET', '지원하지 않는 시트입니다: ' + sheetKey);
}

function findRowById_(sheet, id) {
  const values = readSheetSnapshot_(sheet);
  if (!values.length) return null;
  const headers = values[0].map(function (h) { return String(h).trim(); });
  const idCol = headers.indexOf('id');
  if (idCol < 0) return null;
  for (let i = 1; i < values.length; i++) {
    if (String(values[i][idCol]).trim() === id) return rowObjFromArray_(headers, values[i], i + 1);
  }
  return null;
}

function readTasksFor_(sheet, researchId) {
  const values = readSheetSnapshot_(sheet);
  if (!values.length) return [];
  const headers = values[0].map(function (h) { return String(h).trim(); });
  const out = [];
  for (let i = 1; i < values.length; i++) {
    if (isBlankRow_(values[i])) continue;
    const obj = rowObjFromArray_(headers, values[i], i + 1);
    if (upper_(obj.research_id) === upper_(researchId)) out.push(obj);
  }
  return out;
}

function readDebateRowsFor_(sheet, researchId) {
  const values = readSheetSnapshot_(sheet);
  if (!values.length) return [];
  const headers = values[0].map(function (h) { return String(h).trim(); });
  const out = [];
  for (let i = 1; i < values.length; i++) {
    if (isBlankRow_(values[i])) continue;
    const obj = rowObjFromArray_(headers, values[i], i + 1);
    if (upper_(obj.research_id) === upper_(researchId)) out.push(obj);
  }
  return out;
}

/* ============================================================================
 *  UPDATE_ROW (낙관적 잠금 + lock_token + 상태 머신)
 * ========================================================================== */
function actionUpdateRow_(params, ctx) {
  const sheetKey = requireSheetKey_(params.sheet);
  const id = str_(params.id);
  if (!id) throw new AppError('MISSING_FIELD', 'update_row 에는 id 가 필요합니다 (수정할 행의 id).');
  const data = coerceDataObject_(params.data !== undefined ? params.data : params.fields);
  if (Object.keys(data).length === 0) {
    throw new AppError('MISSING_FIELD', '수정할 필드가 없습니다. data 객체에 "컬럼명": 값 을 넣으세요.');
  }

  const idemKey = cleanIdempotencyKey_(params.idempotency_key);
  if (idemKey) {
    const prev = getIdempotentResult_(idemKey);
    if (prev) return Object.assign({}, prev, { idempotent_replay: true });
  }

  const ss = openSpreadsheet_();
  const sheet = getSheetByKey_(ss, sheetKey);
  if (sheetKey === 'TASK') ensureHelperColumns_(sheet, sheetKey);
  const headers = getHeaders_(sheet);
  validateDataKeys_(data, headers, sheetKey, 'update_row');

  // v1.4.1 (GPT-DEV-038 / P0 #2): TASK 수정은 신원 고정 키(caller_ai)로만 허용
  //   공용 LAB_API_KEY 는 actor_ai 를 임의로 주장할 수 있으므로 TASK 상태·결과 변경을 거부한다.
  if (sheetKey === 'TASK' && !(ctx && ctx.caller_ai)) {
    throw new AppError('CALLER_IDENTITY_REQUIRED', 'TASK 행 수정은 신원이 고정된 키(LAB_API_KEY_CHATGPT / LAB_API_KEY_PICKLE)로만 할 수 있습니다. 공용 LAB_API_KEY 로는 TASK 를 수정할 수 없습니다.');
  }

  const clean = Object.assign({}, data);

  // KNOWLEDGE 보호
  if (sheetKey === 'KNOWLEDGE') {
    const allowed = ['confidence', 'superseded_by', 'source_ids'];
    const bad = Object.keys(clean).filter(function (k) { return allowed.indexOf(k) < 0; });
    if (bad.length) {
      throw new AppError('KNOWLEDGE_IMMUTABLE', 'KNOWLEDGE 행은 ' + allowed.join(', ') + ' 만 수정할 수 있습니다(검증된 지식 보호). 수정 불가 필드: ' + bad.join(', '));
    }
  }

  // 행 찾기
  const values = readSheetSnapshot_(sheet);
  const headerRow = (values.length ? values[0] : []).map(function (h) { return String(h).trim(); });
  const idCol = headerRow.indexOf('id');
  let rowIdx = -1;
  for (let i = 1; i < values.length; i++) {
    if (String(values[i][idCol]).trim() === id) { rowIdx = i; break; }
  }
  if (rowIdx < 0) {
    for (let j = 1; j < values.length; j++) {
      if (low_(values[j][idCol]) === low_(id)) { rowIdx = j; break; }
    }
  }
  if (rowIdx < 0) throw new AppError('ROW_NOT_FOUND', sheetKey + ' 시트에서 id "' + id + '" 인 행을 찾을 수 없습니다.');

  const currentArr = values[rowIdx].slice();
  while (currentArr.length < headerRow.length) currentArr.push('');
  const current = rowObjFromArray_(headerRow, currentArr, rowIdx + 1);
  const statusField = (sheetKey === 'DEBATE') ? 'resolution_status' : 'status';
  const hasStatusField = headerRow.indexOf(statusField) >= 0;

  // expected_status (낙관적 잠금)
  if (params.expected_status !== undefined && params.expected_status !== null && str_(params.expected_status) !== '') {
    if (!hasStatusField) {
      throw new AppError('INVALID_EXPECTED_STATUS', sheetKey + ' 시트에는 "' + statusField + '" 컬럼이 없어 expected_status 를 쓸 수 없습니다.');
    }
    if (upper_(current[statusField]) !== upper_(params.expected_status)) {
      throw new AppError('EXPECTED_STATUS_MISMATCH', 'expected_status 불일치: 기대값 "' + upper_(params.expected_status) + '", 현재 값 "' + current[statusField] + '". 다른 호출자가 먼저 처리했을 수 있습니다. read 로 최신 상태를 확인하세요.', { current_status: current[statusField], current_id: id });
    }
  }

  // ---- 행 단위 락(lock_token) 확인 ----
  const props = PropertiesService.getScriptProperties();
  const lockKey = lockPropKey_(sheetKey, id);
  const lockRaw = props.getProperty(lockKey);
  let lock = null;
  if (lockRaw) {
    try { lock = JSON.parse(lockRaw); } catch (e) { lock = null; }
  }
  const nowMs = Date.now();
  if (lock && (!lock.expires_at_ms || lock.expires_at_ms <= nowMs)) {
    props.deleteProperty(lockKey);
    lock = null;
  }
  const providedToken = str_(params.lock_token);
  if (lock) {
    if (!providedToken) {
      throw new AppError('ROW_LOCKED', '이 행은 다른 호출자가 처리 중입니다(락 보유: ' + (lock.actor_ai || '알 수 없음') + '). lock_token 없이 수정할 수 없습니다. 먼저 read 로 상태를 확인하세요.', { locked_by: lock.actor_ai || null, lock_expires_at_ms: lock.expires_at_ms });
    }
    if (!secureEquals_(providedToken, String(lock.token))) {
      throw new AppError('LOCK_TOKEN_MISMATCH', 'lock_token 이 이 행의 현재 락과 일치하지 않습니다. read 로 최신 상태를 확인하세요.');
    }
  } else if (providedToken) {
    throw new AppError('LOCK_EXPIRED_OR_MISSING', '이 행에 유효한 락이 없습니다(만료되었거나 이미 해제됨). read 로 최신 상태를 확인한 뒤 다시 진행하세요.');
  }

  const actorAi = str_(params.actor_ai) ? resolveIdentityField_(ctx, params.actor_ai, 'actor_ai') : (ctx && ctx.caller_ai ? ctx.caller_ai : '');

  let newLock = null;
  let shouldReleaseLock = false;
  const extras = {};

  // ---- 공통 AI 필드 검증 ----
  if (has_(clean, 'author_ai')) clean.author_ai = resolveIdentityField_(ctx, clean.author_ai, 'author_ai');
  if (has_(clean, 'assigned_reviewer')) {
    clean.assigned_reviewer = str_(clean.assigned_reviewer) === '' ? '' : resolveAiName_(clean.assigned_reviewer, 'assigned_reviewer');
  }
  if (sheetKey === 'DATA' && has_(clean, 'verified')) {
    clean.verified = boolString_(clean.verified, 'verified') || 'FALSE';
  }

  // ---- 0원 가드레일 ----
  const zeroFields = ownGet_(ZERO_COST_FIELDS, sheetKey, []);
  zeroFields.forEach(function (f) {
    if (has_(clean, f)) clean[f] = assertZeroBudget_(f, clean[f]);
  });

  // ---- 시트별 상태 머신 ----
  if (sheetKey === 'TASK') {
    if (has_(clean, 'from_ai')) clean.from_ai = resolveIdentityField_(ctx, clean.from_ai, 'from_ai', { required: true });
    if (has_(clean, 'to_ai')) clean.to_ai = resolveAiName_(clean.to_ai, 'to_ai', { required: true });
    if (has_(clean, 'priority')) {
      clean.priority = upper_(clean.priority);
      if (CONFIG.TASK_PRIORITIES.indexOf(clean.priority) < 0) throw new AppError('INVALID_FIELD', 'priority 는 ' + CONFIG.TASK_PRIORITIES.join(', ') + ' 중 하나여야 합니다.');
    }
    if (has_(clean, 'task_type')) {
      clean.task_type = upper_(clean.task_type);
      if (!/^[A-Z0-9_]{2,40}$/.test(clean.task_type)) throw new AppError('INVALID_FIELD', 'task_type 형식이 올바르지 않습니다.');
    }
    if (has_(clean, 'target_worker_id')) {
      const targetWorker = low_(clean.target_worker_id);
      if (targetWorker && !/^[a-z0-9][a-z0-9._-]{1,31}$/.test(targetWorker)) {
        throw new AppError('INVALID_FIELD', 'target_worker_id 는 소문자/숫자/._- 2~32자여야 합니다. 받은 값: "' + str_(clean.target_worker_id) + '"');
      }
      clean.target_worker_id = targetWorker;
    }
    // v1.4.1 (P0 #2): 승인 후 payload 변조 차단 — 비상태 핵심 필드는 변경 불가
    const coreFields = ['to_ai', 'task_type', 'instruction', 'target_worker_id'];
    const coreChanged = coreFields.filter(function (f) {
      if (!has_(clean, f)) return false;
      const next = (f === 'task_type') ? upper_(clean[f]) : (f === 'to_ai' || f === 'target_worker_id') ? low_(clean[f]) : str_(clean[f]);
      const cur = (f === 'task_type') ? upper_(current[f]) : (f === 'to_ai' || f === 'target_worker_id') ? low_(current[f]) : str_(current[f]);
      return next !== cur;
    });
    if (coreChanged.length) {
      throw new AppError('TASK_CORE_FIELD_IMMUTABLE', 'TASK 의 핵심 필드는 생성 후 변경할 수 없습니다: ' + coreChanged.join(', ') + '. 승인된 작업 내용(payload/대상)을 바꾸려면 기존 TASK 를 CANCELLED 로 닫고 새 TASK 를 투입하세요.', { immutable_fields: coreChanged });
    }
    const newStatus = has_(clean, 'status') ? upper_(clean.status) : '';
    if (has_(clean, 'status')) clean.status = newStatus;

    if (newStatus && newStatus !== upper_(current.status)) {
      if (CONFIG.TASK_STATUSES.indexOf(newStatus) < 0) {
        throw new AppError('INVALID_STATUS', '알 수 없는 TASK status: "' + newStatus + '". 가능한 값: ' + CONFIG.TASK_STATUSES.join(', '));
      }
      const allowedNext = ownGet_(CONFIG.TASK_TRANSITIONS, upper_(current.status), []);
      if (allowedNext.indexOf(newStatus) < 0) {
        throw new AppError('INVALID_TRANSITION', 'TASK 상태 전이 불가: ' + current.status + ' → ' + newStatus + '. 가능한 다음 상태: ' + (allowedNext.join(', ') || '없음'), { allowed_next: allowedNext, current_status: current.status });
      }
      if (!actorAi) {
        throw new AppError('ACTOR_REQUIRED', 'TASK 상태를 바꿀 때는 actor_ai 가 필요합니다 (Pickle / ChatGPT / User).');
      }
      const isUser = actorAi === 'User';
      const isFrom = actorAi === current.from_ai;
      const isTo = actorAi === current.to_ai;
      let allowedActor = false;
      if (newStatus === 'IN_PROGRESS' || newStatus === 'DONE') allowedActor = isTo || isUser;
      else if (newStatus === 'BLOCKED') allowedActor = isTo || isFrom || isUser;
      else if (newStatus === 'CANCELLED') allowedActor = isFrom || isUser;
      else if (newStatus === 'OPEN') allowedActor = isFrom || isUser;
      if (!allowedActor) {
        throw new AppError('ACTOR_NOT_ALLOWED', '이 TASK(' + id + ', from=' + current.from_ai + ', to=' + current.to_ai + ')의 상태를 ' + actorAi + ' 가 ' + newStatus + ' 로 바꿀 수 없습니다.', { allowed_actors: [current.to_ai, current.from_ai, 'User'] });
      }

      if (newStatus === 'DONE' && upper_(current.task_type) === 'PROMOTE_TO_KNOWLEDGE') {
        const verdict = has_(clean, 'output_ref') ? str_(clean.output_ref) : str_(current.output_ref);
        if (!/^(VERIFIED|REJECTED)\b/i.test(verdict)) {
          throw new AppError('VERDICT_REQUIRED', 'PROMOTE_TO_KNOWLEDGE TASK 를 DONE 으로 닫을 때는 output_ref 가 "VERIFIED: ..." 또는 "REJECTED: ..." 로 시작해야 합니다. 예: "VERIFIED: 원문 확인 완료"');
        }
      }

      if (newStatus === 'IN_PROGRESS') {
        newLock = {
          token: generateLockToken_(),
          actor_ai: actorAi,
          acquired_at_ms: Date.now(),
          expires_at_ms: Date.now() + CONFIG.LOCK_TTL_MINUTES * 60000
        };
        extras.lock_token = newLock.token;
        extras.lock_expires_at_ms = newLock.expires_at_ms;
      } else {
        shouldReleaseLock = true;
      }
    }
  } else if (sheetKey === 'DEBATE') {
    if (has_(clean, 'author_ai')) clean.author_ai = resolveIdentityField_(ctx, clean.author_ai, 'author_ai');
    if (has_(clean, 'target_ai')) clean.target_ai = resolveAiName_(clean.target_ai, 'target_ai', { required: true });
    const newRs = has_(clean, 'resolution_status') ? upper_(clean.resolution_status) : '';
    if (has_(clean, 'resolution_status')) clean.resolution_status = newRs;
    if (newRs && newRs !== upper_(current.resolution_status)) {
      if (CONFIG.DEBATE_STATUSES.indexOf(newRs) < 0) {
        throw new AppError('INVALID_STATUS', '알 수 없는 DEBATE resolution_status: "' + newRs + '". 가능한 값: ' + CONFIG.DEBATE_STATUSES.join(', '));
      }
      const cur = upper_(current.resolution_status) || 'OPEN';
      const allowedNext = ownGet_(CONFIG.DEBATE_TRANSITIONS, cur, []);
      if (allowedNext.indexOf(newRs) < 0) {
        throw new AppError('INVALID_TRANSITION', 'DEBATE 상태 전이 불가: ' + cur + ' → ' + newRs + '. 가능한 다음 상태: ' + (allowedNext.join(', ') || '없음'), { allowed_next: allowedNext, current_status: cur });
      }
      if (!actorAi) throw new AppError('ACTOR_REQUIRED', 'DEBATE resolution_status 를 바꿀 때는 actor_ai 가 필요합니다.');
      const isUser = actorAi === 'User';
      const isTarget = actorAi === current.target_ai;
      const isAuthor = actorAi === current.author_ai;
      const allowedActor = isUser || isTarget || (newRs === 'ESCALATED_TO_USER' && isAuthor);
      if (!allowedActor) {
        throw new AppError('ACTOR_NOT_ALLOWED', '이 DEBATE(' + id + ', author=' + current.author_ai + ', target=' + current.target_ai + ')의 상태를 ' + actorAi + ' 가 ' + newRs + ' 로 바꿀 수 없습니다.', { allowed_actors: [current.target_ai, 'User'] });
      }
      if (cur === 'ESCALATED_TO_USER' && newRs === 'RESOLVED' && actorAi !== 'User') {
        throw new AppError('ACTOR_NOT_ALLOWED', 'ESCALATED_TO_USER 토론은 사용자(User)만 RESOLVED 로 닫을 수 있습니다.');
      }
    }
    if ((has_(clean, 'response_summary') || has_(clean, 'argument') || has_(clean, 'stance') || has_(clean, 'evidence_ref')) && !newRs) {
      // 내용만 수정하는 경우: author_ai 또는 target_ai 또는 User
      if (actorAi && actorAi !== 'User' && actorAi !== current.author_ai && actorAi !== current.target_ai) {
        throw new AppError('ACTOR_NOT_ALLOWED', '이 DEBATE 의 당사자(author_ai=' + current.author_ai + ', target_ai=' + current.target_ai + ') 또는 User 만 내용을 수정할 수 있습니다.');
      }
    }
  } else {
    // RESEARCH / EXPERIMENT / ERROR LOG 의 status 는 대문자 정규화만
    if (has_(clean, 'status')) clean.status = upper_(clean.status);
  }

  // updated_at 자동 갱신
  if (headerRow.indexOf('updated_at') >= 0) clean.updated_at = nowKst_();

  // acquire_lock 옵션 (상태 변화 없이도 락 획득)
  const wantAcquire = params.acquire_lock === true || low_(params.acquire_lock) === 'true';
  if (wantAcquire && !newLock && !lock) {
    newLock = {
      token: generateLockToken_(),
      actor_ai: actorAi || '',
      acquired_at_ms: Date.now(),
      expires_at_ms: Date.now() + CONFIG.LOCK_TTL_MINUTES * 60000
    };
    extras.lock_token = newLock.token;
    extras.lock_expires_at_ms = newLock.expires_at_ms;
  }
  const wantRelease = params.release_lock === true || low_(params.release_lock) === 'true';
  if (wantRelease) shouldReleaseLock = true;

  // ---- 쓰기 ----
  const newRow = currentArr.slice();
  const updatedFields = [];
  Object.keys(clean).forEach(function (k) {
    const ci = headerRow.indexOf(k);
    if (ci < 0) return;
    newRow[ci] = escapeCell_(clean[k]);
    updatedFields.push(k);
  });

  withRetry_(function () {
    sheet.getRange(rowIdx + 1, 1, 1, headerRow.length).setValues([newRow]);
  }, 'updateRow');

  // ---- 락 저장/해제 ----
  if (newLock) {
    props.setProperty(lockKey, JSON.stringify(newLock));
  } else if (shouldReleaseLock && lock) {
    props.deleteProperty(lockKey);
  }

  const result = {
    ok: true,
    sheet: sheetKey,
    id: id,
    updated_fields: updatedFields,
    row: rowObjFromArray_(headerRow, newRow, rowIdx + 1)
  };
  if (extras.lock_token) {
    result.lock_token = extras.lock_token;
    result.lock_expires_at_ms = extras.lock_expires_at_ms;
  }
  if (shouldReleaseLock && lock && !newLock) result.lock_released = true;

  putIdempotentResult_(idemKey, result);
  return result;
}

function lockPropKey_(sheetKey, id) {
  return 'LAB_LOCK__' + sheetKey.replace(/[^A-Z0-9]/g, '_') + '__' + String(id).replace(/[^A-Za-z0-9_\-]/g, '_');
}

function generateLockToken_() {
  return 'lk_' + Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '').slice(0, 8);
}

/* ============================================================================
 *  PROMOTE_TO_KNOWLEDGE — 반대편 AI 검증 통과 후에만 KNOWLEDGE 승격
 * ========================================================================== */
function actionPromoteToKnowledge_(params, ctx) {
  const idemKey = cleanIdempotencyKey_(params.idempotency_key);
  if (idemKey) {
    const prev = getIdempotentResult_(idemKey);
    if (prev) return Object.assign({}, prev, { idempotent_replay: true });
  }

  const researchId = requireString_(params.research_id, 'research_id');
  const authorAi = resolveIdentityField_(ctx, params.author_ai, 'author_ai', { required: true, autoFromCaller: true });
  const domain = requireString_(params.domain, 'domain');
  const finding = requireString_(params.rule_or_finding, 'rule_or_finding');

  let confidence = str_(params.confidence) ? upper_(params.confidence) : 'MEDIUM';
  if (['LOW', 'MEDIUM', 'HIGH'].indexOf(confidence) < 0) {
    throw new AppError('INVALID_FIELD', 'confidence 는 LOW, MEDIUM, HIGH 중 하나여야 합니다.');
  }

  let sourceIds = params.source_ids;
  if (Array.isArray(sourceIds)) {
    sourceIds = sourceIds.map(function (x) { return str_(x); }).filter(Boolean).join(',');
  }
  sourceIds = str_(sourceIds);
  if (sourceIds.toLowerCase().indexOf(researchId.toLowerCase()) < 0) {
    sourceIds = sourceIds ? (researchId + ',' + sourceIds) : researchId;
  }

  const ss = openSpreadsheet_();
  const tasksSheet = getSheetByKey_(ss, 'TASK');
  const knowledgeSheet = getSheetByKey_(ss, 'KNOWLEDGE');

  // 반대편 AI가 완료한 검증 TASK 찾기
  const tValues = readSheetSnapshot_(tasksSheet);
  const tHeaders = (tValues.length ? tValues[0] : []).map(function (h) { return String(h).trim(); });
  const allowedVerifiers = verifiersFor_(authorAi);
  let verifiedTask = null;
  for (let i = 1; i < tValues.length; i++) {
    if (isBlankRow_(tValues[i])) continue;
    const t = rowObjFromArray_(tHeaders, tValues[i], i + 1);
    if (low_(t.research_id) !== low_(researchId)) continue;
    if (upper_(t.task_type) !== 'PROMOTE_TO_KNOWLEDGE') continue;
    if (upper_(t.status) !== 'DONE') continue;
    const toAi = normalizeAi_(t.to_ai);
    if (!toAi || allowedVerifiers.indexOf(toAi) < 0) continue;
    if (!/^VERIFIED\b/i.test(str_(t.output_ref))) continue;
    verifiedTask = t;
    break;
  }
  if (!verifiedTask) {
    throw new AppError('PROMOTION_NOT_VERIFIED', 'KNOWLEDGE 승격 거부: research_id "' + researchId + '" 에 대해 반대편 AI(' + allowedVerifiers.join(' 또는 ') + ')가 완료한 검증 TASK가 없습니다. 절차: 1) 반대편 AI 앞으로 task_type=PROMOTE_TO_KNOWLEDGE TASK 생성 2) 상대가 status=DONE + output_ref "VERIFIED: ..." 로 종료 3) 다시 promote_to_knowledge 호출.');
  }

  // 중복 지식 차단
  const kValues = readSheetSnapshot_(knowledgeSheet);
  const kHeaders = (kValues.length ? kValues[0] : []).map(function (h) { return String(h).trim(); });
  for (let j = 1; j < kValues.length; j++) {
    if (isBlankRow_(kValues[j])) continue;
    const k = rowObjFromArray_(kHeaders, kValues[j], j + 1);
    if (low_(k.rule_or_finding) === low_(finding)) {
      throw new AppError('DUPLICATE_KNOWLEDGE', '이미 같은 내용의 KNOWLEDGE 가 있습니다: ' + k.id + '. 새 지식이면 rule_or_finding 을 다르게 쓰거나 기존 행의 superseded_by 를 갱신하세요.', { existing_id: k.id });
    }
  }

  const id = nextId_(knowledgeSheet, 'KNOWLEDGE');
  const createdAt = nowKst_();
  const rowObj = {
    id: id,
    created_at: createdAt,
    author_ai: authorAi,
    domain: domain,
    rule_or_finding: finding,
    confidence: confidence,
    source_ids: sourceIds,
    superseded_by: ''
  };
  const rowArray = kHeaders.map(function (h) {
    if (!h) return '';
    return escapeCell_(has_(rowObj, h) ? rowObj[h] : '');
  });
  const rowIndex = knowledgeSheet.getLastRow() + 1;
  withRetry_(function () {
    knowledgeSheet.getRange(rowIndex, 1, 1, kHeaders.length).setValues([rowArray]);
  }, 'appendKnowledge');

  const result = {
    ok: true,
    sheet: 'KNOWLEDGE',
    id: id,
    created_at: createdAt,
    row_index: rowIndex,
    row: rowObjFromArray_(kHeaders, rowArray, rowIndex),
    verified_by_task: verifiedTask.id,
    verified_by_ai: verifiedTask.to_ai,
    research_id: researchId
  };
  putIdempotentResult_(idemKey, result);
  return result;
}

/* ============================================================================
 *  v1.2 작업자 큐 — 해시 토큰 인증 / lease·fencing / 결과·체크포인트·인계
 *  (투자금 0원 · 공개 포트 없음 · 원문 토큰은 서버에 저장하지 않음)
 * ========================================================================== */

function handleWorkerRoute_(routeKey, route, params) {
  const auth = authenticateWorker_(params, route.scope);
  if (route.action === 'worker_poll') return workerPoll_(params, auth, routeKey === 'lease');
  if (route.action === 'worker_heartbeat') return workerHeartbeat_(params, auth);
  if (route.action === 'worker_checkpoint') return workerCheckpoint_(params, auth);
  if (route.action === 'worker_complete') return workerComplete_(params, auth);
  if (route.action === 'worker_handoff') return workerHandoff_(params, auth);
  if (route.action === 'worker_handoff_accept') return workerHandoffAccept_(params, auth);
  if (route.action === 'worker_handoff_cancel') return workerHandoffCancel_(params, auth);
  throw new AppError('UNKNOWN_ACTION', '지원하지 않는 작업자 라우트입니다.', {});
}

/* ---- 해시 / 시간 / 속성 유틸 ---------------------------------------------- */

function sha256Hex_(text) {
  const bytes = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, String(text), Utilities.Charset.UTF_8);
  let out = '';
  for (let i = 0; i < bytes.length; i++) {
    let b = bytes[i];
    if (b < 0) b += 256;
    out += (b < 16 ? '0' : '') + b.toString(16);
  }
  return out;
}

// 만료 시각: epoch 초/밀리초 또는 KST/ISO 문자열을 모두 받는다
function workerExpiryMs_(value) {
  if (value === undefined || value === null || value === '') return 0;
  if (typeof value === 'number') {
    if (!isFinite(value)) return 0;
    return value > 1e12 ? Math.floor(value) : Math.floor(value * 1000);
  }
  const text = str_(value);
  if (/^\d{10,13}$/.test(text)) {
    const n = Number(text);
    return n > 1e12 ? n : n * 1000;
  }
  return parseKstTimestamp_(text) || 0;
}

function kstFromMs_(ms) {
  const n = Number(ms || 0);
  if (!n) return '';
  return Utilities.formatDate(new Date(n), 'Asia/Seoul', 'yyyy-MM-dd HH:mm');
}

// v1.4.2 (a): 손상된 작업자 상태를 빈 맵으로 대체(fail-open)하지 않는다.
// 조용히 {} 를 돌려주면 활성 lease·완료 원장(DONE)·시도 횟수가 사라져 같은 작업이 중복 실행/중복 완료될 수 있다.
function workerStateCorrupt_(propName, reason) {
  try {
    PropertiesService.getScriptProperties().setProperty(CONFIG.PROPS.WORKER_STOP, 'TRUE');
  } catch (ignore) { /* STOP 기록 실패도 아래 예외로 fail-closed 유지 */ }
  try {
    Logger.log('WORKER_STATE_CORRUPT prop=' + String(propName) + ' reason=' + String(reason || 'invalid'));
  } catch (ignore2) { /* noop */ }
  throw new AppError('STATE_CORRUPT', '작업자 상태 속성 ' + String(propName) + ' 가 손상되어 해석할 수 없습니다. 빈 상태로 대체하지 않고 LAB_WORKER_STOP=TRUE 로 전환했습니다. 스크립트 속성을 점검·복구한 뒤 LAB_WORKER_STOP=FALSE 로 재개하세요.', { state_prop: String(propName) });
}

function workerPropMap_(propName) {
  const raw = PropertiesService.getScriptProperties().getProperty(propName);
  // v1.4.2-fix (PKL3-RP-073 F-03): 빈 맵도 프로토타입 없는 객체로 돌려준다.
  if (raw === null || raw === undefined || String(raw).trim() === '') return Object.create(null);
  let obj;
  try {
    obj = JSON.parse(String(raw));
  } catch (e) {
    return workerStateCorrupt_(propName, 'json_parse_error');
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    return workerStateCorrupt_(propName, 'not_object');
  }
  // v1.4.2-fix (PKL3-RP-073 F-03): "__proto__"/"constructor"/"toString" 키를 조회해도 Object.prototype 이 나오지 않는다.
  return toNullProtoMap_(obj);
}

// UTF-8 바이트 길이 (Apps Script 속성 9KB 한도는 바이트 기준으로 보수적으로 계산)
function utf8ByteLength_(text) {
  const s = String(text === null || text === undefined ? '' : text);
  let bytes = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c < 0x80) bytes += 1;
    else if (c < 0x800) bytes += 2;
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length && s.charCodeAt(i + 1) >= 0xdc00 && s.charCodeAt(i + 1) <= 0xdfff) { bytes += 4; i++; }
    else bytes += 3;
  }
  return bytes;
}

// v1.4.2-fix2 (PKL3-RP-074 F-07): 직렬화 불가(순환 참조 등) 상태는 원장 맵 트림 단계에서 먼저 만나든
// serializeWorkerState_ 에서 만나든 같은 fail-closed(WORKER_STATE_UNSERIALIZABLE + LAB_WORKER_STOP=TRUE)로 처리한다.
function workerStateUnserializable_(propName, cause) {
  try { PropertiesService.getScriptProperties().setProperty(CONFIG.PROPS.WORKER_STOP, 'TRUE'); } catch (ignore) { /* noop */ }
  try {
    const reason = cause ? String((cause && cause.message) || cause).slice(0, 120) : '';
    Logger.log('WORKER_STATE_UNSERIALIZABLE prop=' + String(propName) + (reason ? ' reason=' + reason : ''));
  } catch (ignore2) { /* noop */ }
  throw new AppError('WORKER_STATE_UNSERIALIZABLE', '작업자 상태 ' + String(propName) + ' 를 직렬화할 수 없습니다. LAB_WORKER_STOP=TRUE 로 전환했습니다.', { state_prop: String(propName) });
}

function serializeWorkerState_(propName, obj) {
  let serialized;
  try {
    serialized = JSON.stringify(obj || {});
  } catch (e) {
    // v1.4.2-fix (PKL2-RP-049 P3-02): 직렬화 불가 상태도 다른 상태 오류와 같이 STOP 으로 fail-closed 한다.
    return workerStateUnserializable_(propName, e);
  }
  if (serialized === undefined || serialized === null) serialized = '{}';
  const bytes = utf8ByteLength_(serialized);
  if (bytes > CONFIG.WORKER.MAX_STATE_PROP_BYTES) {
    try { PropertiesService.getScriptProperties().setProperty(CONFIG.PROPS.WORKER_STOP, 'TRUE'); } catch (ignore) { /* noop */ }
    try {
      Logger.log('WORKER_STATE_TOO_LARGE prop=' + String(propName) + ' bytes=' + bytes + ' limit=' + CONFIG.WORKER.MAX_STATE_PROP_BYTES);
    } catch (ignore2) { /* noop */ }
    throw new AppError('WORKER_STATE_TOO_LARGE', '작업자 상태 ' + String(propName) + ' 가 한도(' + CONFIG.WORKER.MAX_STATE_PROP_BYTES + '바이트)를 넘어 저장하지 않았습니다(' + bytes + '바이트). LAB_WORKER_STOP=TRUE 로 전환했습니다.', { state_prop: String(propName), bytes: bytes, limit: CONFIG.WORKER.MAX_STATE_PROP_BYTES });
  }
  return serialized;
}

// v1.4.2-fix (PKL3-RP-073 F-01): DONE/HANDOFFS/CHECKPOINTS 처럼 개별 엔트리 원장 맵은 8KB 가드 전에
// 오래된 엔트리부터 정리한다. 엔트리 수 상한(MAX_DONE_ENTRIES 등)과 UTF-8 바이트 예산(MAX_STATE_PROP_TRIM_BYTES)을
// 함께 적용한다. 마지막 1건은 지우지 않으므로, 단일 엔트리 자체가 한도를 넘으면 기존처럼
// WORKER_STATE_TOO_LARGE 로 fail-closed 된다. LEASES/ATTEMPTS 처럼 트림 불가한 맵은 건드리지 않는다.
function workerLedgerTrimMeta_(propName) {
  const name = String(propName);
  if (name === CONFIG.WORKER.DONE_PROP) return { maxEntries: CONFIG.WORKER.MAX_DONE_ENTRIES, bySeq: false };
  if (name === CONFIG.WORKER.HANDOFFS_PROP) return { maxEntries: CONFIG.WORKER.MAX_HANDOFFS, bySeq: false };
  if (name === CONFIG.WORKER.CHECKPOINTS_PROP) return { maxEntries: CONFIG.WORKER.MAX_CHECKPOINTS, bySeq: true };
  return null;
}

function trimWorkerLedgerMap_(propName, obj) {
  const meta = workerLedgerTrimMeta_(propName);
  if (!meta || !obj || typeof obj !== 'object' || Array.isArray(obj)) return obj;
  let bytes;
  try {
    bytes = utf8ByteLength_(JSON.stringify(obj));
  } catch (e) {
    // v1.4.2-fix2 (PKL3-RP-074 F-07): 원장 맵의 순환 참조 등 직렬화 불가는 여기서 TypeError 를 밖으로
    // 던지지 않고 serializeWorkerState_ 와 같은 fail-closed(WORKER_STATE_UNSERIALIZABLE + STOP=TRUE) 로 처리한다.
    return workerStateUnserializable_(propName, e);
  }
  let removed = 0;
  let keys = Object.keys(obj);
  // v1.4.2-fix2 (PKL2-RP-050 E-30 / PKL3-RP-074 X-14): CHECKPOINTS(bySeq)는 Object.keys 순서
  // (정수형 task_id 가 숫자 오름차순으로 앞에 옴)가 아니라 seq 오름차순으로 먼저 정렬해,
  // 엔트리 수 상한 트림과 바이트 예산 트림 모두 오래된 seq 부터 지운다.
  if (meta.bySeq && keys.length > 1) {
    keys = keys.slice().sort(function (a, b) {
      const sa = Number((obj[a] && obj[a].seq) || 0);
      const sb = Number((obj[b] && obj[b].seq) || 0);
      return sa - sb;
    });
  }
  const budget = CONFIG.WORKER.MAX_STATE_PROP_TRIM_BYTES;
  while ((keys.length > meta.maxEntries || bytes > budget) && keys.length > 1) {
    delete obj[keys.shift()];
    removed++;
    bytes = utf8ByteLength_(JSON.stringify(obj));
  }
  if (removed > 0) {
    try {
      Logger.log('WORKER_STATE_TRIMMED prop=' + String(propName) + ' removed=' + removed + ' bytes=' + bytes + ' budget=' + budget);
    } catch (ignore) { /* noop */ }
  }
  return obj;
}

// v1.4.2-fix (PKL3-RP-073 F-02): 클라이언트가 보낸 checkpoint·원장 엔트리의 크기를 입력 단계에서
// UTF-8 바이트로 검사한다 — 저장 단계에서 WORKER_STATE_TOO_LARGE + LAB_WORKER_STOP=TRUE 로 번지는 것을 막는다.
function serializedUtf8Bytes_(value) {
  let text;
  try { text = JSON.stringify(value); } catch (e) { text = undefined; }
  if (text === undefined || text === null) return -1;
  return utf8ByteLength_(text);
}

function assertCheckpointSize_(checkpoint, fieldName) {
  const bytes = serializedUtf8Bytes_(checkpoint);
  if (bytes < 0 || bytes > CONFIG.WORKER.MAX_CHECKPOINT_BYTES) {
    throw new AppError('FIELD_TOO_LONG', fieldName + ' 가 너무 큽니다(최대 ' + CONFIG.WORKER.MAX_CHECKPOINT_BYTES + '바이트, UTF-8 기준).', { field: fieldName, bytes: bytes, limit: CONFIG.WORKER.MAX_CHECKPOINT_BYTES });
  }
  return bytes;
}

function assertLedgerEntrySize_(entry, fieldName) {
  const bytes = serializedUtf8Bytes_(entry);
  if (bytes < 0 || bytes > CONFIG.WORKER.MAX_LEDGER_ENTRY_BYTES) {
    throw new AppError('FIELD_TOO_LONG', fieldName + ' 항목이 너무 큽니다(최대 ' + CONFIG.WORKER.MAX_LEDGER_ENTRY_BYTES + '바이트, UTF-8 기준).', { field: fieldName, bytes: bytes, limit: CONFIG.WORKER.MAX_LEDGER_ENTRY_BYTES });
  }
  return bytes;
}

// v1.4.2 (b): 여러 상태 맵을 전부 성공/전부 거부로 원자적으로 저장한다.
// 1) 모든 맵을 직렬화하고 크기(8KB)를 먼저 검사 — 하나라도 넘거나 직렬화 불가면 아무 속성도 쓰지 않는다.
// 2) 순차 저장 후 읽기 검증. 중간 실패·되읽기 불일치 시 이미 쓴 값을 이전 값으로 되돌리기(롤백)하고 실패로 처리.
// 3) 크기 초과·저장 실패 시 LAB_WORKER_STOP=TRUE 로 fail-closed.
function saveWorkerPropMaps_(updates) {
  const list = Array.isArray(updates) ? updates : Object.keys(updates || {}).map(function (k) { return { name: k, obj: updates[k] }; });
  const props = PropertiesService.getScriptProperties();
  const prepared = [];
  const prev = {};
  for (let i = 0; i < list.length; i++) {
    const name = String(list[i].name);
    // v1.4.2-fix (PKL3-RP-073 F-01): 원장 맵(DONE/HANDOFFS/CHECKPOINTS)은 직렬화 전에 예산 안으로 정리한다.
    const value = serializeWorkerState_(name, trimWorkerLedgerMap_(name, list[i].obj));
    prepared.push({ name: name, value: value });
    prev[name] = props.getProperty(name);
  }
  const written = [];
  try {
    for (let w = 0; w < prepared.length; w++) {
      props.setProperty(prepared[w].name, prepared[w].value);
      written.push(prepared[w].name);
    }
    for (let r = 0; r < prepared.length; r++) {
      if (props.getProperty(prepared[r].name) !== prepared[r].value) {
        throw new Error('readback_mismatch:' + prepared[r].name);
      }
    }
  } catch (e) {
    for (let k = written.length - 1; k >= 0; k--) {
      try {
        if (prev[written[k]] === null || prev[written[k]] === undefined) props.deleteProperty(written[k]);
        else props.setProperty(written[k], prev[written[k]]);
      } catch (ignoreRollback) { /* best-effort rollback */ }
    }
    try { props.setProperty(CONFIG.PROPS.WORKER_STOP, 'TRUE'); } catch (ignoreStop) { /* noop */ }
    try {
      Logger.log('WORKER_STATE_SAVE_FAILED rollback=' + written.length + ' reason=' + String((e && e.message) || e || '').slice(0, 120));
    } catch (ignoreLog) { /* noop */ }
    throw new AppError('WORKER_STATE_SAVE_FAILED', '작업자 상태 저장에 실패해 변경을 모두 되돌렸습니다. LAB_WORKER_STOP=TRUE 로 전환했습니다. 잠시 후 다시 시도하세요.', { retryable: true });
  }
  return true;
}

function saveWorkerPropMap_(propName, obj) {
  return saveWorkerPropMaps_([{ name: propName, obj: obj }]);
}

function workerNextFence_() {
  const props = PropertiesService.getScriptProperties();
  const current = Number(props.getProperty(CONFIG.WORKER.FENCE_PROP) || '0') || 0;
  const next = current + 1;
  props.setProperty(CONFIG.WORKER.FENCE_PROP, String(next));
  return next;
}

function workerStopActive_() {
  // v1.4.1 (GPT-DEV-038 / P1, fail-closed): LAB_WORKER_STOP 이 명시적으로 "FALSE" 일 때만 가동한다.
  // 미설정/빈 값/오타("true", "1", "YES", undefined 등)는 모두 STOP=true 로 간주한다.
  return upper_(PropertiesService.getScriptProperties().getProperty(CONFIG.PROPS.WORKER_STOP)) !== 'FALSE';
}

function requireWorkerId_(raw) {
  const id = low_(raw);
  if (!id) throw new AppError('WORKER_ID_REQUIRED', 'worker_id 가 필요합니다.', {});
  if (!/^[a-z0-9][a-z0-9._-]{1,31}$/.test(id)) {
    throw new AppError('INVALID_WORKER_ID', 'worker_id 형식이 올바르지 않습니다(소문자/숫자/._- 2~32자). 받은 값: "' + id + '"', {});
  }
  return id;
}

function workerLimit_(raw) {
  if (raw === undefined || raw === null || raw === '') return 1;
  const n = Number(raw);
  if (!isFinite(n) || Math.floor(n) !== n || n < 1) {
    throw new AppError('INVALID_LIMIT', 'limit 은 1 이상의 정수여야 합니다.', {});
  }
  return Math.min(n, CONFIG.WORKER.MAX_POLL_LIMIT);
}

/* ---- 인증: SHA-256 해시 + 만료 + 최소권한 scope --------------------------- */

function workerTokenList_() {
  const raw = PropertiesService.getScriptProperties().getProperty(CONFIG.PROPS.WORKER_TOKENS);
  if (!raw) {
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_WORKER_TOKENS 스크립트 속성이 없습니다. scripts/issue_worker_token.py --print-gas-json 결과(해시만)를 붙여넣으세요.', {});
  }
  let data;
  try {
    data = JSON.parse(raw);
  } catch (e) {
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_WORKER_TOKENS 가 올바른 JSON 이 아닙니다.', {});
  }
  const list = Array.isArray(data) ? data : (data && Array.isArray(data.tokens) ? data.tokens : null);
  if (!list || !list.length) {
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_WORKER_TOKENS 에 토큰이 없습니다.', {});
  }
  for (let i = 0; i < list.length; i++) {
    const entry = list[i] || {};
    if (entry.token || entry.raw || entry.secret || entry.plaintext) {
      throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_WORKER_TOKENS 에 원문 토큰 필드가 있습니다 — SHA-256 해시만 저장하세요.', {});
    }
  }
  return list;
}

function authenticateWorker_(params, requiredScope) {
  // v1.4.2 (d): 인증 실패가 짧은 시간에 많으면 토큰 비교 전에 일시 거부한다 (Cache 장애 시 fail-closed)
  authGuardCheck_('worker');
  // v1.3: POST JSON 본문의 worker_token 필드로만 받는다 (쿼리·헤더 토큰 없음).
  const presented = str_(params && params.worker_token);
  if (!presented) {
    authAudit_('failure', 'worker_token', 'WORKER_TOKEN_REQUIRED');
    throw new AppError('WORKER_TOKEN_REQUIRED', 'worker_token 이 없습니다. POST JSON 본문의 worker_token 필드에 작업자 토큰을 넣어 주세요.', {});
  }
  if (presented.length < CONFIG.WORKER.TOKEN_MIN_LENGTH) {
    authGuardRecordFailure_('worker');
    authAudit_('failure', 'worker_token', 'WORKER_TOKEN_INVALID');
    throw new AppError('WORKER_TOKEN_INVALID', '작업자 토큰 형식이 올바르지 않습니다.', {});
  }
  const digest = sha256Hex_(presented);
  const list = workerTokenList_();
  let match = null;
  for (let i = 0; i < list.length; i++) {
    const entry = list[i] || {};
    const stored = low_(entry.sha256);
    if (stored && /^[0-9a-f]{64}$/.test(stored) && secureEquals_(digest, stored)) {
      match = entry;
      break;
    }
  }
  if (!match) {
    authGuardRecordFailure_('worker');
    authAudit_('failure', 'worker_token', 'WORKER_TOKEN_INVALID');
    throw new AppError('WORKER_TOKEN_INVALID', '등록되지 않은 작업자 토큰입니다.', {});
  }
  if (match.revoked === true) {
    authAudit_('failure', 'worker_token', 'WORKER_TOKEN_REVOKED');
    throw new AppError('WORKER_TOKEN_REVOKED', '폐기된 작업자 토큰입니다.', {});
  }
  const expiresMs = workerExpiryMs_(match.expires_at);
  if (!expiresMs) {
    authAudit_('failure', 'worker_token', 'SERVER_NOT_CONFIGURED');
    throw new AppError('SERVER_NOT_CONFIGURED', '토큰 항목에 expires_at 이 없습니다 — 단기 토큰은 만료 시각이 필수입니다.', {});
  }
  if (Date.now() >= expiresMs) {
    authAudit_('failure', 'worker_token', 'WORKER_TOKEN_EXPIRED');
    throw new AppError('WORKER_TOKEN_EXPIRED', '작업자 토큰이 만료되었습니다 — 새 토큰을 발급하세요.', {});
  }
  const scopes = Array.isArray(match.scopes) ? match.scopes : (match.scopes ? [match.scopes] : []);
  if (scopes.map(function (s) { return str_(s); }).indexOf(requiredScope) < 0) {
    authAudit_('failure', 'worker_token', 'WORKER_SCOPE_DENIED');
    throw new AppError('WORKER_SCOPE_DENIED', '이 토큰에는 ' + requiredScope + ' 권한이 없습니다.', { required_scope: requiredScope });
  }
  const tokenWorker = low_(match.worker_id);
  const tokenAgent = low_(match.agent_id);
  // v1.4.0: worker_id·agent_id 필수 바인딩 — 하나라도 없으면 토큰 자체를 거부(fail-closed)
  if (!tokenWorker || !tokenAgent) {
    authAudit_('failure', 'worker_token', 'TOKEN_BINDING_MISSING');
    throw new AppError('TOKEN_BINDING_MISSING', '작업자 토큰에 worker_id/agent_id 바인딩이 없습니다 — scripts/issue_worker_token.py --worker-id <id> --agent-id <id> 로 새 토큰을 발행해 LAB_WORKER_TOKENS 를 교체하세요.', {});
  }
  if (!/^[a-z0-9][a-z0-9._-]{1,31}$/.test(tokenWorker) || !/^[a-z0-9][a-z0-9._-]{0,31}$/.test(tokenAgent)) {
    authAudit_('failure', 'worker_token', 'SERVER_NOT_CONFIGURED');
    throw new AppError('SERVER_NOT_CONFIGURED', 'LAB_WORKER_TOKENS 의 worker_id/agent_id 바인딩 형식이 올바르지 않습니다.', {});
  }
  const requested = low_(params && params.worker_id);
  if (requested && tokenWorker !== requested) {
    authAudit_('failure', 'worker_token', 'WORKER_ID_MISMATCH');
    throw new AppError('WORKER_ID_MISMATCH', '토큰이 다른 worker_id 에 묶여 있습니다.', {});
  }
  const requestedAgent = low_(params && params.agent_id);
  if (requestedAgent && tokenAgent !== requestedAgent) {
    authAudit_('failure', 'worker_token', 'WORKER_AGENT_MISMATCH');
    throw new AppError('WORKER_AGENT_MISMATCH', '토큰이 다른 agent_id 에 묶여 있습니다.', {});
  }
  authAudit_('success', 'worker_token', 'OK');
  return {
    token_id: str_(match.token_id),
    worker_id: tokenWorker,
    agent_id: tokenAgent,
    scopes: scopes.map(function (s) { return str_(s); }),
    expires_at: kstFromMs_(expiresMs)
  };
}

/* ---- lease 공통 ------------------------------------------------------------ */

function workerRequireLeaseId_(params) {
  const leaseId = str_(params && params.lease_id);
  if (!leaseId) {
    throw new AppError('LEASE_REQUIRED', 'lease_id 가 필요합니다 — poll(tasks/lease)이 발급한 lease_id 를 그대로 보내세요.', {});
  }
  return leaseId;
}

// v1.4.0: lease_id 로만 lease 를 찾는다 (task_id 만으로 찾는 우회 없음). 없으면 null.
// v1.4.1 (P0 #4): lease_id 는 존재하지만 다른 task_id 와 짝지어졌으면 LEASE_TASK_MISMATCH 로 거부한다.
function workerFindLease_(leases, leaseId, taskId) {
  const wanted = str_(leaseId);
  if (!wanted) {
    throw new AppError('LEASE_REQUIRED', 'lease_id 가 필요합니다 — poll(tasks/lease)이 발급한 lease_id 를 그대로 보내세요.', {});
  }
  const tid = str_(taskId);
  const keys = Object.keys(leases);
  for (let i = 0; i < keys.length; i++) {
    const lease = leases[keys[i]] || {};
    if (str_(lease.lease_id) !== wanted) continue;
    if (tid && keys[i] !== tid) {
      throw new AppError('LEASE_TASK_MISMATCH', 'lease_id 가 요청 task_id 와 다른 작업의 lease 입니다.', { lease_task_id: keys[i] });
    }
    return { task_id: keys[i], lease: lease };
  }
  return null;
}

// v1.4.0: fencing_token 필수 — 누락·불일치·오래된 값 모두 WORKER_FENCING_MISMATCH
function workerCheckFencing_(lease, fencingToken) {
  const raw = str_(fencingToken);
  if (!raw) {
    throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 필요합니다 — poll(tasks/lease)이 발급한 값을 그대로 보내세요.', {});
  }
  const n = Number(raw);
  if (!isFinite(n) || Math.floor(n) !== n) throw new AppError('INVALID_FIELD', 'fencing_token 은 정수여야 합니다.', {});
  if (n !== Number(lease.fencing_token || 0)) {
    throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 현재 lease 와 다릅니다 (다른 작업자가 인수했을 수 있음).', {});
  }
  return n;
}

// 완료 원장(LAB_WORKER_DONE)에서 같은 lease_id(우선) 또는 같은 task_id 항목을 찾는다.
function workerFindDone_(done, taskId, leaseId) {
  const keys = Object.keys(done);
  for (let i = 0; i < keys.length; i++) {
    const rec = done[keys[i]] || {};
    if (str_(rec.task_id) === taskId && str_(rec.lease_id) === leaseId) return { key: keys[i], record: rec };
  }
  for (let i = 0; i < keys.length; i++) {
    const rec = done[keys[i]] || {};
    if (str_(rec.task_id) === taskId) return { key: keys[i], record: rec };
  }
  return null;
}

function workerTaskLookup_(taskId) {
  const ss = openSpreadsheet_();
  const sheet = getSheetByKey_(ss, 'TASK');
  const values = readSheetSnapshot_(sheet);
  const headers = values.length ? values[0].map(function (h) { return String(h).trim(); }) : [];
  const cId = headers.indexOf('id');
  if (cId < 0) throw new AppError('SHEET_NOT_READY', 'TASK 시트에 id 헤더가 없습니다.', {});
  for (let i = 1; i < values.length; i++) {
    if (str_(values[i][cId]) === str_(taskId)) {
      return { sheet: sheet, headers: headers, values: values, rowIndex: i + 1 };
    }
  }
  return null;
}

function workerRowGet_(lookup, name) {
  const index = lookup.headers.indexOf(name);
  if (index < 0) return '';
  const row = lookup.values[lookup.rowIndex - 1] || [];
  return row[index];
}

function workerDedupKey_(taskId, taskType, instruction) {
  return 'task-' + sha256Hex_([str_(taskId), low_(taskType), str_(instruction)].join('|')).slice(0, 16);
}

function parseWorkerPayload_(raw) {
  const text = str_(raw);
  if (!text) return {};
  if (text.charAt(0) === '{') {
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed;
    } catch (e) { /* 아래 fallback */ }
  }
  return { instruction: text };
}

function workerTaskView_(lookup, lease) {
  const taskId = str_(workerRowGet_(lookup, 'id'));
  const taskType = low_(workerRowGet_(lookup, 'task_type'));
  const instruction = workerRowGet_(lookup, 'instruction');
  return {
    task_id: taskId,
    task_type: taskType,
    payload: parseWorkerPayload_(instruction),
    dedup_key: str_(lease.dedup_key) || workerDedupKey_(taskId, taskType, instruction),
    attempt: Number(lease.attempt || 1),
    lease_id: str_(lease.lease_id),
    fencing_token: Number(lease.fencing_token || 0),
    lease_expires_at: kstFromMs_(Number(lease.expires_at_ms || 0))
  };
}

/* ---- poll / lease --------------------------------------------------------- */

function workerPoll_(params, auth, includeLeases) {
  const workerId = auth.worker_id;
  // v1.4.0: agent_id 는 항상 토큰 바인딩 값만 쓴다 (요청값으로 덮어쓸 수 없고, 불일치는 authenticateWorker_ 가 거부)
  const agentId = auth.agent_id;
  if (!agentId) {
    throw new AppError('TOKEN_BINDING_MISSING', '작업자 토큰에 agent_id 바인딩이 없습니다.', {});
  }
  if (workerStopActive_()) {
    return { ok: true, stop: true, tasks: [], leases: [], server_time: nowKst_() };
  }
  const limit = workerLimit_(params.limit);
  const tasks = mutate_(function () { return workerLeaseTasks_(workerId, agentId, limit); });
  const result = { ok: true, stop: false, tasks: tasks, server_time: nowKst_(), lease_seconds: CONFIG.WORKER.LEASE_TTL_SECONDS };
  result.leases = tasks;
  return result;
}

function workerLeaseTasks_(workerId, agentId, limit) {
  const ss = openSpreadsheet_();
  const sheet = getSheetByKey_(ss, 'TASK');
  const values = readSheetSnapshot_(sheet);
  if (!values.length) return [];
  const headers = values[0].map(function (h) { return String(h).trim(); });
  const cId = headers.indexOf('id');
  const cStatus = headers.indexOf('status');
  const cTo = headers.indexOf('to_ai');
  const cType = headers.indexOf('task_type');
  const cOut = headers.indexOf('output_ref');
  const cTarget = headers.indexOf('target_worker_id');
  if (cId < 0 || cStatus < 0 || cTo < 0 || cType < 0) {
    throw new AppError('SHEET_NOT_READY', 'TASK 시트 헤더(id/status/to_ai/task_type)를 확인하세요.', {});
  }
  const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
  const attempts = workerPropMap_(CONFIG.WORKER.ATTEMPTS_PROP);
  const now = Date.now();

  // 만료 lease 회수: 조용히 끊긴 시도도 1회로 센다 (무한 재시도 금지)
  // v1.4.2-fix (PKL3-RP-073 F-03): 프로토타입 없는 맵 — task_id "constructor"/"__proto__"/"toString" 이
  // Object.prototype 값으로 조회되어 getRange(객체) → INTERNAL_ERROR 가 되는 것을 막는다.
  const rowById = Object.create(null);
  for (let r = 1; r < values.length; r++) {
    const id = str_(values[r][cId]);
    if (id) rowById[id] = r + 1;
  }
  let reaped = false;
  Object.keys(leases).forEach(function (taskId) {
    const lease = leases[taskId] || {};
    if (Number(lease.expires_at_ms || 0) > now) return;
    reaped = true;
    const nextAttempt = (Number(attempts[taskId] || 0) || Number(lease.attempt || 1)) + 1;
    attempts[taskId] = nextAttempt;
    delete leases[taskId];
    const rowIndex = rowById[taskId];
    if (!rowIndex) return;
    if (nextAttempt > CONFIG.WORKER.MAX_ATTEMPTS) {
      sheet.getRange(rowIndex, cStatus + 1).setValue('BLOCKED');
      if (cOut >= 0) sheet.getRange(rowIndex, cOut + 1).setValue(escapeCell_('WORKER lease 만료 ' + nextAttempt + '회 — 재시도 한도 초과, 사용자 확인 필요'));
      values[rowIndex - 1][cStatus] = 'BLOCKED';
    } else {
      sheet.getRange(rowIndex, cStatus + 1).setValue('OPEN');
      values[rowIndex - 1][cStatus] = 'OPEN';
    }
  });

  const picked = [];
  for (let i = 1; i < values.length && picked.length < limit; i++) {
    const row = values[i];
    if (isBlankRow_(row)) continue;
    const taskId = str_(row[cId]);
    if (!taskId) continue;
    if (upper_(row[cStatus]) !== 'OPEN') continue;
    if (low_(row[cTo]) !== agentId) continue;
    // v1.4.0: 대상 PC 제한 — target_worker_id 가 있으면 그 worker_id 만 lease 가능 (빈 값은 기존 호환)
    if (cTarget >= 0) {
      const targetWorker = low_(row[cTarget]);
      if (targetWorker && targetWorker !== workerId) continue;
    }
    const taskType = low_(row[cType]);
    if (CONFIG.WORKER.ALLOWED_TASKS.indexOf(taskType) < 0) continue;
    const existing = leases[taskId];
    if (existing && Number(existing.expires_at_ms || 0) > now && low_(existing.worker_id) !== workerId) continue;
    let attempt = Number(attempts[taskId] || 1);
    if (!isFinite(attempt) || attempt < 1) attempt = 1;
    if (attempt > CONFIG.WORKER.MAX_ATTEMPTS) continue;
    const instruction = row[headers.indexOf('instruction') >= 0 ? headers.indexOf('instruction') : 0];
    const lease = {
      lease_id: 'wl_' + Utilities.getUuid().replace(/-/g, '').slice(0, 20),
      worker_id: workerId,
      agent_id: agentId,
      fencing_token: workerNextFence_(),
      acquired_at_ms: now,
      expires_at_ms: now + CONFIG.WORKER.LEASE_TTL_SECONDS * 1000,
      attempt: attempt,
      dedup_key: workerDedupKey_(taskId, taskType, instruction),
      seq: 0
    };
    leases[taskId] = lease;
    sheet.getRange(i + 1, cStatus + 1).setValue('IN_PROGRESS');
    values[i][cStatus] = 'IN_PROGRESS';
    picked.push({
      task_id: taskId,
      task_type: taskType,
      payload: parseWorkerPayload_(instruction),
      dedup_key: lease.dedup_key,
      attempt: attempt,
      lease_id: lease.lease_id,
      fencing_token: lease.fencing_token,
      lease_expires_at: kstFromMs_(lease.expires_at_ms)
    });
  }

  if (picked.length || reaped) {
    // v1.4.2 (b): 회수한 만료 lease 삭제와 attempts 증가를 함께 원자적으로 저장한다
    // (picked 가 비어도 만료 lease 삭제를 빠뜨리면 다음 poll 에서 같은 lease 를 다시 회수해 attempts 가 계속 늘어난다).
    saveWorkerPropMaps_([
      { name: CONFIG.WORKER.LEASES_PROP, obj: leases },
      { name: CONFIG.WORKER.ATTEMPTS_PROP, obj: attempts }
    ]);
  } else if (Object.keys(attempts).length) {
    saveWorkerPropMap_(CONFIG.WORKER.ATTEMPTS_PROP, attempts);
  }
  return picked;
}

/* ---- heartbeat / checkpoint ------------------------------------------------ */

function workerHeartbeat_(params, auth) {
  const workerId = auth.worker_id;
  const leaseId = workerRequireLeaseId_(params);
  const taskId = str_(params.task_id);
  return mutate_(function () {
    const now = Date.now();
    const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
    const found = workerFindLease_(leases, leaseId, taskId);
    if (!found) throw new AppError('WORKER_LEASE_NOT_FOUND', 'lease 를 찾을 수 없습니다 (만료되었거나 이미 종료됨).', {});
    const lease = found.lease;
    if (low_(lease.worker_id) !== workerId) throw new AppError('WORKER_LEASE_NOT_HELD', '이 lease 는 다른 작업자가 보유하고 있습니다.', {});
    if (Number(lease.expires_at_ms || 0) <= now) throw new AppError('WORKER_LEASE_EXPIRED', 'lease 가 만료되었습니다 — 다시 poll 하세요.', {});
    workerCheckFencing_(lease, params.fencing_token);
    lease.expires_at_ms = now + CONFIG.WORKER.LEASE_TTL_SECONDS * 1000;
    saveWorkerPropMap_(CONFIG.WORKER.LEASES_PROP, leases);
    return {
      ok: true,
      stop: workerStopActive_(),
      lease_id: lease.lease_id,
      fencing_token: lease.fencing_token,
      lease_expires_at: kstFromMs_(lease.expires_at_ms),
      server_time: nowKst_()
    };
  });
}

function workerCheckpoint_(params, auth) {
  const workerId = auth.worker_id;
  const leaseId = workerRequireLeaseId_(params);
  const taskId = str_(params.task_id);
  const checkpoint = (params.checkpoint && typeof params.checkpoint === 'object' && !Array.isArray(params.checkpoint)) ? params.checkpoint : {};
  // v1.4.2-fix (PKL3-RP-073 F-02): 문자 수 대신 UTF-8 바이트 상한으로 입력 단계에서 거부한다.
  assertCheckpointSize_(checkpoint, 'checkpoint');
  return mutate_(function () {
    const now = Date.now();
    const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
    const checkpoints = workerPropMap_(CONFIG.WORKER.CHECKPOINTS_PROP);
    const found = workerFindLease_(leases, leaseId, taskId);
    if (!found) throw new AppError('WORKER_LEASE_NOT_FOUND', 'lease 를 찾을 수 없습니다.', {});
    const lease = found.lease;
    if (low_(lease.worker_id) !== workerId) throw new AppError('WORKER_LEASE_NOT_HELD', '이 lease 는 다른 작업자가 보유하고 있습니다.', {});
    if (Number(lease.expires_at_ms || 0) <= now) throw new AppError('WORKER_LEASE_EXPIRED', 'lease 가 만료되었습니다 — 다시 poll 하세요.', {});
    workerCheckFencing_(lease, params.fencing_token);
    const props = PropertiesService.getScriptProperties();
    const seq = (Number(props.getProperty(CONFIG.WORKER.CKPT_SEQ_PROP) || '0') || 0) + 1;
    const record = { seq: seq, at: nowKst_(), worker_id: workerId, fencing_token: Number(lease.fencing_token || 0), data: checkpoint };
    // v1.4.2-fix (PKL3-RP-073 F-02): 저장 전에 단일 엔트리 크기를 검사해 FIELD_TOO_LONG 으로 사전 거부한다.
    assertLedgerEntrySize_(record, 'checkpoint');
    props.setProperty(CONFIG.WORKER.CKPT_SEQ_PROP, String(seq));
    // v1.4.2-fix (F-01): 최신 체크포인트가 항상 뒤(최근)로 오도록 기존 키를 지우고 다시 넣는다.
    delete checkpoints[found.task_id];
    checkpoints[found.task_id] = record;
    // v1.4.2-fix2 (PKL2-RP-050 E-30 / PKL3-RP-074 X-14): 엔트리 수 상한 트림도 seq 오름차순으로
    // 오래된 것부터 지운다(정수형 task_id 가 Object.keys 앞에 와도 새 체크포인트가 먼저 지워지지 않는다).
    trimWorkerLedgerMap_(CONFIG.WORKER.CHECKPOINTS_PROP, checkpoints);
    lease.expires_at_ms = now + CONFIG.WORKER.LEASE_TTL_SECONDS * 1000;
    saveWorkerPropMaps_([
      { name: CONFIG.WORKER.CHECKPOINTS_PROP, obj: checkpoints },
      { name: CONFIG.WORKER.LEASES_PROP, obj: leases }
    ]);
    return { ok: true, checkpoint_seq: seq, lease_id: lease.lease_id, fencing_token: lease.fencing_token, lease_expires_at: kstFromMs_(lease.expires_at_ms) };
  });
}

/* ---- results / handoff ----------------------------------------------------- */

function workerSummary_(result) {
  let text;
  try { text = JSON.stringify(result || {}); } catch (e) { text = '{}'; }
  if (!text) text = '{}';
  return text.length > 300 ? text.slice(0, 300) + '…' : text;
}

function workerComplete_(params, auth) {
  const workerId = auth.worker_id;
  const taskId = requireString_(params.task_id, 'task_id');
  // v1.4.0: lease_id·fencing_token 필수 (완료 후 재전송도 예외 없음)
  const leaseId = str_(params.lease_id);
  if (!leaseId) throw new AppError('LEASE_REQUIRED', 'lease_id 가 필요합니다 — poll(tasks/lease)이 발급한 lease_id 를 그대로 보내세요.', {});
  const fencingRaw = str_(params.fencing_token);
  if (!fencingRaw) throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 필요합니다 — poll(tasks/lease)이 발급한 값을 그대로 보내세요.', {});
  const fencingIn = Number(fencingRaw);
  if (!isFinite(fencingIn) || Math.floor(fencingIn) !== fencingIn) throw new AppError('INVALID_FIELD', 'fencing_token 은 정수여야 합니다.', {});
  // v1.4.1 (GPT-DEV-038 / P0 #4): status 필수 — 기본 "OK" 허용 금지, 허용 목록 외 값 거부
  const statusRaw = upper_(params.status);
  if (!statusRaw) {
    throw new AppError('STATUS_REQUIRED', 'results(complete)에는 status 필드가 필수입니다(예: OK, ERROR, REJECTED, DENIED, STOPPED, WAITING_BUDGET).', {});
  }
  if (CONFIG.WORKER.RESULT_STATUSES.indexOf(statusRaw) < 0) {
    throw new AppError('INVALID_STATUS', '알 수 없는 result status: "' + statusRaw + '". 허용 값: ' + CONFIG.WORKER.RESULT_STATUSES.join(', '), {});
  }
  const phase = upper_(params.phase);
  const hasDelta = params.delta !== undefined && params.delta !== null;
  let deltaObj = null;
  if (hasDelta) {
    if (typeof params.delta !== 'object' || Array.isArray(params.delta)) throw new AppError('INVALID_FIELD', 'delta 는 JSON 객체여야 합니다.', {});
    deltaObj = params.delta;
  }
  const baseResult = (params.result && typeof params.result === 'object' && !Array.isArray(params.result)) ? params.result : {};
  const result = deltaObj ? Object.assign({}, baseResult, deltaObj) : baseResult;
  const errorText = str_(params.error).slice(0, 1000);
  let attemptIn = null;
  if (params.attempt !== undefined && params.attempt !== null && str_(params.attempt) !== '') {
    const n = Number(params.attempt);
    if (!isFinite(n) || Math.floor(n) !== n || n < 1) throw new AppError('INVALID_FIELD', 'attempt 는 1 이상의 정수여야 합니다.', {});
    attemptIn = n;
  }

  return mutate_(function () {
    const now = Date.now();
    const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
    const attempts = workerPropMap_(CONFIG.WORKER.ATTEMPTS_PROP);
    const done = workerPropMap_(CONFIG.WORKER.DONE_PROP);
    const found = workerFindLease_(leases, leaseId, taskId);
    if (!found) {
      // v1.4.0: 완료 후 재전송 멱등 — 같은 task·lease·fencing·worker 일 때만 기존 완료를 돌려준다.
      // v1.4.1 (P0 #4): DUPLICATE 는 동일 task_id 의 terminal 완료 상태일 때만 반환한다.
      const hit = workerFindDone_(done, taskId, leaseId);
      if (hit) {
        const rec = hit.record;
        if (str_(rec.task_id) !== str_(taskId)) throw new AppError('DEDUP_KEY_MISMATCH', '완료 원장의 task_id 가 다릅니다.', {});
        if (CONFIG.WORKER.SUCCESS_STATUSES.indexOf(upper_(rec.status)) < 0) {
          throw new AppError('DUPLICATE_NOT_TERMINAL', '완료 원장에 terminal 성공 상태가 아닌 기록이 있어 DUPLICATE 로 응답할 수 없습니다.', {});
        }
        const doneParamDedup = str_(params.dedup_key);
        if (doneParamDedup && str_(rec.dedup_key) && doneParamDedup !== str_(rec.dedup_key)) {
          throw new AppError('DEDUP_KEY_MISMATCH', 'dedup_key 가 서버가 도출한 완료 dedup_key 와 다릅니다.', {});
        }
        if (rec.worker_id && low_(rec.worker_id) !== workerId) throw new AppError('WORKER_LEASE_NOT_HELD', '이 작업은 다른 작업자가 완료했습니다.', {});
        if (rec.lease_id && str_(rec.lease_id) !== leaseId) throw new AppError('WORKER_FENCING_MISMATCH', 'lease_id 가 완료된 lease 와 다릅니다.', {});
        if (rec.fencing_token !== undefined && rec.fencing_token !== null && Number(rec.fencing_token) !== fencingIn) {
          throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 완료된 lease 와 다릅니다 (오래된 값).', {});
        }
        return { ok: true, status: 'DUPLICATE', duplicate: true, task_id: taskId, dedup_key: hit.key, lease_id: rec.lease_id || leaseId, fencing_token: fencingIn };
      }
      throw new AppError('WORKER_LEASE_NOT_FOUND', '이 작업에 대한 유효한 lease 가 없습니다 — 다시 poll 하세요.', {});
    }
    const lease = found.lease;
    const tid = found.task_id;
    if (low_(lease.worker_id) !== workerId) throw new AppError('WORKER_LEASE_NOT_HELD', '이 lease 는 다른 작업자가 보유하고 있습니다.', {});
    const fencing = workerCheckFencing_(lease, fencingRaw);
    const leaseAttempt = Number(lease.attempt || 1);
    const attempt = attemptIn === null ? leaseAttempt : attemptIn;
    if (attempt !== leaseAttempt) {
      throw new AppError('WORKER_ATTEMPT_MISMATCH', 'attempt 가 lease 의 attempt 와 다릅니다 (lease=' + leaseAttempt + ', 결과=' + attempt + ').', {});
    }
    const paramDedup = str_(params.dedup_key);
    const leaseDedup = str_(lease.dedup_key);
    // v1.4.1 (P0 #4): dedup_key 는 서버가 도출한 값만 쓴다 — 클라이언트 값이 다르면 DEDUP_KEY_MISMATCH
    const dedupKey = leaseDedup || workerDedupKey_(tid, '', '');
    if (paramDedup && paramDedup !== dedupKey) {
      throw new AppError('DEDUP_KEY_MISMATCH', 'dedup_key 가 서버가 도출한 값과 다릅니다.', { expected_dedup_key: dedupKey });
    }
    if (done[dedupKey]) {
      const rec = done[dedupKey];
      if (str_(rec.task_id) !== str_(tid)) {
        throw new AppError('DEDUP_KEY_MISMATCH', '이 dedup_key 는 다른 task 의 완료 기록입니다.', {});
      }
      if (CONFIG.WORKER.SUCCESS_STATUSES.indexOf(upper_(rec.status)) < 0) {
        throw new AppError('DUPLICATE_NOT_TERMINAL', '완료 원장의 상태가 terminal 성공이 아닙니다.', {});
      }
      if (str_(rec.lease_id) && str_(rec.lease_id) !== leaseId) {
        throw new AppError('WORKER_FENCING_MISMATCH', 'lease_id 가 완료된 lease 와 다릅니다.', {});
      }
      if (Number(rec.fencing_token || 0) !== fencing) {
        throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 완료된 lease 와 다릅니다 (오래된 값).', {});
      }
      return { ok: true, status: 'DUPLICATE', duplicate: true, task_id: tid, dedup_key: dedupKey, lease_id: str_(rec.lease_id) || leaseId, fencing_token: Number(rec.fencing_token || fencing) };
    }
    if (params.seq !== undefined && params.seq !== null && str_(params.seq) !== '') {
      const seq = Number(params.seq);
      if (!isFinite(seq) || Math.floor(seq) !== seq) throw new AppError('INVALID_FIELD', 'seq 는 정수여야 합니다.', {});
      if (seq <= Number(lease.seq || 0)) throw new AppError('WORKER_SEQ_OUT_OF_ORDER', 'seq 가 이전 결과보다 크지 않습니다.', {});
      lease.seq = seq;
    }
    if (phase === 'PROGRESS' || phase === 'CHECKPOINT' || phase === 'HEARTBEAT') {
      lease.expires_at_ms = now + CONFIG.WORKER.LEASE_TTL_SECONDS * 1000;
      saveWorkerPropMap_(CONFIG.WORKER.LEASES_PROP, leases);
      return { ok: true, status: 'PROGRESS', task_status: 'IN_PROGRESS', lease_id: lease.lease_id, fencing_token: lease.fencing_token, lease_expires_at: kstFromMs_(lease.expires_at_ms) };
    }

    const lookup = workerTaskLookup_(tid);
    if (!lookup) throw new AppError('ROW_NOT_FOUND', 'TASK 에서 ' + tid + ' 행을 찾을 수 없습니다.', {});
    const cStatus = lookup.headers.indexOf('status');
    const cOut = lookup.headers.indexOf('output_ref');
    if (cStatus < 0) throw new AppError('SHEET_NOT_READY', 'TASK 시트에 status 헤더가 없습니다.', {});

    const success = CONFIG.WORKER.SUCCESS_STATUSES.indexOf(statusRaw) >= 0;
    delete leases[tid];
    if (success) {
      lookup.sheet.getRange(lookup.rowIndex, cStatus + 1).setValue('DONE');
      if (cOut >= 0) {
        lookup.sheet.getRange(lookup.rowIndex, cOut + 1).setValue(escapeCell_('WORKER ' + statusRaw + ' · ' + workerId + ' · attempt ' + attempt + ' · ' + workerSummary_(result)));
      }
      done[dedupKey] = { task_id: tid, dedup_key: dedupKey, lease_id: lease.lease_id, status: statusRaw, at: nowKst_(), fencing_token: fencing, attempt: attempt, worker_id: workerId };
      delete attempts[tid];
      const doneKeys = Object.keys(done);
      while (doneKeys.length > CONFIG.WORKER.MAX_DONE_ENTRIES) { delete done[doneKeys.shift()]; }
      saveWorkerPropMaps_([
        { name: CONFIG.WORKER.DONE_PROP, obj: done },
        { name: CONFIG.WORKER.LEASES_PROP, obj: leases },
        { name: CONFIG.WORKER.ATTEMPTS_PROP, obj: attempts }
      ]);
      return { ok: true, status: 'DONE', task_status: 'done', attempt: attempt, dedup_key: dedupKey, lease_id: lease.lease_id, fencing_token: fencing };
    }

    const nextAttempt = attempt + 1;
    attempts[tid] = nextAttempt;
    if (nextAttempt > CONFIG.WORKER.MAX_ATTEMPTS) {
      lookup.sheet.getRange(lookup.rowIndex, cStatus + 1).setValue('BLOCKED');
      if (cOut >= 0) {
        lookup.sheet.getRange(lookup.rowIndex, cOut + 1).setValue(escapeCell_('FAILED ' + statusRaw + ' · attempt ' + attempt + '회 한도 초과 · ' + errorText + ' · 사용자 확인 필요'));
      }
      saveWorkerPropMaps_([
        { name: CONFIG.WORKER.LEASES_PROP, obj: leases },
        { name: CONFIG.WORKER.ATTEMPTS_PROP, obj: attempts }
      ]);
      return { ok: true, status: 'FAILED', task_status: 'blocked', attempt: nextAttempt, dedup_key: dedupKey };
    }
    lookup.sheet.getRange(lookup.rowIndex, cStatus + 1).setValue('OPEN');
    if (cOut >= 0) {
      lookup.sheet.getRange(lookup.rowIndex, cOut + 1).setValue(escapeCell_('RETRY ' + nextAttempt + '/' + CONFIG.WORKER.MAX_ATTEMPTS + ' · ' + statusRaw + ' · ' + errorText));
    }
    saveWorkerPropMaps_([
      { name: CONFIG.WORKER.LEASES_PROP, obj: leases },
      { name: CONFIG.WORKER.ATTEMPTS_PROP, obj: attempts }
    ]);
    return { ok: true, status: 'RETRY_QUEUED', task_status: 'open', attempt: nextAttempt, dedup_key: dedupKey };
  });
}

function workerHandoff_(params, auth) {
  const workerId = auth.worker_id;
  const leaseId = str_(params.lease_id);
  if (!leaseId) throw new AppError('LEASE_REQUIRED', 'lease_id 가 필요합니다 — poll(tasks/lease)이 발급한 lease_id 를 그대로 보내세요.', {});
  const taskId = str_(params.task_id);
  const fencingRaw = str_(params.fencing_token);
  if (!fencingRaw) throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 필요합니다 — poll(tasks/lease)이 발급한 값을 그대로 보내세요.', {});
  const fencingIn = Number(fencingRaw);
  if (!isFinite(fencingIn) || Math.floor(fencingIn) !== fencingIn) throw new AppError('INVALID_FIELD', 'fencing_token 은 정수여야 합니다.', {});
  const toWorker = low_(params.to_worker_id || params.to_agent_id);
  const reason = str_(params.reason).slice(0, 300);
  const checkpoint = (params.checkpoint && typeof params.checkpoint === 'object' && !Array.isArray(params.checkpoint)) ? params.checkpoint : {};
  // v1.4.2-fix (PKL3-RP-073 F-02): handoff checkpoint 도 입력 단계에서 UTF-8 바이트 상한으로 거부한다.
  assertCheckpointSize_(checkpoint, 'checkpoint');
  return mutate_(function () {
    const now = Date.now();
    const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
    const handoffs = workerPropMap_(CONFIG.WORKER.HANDOFFS_PROP);
    const found = workerFindLease_(leases, leaseId, taskId);
    if (!found) {
      // v1.4.0: 같은 lease 로 이미 인계한 경우의 재전송은 멱등 응답
      const hkeys = Object.keys(handoffs);
      for (let i = 0; i < hkeys.length; i++) {
        const rec = handoffs[hkeys[i]] || {};
        if (str_(rec.lease_id) === leaseId && low_(rec.from_worker_id) === workerId) {
          if (Number(rec.fencing_token || 0) !== fencingIn) {
            throw new AppError('WORKER_FENCING_MISMATCH', 'fencing_token 이 인계된 lease 와 다릅니다.', {});
          }
          return { ok: true, status: 'DUPLICATE', duplicate: true, handoff_id: hkeys[i], task_id: rec.task_id, task_status: rec.status === 'accepted' ? 'in_progress' : 'handoff_pending', fencing_token: Number(rec.fencing_token || 0) };
        }
      }
      throw new AppError('WORKER_LEASE_NOT_FOUND', 'lease 를 찾을 수 없습니다.', {});
    }
    const lease = found.lease;
    const tid = found.task_id;
    if (low_(lease.worker_id) !== workerId) throw new AppError('WORKER_LEASE_NOT_HELD', '이 lease 는 다른 작업자가 보유하고 있습니다.', {});
    if (Number(lease.expires_at_ms || 0) <= now) throw new AppError('WORKER_LEASE_EXPIRED', 'lease 가 만료되었습니다 — 다시 poll 하세요.', {});
    const fencing = workerCheckFencing_(lease, fencingRaw);
    const handoffId = 'wh_' + Utilities.getUuid().replace(/-/g, '').slice(0, 20);
    const record = {
      handoff_id: handoffId,
      task_id: tid,
      lease_id: lease.lease_id,
      from_worker_id: workerId,
      from_agent_id: low_(auth.agent_id),
      to_worker_id: toWorker,
      reason: reason,
      checkpoint: checkpoint,
      attempt: Number(lease.attempt || 1),
      dedup_key: str_(lease.dedup_key),
      fencing_token: fencing,
      status: 'pending',
      created_at: nowKst_(),
      expires_at_ms: now + CONFIG.WORKER.HANDOFF_TTL_SECONDS * 1000,
      accepted_by: '',
      accepted_at: ''
    };
    // v1.4.2-fix (PKL3-RP-073 F-02): 시트 갱신·상태 저장 전에 단일 엔트리 크기를 검사한다.
    assertLedgerEntrySize_(record, 'handoff');
    handoffs[handoffId] = record;
    const keys = Object.keys(handoffs);
    while (keys.length > CONFIG.WORKER.MAX_HANDOFFS) { delete handoffs[keys.shift()]; }
    delete leases[tid];
    const lookup = workerTaskLookup_(tid);
    if (lookup) {
      const cStatus = lookup.headers.indexOf('status');
      const cOut = lookup.headers.indexOf('output_ref');
      if (cStatus >= 0) lookup.sheet.getRange(lookup.rowIndex, cStatus + 1).setValue('OPEN');
      if (cOut >= 0) {
        lookup.sheet.getRange(lookup.rowIndex, cOut + 1).setValue(escapeCell_('HANDOFF → ' + (toWorker || 'any worker') + ' · ' + reason));
      }
    }
    saveWorkerPropMaps_([
      { name: CONFIG.WORKER.LEASES_PROP, obj: leases },
      { name: CONFIG.WORKER.HANDOFFS_PROP, obj: handoffs }
    ]);
    return { ok: true, handoff_id: handoffId, task_id: tid, task_status: 'handoff_pending', fencing_token: fencing, handoff_expires_at: kstFromMs_(handoffs[handoffId].expires_at_ms) };
  });
}

function workerHandoffAccept_(params, auth) {
  const workerId = auth.worker_id;
  const handoffId = requireString_(params.handoff_id, 'handoff_id');
  // v1.4.1 (GPT-DEV-038 / P0 #3): handoff accept 는 새 배포와 같다 — STOP 이면 즉시 거부(fail-closed)
  if (workerStopActive_()) {
    throw new AppError('WORKER_STOPPED', 'LAB_WORKER_STOP 이 활성화되어 handoff 를 인수할 수 없습니다.', {});
  }
  return mutate_(function () {
    const now = Date.now();
    const handoffs = workerPropMap_(CONFIG.WORKER.HANDOFFS_PROP);
    const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
    const attempts = workerPropMap_(CONFIG.WORKER.ATTEMPTS_PROP);
    const record = handoffs[handoffId];
    if (!record) throw new AppError('WORKER_HANDOFF_NOT_FOUND', 'handoff 를 찾을 수 없습니다.', {});
    if (record.status === 'accepted') {
      if (low_(record.accepted_by) === workerId) {
        const existing = leases[record.task_id] || {};
        if (str_(existing.lease_id) && low_(existing.worker_id) === workerId && Number(existing.expires_at_ms || 0) > now) {
          return { ok: true, status: 'ALREADY_ACCEPTED', handoff_id: handoffId, lease_id: str_(existing.lease_id), fencing_token: Number(existing.fencing_token || 0) };
        }
      }
      throw new AppError('WORKER_HANDOFF_NOT_PENDING', '이 handoff 는 다른 작업자가 이미 인수했거나 유효한 lease 가 없습니다.', {});
    }
    if (record.status !== 'pending') throw new AppError('WORKER_HANDOFF_NOT_PENDING', 'handoff 상태가 pending 이 아닙니다.', {});
    // v1.4.1 (P0 #3): 만료된 handoff 거부 — expires_at_ms 가 없는 구기록도 fail-closed 로 만료 취급
    const expiresMs = Number(record.expires_at_ms || 0);
    if (!expiresMs || expiresMs <= now) {
      throw new AppError('WORKER_HANDOFF_EXPIRED', 'handoff 가 만료되었습니다 (유효시간 ' + CONFIG.WORKER.HANDOFF_TTL_SECONDS + '초). 발신 worker 가 다시 인계해야 합니다.', {});
    }
    if (low_(record.to_worker_id) && low_(record.to_worker_id) !== workerId) {
      throw new AppError('WORKER_TARGET_MISMATCH', '이 handoff 는 다른 작업자(to_worker_id)에게 지정되었습니다.', {});
    }
    // v1.4.1 (P0 #3): attempt 상한 초과 거부
    const recAttempt = Number(record.attempt || 1) || 1;
    const mapAttempt = Number(attempts[record.task_id] || 0) || 0;
    const effAttempt = Math.max(recAttempt, mapAttempt);
    if (effAttempt > CONFIG.WORKER.MAX_ATTEMPTS) {
      throw new AppError('WORKER_ATTEMPT_EXCEEDED', 'attempt 상한(' + CONFIG.WORKER.MAX_ATTEMPTS + ')을 초과해 handoff 를 인수할 수 없습니다.', { max_attempts: CONFIG.WORKER.MAX_ATTEMPTS });
    }
    const lookup = workerTaskLookup_(record.task_id);
    if (!lookup) throw new AppError('ROW_NOT_FOUND', 'handoff 가 가리키는 TASK 행이 없습니다.', {});
    // v1.4.1 (P0 #3): 종료된 TASK 는 인수 불가
    const taskStatus = upper_(workerRowGet_(lookup, 'status'));
    if (taskStatus === 'DONE' || taskStatus === 'CANCELLED' || taskStatus === 'BLOCKED') {
      throw new AppError('WORKER_TASK_TERMINAL', '이미 종료된 TASK(' + taskStatus + ')는 handoff 를 인수할 수 없습니다.', { task_status: taskStatus });
    }
    // v1.4.1 (P0 #3): 활성 lease 가 남아 있으면 인수 불가 (기존 lease 덮어쓰기 금지)
    const existingLease = leases[record.task_id];
    if (existingLease && Number(existingLease.expires_at_ms || 0) > now) {
      throw new AppError('WORKER_ACTIVE_LEASE_EXISTS', '이 TASK 에 활성 lease 가 남아 있어 handoff 를 인수할 수 없습니다.', {});
    }
    if (taskStatus !== 'OPEN') {
      throw new AppError('WORKER_ACTIVE_LEASE_EXISTS', 'TASK 상태가 OPEN 이 아니어서 handoff 를 인수할 수 없습니다 (status=' + taskStatus + ').', { task_status: taskStatus });
    }
    if (existingLease) { delete leases[record.task_id]; }
    // v1.4.0: 대상 PC 제한 — target_worker_id 가 있으면 그 worker 만 인수할 수 있다
    const targetWorker = low_(workerRowGet_(lookup, 'target_worker_id'));
    if (targetWorker && targetWorker !== workerId) {
      throw new AppError('WORKER_TARGET_MISMATCH', '이 작업은 다른 작업자(target_worker_id)에게 지정되었습니다.', {});
    }
    const lease = {
      lease_id: 'wl_' + Utilities.getUuid().replace(/-/g, '').slice(0, 20),
      worker_id: workerId,
      agent_id: auth.agent_id,
      fencing_token: workerNextFence_(),
      acquired_at_ms: now,
      expires_at_ms: now + CONFIG.WORKER.LEASE_TTL_SECONDS * 1000,
      attempt: effAttempt,
      dedup_key: str_(record.dedup_key),
      seq: 0
    };
    leases[record.task_id] = lease;
    const cStatus = lookup.headers.indexOf('status');
    if (cStatus >= 0) lookup.sheet.getRange(lookup.rowIndex, cStatus + 1).setValue('IN_PROGRESS');
    record.status = 'accepted';
    record.accepted_by = workerId;
    record.accepted_at = nowKst_();
    record.accepted_agent_id = low_(auth.agent_id);
    saveWorkerPropMaps_([
      { name: CONFIG.WORKER.HANDOFFS_PROP, obj: handoffs },
      { name: CONFIG.WORKER.LEASES_PROP, obj: leases }
    ]);
    return {
      ok: true,
      status: 'ACCEPTED',
      handoff_id: handoffId,
      lease_id: lease.lease_id,
      fencing_token: lease.fencing_token,
      lease_expires_at: kstFromMs_(lease.expires_at_ms),
      task: workerTaskView_(lookup, lease)
    };
  });
}

function workerHandoffCancel_(params, auth) {
  const workerId = auth.worker_id;
  const handoffId = requireString_(params.handoff_id, 'handoff_id');
  return mutate_(function () {
    const handoffs = workerPropMap_(CONFIG.WORKER.HANDOFFS_PROP);
    const record = handoffs[handoffId];
    if (!record) throw new AppError('WORKER_HANDOFF_NOT_FOUND', 'handoff 를 찾을 수 없습니다.', {});
    if (record.status !== 'pending') throw new AppError('WORKER_HANDOFF_NOT_PENDING', 'handoff 상태가 pending 이 아닙니다.', {});
    // v1.4.1 (P0 #3): 발신/수신 worker 또는 해당 agent 만 취소 가능 (제3자 취소 거부)
    const callerAgent = low_(auth.agent_id);
    const isFromWorker = low_(record.from_worker_id) === workerId;
    const isToWorker = !!low_(record.to_worker_id) && low_(record.to_worker_id) === workerId;
    const isFromAgent = !!low_(record.from_agent_id) && low_(record.from_agent_id) === callerAgent;
    const isToAgent = !!low_(record.to_agent_id) && low_(record.to_agent_id) === callerAgent;
    if (!(isFromWorker || isToWorker || isFromAgent || isToAgent)) {
      throw new AppError('WORKER_HANDOFF_FORBIDDEN', '이 handoff 를 취소할 권한이 없습니다 (발신/수신 worker 또는 해당 agent 만 취소할 수 있습니다).', {});
    }
    record.status = 'cancelled';
    record.cancelled_by = workerId;
    record.cancelled_at = nowKst_();
    saveWorkerPropMap_(CONFIG.WORKER.HANDOFFS_PROP, handoffs);
    return { ok: true, status: 'CANCELLED', handoff_id: handoffId, task_status: 'open' };
  });
}

/* ---- 편집기에서 수동 실행하는 관리 함수 (HTTP 로 노출되지 않음) ----------- */

/**
 * setWorkerStop(true/false): 로컬 작업자에게 새 작업 배포를 멈추거나 재개한다.
 * 이미 받은 작업의 결과 보고는 계속 허용된다.
 */
function setWorkerStop(flag) {
  const active = flag === undefined ? true : (upper_(flag) === 'TRUE' || flag === true);
  PropertiesService.getScriptProperties().setProperty(CONFIG.PROPS.WORKER_STOP, active ? 'TRUE' : 'FALSE');
  const message = 'LAB_WORKER_STOP=' + (active ? 'TRUE (작업 배포 중지)' : 'FALSE (재개)');
  Logger.log(message);
  return message;
}

/** 작업자 큐 상태 요약(비밀 없음): 등록 토큰 메타데이터 / lease / 인계 대기. */
function workerQueueStatus() {
  let tokens = [];
  try {
    const list = workerTokenList_();
    tokens = list.map(function (entry) {
      return {
        token_id: str_(entry.token_id),
        expires_at: kstFromMs_(workerExpiryMs_(entry.expires_at)),
        scopes: entry.scopes || [],
        worker_id: str_(entry.worker_id),
        agent_id: str_(entry.agent_id),
        revoked: entry.revoked === true
      };
    });
  } catch (e) {
    tokens = [];
  }
  const leases = workerPropMap_(CONFIG.WORKER.LEASES_PROP);
  const handoffs = workerPropMap_(CONFIG.WORKER.HANDOFFS_PROP);
  const now = Date.now();
  const activeLeases = Object.keys(leases).filter(function (k) { return Number(leases[k].expires_at_ms || 0) > now; }).length;
  const pendingHandoffs = Object.keys(handoffs).filter(function (k) { return handoffs[k].status === 'pending'; }).length;
  const report = {
    stop: workerStopActive_(),
    tokens: tokens,
    active_leases: activeLeases,
    pending_handoffs: pendingHandoffs,
    max_attempts: CONFIG.WORKER.MAX_ATTEMPTS,
    lease_ttl_seconds: CONFIG.WORKER.LEASE_TTL_SECONDS,
    allowed_tasks: CONFIG.WORKER.ALLOWED_TASKS.slice()
  };
  Logger.log(JSON.stringify(report, null, 2));
  return report;
}

/* ============================================================================
 *  초기 설정 / 키 생성 (편집기에서 수동 실행하는 함수 — HTTP 로 노출되지 않음)
 * ========================================================================== */

/**
 * setupLab(): 8개 탭·헤더 확인/생성, TASK 보조 컬럼(parent_task_id, depth) 추가.
 * Apps Script 편집기에서 한 번 실행하세요. api_key 값은 건드리지 않습니다.
 */
function setupLab() {
  const ss = SpreadsheetApp.openById(getSpreadsheetId_());
  const report = { ok: true, created_sheets: [], written_headers: [], added_columns: [], warnings: [], tabs: {} };

  SHEET_ORDER.forEach(function (key) {
    let sh = ss.getSheetByName(key);
    if (!sh) {
      sh = ss.insertSheet(key);
      report.created_sheets.push(key);
    }
    const expected = EXPECTED_HEADERS[key].slice();
    const helpers = HELPER_COLUMNS[key] || [];
    const lastCol = Math.max(sh.getLastColumn(), 1);
    const lastRow = sh.getLastRow();

    let headerRow = [];
    if (lastRow >= 1) {
      headerRow = sh.getRange(1, 1, 1, lastCol).getValues()[0].map(function (v) { return String(v).trim(); });
    }

    const allBlank = headerRow.every(function (h) { return h === ''; });
    if (allBlank) {
      sh.getRange(1, 1, 1, expected.length).setValues([expected]);
      headerRow = expected.slice();
      report.written_headers.push(key);
    } else {
      for (let i = 0; i < expected.length; i++) {
        if (headerRow.indexOf(expected[i]) < 0) {
          report.warnings.push(key + ': 기존 헤더에 "' + expected[i] + '" 가 없습니다. (자동 덮어쓰지 않았습니다 — 수동 확인 필요)');
        } else if (headerRow[i] !== expected[i]) {
          report.warnings.push(key + ': ' + (i + 1) + '번째 헤더가 기대값 "' + expected[i] + '" 와 다릅니다(현재 "' + headerRow[i] + '"). 헤더 이름 기준으로 동작하므로 계속 사용 가능합니다.');
        }
      }
    }

    // 보조 컬럼 추가 (TASK: parent_task_id, depth)
    for (let h = 0; h < helpers.length; h++) {
      if (headerRow.indexOf(helpers[h]) >= 0) continue;
      let last = 0;
      for (let c = 0; c < headerRow.length; c++) { if (String(headerRow[c]).trim() !== '') last = c + 1; }
      const col = last + 1;
      sh.getRange(1, col).setValue(helpers[h]);
      while (headerRow.length < col) headerRow.push('');
      headerRow[col - 1] = helpers[h];
      report.added_columns.push(key + '!' + helpers[h]);
    }

    report.tabs[key] = { headers: headerRow.filter(function (x) { return x !== ''; }) };
  });

  const hasKey = !!PropertiesService.getScriptProperties().getProperty(CONFIG.PROPS.API_KEY);
  report.api_key_configured = hasKey;
  if (!hasKey) report.warnings.push('LAB_API_KEY 가 Script Properties 에 없습니다. 프로젝트 설정 > 스크립트 속성에 추가하거나 generateApiKey() 를 한 번 실행하세요.');

  Logger.log(JSON.stringify(report, null, 2));
  return report;
}

/**
 * generateApiKey(): 무작위 LAB_API_KEY 를 만들어 Script Properties 에 저장.
 * 키 값 자체는 로그/반환값으로 출력하지 않습니다. 값은
 * [프로젝트 설정 → 스크립트 속성 → LAB_API_KEY] 의 눈 아이콘으로 확인하세요.
 */
function generateApiKey() {
  const props = PropertiesService.getScriptProperties();
  const key = 'lab_' + Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '').slice(0, 12);
  props.setProperty(CONFIG.PROPS.API_KEY, key);
  const msg = 'LAB_API_KEY 를 새로 만들어 Script Properties 에 저장했습니다(값은 출력하지 않음). [프로젝트 설정 → 스크립트 속성 → LAB_API_KEY] 에서 눈 아이콘을 눌러 복사한 뒤, GPT Instructions 의 YOUR_SECRET_API_KEY 자리에 넣으세요.';
  Logger.log(msg);
  return msg;
}
