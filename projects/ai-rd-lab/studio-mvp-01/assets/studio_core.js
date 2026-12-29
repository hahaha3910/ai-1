/*
 * AI-LAB Offline Studio — STUDIO-MVP-01 core logic
 * 오프라인 · 0원 · 표준 라이브러리 없음(브라우저 내장 기능만) · 외부 요청 0
 *
 * 이 파일은 브라우저의 index.html에서 <script src>로 로드되고,
 * 오프라인 단위 테스트(Deno)에서도 같은 전역 객체(globalThis.StudioCore)를 통해 사용됩니다.
 * 순수 로직만 담고 DOM은 다루지 않습니다.
 */
(function (global) {
  'use strict';

  var SCHEMA = 'studio-mvp-01/1';
  var DATA_SCHEMA = 'studio-mvp-01-data/1';
  var CURRENCY = 'KRW';
  var MAX_ROUNDS = 3;
  var MAX_FIXES_PER_ROUND = 3;
  var DEFAULT_MAX_FIXES = 3;
  var IMPORT_LIMITS = {
    evidence: 200,
    criteria: 8,
    similar: 100,
    objections: 100,
    requirements: 200,
    assignments: 20,
    customFields: 20,
    reviews: 100,
    defects: 100,
    changes: 100,
    log: 5000
  };

  var STATUS = {
    RUNNING: 'RUNNING',
    AWAITING_APPROVAL: 'AWAITING_APPROVAL',
    APPROVED: 'APPROVED',
    REJECTED: 'REJECTED',
    HALTED_STOP: 'HALTED_STOP',
    HALTED_BUDGET: 'HALTED_BUDGET'
  };
  var OUTCOME = {
    PASS: 'PASS',
    MAX_ROUNDS: 'MAX_ROUNDS',
    STOP: 'STOP',
    BUDGET: 'BUDGET'
  };
  var SEVERITY_ORDER = { critical: 0, major: 1, minor: 2 };
  var SEVERITIES = ['critical', 'major', 'minor'];

  var STEPS = [
    { no: 1, id: 'step1', title: '주제·관찰 근거' },
    { no: 2, id: 'step2', title: 'HMW 문제정의' },
    { no: 3, id: 'step3', title: '아이디어 3개·가중 평가' },
    { no: 4, id: 'step4', title: '유사 서비스·반론' },
    { no: 5, id: 'step5', title: '요구사항·수용기준' },
    { no: 6, id: 'step6', title: '시제품 (로컬 HTML)' },
    { no: 7, id: 'step7', title: '독립 검토 (수동 인계)' },
    { no: 8, id: 'step8', title: '결함 수정 최대 3라운드' },
    { no: 9, id: 'step9', title: '요약·원본·JSON 내보내기' }
  ];

  var LIMITS = {
    short: 200,
    medium: 500,
    long: 4000,
    statement: 1000
  };

  // AI 직원별 업무 배정(5단계) — 후보는 이름 제안일 뿐이며 직접 입력도 가능하다.
  var ASSIGNMENT_OWNERS = [
    { name: 'GPT', duty: '총괄·교차검토', role: 'lead' },
    { name: 'Claude Code', duty: '개발', role: 'dev' },
    { name: '피클1', duty: '개발·통합', role: 'dev' },
    { name: '피클2', duty: '기능 검증', role: 'verify' },
    { name: '피클3', duty: '보안 검증', role: 'verify' },
    { name: '뮤즈1', duty: '스킬 연구', role: 'research' }
  ];
  var ASSIGNMENT_ROLES = [
    { code: 'dev', label: '개발' },
    { code: 'verify', label: '검증' },
    { code: 'research', label: '연구' },
    { code: 'lead', label: '총괄' }
  ];
  var ASSIGNMENT_STATUSES = [
    { code: 'waiting', label: '대기' },
    { code: 'active', label: '진행' },
    { code: 'done', label: '완료' },
    { code: 'failed', label: '실패' },
    { code: 'blocked', label: '차단' }
  ];
  var ASSIGNMENT_TEXT_LIMITS = { owner: LIMITS.short, task: LIMITS.medium, evidence: LIMITS.medium };

  // ---------------------------------------------------------------------
  // 오류 타입
  // ---------------------------------------------------------------------
  function StudioError(code, message, details) {
    this.name = 'StudioError';
    this.code = code;
    this.message = message || code;
    this.details = details || null;
    if (Error.captureStackTrace) { Error.captureStackTrace(this, StudioError); }
  }
  StudioError.prototype = Object.create(Error.prototype);
  StudioError.prototype.constructor = StudioError;

  function ApprovalRequiredError(code, message) {
    StudioError.call(this, code || 'APPROVAL_REQUIRED', message || 'APPROVAL_REQUIRED');
    this.name = 'ApprovalRequiredError';
  }
  ApprovalRequiredError.prototype = Object.create(StudioError.prototype);
  ApprovalRequiredError.prototype.constructor = ApprovalRequiredError;

  function InvalidTransitionError(message) {
    StudioError.call(this, 'INVALID_TRANSITION', message || 'INVALID_TRANSITION');
    this.name = 'InvalidTransitionError';
  }
  InvalidTransitionError.prototype = Object.create(StudioError.prototype);
  InvalidTransitionError.prototype.constructor = InvalidTransitionError;

  // ---------------------------------------------------------------------
  // 문자열 안전 처리
  // ---------------------------------------------------------------------
  function escapeHtml(value) {
    var s = value === null || value === undefined ? '' : String(value);
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function sanitizeText(value, maxLen) {
    if (value === null || value === undefined) { return ''; }
    var s = String(value);
    s = s.replace(/\r\n?/g, '\n');
    s = s.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '');
    s = s.trim();
    if (typeof maxLen === 'number' && maxLen > 0 && s.length > maxLen) {
      s = s.slice(0, maxLen);
    }
    return s;
  }

  // ---------------------------------------------------------------------
  // 민감값(개인정보·비밀) 감지 — 저장/내보내기 fail-closed 차단용 (L-08 보강)
  // 값 자체는 절대 로그/화면에 다시 쓰지 않고 유형만 보고한다.
  // 매칭 전에 유니코드 정규화(NFKC: 전각→ASCII)·제로폭/포맷 문자 제거·대시 통일·
  // 줄바꿈/공백 압축을 적용해 흔한 표기 우회(전각 숫자·제로폭 삽입·줄바꿈 분리)를 막는다.
  // studio_integrations.js의 containsSensitive도 같은 규칙을 쓴다(동기화 유지).
  // ---------------------------------------------------------------------
  // L-08 P3 보강: 비가시 문자(U+180E·U+FE0F·U+034F·U+3164·U+2800·변형 선택자·한글 채움문자 등)까지 제거한다.
  var SENSITIVE_SCAN_FORMAT_RE = /[\u00AD\u034F\u061C\u115F\u1160\u17B4\u17B5\u180B-\u180F\u200B-\u200F\u202A-\u202E\u2060-\u206F\u2800\u3164\uFE00-\uFE0F\uFEFF\uFFA0]/g;
  var SENSITIVE_SCAN_DASH_RE = /[\u2010-\u2015\u2212\uFF0D]/g;
  var SENSITIVE_SCAN_MAX_DEPTH = 32;

  function normalizeSensitiveText(text) {
    var s = String(text === null || text === undefined ? '' : text);
    if (typeof s.normalize === 'function') {
      try { s = s.normalize('NFKC'); } catch (e) { /* noop */ }
    }
    s = s.replace(SENSITIVE_SCAN_FORMAT_RE, '');
    s = s.replace(SENSITIVE_SCAN_DASH_RE, '-');
    s = s.replace(/[\s\u3000]+/g, ' ');
    return s;
  }

  var SENSITIVE_PATTERNS = [
    { type: 'email', re: /[A-Za-z0-9._%+\-\uAC00-\uD7A3]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/g },
    { type: 'rrn', re: /(?<!\d)\d{6}[- .]?\d{7}(?!\d)/g },
    { type: 'card', re: /(?<!\d)(?:(?:\d{4}[- ]?){3}\d{4}|3[47]\d{2}[- ]?\d{6}[- ]?\d{5}|3[47]\d{2}[- ]?\d{4}[- ]?\d{4}[- ]?\d{3})(?!\d)/g },
    { type: 'phone', re: /(?<!\d)(?:\(?0\d{1,3}\)?[- ._/,·]?\d{3,4}[- ._/,·]?\d{4}|(?:\+82|\b82)[- .]?\(?0?\d{1,3}\)?[- ._/,·]?\d{3,4}[- ._/,·]?\d{4})(?!\d)/g },
    { type: 'api_key', re: /(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_\-]{3,}|AIza[0-9A-Za-z_\-]{10,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{2,})/gi },
    { type: 'long_token', re: /\b[A-Za-z0-9]{32,}\b/g },
    { type: 'secret_kv', re: /(?:password|passwd|pwd|secret|token|api[\s_-]?key)\s*[:=]\s*\S{3,}|(?:비밀번호|패스워드|인증번호|비밀\s*번호|API\s*키|액세스\s*키)\s*[:=]\s*\S{2,}|(?:비밀번호|패스워드|인증번호|비밀\s*번호|API\s*키|액세스\s*키)(?:는|은|이|가|를|을|도|만)\s*:?\s*[A-Za-z0-9!@#$%^&*._\-]{2,}/gi }
  ];

  // 정상적인 40자 git SHA-1·64자 SHA-256(순수 hex)은 long_token 오탐에서 제외한다.
  // 실제 API 키·시크릿은 api_key/secret_kv 패턴과 일반 long_token으로 계속 차단된다.
  function isBenignHexDigest(token) {
    return (token.length === 40 || token.length === 64) && /^[0-9a-fA-F]+$/.test(token);
  }

  function findSensitive(text) {
    var out = [];
    if (typeof text !== 'string' || text.length === 0) { return out; }
    var scan = normalizeSensitiveText(text);
    for (var i = 0; i < SENSITIVE_PATTERNS.length; i++) {
      var pat = SENSITIVE_PATTERNS[i];
      pat.re.lastIndex = 0;
      var m;
      while ((m = pat.re.exec(scan)) !== null) {
        if (m[0].length === 0) { pat.re.lastIndex++; continue; }
        if (pat.type === 'long_token' && isBenignHexDigest(m[0])) { continue; }
        out.push({ type: pat.type, index: m.index, length: m[0].length });
      }
    }
    return out;
  }

  // L-09 보강: 깊은 중첩(예: 30,000단계)에서 재귀 스택이 넘치지 않도록 깊이 상한을 둔다.
  // 상한을 넘기면 조용히 넘기지 않고 실패(fail-closed, type: nesting_depth)로 보고한다.
  function collectStrings(value, path, out, depth) {
    var d = typeof depth === 'number' ? depth : 0;
    if (d > SENSITIVE_SCAN_MAX_DEPTH) { out.depthExceeded = true; return; }
    if (typeof value === 'string') {
      if (value.length > 0) { out.push({ path: path, text: value }); }
    } else if (Array.isArray(value)) {
      for (var i = 0; i < value.length; i++) {
        collectStrings(value[i], path + '[' + i + ']', out, d + 1);
      }
    } else if (value && typeof value === 'object') {
      var keys = Object.keys(value);
      for (var k = 0; k < keys.length; k++) {
        collectStrings(value[keys[k]], path ? path + '.' + keys[k] : keys[k], out, d + 1);
      }
    }
  }

  // 프로젝트(또는 임의 객체) 전체에서 민감해 보이는 문자열을 찾는다.
  // 반환: { ok, findings: [{ path, type }] } — 원문 값은 담지 않는다.
  function scanSensitive(value) {
    var strings = [];
    collectStrings(value, '', strings, 0);
    if (strings.depthExceeded) {
      return { ok: false, findings: [{ path: '', type: 'nesting_depth' }] };
    }
    var findings = [];
    for (var i = 0; i < strings.length; i++) {
      var hits = findSensitive(strings[i].text);
      for (var j = 0; j < hits.length; j++) {
        findings.push({ path: strings[i].path, type: hits[j].type });
      }
    }
    return { ok: findings.length === 0, findings: findings };
  }

  // ---------------------------------------------------------------------
  // 아이디어 가중 평가
  // ---------------------------------------------------------------------
  function round2(n) { return Math.round((n + Number.EPSILON) * 100) / 100; }
  function round6(n) { return Math.round((n + Number.EPSILON) * 1000000) / 1000000; }

  function normalizeCriteria(criteria) {
    if (!Array.isArray(criteria) || criteria.length === 0) {
      throw new StudioError('INVALID_WEIGHTS', '평가 기준이 최소 1개 필요합니다.');
    }
    var seen = Object.create(null);
    var out = [];
    for (var i = 0; i < criteria.length; i++) {
      var c = criteria[i] || {};
      var name = sanitizeText(c.name, LIMITS.short);
      if (!name) {
        throw new StudioError('INVALID_WEIGHTS', '평가 기준 이름이 비어 있습니다. (' + (i + 1) + '번째)');
      }
      if (seen[name]) {
        throw new StudioError('INVALID_WEIGHTS', '평가 기준 이름이 중복되었습니다: ' + name);
      }
      seen[name] = true;
      var w = c.weight;
      if (typeof w === 'string' && w.trim() !== '') { w = Number(w); }
      if (typeof w !== 'number' || !isFinite(w) || w <= 0 || w > 1000) {
        throw new StudioError('INVALID_WEIGHTS', '가중치는 0보다 크고 1000 이하인 숫자여야 합니다: ' + name);
      }
      out.push({ id: String(c.id || ('c' + (i + 1))), name: name, weight: w });
    }
    return out;
  }

  function evaluateIdeas(criteriaInput, ideasInput) {
    var criteria = normalizeCriteria(criteriaInput);
    if (!Array.isArray(ideasInput) || ideasInput.length !== 3) {
      throw new StudioError('IDEAS_REQUIRED', '아이디어는 정확히 3개여야 합니다.');
    }
    var totalWeight = 0;
    for (var c = 0; c < criteria.length; c++) { totalWeight += criteria[c].weight; }
    var maxScore = totalWeight * 5;
    var rows = [];
    for (var i = 0; i < 3; i++) {
      var idea = ideasInput[i] || {};
      var title = sanitizeText(idea.title, LIMITS.short);
      if (!title) {
        throw new StudioError('IDEAS_REQUIRED', '아이디어 ' + (i + 1) + '의 제목이 비어 있습니다.');
      }
      var scores = (idea.scores && typeof idea.scores === 'object') ? idea.scores : {};
      var raw = 0;
      var breakdown = [];
      for (var k = 0; k < criteria.length; k++) {
        var crit = criteria[k];
        // L-06 잔여(RP-055): 프로토타입 체인(Object.prototype.toString 등)이 아니라 반드시 own 속성만 읽는다.
        var sv = Object.prototype.hasOwnProperty.call(scores, crit.id) ? scores[crit.id] : undefined;
        if (typeof sv === 'string' && sv.trim() !== '') { sv = Number(sv); }
        if (typeof sv !== 'number' || !isFinite(sv) || Math.floor(sv) !== sv || sv < 1 || sv > 5) {
          throw new StudioError('INVALID_SCORES',
            '아이디어 "' + title + '"의 "' + crit.name + '" 점수는 1~5 정수여야 합니다.');
        }
        var contrib = crit.weight * sv;
        raw += contrib;
        breakdown.push({ criterionId: crit.id, name: crit.name, weight: crit.weight, score: sv, contrib: round2(contrib) });
      }
      rows.push({
        index: i,
        title: title,
        rawScore: round2(raw),
        maxScore: round2(maxScore),
        percent: round2((raw / maxScore) * 100),
        breakdown: breakdown
      });
    }
    var ranked = rows.slice().sort(function (a, b) {
      if (b.percent !== a.percent) { return b.percent - a.percent; }
      if (b.rawScore !== a.rawScore) { return b.rawScore - a.rawScore; }
      return a.index - b.index;
    });
    for (var r = 0; r < ranked.length; r++) { ranked[r].rank = r + 1; }
    rows.sort(function (a, b) { return a.index - b.index; });
    return {
      ok: true,
      totalWeight: round2(totalWeight),
      maxScore: round2(maxScore),
      formula: '가중 점수 = Σ(가중치 × 점수) ÷ (Σ가중치 × 5) × 100',
      rows: rows,
      ranking: ranked.map(function (x) { return { index: x.index, title: x.title, percent: x.percent, rank: x.rank }; }),
      winnerIndex: ranked[0].index,
      winnerTitle: ranked[0].title,
      winnerPercent: ranked[0].percent,
      tie: ranked.length > 1 && ranked[0].percent === ranked[1].percent
    };
  }

  // ---------------------------------------------------------------------
  // 반복 개선 루프 엔진 — QUALITY-02 quality_loop.py 의미론을 그대로 따른다.
  // (최대 3라운드 · PASS 조기 종료 · 회귀/악화 시 직전 최고 버전 롤백 ·
  //  STOP/예산 fail-closed · PASS여도 승인 대기)
  // ---------------------------------------------------------------------
  function normalizePolicy(input) {
    var p = input || {};
    var maxRounds = p.maxRounds === undefined ? MAX_ROUNDS : p.maxRounds;
    var maxFixes = p.maxFixesPerRound === undefined ? DEFAULT_MAX_FIXES : p.maxFixesPerRound;
    var budget = p.budgetLimitKrw === undefined ? 0 : p.budgetLimitKrw;
    var roundCost = p.roundCostKrw === undefined ? 0 : p.roundCostKrw;
    var tol = p.rollbackTolerance === undefined ? 0 : p.rollbackTolerance;
    if (typeof maxRounds !== 'number' || Math.floor(maxRounds) !== maxRounds || maxRounds < 1) {
      throw new StudioError('INVALID_POLICY', 'maxRounds는 1 이상의 정수여야 합니다.');
    }
    if (maxRounds > MAX_ROUNDS) {
      throw new StudioError('INVALID_POLICY', 'maxRounds는 하드 상한 MAX_ROUNDS(3)을 넘을 수 없습니다.');
    }
    if (typeof maxFixes !== 'number' || Math.floor(maxFixes) !== maxFixes || maxFixes < 1) {
      throw new StudioError('INVALID_POLICY', 'maxFixesPerRound는 1 이상의 정수여야 합니다.');
    }
    if (maxFixes > MAX_FIXES_PER_ROUND) {
      throw new StudioError('INVALID_POLICY', 'maxFixesPerRound는 하드 상한 MAX_FIXES_PER_ROUND(3)을 넘을 수 없습니다.');
    }
    if (typeof budget !== 'number' || !isFinite(budget) || budget < 0) {
      throw new StudioError('INVALID_POLICY', 'budgetLimitKrw는 0 이상이어야 합니다.');
    }
    if (typeof roundCost !== 'number' || !isFinite(roundCost) || roundCost < 0) {
      throw new StudioError('INVALID_POLICY', 'roundCostKrw는 0 이상이어야 합니다.');
    }
    if (typeof tol !== 'number' || !isFinite(tol) || tol < 0) {
      throw new StudioError('INVALID_POLICY', 'rollbackTolerance는 0 이상이어야 합니다.');
    }
    return {
      maxRounds: maxRounds,
      maxFixesPerRound: maxFixes,
      budgetLimitKrw: budget,
      roundCostKrw: roundCost,
      rollbackTolerance: tol,
      passEarlyExit: p.passEarlyExit === undefined ? true : !!p.passEarlyExit,
      currency: CURRENCY
    };
  }

  function normalizeDefect(d) {
    var id = sanitizeText(d.criterionId || d.id, LIMITS.short);
    if (!id) { throw new StudioError('INVALID_EVALUATION', '결함에는 기준 id가 필요합니다.'); }
    var sev = SEVERITIES.indexOf(d.severity) >= 0 ? d.severity : 'major';
    return {
      criterionId: id,
      summary: sanitizeText(d.summary, LIMITS.medium) || (id + ' 미충족'),
      severity: sev,
      hint: sanitizeText(d.hint, LIMITS.medium)
    };
  }

  function normalizeEvaluation(input) {
    if (!input || typeof input !== 'object') {
      throw new StudioError('INVALID_EVALUATION', '평가 결과 객체가 필요합니다.');
    }
    var score = input.score;
    if (typeof score === 'string' && score.trim() !== '') { score = Number(score); }
    if (typeof score !== 'number' || !isFinite(score) || score < 0 || score > 100) {
      throw new StudioError('INVALID_EVALUATION', '점수는 0~100 사이의 숫자여야 합니다.');
    }
    var defectsIn = Array.isArray(input.defects) ? input.defects : [];
    if (defectsIn.length > IMPORT_LIMITS.defects) {
      throw new StudioError('INVALID_EVALUATION', '결함 항목이 너무 많습니다(최대 ' + IMPORT_LIMITS.defects + '개).');
    }
    var defects = [];
    var seen = Object.create(null);
    for (var i = 0; i < defectsIn.length; i++) {
      var d = normalizeDefect(defectsIn[i] || {});
      if (seen[d.criterionId]) { continue; }
      seen[d.criterionId] = true;
      defects.push(d);
    }
    return {
      score: round2(score),
      passed: !!input.passed,
      defects: defects,
      notes: sanitizeText(input.notes, LIMITS.medium)
    };
  }

  function prioritizeDefects(defects, maxCount) {
    var arr = Array.isArray(defects) ? defects.slice() : [];
    arr.sort(function (a, b) {
      var sa = SEVERITY_ORDER[a.severity] === undefined ? 99 : SEVERITY_ORDER[a.severity];
      var sb = SEVERITY_ORDER[b.severity] === undefined ? 99 : SEVERITY_ORDER[b.severity];
      return sa - sb;
    });
    if (typeof maxCount === 'number' && maxCount >= 0) { return arr.slice(0, maxCount); }
    return arr;
  }

  function uniqueIds(defects) {
    var out = [];
    for (var i = 0; i < defects.length; i++) {
      if (out.indexOf(defects[i].criterionId) < 0) { out.push(defects[i].criterionId); }
    }
    return out;
  }

  function createLoop(policyInput) {
    var policy = normalizePolicy(policyInput);
    return {
      policy: policy,
      status: STATUS.RUNNING,
      outcome: '',
      rounds: [],
      roundsRun: 0,
      revisionCount: 0,
      defectsFixedTotal: 0,
      rollbackCount: 0,
      regressionCount: 0,
      bestVersion: null,
      finalVersion: null,
      approval: null,
      haltReason: null,
      totalCostKrw: 0,
      pendingDefectIds: [],
      fixedEver: [],
      baselineDefectIds: [],
      log: []
    };
  }

  function pushLog(state, stage, extra) {
    var ev = { seq: state.log.length + 1, ts: new Date().toISOString(), stage: stage };
    if (extra) {
      var keys = Object.keys(extra);
      for (var i = 0; i < keys.length; i++) { ev[keys[i]] = extra[keys[i]]; }
    }
    state.log.push(ev);
  }

  function bestRecordOf(state) {
    if (!state.bestVersion) { return null; }
    return state.rounds[state.bestVersion - 1] || null;
  }

  function isBetterCandidate(best, cand) {
    if (cand.evaluation.score > best.evaluation.score) { return true; }
    if (cand.evaluation.score < best.evaluation.score) { return false; }
    if (cand.evaluation.defects.length < best.evaluation.defects.length) { return true; }
    if (cand.evaluation.defects.length > best.evaluation.defects.length) { return false; }
    return cand.version > best.version;
  }

  function haltLoop(state, status, outcome, reason) {
    state.status = status;
    state.outcome = outcome;
    state.haltReason = reason;
    pushLog(state, 'halted', { status: status, reason: reason });
  }

  function finishMaxRounds(state) {
    var best = bestRecordOf(state);
    state.outcome = OUTCOME.MAX_ROUNDS;
    state.status = STATUS.AWAITING_APPROVAL;
    if (best) { state.finalVersion = best.version; }
    pushLog(state, 'max_rounds_reached', {
      maxRounds: state.policy.maxRounds,
      roundsRun: state.roundsRun,
      bestVersion: state.bestVersion
    });
    pushLog(state, 'approval_gate', {
      status: STATUS.AWAITING_APPROVAL,
      outcome: state.outcome,
      finalVersion: state.finalVersion,
      autoApprove: false
    });
  }

  function processEvaluation(state, record) {
    var evaluation = record.evaluation;
    var curIds = uniqueIds(evaluation.defects);
    var regressions = curIds.filter(function (id) { return state.fixedEver.indexOf(id) >= 0; }).sort();
    record.regressions = regressions;
    record.effectivePassed = !!evaluation.passed && curIds.length === 0 && regressions.length === 0;
    state.rounds.push(record);
    state.roundsRun = state.rounds.length;
    if (regressions.length) { state.regressionCount += regressions.length; }
    var best = bestRecordOf(state);

    pushLog(state, 'evaluate_done', {
      round: record.version,
      score: evaluation.score,
      evaluatorPassed: !!evaluation.passed,
      effectivePassed: record.effectivePassed,
      defectIds: curIds.slice(),
      regressions: regressions.slice()
    });

    if (record.effectivePassed) {
      var newly = state.baselineDefectIds.filter(function (id) { return curIds.indexOf(id) < 0; });
      if (newly.length) {
        state.defectsFixedTotal += newly.length;
        for (var i = 0; i < newly.length; i++) {
          if (state.fixedEver.indexOf(newly[i]) < 0) { state.fixedEver.push(newly[i]); }
        }
        pushLog(state, 'defects_resolved_confirmed', { round: record.version, resolved: newly.slice() });
      }
      state.baselineDefectIds = curIds.slice();
      if (!best || !best.effectivePassed || evaluation.score > best.evaluation.score) {
        state.bestVersion = record.version;
      }
      state.finalVersion = record.version;
      state.outcome = OUTCOME.PASS;
      state.status = STATUS.AWAITING_APPROVAL;
      state.pendingDefectIds = [];
      pushLog(state, 'early_exit_pass', { round: record.version, remainingRounds: state.policy.maxRounds - state.roundsRun });
      pushLog(state, 'approval_gate', {
        status: STATUS.AWAITING_APPROVAL,
        outcome: state.outcome,
        finalVersion: state.finalVersion,
        autoApprove: false
      });
      return { event: 'pass' };
    }

    if (regressions.length && best) {
      record.degraded = true;
      record.rolledBack = true;
      state.rollbackCount += 1;
      state.baselineDefectIds = uniqueIds(best.evaluation.defects);
      state.pendingDefectIds = prioritizeDefects(best.evaluation.defects, state.policy.maxFixesPerRound)
        .map(function (d) { return d.criterionId; });
      pushLog(state, 'quality_degraded', { round: record.version, reason: 'regression', bestVersion: best.version });
      pushLog(state, 'rollback', { fromVersion: record.version, toVersion: best.version, reason: 'regression' });
      return { event: 'rollback', to: best.version, reason: 'regression' };
    }

    if (best && evaluation.score < best.evaluation.score - state.policy.rollbackTolerance) {
      record.degraded = true;
      record.rolledBack = true;
      state.rollbackCount += 1;
      state.baselineDefectIds = uniqueIds(best.evaluation.defects);
      state.pendingDefectIds = prioritizeDefects(best.evaluation.defects, state.policy.maxFixesPerRound)
        .map(function (d) { return d.criterionId; });
      pushLog(state, 'quality_degraded', { round: record.version, reason: 'score_drop', bestVersion: best.version });
      pushLog(state, 'rollback', { fromVersion: record.version, toVersion: best.version, reason: 'score_drop' });
      return { event: 'rollback', to: best.version, reason: 'score_drop' };
    }

    var newly2 = state.baselineDefectIds.filter(function (id) { return curIds.indexOf(id) < 0; });
    if (newly2.length) {
      state.defectsFixedTotal += newly2.length;
      for (var j = 0; j < newly2.length; j++) {
        if (state.fixedEver.indexOf(newly2[j]) < 0) { state.fixedEver.push(newly2[j]); }
      }
      pushLog(state, 'defects_resolved_confirmed', { round: record.version, resolved: newly2.slice() });
    }
    state.baselineDefectIds = curIds.slice();
    if (!best || isBetterCandidate(best, record)) {
      state.bestVersion = record.version;
      pushLog(state, 'new_best', { round: record.version, score: evaluation.score });
    }
    state.pendingDefectIds = prioritizeDefects(evaluation.defects, state.policy.maxFixesPerRound)
      .map(function (d) { return d.criterionId; });
    pushLog(state, 'next_fix_targets', { round: record.version, targetDefectIds: state.pendingDefectIds.slice() });
    return { event: 'accepted' };
  }

  // 1라운드: 초안(v1) 평가 등록
  function startLoop(state, options) {
    var opts = options || {};
    if (!state || state.status !== STATUS.RUNNING || state.rounds.length !== 0) {
      throw new InvalidTransitionError('startLoop는 RUNNING 이고 기록이 없는 루프에서만 호출할 수 있습니다.');
    }
    if (opts.stopActive) {
      haltLoop(state, STATUS.HALTED_STOP, OUTCOME.STOP, 'stop_before_round_1');
      return { status: state.status, outcome: state.outcome, event: 'stop' };
    }
    var roundCost = state.policy.roundCostKrw;
    if (roundCost > state.policy.budgetLimitKrw + 1e-9) {
      haltLoop(state, STATUS.HALTED_BUDGET, OUTCOME.BUDGET, 'budget_exceeded_before_round_1');
      return { status: state.status, outcome: state.outcome, event: 'budget' };
    }
    state.totalCostKrw = round6(state.totalCostKrw + roundCost);
    var evaluation = normalizeEvaluation(opts.evaluation);
    var record = {
      version: 1,
      roundNo: 1,
      producedBy: 'draft',
      requestedDefectIds: [],
      claimedFixedIds: [],
      changes: [],
      evaluation: evaluation,
      regressions: [],
      degraded: false,
      rolledBack: false,
      effectivePassed: false,
      costKrw: roundCost,
      artifactKey: opts.artifactKey === undefined ? '' : String(opts.artifactKey)
    };
    pushLog(state, 'round_start', { round: 1, costChargedKrw: roundCost, totalCostKrw: state.totalCostKrw });
    var res = processEvaluation(state, record);
    if (state.status === STATUS.RUNNING && state.roundsRun >= state.policy.maxRounds) {
      finishMaxRounds(state);
      return { status: state.status, outcome: state.outcome, event: 'max_rounds' };
    }
    return { status: state.status, outcome: state.outcome, event: res.event };
  }

  // 2라운드 이후: 결함 수정본 평가 등록
  function applyFix(state, options) {
    var opts = options || {};
    if (!state || state.status !== STATUS.RUNNING || state.rounds.length === 0) {
      throw new InvalidTransitionError('applyFix는 RUNNING 이고 초안 평가가 끝난 루프에서만 호출할 수 있습니다.');
    }
    var roundNo = state.rounds.length + 1;
    if (roundNo > state.policy.maxRounds) {
      throw new InvalidTransitionError('최대 라운드(' + state.policy.maxRounds + ')를 초과할 수 없습니다.');
    }
    if (opts.stopActive) {
      haltLoop(state, STATUS.HALTED_STOP, OUTCOME.STOP, 'stop_before_round_' + roundNo);
      return { status: state.status, outcome: state.outcome, event: 'stop' };
    }
    var extraCost = typeof opts.costKrw === 'number' ? opts.costKrw : 0;
    if (!isFinite(extraCost) || extraCost < 0) {
      throw new StudioError('INVALID_POLICY', '비용은 0 이상의 숫자여야 합니다.');
    }
    var roundCost = round6(state.policy.roundCostKrw + extraCost);
    var nextTotal = round6(state.totalCostKrw + roundCost);
    if (nextTotal > state.policy.budgetLimitKrw + 1e-9) {
      if (extraCost > 0) {
        pushLog(state, 'paid_api_blocked', { round: roundNo, costKrw: extraCost });
      }
      haltLoop(state, STATUS.HALTED_BUDGET, OUTCOME.BUDGET, 'budget_exceeded_before_round_' + roundNo);
      return { status: state.status, outcome: state.outcome, event: 'budget' };
    }
    state.totalCostKrw = nextTotal;
    state.revisionCount += 1;
    var evaluation = normalizeEvaluation(opts.evaluation);
    var claimed = Array.isArray(opts.claimedFixedIds) ? opts.claimedFixedIds.map(function (x) { return String(x); }) : [];
    var changes = Array.isArray(opts.changes) ? opts.changes.map(function (x) { return sanitizeText(x, LIMITS.medium); }) : [];
    var record = {
      version: roundNo,
      roundNo: roundNo,
      producedBy: 'fix',
      requestedDefectIds: state.pendingDefectIds.slice(),
      claimedFixedIds: claimed,
      changes: changes,
      evaluation: evaluation,
      regressions: [],
      degraded: false,
      rolledBack: false,
      effectivePassed: false,
      costKrw: roundCost,
      artifactKey: opts.artifactKey === undefined ? '' : String(opts.artifactKey)
    };
    pushLog(state, 'round_start', { round: roundNo, costChargedKrw: roundCost, totalCostKrw: state.totalCostKrw });
    pushLog(state, 'fix_done', {
      round: roundNo,
      targetDefectIds: record.requestedDefectIds.slice(),
      claimedFixedIds: claimed.slice(),
      changes: changes.slice()
    });
    var res = processEvaluation(state, record);
    if (state.status === STATUS.RUNNING && state.roundsRun >= state.policy.maxRounds) {
      finishMaxRounds(state);
      return { status: state.status, outcome: state.outcome, event: 'max_rounds' };
    }
    return { status: state.status, outcome: state.outcome, event: res.event };
  }

  // 사용자가 STOP을 누른 즉시 진행 중 루프를 fail-closed로 멈춘다.
  function haltByStop(state, reason) {
    if (state.status === STATUS.RUNNING) {
      haltLoop(state, STATUS.HALTED_STOP, OUTCOME.STOP, reason || 'stop_manual');
    }
    return state.status;
  }

  // 승인 게이트 — PASS여도 자동 승인 없음. 이름 있는 승인자 명시 필요. STOP이면 승인 불가.
  function decideApproval(state, options) {
    var opts = options || {};
    if (!state || state.status !== STATUS.AWAITING_APPROVAL) {
      throw new InvalidTransitionError(
        '승인은 AWAITING_APPROVAL 상태에서만 가능합니다. (현재=' + (state && state.status) + ')'
      );
    }
    var approver = typeof opts.approver === 'string' ? opts.approver.trim() : '';
    if (!approver) {
      throw new StudioError('APPROVER_REQUIRED', '승인자 이름이 필요합니다. 익명 자동 승인은 허용하지 않습니다.');
    }
    if (opts.stopActive) {
      state.status = STATUS.HALTED_STOP;
      state.outcome = OUTCOME.STOP;
      state.haltReason = 'stop_during_approval';
      pushLog(state, 'halted', { status: state.status, reason: state.haltReason, context: 'approval' });
      return { halted: true, status: state.status };
    }
    state.status = opts.approved ? STATUS.APPROVED : STATUS.REJECTED;
    state.approval = {
      approved: !!opts.approved,
      approver: approver,
      note: sanitizeText(opts.note, LIMITS.medium),
      decidedAt: opts.now || new Date().toISOString()
    };
    pushLog(state, 'approval_decision', { status: state.status, approved: !!opts.approved, approver: approver });
    return { halted: false, status: state.status };
  }

  // 승인된 결과에서만 최종 산출물을 꺼낸다.
  function requireApproved(state) {
    if (!state || state.status !== STATUS.APPROVED || state.finalVersion === null) {
      throw new ApprovalRequiredError(
        'APPROVAL_REQUIRED',
        '최종 산출물은 사용자 명시 승인(APPROVED) 후에만 열 수 있습니다. (현재=' + (state && state.status) + ')'
      );
    }
    return state.finalVersion;
  }

  // ---------------------------------------------------------------------
  // 프로젝트 상태 · 검증
  // ---------------------------------------------------------------------
  function nowIso() { return new Date().toISOString(); }

  function createEmptyProject() {
    return {
      schema: SCHEMA,
      createdAt: nowIso(),
      updatedAt: nowIso(),
      meta: { title: '', author: '', syntheticOnly: true },
      stop: false,
      step1: { topic: '', targetUser: '', observation: '', evidence: [] },
      step2: { who: '', need: '', insight: '', statement: '' },
      step3: {
        criteria: [
          { id: 'c1', name: '문제 적합성', weight: 3 },
          { id: 'c2', name: '실현 가능성', weight: 3 },
          { id: 'c3', name: '차별성', weight: 2 },
          { id: 'c4', name: '비용 효율', weight: 2 }
        ],
        ideas: [
          { id: 'i1', title: '', desc: '', scores: {} },
          { id: 'i2', title: '', desc: '', scores: {} },
          { id: 'i3', title: '', desc: '', scores: {} }
        ],
        chosenIdeaId: '',
        result: null
      },
      step4: { similar: [], objections: [] },
      step5: { requirements: [], assignments: [] },
      step6: {
        problemId: '',
        features: [],
        artifactKey: '',
        custom: { title: '', intro: '', submitLabel: '제출', successMessage: '접수되었습니다. (로컬 시제품)', fields: [] },
        artifact: { key: '', html: '', md: '' }
      },
      step7: { reviews: [] },
      step8: { loop: null, pendingFix: null, versionArtifacts: {} },
      step9: { lastExportAt: '' }
    };
  }

  function isPlainObject(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }
  function isMissing(v) { return v === undefined || v === null; }
  function shapeError(path, message) {
    throw new StudioError('INVALID_PROJECT', '프로젝트 JSON 형식이 잘못되었습니다: ' + path + ' — ' + message);
  }
  function checkStringField(obj, key, path) {
    var v = obj[key];
    if (isMissing(v)) { return; }
    if (typeof v !== 'string') { shapeError(path + '.' + key, '문자열이어야 합니다.'); }
  }
  function checkStringArray(v, path, maxItems) {
    if (isMissing(v)) { return; }
    if (!Array.isArray(v)) { shapeError(path, '문자열 배열이어야 합니다.'); }
    if (maxItems && v.length > maxItems) { shapeError(path, '항목이 너무 많습니다(최대 ' + maxItems + '개).'); }
    for (var i = 0; i < v.length; i++) {
      if (typeof v[i] !== 'string') { shapeError(path + '[' + i + ']', '문자열이어야 합니다.'); }
    }
  }
  function checkObjectArray(v, path, maxItems) {
    if (isMissing(v)) { return; }
    if (!Array.isArray(v)) { shapeError(path, '배열이어야 합니다.'); }
    if (maxItems && v.length > maxItems) { shapeError(path, '항목이 너무 많습니다(최대 ' + maxItems + '개).'); }
    for (var i = 0; i < v.length; i++) {
      if (!isPlainObject(v[i])) { shapeError(path + '[' + i + ']', '객체여야 합니다.'); }
    }
  }
  function isStringArrayOf(v, maxItems) {
    if (!Array.isArray(v)) { return false; }
    if (maxItems && v.length > maxItems) { return false; }
    for (var i = 0; i < v.length; i++) {
      if (typeof v[i] !== 'string' || v[i].length > 500) { return false; }
    }
    return true;
  }

  // step3 가중 평가 결과의 형식 검사 — 형식이 어긋나면 결과를 버리고(null) 재계산을 안내한다.
  function isValidIdeaResultShape(res) {
    if (!isPlainObject(res)) { return false; }
    if (typeof res.formula !== 'string') { return false; }
    if (typeof res.totalWeight !== 'number' || !isFinite(res.totalWeight)) { return false; }
    if (typeof res.winnerIndex !== 'number' || !isFinite(res.winnerIndex)) { return false; }
    if (typeof res.winnerTitle !== 'string') { return false; }
    if (typeof res.winnerPercent !== 'number' || !isFinite(res.winnerPercent)) { return false; }
    if (!isMissing(res.tie) && typeof res.tie !== 'boolean') { return false; }
    if (!Array.isArray(res.rows) || res.rows.length > 10) { return false; }
    if (!Array.isArray(res.ranking) || res.ranking.length > 10) { return false; }
    for (var i = 0; i < res.rows.length; i++) {
      var r = res.rows[i];
      if (!isPlainObject(r)) { return false; }
      if (typeof r.index !== 'number' || typeof r.rank !== 'number') { return false; }
      if (typeof r.title !== 'string') { return false; }
      if (typeof r.percent !== 'number' || typeof r.rawScore !== 'number' || typeof r.maxScore !== 'number') { return false; }
      if (!Array.isArray(r.breakdown) || r.breakdown.length > 16) { return false; }
      for (var b = 0; b < r.breakdown.length; b++) {
        var bd = r.breakdown[b];
        if (!isPlainObject(bd)) { return false; }
        if (typeof bd.name !== 'string' || typeof bd.weight !== 'number' || typeof bd.score !== 'number' || typeof bd.contrib !== 'number') { return false; }
      }
    }
    for (var k = 0; k < res.ranking.length; k++) {
      var q = res.ranking[k];
      if (!isPlainObject(q)) { return false; }
      if (typeof q.index !== 'number' || typeof q.title !== 'string' || typeof q.percent !== 'number' || typeof q.rank !== 'number') { return false; }
    }
    return true;
  }

  // 외부 JSON 불러오기 검증 — 스키마·필수 구조·중첩 타입이 다르면 거부한다(fail-closed, L-03/L-04).
  function validateProjectShape(p) {
    if (!isPlainObject(p)) { throw new StudioError('INVALID_PROJECT', '프로젝트 JSON이 객체가 아닙니다.'); }
    if (p.schema !== SCHEMA) {
      throw new StudioError('INVALID_PROJECT', '지원하지 않는 스키마입니다: ' + String(p.schema));
    }
    var required = ['step1', 'step2', 'step3', 'step4', 'step5', 'step6', 'step7', 'step8', 'step9', 'meta'];
    for (var i = 0; i < required.length; i++) {
      if (!isPlainObject(p[required[i]])) {
        throw new StudioError('INVALID_PROJECT', '필수 구역이 없습니다: ' + required[i]);
      }
    }
    // meta
    checkStringField(p.meta, 'title', 'meta');
    checkStringField(p.meta, 'author', 'meta');
    // step1
    ['topic', 'targetUser', 'observation'].forEach(function (k) { checkStringField(p.step1, k, 'step1'); });
    checkStringArray(p.step1.evidence, 'step1.evidence', IMPORT_LIMITS.evidence);
    // step2
    ['who', 'need', 'insight', 'statement'].forEach(function (k) { checkStringField(p.step2, k, 'step2'); });
    // step3
    if (!Array.isArray(p.step3.criteria) || !Array.isArray(p.step3.ideas)) {
      throw new StudioError('INVALID_PROJECT', 'step3 기준/아이디어 형식이 잘못되었습니다.');
    }
    if (p.step3.criteria.length > IMPORT_LIMITS.criteria) { shapeError('step3.criteria', '평가 기준은 최대 8개까지입니다.'); }
    if (p.step3.ideas.length > 3) { shapeError('step3.ideas', '아이디어는 최대 3개까지입니다.'); }
    checkObjectArray(p.step3.criteria, 'step3.criteria', IMPORT_LIMITS.criteria);
    checkObjectArray(p.step3.ideas, 'step3.ideas', 3);
    for (var c = 0; c < p.step3.criteria.length; c++) {
      var cr = p.step3.criteria[c];
      checkStringField(cr, 'name', 'step3.criteria[' + c + ']');
      if (!isMissing(cr.id) && typeof cr.id !== 'string' && typeof cr.id !== 'number') { shapeError('step3.criteria[' + c + '].id', '문자열이어야 합니다.'); }
      if (!isMissing(cr.weight) && typeof cr.weight !== 'number' && typeof cr.weight !== 'string') { shapeError('step3.criteria[' + c + '].weight', '숫자 또는 문자열이어야 합니다.'); }
    }
    for (var id = 0; id < p.step3.ideas.length; id++) {
      var idea = p.step3.ideas[id];
      checkStringField(idea, 'title', 'step3.ideas[' + id + ']');
      checkStringField(idea, 'desc', 'step3.ideas[' + id + ']');
      if (!isMissing(idea.id) && typeof idea.id !== 'string' && typeof idea.id !== 'number') { shapeError('step3.ideas[' + id + '].id', '문자열이어야 합니다.'); }
      if (!isMissing(idea.scores)) {
        if (!isPlainObject(idea.scores)) { shapeError('step3.ideas[' + id + '].scores', '객체여야 합니다.'); }
        var skeys = Object.keys(idea.scores);
        for (var sk = 0; sk < skeys.length; sk++) {
          var sv = idea.scores[skeys[sk]];
          if (!isMissing(sv) && typeof sv !== 'number' && typeof sv !== 'string') { shapeError('step3.ideas[' + id + '].scores.' + skeys[sk], '숫자 또는 문자열이어야 합니다.'); }
        }
      }
    }
    checkStringField(p.step3, 'chosenIdeaId', 'step3');
    if (!isMissing(p.step3.result) && !isPlainObject(p.step3.result)) { shapeError('step3.result', '객체 또는 null이어야 합니다.'); }
    // step4
    checkObjectArray(p.step4.similar, 'step4.similar', IMPORT_LIMITS.similar);
    if (Array.isArray(p.step4.similar)) {
      for (var a = 0; a < p.step4.similar.length; a++) {
        var similarItem = p.step4.similar[a];
        ['name', 'what', 'difference'].forEach(function (k) { checkStringField(similarItem, k, 'step4.similar[' + a + ']'); });
      }
    }
    checkObjectArray(p.step4.objections, 'step4.objections', IMPORT_LIMITS.objections);
    if (Array.isArray(p.step4.objections)) {
      for (var b2 = 0; b2 < p.step4.objections.length; b2++) {
        var objItem = p.step4.objections[b2];
        ['objection', 'response'].forEach(function (k) { checkStringField(objItem, k, 'step4.objections[' + b2 + ']'); });
      }
    }
    // step5
    checkObjectArray(p.step5.requirements, 'step5.requirements', IMPORT_LIMITS.requirements);
    if (Array.isArray(p.step5.requirements)) {
      for (var rq = 0; rq < p.step5.requirements.length; rq++) {
        var reqItem = p.step5.requirements[rq];
        ['text', 'acceptance'].forEach(function (k) { checkStringField(reqItem, k, 'step5.requirements[' + rq + ']'); });
      }
    }
    validateAssignmentsShape(p.step5);
    // step6
    checkStringField(p.step6, 'problemId', 'step6');
    checkStringField(p.step6, 'artifactKey', 'step6');
    checkStringArray(p.step6.features, 'step6.features', 64);
    if (!isMissing(p.step6.artifact)) {
      if (!isPlainObject(p.step6.artifact)) { shapeError('step6.artifact', '객체여야 합니다.'); }
      ['key', 'html', 'md'].forEach(function (k) { checkStringField(p.step6.artifact, k, 'step6.artifact'); });
    }
    if (!isMissing(p.step6.custom)) {
      if (!isPlainObject(p.step6.custom)) { shapeError('step6.custom', '객체여야 합니다.'); }
      ['title', 'intro', 'submitLabel', 'successMessage'].forEach(function (k) { checkStringField(p.step6.custom, k, 'step6.custom'); });
      if (!isMissing(p.step6.custom.fields)) {
        checkObjectArray(p.step6.custom.fields, 'step6.custom.fields', IMPORT_LIMITS.customFields);
        for (var f = 0; f < p.step6.custom.fields.length; f++) {
          var fld = p.step6.custom.fields[f];
          checkStringField(fld, 'label', 'step6.custom.fields[' + f + ']');
          checkStringField(fld, 'type', 'step6.custom.fields[' + f + ']');
          if (!isMissing(fld.required) && typeof fld.required !== 'boolean') { shapeError('step6.custom.fields[' + f + '].required', '불리언이어야 합니다.'); }
          if (!isMissing(fld.options) && !Array.isArray(fld.options) && typeof fld.options !== 'string') { shapeError('step6.custom.fields[' + f + '].options', '문자열 배열이어야 합니다.'); }
          if (Array.isArray(fld.options)) {
            for (var oi = 0; oi < fld.options.length; oi++) {
              if (typeof fld.options[oi] !== 'string') { shapeError('step6.custom.fields[' + f + '].options[' + oi + ']', '문자열이어야 합니다.'); }
            }
          }
        }
      }
    }
    // step7
    if (!Array.isArray(p.step7.reviews)) {
      throw new StudioError('INVALID_PROJECT', 'step7.reviews 형식이 잘못되었습니다.');
    }
    if (p.step7.reviews.length > IMPORT_LIMITS.reviews) { shapeError('step7.reviews', '검토 기록이 너무 많습니다(최대 ' + IMPORT_LIMITS.reviews + '개).'); }
    for (var rv = 0; rv < p.step7.reviews.length; rv++) {
      var review = p.step7.reviews[rv];
      if (!isPlainObject(review)) { shapeError('step7.reviews[' + rv + ']', '객체여야 합니다.'); }
      checkStringField(review, 'reviewer', 'step7.reviews[' + rv + ']');
      checkStringField(review, 'note', 'step7.reviews[' + rv + ']');
      checkStringField(review, 'ts', 'step7.reviews[' + rv + ']');
      if (!isMissing(review.score) && typeof review.score !== 'number') { shapeError('step7.reviews[' + rv + '].score', '숫자여야 합니다.'); }
      if (!isMissing(review.passed) && typeof review.passed !== 'boolean') { shapeError('step7.reviews[' + rv + '].passed', '불리언이어야 합니다.'); }
      if (!isMissing(review.version) && typeof review.version !== 'number') { shapeError('step7.reviews[' + rv + '].version', '숫자여야 합니다.'); }
      checkObjectArray(review.defects, 'step7.reviews[' + rv + '].defects', IMPORT_LIMITS.defects);
      if (Array.isArray(review.defects)) {
        for (var df = 0; df < review.defects.length; df++) {
          var defItem = review.defects[df];
          ['criterionId', 'severity', 'summary', 'hint'].forEach(function (k) { checkStringField(defItem, k, 'step7.reviews[' + rv + '].defects[' + df + ']'); });
        }
      }
    }
    // step8
    if (!isMissing(p.step8.loop) && !isPlainObject(p.step8.loop)) { shapeError('step8.loop', '객체 또는 null이어야 합니다.'); }
    if (!isMissing(p.step8.pendingFix)) {
      if (!isPlainObject(p.step8.pendingFix)) { shapeError('step8.pendingFix', '객체 또는 null이어야 합니다.'); }
      var pf = p.step8.pendingFix;
      checkStringArray(pf.requestedDefectIds, 'step8.pendingFix.requestedDefectIds', IMPORT_LIMITS.changes);
      checkStringArray(pf.claimedFixedIds, 'step8.pendingFix.claimedFixedIds', IMPORT_LIMITS.changes);
      checkStringArray(pf.changes, 'step8.pendingFix.changes', IMPORT_LIMITS.changes);
      checkStringArray(pf.candidateFeatures, 'step8.pendingFix.candidateFeatures', 64);
      checkStringField(pf, 'candidateKey', 'step8.pendingFix');
    }
    if (!isMissing(p.step8.versionArtifacts)) {
      if (!isPlainObject(p.step8.versionArtifacts)) { shapeError('step8.versionArtifacts', '객체여야 합니다.'); }
      var vkeys = Object.keys(p.step8.versionArtifacts);
      if (vkeys.length > MAX_ROUNDS) { shapeError('step8.versionArtifacts', '버전 산출물은 최대 ' + MAX_ROUNDS + '개입니다.'); }
      for (var vi = 0; vi < vkeys.length; vi++) {
        if (!/^[1-9]$/.test(vkeys[vi]) || Number(vkeys[vi]) > MAX_ROUNDS) { shapeError('step8.versionArtifacts', '버전 번호(1~' + MAX_ROUNDS + ') 키가 아닙니다: ' + vkeys[vi].slice(0, 20)); }
        var snap = p.step8.versionArtifacts[vkeys[vi]];
        if (!isPlainObject(snap)) { shapeError('step8.versionArtifacts.' + vkeys[vi], '객체여야 합니다.'); }
        ['key', 'html', 'md'].forEach(function (k) { checkStringField(snap, k, 'step8.versionArtifacts.' + vkeys[vi]); });
      }
    }
    // step9
    checkStringField(p.step9, 'lastExportAt', 'step9');
    return true;
  }

  // 불러온 라운드 기록 1건을 검증·정규화한다(L-05 — 기록 형식·0원 비용·순번 강제).
  function sanitizeImportedRound(rec, index) {
    var path = 'step8.loop.rounds[' + index + ']';
    if (!isPlainObject(rec)) { shapeError(path, '객체여야 합니다.'); }
    var version = index + 1;
    if (rec.version !== version || rec.roundNo !== version) { shapeError(path + '.version', '버전 번호가 순서와 맞지 않습니다.'); }
    if (rec.producedBy !== 'draft' && rec.producedBy !== 'fix') { shapeError(path + '.producedBy', 'draft 또는 fix여야 합니다.'); }
    if (version === 1 && rec.producedBy !== 'draft') { shapeError(path + '.producedBy', 'v1은 draft여야 합니다.'); }
    if (version > 1 && rec.producedBy !== 'fix') { shapeError(path + '.producedBy', 'v2 이후는 fix여야 합니다.'); }
    if (!isStringArrayOf(rec.requestedDefectIds, IMPORT_LIMITS.changes)) { shapeError(path + '.requestedDefectIds', '문자열 배열이어야 합니다.'); }
    if (!isStringArrayOf(rec.claimedFixedIds, IMPORT_LIMITS.changes)) { shapeError(path + '.claimedFixedIds', '문자열 배열이어야 합니다.'); }
    if (!isStringArrayOf(rec.changes, IMPORT_LIMITS.changes)) { shapeError(path + '.changes', '문자열 배열이어야 합니다.'); }
    if (!isStringArrayOf(rec.regressions, IMPORT_LIMITS.changes)) { shapeError(path + '.regressions', '문자열 배열이어야 합니다.'); }
    if (rec.costKrw !== 0) { shapeError(path + '.costKrw', '비용은 0원만 허용됩니다(0원 고정 정책).'); }
    if (!isPlainObject(rec.evaluation)) { shapeError(path + '.evaluation', '객체여야 합니다.'); }
    if (!isMissing(rec.evaluation.defects) && !Array.isArray(rec.evaluation.defects)) { shapeError(path + '.evaluation.defects', '배열이어야 합니다.'); }
    if (Array.isArray(rec.evaluation.defects) && rec.evaluation.defects.length > IMPORT_LIMITS.defects) {
      shapeError(path + '.evaluation.defects', '결함 항목이 너무 많습니다(최대 ' + IMPORT_LIMITS.defects + '개).');
    }
    var evaluation;
    try { evaluation = normalizeEvaluation(rec.evaluation); }
    catch (e) { throw new StudioError('INVALID_PROJECT', '프로젝트 JSON 형식이 잘못되었습니다: ' + path + '.evaluation — ' + (e && e.message ? e.message : String(e))); }
    return {
      version: version,
      roundNo: version,
      producedBy: rec.producedBy,
      requestedDefectIds: rec.requestedDefectIds.slice(),
      claimedFixedIds: rec.claimedFixedIds.slice(),
      changes: rec.changes.map(function (x) { return sanitizeText(x, LIMITS.medium); }),
      evaluation: evaluation,
      regressions: rec.regressions.slice(),
      degraded: rec.degraded === true,
      rolledBack: rec.rolledBack === true,
      effectivePassed: rec.effectivePassed === true,
      costKrw: 0,
      artifactKey: typeof rec.artifactKey === 'string' ? rec.artifactKey : ''
    };
  }

  // 불러온 step8.loop는 신뢰하지 않고 다시 검증·정규화한다(L-05).
  // - 정책: maxRounds 1..3, maxFixesPerRound 1..3(normalizePolicy가 하드 상한 강제), 예산·회차 비용 0원 고정(그 외 거부)
  // - 라운드 기록: 1..3 순번·평가 형식·0원 비용 검증(위반 시 거부)
  // - 상태·카운터·버전 범위: 허용값과 기록과의 교차 검증
  // - 승인: 외부에서 주입된 APPROVED는 신뢰하지 않고 AWAITING_APPROVAL(승인 게이트 재확인)로 되돌리고 approval을 비우고 recheckRequired=true로 표시
  function sanitizeImportedLoop(input) {
    if (input === null || input === undefined) { return null; }
    if (!isPlainObject(input)) { shapeError('step8.loop', '객체 또는 null이어야 합니다.'); }
    if (!isPlainObject(input.policy)) { shapeError('step8.loop.policy', '객체여야 합니다.'); }
    var policy;
    try { policy = normalizePolicy(input.policy); }
    catch (e) { throw new StudioError('INVALID_PROJECT', '프로젝트 JSON 형식이 잘못되었습니다: step8.loop.policy — ' + (e && e.message ? e.message : String(e))); }
    if (policy.budgetLimitKrw !== 0 || policy.roundCostKrw !== 0) {
      shapeError('step8.loop.policy', '0원 고정 정책 위반(예산·회차 비용은 0이어야 합니다).');
    }
    if (!Array.isArray(input.rounds)) { shapeError('step8.loop.rounds', '배열이어야 합니다.'); }
    if (input.rounds.length > MAX_ROUNDS) { shapeError('step8.loop.rounds', '라운드 기록은 최대 ' + MAX_ROUNDS + '개입니다.'); }
    if (input.rounds.length > policy.maxRounds) { shapeError('step8.loop.rounds', '라운드 기록 수가 정책의 최대 라운드(' + policy.maxRounds + ')를 넘습니다.'); }
    var rounds = [];
    for (var i = 0; i < input.rounds.length; i++) { rounds.push(sanitizeImportedRound(input.rounds[i], i)); }
    var statuses = [STATUS.RUNNING, STATUS.AWAITING_APPROVAL, STATUS.APPROVED, STATUS.REJECTED, STATUS.HALTED_STOP, STATUS.HALTED_BUDGET];
    if (statuses.indexOf(input.status) < 0) { shapeError('step8.loop.status', '허용되지 않는 상태입니다: ' + String(input.status).slice(0, 40)); }
    var outcomes = ['', OUTCOME.PASS, OUTCOME.MAX_ROUNDS, OUTCOME.STOP, OUTCOME.BUDGET];
    if (outcomes.indexOf(input.outcome) < 0) { shapeError('step8.loop.outcome', '허용되지 않는 종료 사유입니다.'); }
    if (input.status === STATUS.RUNNING && input.outcome === OUTCOME.PASS) { shapeError('step8.loop.outcome', 'RUNNING 상태에서는 종료 사유 PASS를 쓸 수 없습니다.'); }
    if (input.roundsRun !== undefined && input.roundsRun !== rounds.length) { shapeError('step8.loop.roundsRun', '라운드 기록 수와 일치하지 않습니다.'); }
    var expectedRevisions = rounds.length > 0 ? rounds.length - 1 : 0;
    if (input.revisionCount !== undefined && input.revisionCount !== expectedRevisions) { shapeError('step8.loop.revisionCount', '라운드 기록과 일치하지 않습니다.'); }
    var expectedRollbacks = 0;
    var expectedRegressions = 0;
    for (var r = 0; r < rounds.length; r++) {
      if (rounds[r].rolledBack) { expectedRollbacks += 1; }
      expectedRegressions += rounds[r].regressions.length;
    }
    if (input.rollbackCount !== undefined && input.rollbackCount !== expectedRollbacks) { shapeError('step8.loop.rollbackCount', '라운드 기록과 일치하지 않습니다.'); }
    if (input.regressionCount !== undefined && input.regressionCount !== expectedRegressions) { shapeError('step8.loop.regressionCount', '라운드 기록과 일치하지 않습니다.'); }
    if (input.totalCostKrw !== undefined && input.totalCostKrw !== 0) { shapeError('step8.loop.totalCostKrw', '비용은 0원만 허용됩니다(0원 고정 정책).'); }
    function versionOrNull(v, name) {
      if (v === null || v === undefined) { return null; }
      if (typeof v !== 'number' || Math.floor(v) !== v || v < 1 || v > rounds.length) {
        shapeError('step8.loop.' + name, '라운드 기록 범위를 벗어났습니다.');
      }
      return v;
    }
    var bestVersion = versionOrNull(input.bestVersion, 'bestVersion');
    var finalVersion = versionOrNull(input.finalVersion, 'finalVersion');
    if (finalVersion !== null && rounds[finalVersion - 1] && rounds[finalVersion - 1].rolledBack) {
      shapeError('step8.loop.finalVersion', '롤백된 버전은 최종 버전이 될 수 없습니다.');
    }
    if (!isStringArrayOf(input.pendingDefectIds, IMPORT_LIMITS.changes)) { shapeError('step8.loop.pendingDefectIds', '문자열 배열이어야 합니다.'); }
    if (!isStringArrayOf(input.fixedEver, IMPORT_LIMITS.changes)) { shapeError('step8.loop.fixedEver', '문자열 배열이어야 합니다.'); }
    if (!isStringArrayOf(input.baselineDefectIds, IMPORT_LIMITS.changes)) { shapeError('step8.loop.baselineDefectIds', '문자열 배열이어야 합니다.'); }
    if (!Array.isArray(input.log)) { shapeError('step8.loop.log', '배열이어야 합니다.'); }
    if (input.log.length > IMPORT_LIMITS.log) { shapeError('step8.loop.log', '로그가 너무 많습니다(최대 ' + IMPORT_LIMITS.log + '개).'); }
    var logOut = [];
    for (var li = 0; li < input.log.length; li++) {
      if (!isPlainObject(input.log[li])) { shapeError('step8.loop.log[' + li + ']', '객체여야 합니다.'); }
      logOut.push(JSON.parse(JSON.stringify(input.log[li])));
    }
    if (!isMissing(input.haltReason) && typeof input.haltReason !== 'string') { shapeError('step8.loop.haltReason', '문자열 또는 null이어야 합니다.'); }
    var defectsFixed = (typeof input.defectsFixedTotal === 'number' && Math.floor(input.defectsFixedTotal) === input.defectsFixedTotal && input.defectsFixedTotal >= 0 && input.defectsFixedTotal <= 1000) ? input.defectsFixedTotal : 0;

    // 상태-기록 정합성
    if (rounds.length === 0 && (input.status === STATUS.AWAITING_APPROVAL || input.status === STATUS.APPROVED || input.status === STATUS.REJECTED)) {
      shapeError('step8.loop.status', '라운드 기록 없이 ' + input.status + ' 상태일 수 없습니다.');
    }
    if (input.status === STATUS.AWAITING_APPROVAL || input.status === STATUS.APPROVED || input.status === STATUS.REJECTED) {
      if (finalVersion === null) { shapeError('step8.loop.finalVersion', '승인 단계 상태에는 최종 버전이 있어야 합니다.'); }
      if (input.outcome !== OUTCOME.PASS && input.outcome !== OUTCOME.MAX_ROUNDS) { shapeError('step8.loop.outcome', '승인 단계 상태의 종료 사유가 PASS/MAX_ROUNDS가 아닙니다.'); }
    }
    if (rounds.length > 0 && input.status === STATUS.RUNNING && rounds.length >= policy.maxRounds) {
      shapeError('step8.loop.status', '최대 라운드에 도달한 기록은 RUNNING일 수 없습니다.');
    }
    // P3(RP-055 P3-B): outcome PASS는 실제 통과 라운드(평가자 passed·결함 0·회귀 0)만 가리킬 수 있다.
    if (input.outcome === OUTCOME.PASS) {
      if (finalVersion === null) { shapeError('step8.loop.finalVersion', 'PASS 종료 사유에는 최종 버전이 있어야 합니다.'); }
      var passRound = rounds[finalVersion - 1];
      if (!passRound || passRound.evaluation.passed !== true ||
          passRound.evaluation.defects.length !== 0 || passRound.regressions.length !== 0) {
        shapeError('step8.loop.outcome', 'PASS 종료 사유는 평가 통과(passed)·결함 0·회귀 0인 최종 라운드와 함께여야 합니다.');
      }
    }
    // P3(RP-055 P3-B): 진행 중·중단 상태에는 승인 기록이 있을 수 없다(승인은 AWAITING_APPROVAL에서만).
    if (input.status === STATUS.RUNNING || input.status === STATUS.HALTED_STOP || input.status === STATUS.HALTED_BUDGET) {
      if (!isMissing(input.approval)) { shapeError('step8.loop.approval', input.status + ' 상태에는 승인 기록이 있을 수 없습니다.'); }
    }

    var approvalOut = null;
    if (!isMissing(input.approval)) {
      if (!isPlainObject(input.approval)) { shapeError('step8.loop.approval', '객체 또는 null이어야 합니다.'); }
      if (typeof input.approval.approver !== 'string' || !input.approval.approver.trim()) { shapeError('step8.loop.approval.approver', '승인자 이름이 비어 있습니다.'); }
      if (typeof input.approval.approved !== 'boolean') { shapeError('step8.loop.approval.approved', '불리언이어야 합니다.'); }
      approvalOut = {
        approved: input.approval.approved,
        approver: sanitizeText(input.approval.approver, 100),
        note: typeof input.approval.note === 'string' ? sanitizeText(input.approval.note, LIMITS.medium) : '',
        decidedAt: typeof input.approval.decidedAt === 'string' ? input.approval.decidedAt : ''
      };
    }

    var loop = {
      policy: policy,
      status: input.status,
      outcome: input.outcome,
      rounds: rounds,
      roundsRun: rounds.length,
      revisionCount: expectedRevisions,
      defectsFixedTotal: defectsFixed,
      rollbackCount: expectedRollbacks,
      regressionCount: expectedRegressions,
      bestVersion: bestVersion,
      finalVersion: finalVersion,
      approval: approvalOut,
      haltReason: typeof input.haltReason === 'string' ? sanitizeText(input.haltReason, LIMITS.short) : null,
      totalCostKrw: 0,
      pendingDefectIds: input.pendingDefectIds.slice(),
      fixedEver: input.fixedEver.slice(),
      baselineDefectIds: input.baselineDefectIds.slice(),
      log: logOut,
      recheckRequired: false
    };

    // 외부에서 불러온 승인(APPROVED)은 신뢰하지 않는다 — 승인 게이트 재확인 상태로 되돌린다.
    if (loop.status === STATUS.APPROVED) {
      loop.status = STATUS.AWAITING_APPROVAL;
      loop.approval = null;
      loop.recheckRequired = true;
    } else if (loop.status === STATUS.AWAITING_APPROVAL) {
      if (loop.approval) { loop.approval = null; }
      // P3(RP-055 P3-B): 외부/재불러오기 JSON의 recheckRequired:true(재확인 필요 표시)를 보존한다.
      loop.recheckRequired = input.recheckRequired === true;
    } else if (loop.status === STATUS.REJECTED) {
      if (!loop.approval || loop.approval.approved !== false) { shapeError('step8.loop.approval', '거절 상태에는 거절 기록이 있어야 합니다.'); }
    } else if (loop.approval) {
      loop.approval = null;
    }
    return loop;
  }

  function fillString(obj, key, def) {
    return (obj && typeof obj[key] === 'string') ? obj[key] : (def === undefined ? '' : def);
  }
  function fillStringArray(arr, maxItems) {
    if (!Array.isArray(arr)) { return []; }
    var out = [];
    for (var i = 0; i < arr.length && i < (maxItems || arr.length); i++) { out.push(arr[i]); }
    return out;
  }
  function normalizeNamedObjects(arr, fields) {
    var out = [];
    if (!Array.isArray(arr)) { return out; }
    for (var i = 0; i < arr.length; i++) {
      var item = {};
      for (var f = 0; f < fields.length; f++) { item[fields[f]] = fillString(arr[i], fields[f]); }
      out.push(item);
    }
    return out;
  }

  // 불러온 프로젝트를 빈 프로젝트 기본값 위에 안전하게 정규화한다.
  // (누락 필드 기본값 보완 · 중첩 타입은 validateProjectShape에서 엄격 검증 · step8.loop는 재검증/승인 리셋)
  function normalizeProject(input) {
    validateProjectShape(input);
    var base = createEmptyProject();
    var src = JSON.parse(JSON.stringify(input));
    var out = createEmptyProject();
    out.schema = SCHEMA;
    out.createdAt = (typeof src.createdAt === 'string' && src.createdAt) ? src.createdAt : base.createdAt;
    out.updatedAt = (typeof src.updatedAt === 'string' && src.updatedAt) ? src.updatedAt : base.updatedAt;
    out.stop = src.stop === true;
    out.meta = {
      title: fillString(src.meta, 'title'),
      author: fillString(src.meta, 'author'),
      syntheticOnly: true
    };
    out.step1 = {
      topic: fillString(src.step1, 'topic'),
      targetUser: fillString(src.step1, 'targetUser'),
      observation: fillString(src.step1, 'observation'),
      evidence: fillStringArray(src.step1.evidence, IMPORT_LIMITS.evidence)
    };
    out.step2 = {
      who: fillString(src.step2, 'who'),
      need: fillString(src.step2, 'need'),
      insight: fillString(src.step2, 'insight'),
      statement: fillString(src.step2, 'statement')
    };
    // step3
    var criteria = [];
    for (var ci = 0; ci < src.step3.criteria.length; ci++) {
      var c = src.step3.criteria[ci];
      var cid = (isMissing(c.id) || String(c.id) === '') ? ('c' + (ci + 1)) : String(c.id);
      var w = (c.weight === undefined || c.weight === null) ? '' : c.weight;
      criteria.push({ id: sanitizeText(cid, 40) || ('c' + (ci + 1)), name: fillString(c, 'name'), weight: w });
    }
    if (criteria.length === 0) { criteria = JSON.parse(JSON.stringify(base.step3.criteria)); }
    var ideas = [];
    for (var ii = 0; ii < 3; ii++) {
      var srcIdea = src.step3.ideas[ii] || {};
      var scores = Object.create(null);
      if (isPlainObject(srcIdea.scores)) {
        var skeys = Object.keys(srcIdea.scores);
        for (var si = 0; si < skeys.length; si++) {
          var sv = srcIdea.scores[skeys[si]];
          if (typeof sv === 'number' || typeof sv === 'string') { scores[skeys[si]] = sv; }
        }
      }
      ideas.push({
        id: (isMissing(srcIdea.id) || String(srcIdea.id) === '') ? ('i' + (ii + 1)) : String(srcIdea.id),
        title: fillString(srcIdea, 'title'),
        desc: fillString(srcIdea, 'desc'),
        scores: scores
      });
    }
    out.step3 = {
      criteria: criteria,
      ideas: ideas,
      chosenIdeaId: fillString(src.step3, 'chosenIdeaId'),
      result: (src.step3.result && isValidIdeaResultShape(src.step3.result)) ? src.step3.result : null
    };
    out.step4 = {
      similar: normalizeNamedObjects(src.step4.similar, ['name', 'what', 'difference']),
      objections: normalizeNamedObjects(src.step4.objections, ['objection', 'response'])
    };
    out.step5 = {
      requirements: normalizeNamedObjects(src.step5.requirements, ['text', 'acceptance']),
      assignments: normalizeAssignments(src.step5.assignments)
    };
    // step6
    var customSrc = isPlainObject(src.step6.custom) ? src.step6.custom : {};
    var customFields = [];
    var srcFields = Array.isArray(customSrc.fields) ? customSrc.fields : [];
    for (var fi = 0; fi < srcFields.length && fi < IMPORT_LIMITS.customFields; fi++) {
      var f0 = srcFields[fi];
      var opts = [];
      if (Array.isArray(f0.options)) { opts = f0.options.slice(0, 50); }
      else if (typeof f0.options === 'string') { opts = f0.options.split(',').map(function (x) { return x.trim(); }).filter(Boolean); }
      customFields.push({
        label: fillString(f0, 'label'),
        type: FIELD_TYPES.indexOf(f0.type) >= 0 ? f0.type : 'text',
        required: f0.required === true,
        options: opts
      });
    }
    var artSrc = isPlainObject(src.step6.artifact) ? src.step6.artifact : {};
    out.step6 = {
      problemId: fillString(src.step6, 'problemId'),
      features: fillStringArray(src.step6.features, 64),
      artifactKey: fillString(src.step6, 'artifactKey'),
      custom: {
        title: fillString(customSrc, 'title'),
        intro: fillString(customSrc, 'intro'),
        submitLabel: fillString(customSrc, 'submitLabel') || base.step6.custom.submitLabel,
        successMessage: fillString(customSrc, 'successMessage') || base.step6.custom.successMessage,
        fields: customFields
      },
      artifact: { key: fillString(artSrc, 'key'), html: fillString(artSrc, 'html'), md: fillString(artSrc, 'md') }
    };
    // step7
    var reviews = [];
    for (var ri = 0; ri < src.step7.reviews.length; ri++) {
      var rv = src.step7.reviews[ri];
      var defects = [];
      if (Array.isArray(rv.defects)) {
        for (var di = 0; di < rv.defects.length; di++) {
          var d0 = rv.defects[di];
          defects.push({
            criterionId: fillString(d0, 'criterionId'),
            severity: SEVERITIES.indexOf(d0.severity) >= 0 ? d0.severity : 'major',
            summary: fillString(d0, 'summary'),
            hint: fillString(d0, 'hint')
          });
        }
      }
      reviews.push({
        reviewer: fillString(rv, 'reviewer'),
        score: (typeof rv.score === 'number' && isFinite(rv.score)) ? rv.score : 0,
        passed: rv.passed === true,
        defects: defects,
        note: fillString(rv, 'note'),
        ts: fillString(rv, 'ts'),
        version: (typeof rv.version === 'number' && isFinite(rv.version)) ? rv.version : null
      });
    }
    out.step7 = { reviews: reviews };
    // step8
    var vaOut = {};
    if (isPlainObject(src.step8.versionArtifacts)) {
      var vaKeys = Object.keys(src.step8.versionArtifacts);
      for (var vk = 0; vk < vaKeys.length; vk++) {
        var vkey = vaKeys[vk];
        if (!/^[1-9]$/.test(vkey) || Number(vkey) > MAX_ROUNDS) { continue; }
        var sn = src.step8.versionArtifacts[vkey];
        vaOut[vkey] = { key: fillString(sn, 'key'), html: fillString(sn, 'html'), md: fillString(sn, 'md') };
      }
    }
    var loopOut = sanitizeImportedLoop(src.step8.loop);
    var pfOut = null;
    if (loopOut && loopOut.status === STATUS.RUNNING && isPlainObject(src.step8.pendingFix)) {
      pfOut = {
        requestedDefectIds: fillStringArray(src.step8.pendingFix.requestedDefectIds, IMPORT_LIMITS.changes),
        claimedFixedIds: fillStringArray(src.step8.pendingFix.claimedFixedIds, IMPORT_LIMITS.changes),
        changes: fillStringArray(src.step8.pendingFix.changes, IMPORT_LIMITS.changes),
        candidateKey: fillString(src.step8.pendingFix, 'candidateKey'),
        candidateFeatures: fillStringArray(src.step8.pendingFix.candidateFeatures, 64)
      };
    }
    out.step8 = { loop: loopOut, pendingFix: pfOut, versionArtifacts: vaOut };
    out.step9 = { lastExportAt: fillString(src.step9, 'lastExportAt') };
    return out;
  }

  // ---------------------------------------------------------------------
  // AI 직원별 업무 배정 (5단계 안의 수동 협업 모드)
  // AI를 호출하지 않는다. 사람이 배정문을 복사해 전달하고, 상태·증거도 사람이 기록한다.
  // 요구사항에는 id가 없으므로 순번(requirementNo, 0=연결 없음)으로 연결하고 삭제 시 함께 옮긴다.
  // ---------------------------------------------------------------------
  function isBlankEvidence(value) { return normalizeSensitiveText(value).trim() === ''; }
  function assignmentsOf(project) {
    var s5 = project && project.step5;
    return (s5 && Array.isArray(s5.assignments)) ? s5.assignments : [];
  }
  function requirementsOf(project) { return (project.step5 && project.step5.requirements) || []; }
  function labelOf(list, code) {
    for (var i = 0; i < list.length; i++) { if (list[i].code === code) { return list[i].label; } }
    return '';
  }
  function assignmentStatusLabel(code) { return labelOf(ASSIGNMENT_STATUSES, code); }
  function assignmentRoleLabel(code) { return labelOf(ASSIGNMENT_ROLES, code); }
  function assertAssignmentsEditable(project) {
    if (project.stop === true) { throw new StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 업무 배정을 바꿀 수 없습니다.'); }
  }
  function getAssignment(project, index) {
    var list = assignmentsOf(project);
    if (typeof index !== 'number' || !list[index]) { throw new StudioError('INVALID_ASSIGNMENT', '업무 배정을 찾을 수 없습니다.'); }
    return list[index];
  }

  function validateAssignmentsShape(step5) {
    var list = step5.assignments;
    checkObjectArray(list, 'step5.assignments', IMPORT_LIMITS.assignments);
    if (!Array.isArray(list)) { return; }
    var reqCount = Array.isArray(step5.requirements) ? step5.requirements.length : 0;
    for (var i = 0; i < list.length; i++) {
      var row = list[i];
      var path = 'step5.assignments[' + i + ']';
      ['owner', 'role', 'task', 'status', 'evidence'].forEach(function (k) {
        checkStringField(row, k, path);
        var max = ASSIGNMENT_TEXT_LIMITS[k];
        if (max && typeof row[k] === 'string' && row[k].length > max) { shapeError(path + '.' + k, '최대 ' + max + '자까지입니다.'); }
      });
      if (!isMissing(row.role) && !labelOf(ASSIGNMENT_ROLES, row.role)) { shapeError(path + '.role', '허용되지 않는 역할입니다.'); }
      if (!isMissing(row.status) && !labelOf(ASSIGNMENT_STATUSES, row.status)) { shapeError(path + '.status', '허용되지 않는 상태입니다.'); }
      if (!isMissing(row.recheckRequired) && typeof row.recheckRequired !== 'boolean') { shapeError(path + '.recheckRequired', '불리언이어야 합니다.'); }
      var no = row.requirementNo;
      if (!isMissing(no) && (typeof no !== 'number' || Math.floor(no) !== no || no < 0 || no > reqCount)) {
        shapeError(path + '.requirementNo', '연결한 요구사항이 없습니다.');
      }
    }
  }

  // 증거 없는 완료는 신뢰하지 않는다 — 대기로 되돌리고 recheckRequired로 알린다(불러온 승인 처리와 같은 방식).
  function normalizeAssignments(input) {
    var out = [];
    if (!Array.isArray(input)) { return out; }
    for (var i = 0; i < input.length; i++) {
      var src = input[i];
      var row = {
        owner: sanitizeText(fillString(src, 'owner'), ASSIGNMENT_TEXT_LIMITS.owner),
        role: fillString(src, 'role', 'dev'),
        task: sanitizeText(fillString(src, 'task'), ASSIGNMENT_TEXT_LIMITS.task),
        requirementNo: typeof src.requirementNo === 'number' ? src.requirementNo : 0,
        status: fillString(src, 'status', 'waiting'),
        evidence: sanitizeText(fillString(src, 'evidence'), ASSIGNMENT_TEXT_LIMITS.evidence),
        recheckRequired: false
      };
      if (isBlankEvidence(row.evidence)) {
        if (row.status === 'done') {
          row.status = 'waiting';
          row.recheckRequired = true;
        } else if (row.status === 'waiting') {
          row.recheckRequired = src.recheckRequired === true;
        }
      }
      out.push(row);
    }
    return out;
  }

  function assignmentRecheckNumbers(project) {
    var out = [];
    assignmentsOf(project).forEach(function (row, i) { if (row.recheckRequired === true) { out.push(i + 1); } });
    return out;
  }

  function addAssignment(project) {
    assertAssignmentsEditable(project);
    if (!Array.isArray(project.step5.assignments)) { project.step5.assignments = []; }
    if (project.step5.assignments.length >= IMPORT_LIMITS.assignments) {
      throw new StudioError('LIMIT_EXCEEDED', '업무 배정은 최대 ' + IMPORT_LIMITS.assignments + '개까지입니다.');
    }
    var row = { owner: '', role: 'dev', task: '', requirementNo: 0, status: 'waiting', evidence: '', recheckRequired: false };
    project.step5.assignments.push(row);
    return row;
  }

  function removeAssignment(project, index) {
    assertAssignmentsEditable(project);
    getAssignment(project, index);
    project.step5.assignments.splice(index, 1);
  }

  // 한 칸을 바꾼다. 거부할 때는 예외를 던지고 행을 바꾸지 않는다.
  // 반환 statusReverted=true: 완료 상태에서 증거를 지워 대기로 되돌렸다는 뜻.
  function setAssignmentField(project, index, field, value) {
    assertAssignmentsEditable(project);
    var row = getAssignment(project, index);
    var statusReverted = false;
    if (field === 'owner' || field === 'task' || field === 'evidence') {
      // 입력 중인 값이므로 앞뒤 공백은 남기고 제어문자·길이만 정리한다.
      row[field] = String(isMissing(value) ? '' : value).replace(/\r\n?/g, '\n')
        .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '').slice(0, ASSIGNMENT_TEXT_LIMITS[field]);
      if (field === 'evidence') {
        if (!isBlankEvidence(row.evidence)) {
          row.recheckRequired = false;
        } else if (row.status === 'done') {
          row.status = 'waiting';
          statusReverted = true;
        }
      }
    } else if (field === 'role') {
      if (!labelOf(ASSIGNMENT_ROLES, value)) { throw new StudioError('INVALID_ASSIGNMENT', '허용되지 않는 역할입니다.'); }
      row.role = value;
    } else if (field === 'status') {
      if (!labelOf(ASSIGNMENT_STATUSES, value)) { throw new StudioError('INVALID_ASSIGNMENT', '허용되지 않는 상태입니다.'); }
      if (value === 'done' && isBlankEvidence(row.evidence)) {
        throw new StudioError('EVIDENCE_REQUIRED', '증거(파일·해시·링크)를 적어야 완료로 바꿀 수 있습니다.');
      }
      row.status = value;
      row.recheckRequired = false;
    } else if (field === 'requirementNo') {
      if (typeof value !== 'number' || Math.floor(value) !== value || value < 0 || value > requirementsOf(project).length) {
        throw new StudioError('INVALID_ASSIGNMENT', '연결할 요구사항이 없습니다.');
      }
      row.requirementNo = value;
    } else {
      throw new StudioError('INVALID_ASSIGNMENT', '바꿀 수 없는 항목입니다.');
    }
    return { statusReverted: statusReverted };
  }

  // 요구사항을 지우면서 배정 연결 순번을 맞춘다. 반환: 연결이 풀린 배정 수.
  function removeRequirement(project, index) {
    requirementsOf(project).splice(index, 1);
    var no = index + 1;
    var unlinked = 0;
    assignmentsOf(project).forEach(function (row) {
      if (row.requirementNo === no) { row.requirementNo = 0; unlinked += 1; }
      else if (row.requirementNo > no) { row.requirementNo -= 1; }
    });
    return unlinked;
  }

  // 같은 요구사항에서 같은 담당이 개발과 검증을 모두 맡으면 경고한다(차단하지 않음).
  // 이름은 전각·비가시 문자·공백·대소문자 차이를 무시하고 비교한다.
  function findSelfReviewWarnings(project) {
    var groups = Object.create(null);
    var order = [];
    assignmentsOf(project).forEach(function (row) {
      var who = normalizeSensitiveText(row.owner).replace(/\s+/g, '').toLowerCase();
      if (!who || !row.requirementNo || (row.role !== 'dev' && row.role !== 'verify')) { return; }
      var key = row.requirementNo + ':' + who;
      if (!groups[key]) {
        groups[key] = { owner: sanitizeText(row.owner, ASSIGNMENT_TEXT_LIMITS.owner), requirementNo: row.requirementNo, dev: false, verify: false };
        order.push(key);
      }
      groups[key][row.role] = true;
    });
    return order.map(function (k) { return groups[k]; }).filter(function (g) { return g.dev && g.verify; }).map(function (g) {
      return {
        owner: g.owner,
        requirementNo: g.requirementNo,
        message: '요구사항 ' + g.requirementNo + ': "' + g.owner + '"이(가) 개발과 검증을 모두 맡았습니다. 만든 사람과 검증하는 사람을 다르게 정해 주세요.'
      };
    });
  }

  function oneLine(value) { return sanitizeText(value).replace(/\s*\n\s*/g, ' '); }
  function asQuote(value) { return sanitizeText(value).split('\n').map(function (x) { return '> ' + x; }).join('\n'); }

  // 담당 AI에게 사람이 직접 전달하는 배정문. 여러 줄 입력은 인용으로 넣어 제한 조항과 섞이지 않게 한다.
  function buildAssignmentMd(project, index) {
    var row = getAssignment(project, index);
    var owner = oneLine(row.owner);
    if (!owner) { throw new StudioError('INVALID_ASSIGNMENT', '담당을 정해야 배정문을 만들 수 있습니다.'); }
    if (!sanitizeText(row.task)) { throw new StudioError('INVALID_ASSIGNMENT', '할 일을 적어야 배정문을 만들 수 있습니다.'); }
    var req = row.requirementNo ? requirementsOf(project)[row.requirementNo - 1] : null;
    var L = [];
    L.push('# 업무 배정문 — ' + owner + ' (' + assignmentRoleLabel(row.role) + ')');
    L.push('');
    L.push('> 수동 협업 모드: Studio는 AI를 자동으로 부르지 않습니다. 사람이 이 글을 복사해 담당에게 직접 전달합니다.');
    L.push('');
    L.push('- 배정 번호: ' + (index + 1));
    L.push('- 담당: ' + owner);
    L.push('- 역할: ' + assignmentRoleLabel(row.role));
    L.push('- 현재 상태(사람이 기록): ' + assignmentStatusLabel(row.status));
    L.push('');
    L.push('## 주제');
    L.push(asQuote(project.step1.topic || '(미작성)'));
    L.push('');
    L.push('## 문제정의 (HMW)');
    L.push(asQuote(project.step2.statement || '(미작성)'));
    L.push('');
    L.push('## 할 일');
    L.push(asQuote(row.task));
    L.push('');
    L.push('## 연결 요구사항과 수용기준');
    if (req) {
      L.push('요구사항 ' + row.requirementNo + ':');
      L.push(asQuote(req.text || '(미작성)'));
      L.push('');
      L.push('수용기준:');
      L.push(asQuote(req.acceptance || '(미작성)'));
    } else {
      L.push('- 연결된 요구사항이 없습니다. 완료 기준을 배정한 사람에게 먼저 확인하세요.');
    }
    L.push('');
    L.push('## 증거 제출');
    L.push('- 결과와 함께 파일 이름, 해시(SHA-256) 또는 링크 중 하나 이상을 제출하세요. 증거가 없으면 완료로 기록하지 않습니다.');
    L.push('- 실행한 명령과 실제 결과(PASS/FAIL/BLOCKED)를 그대로 적으세요. 실행하지 않은 것은 통과로 적지 마세요.');
    if (row.role === 'verify') { L.push('- 검증 담당은 자신이 만든 결과물을 검증하지 않습니다. 직접 만든 것이면 배정한 사람에게 알리세요.'); }
    if (!isBlankEvidence(row.evidence)) {
      L.push('');
      L.push('지금까지 기록된 증거:');
      L.push(asQuote(row.evidence));
    }
    L.push('');
    L.push('## 제한');
    L.push('- STOP=TRUE 유지: 운영 실행, 실제 PC 자동 조작, main 병합, 배포를 하지 않습니다.');
    L.push('- 추가 비용 0원: 유료 API와 결제를 쓰지 않고, 승인 없이 설치하거나 권한을 넓히지 않습니다.');
    L.push('- 합성(가상) 데이터만 사용하고 개인정보와 API 키를 넣지 않습니다.');
    L.push('- 막히면 우회하지 말고 BLOCKED와 필요한 조치를 보고합니다.');
    return L.join('\n') + '\n';
  }

  function validateStep(project, stepNo) {
    var errors = [];
    var p = project || {};
    function add(field, message) { errors.push({ field: field, message: message }); }
    if (stepNo === 1) {
      if (!sanitizeText(p.step1.topic, LIMITS.short)) { add('step1.topic', '주제를 입력해 주세요.'); }
      if (!sanitizeText(p.step1.targetUser, LIMITS.short)) { add('step1.targetUser', '대상 사용자를 입력해 주세요.'); }
      var ev = (p.step1.evidence || []).filter(function (x) { return sanitizeText(x, LIMITS.medium); });
      if (!sanitizeText(p.step1.observation, LIMITS.long) && ev.length === 0) {
        add('step1.observation', '관찰 근거(요약 또는 근거 항목)를 하나 이상 입력해 주세요.');
      }
    } else if (stepNo === 2) {
      if (!sanitizeText(p.step2.statement, LIMITS.statement)) {
        add('step2.statement', 'HMW 문제정의 문장을 입력하거나 "HMW 문장 만들기"로 생성해 주세요.');
      }
    } else if (stepNo === 3) {
      try {
        evaluateIdeas(p.step3.criteria, p.step3.ideas);
      } catch (e) {
        add('step3', e.message);
      }
      if (!sanitizeText(p.step3.chosenIdeaId, 40)) {
        add('step3.chosenIdeaId', '아이디어를 하나 선택해 주세요.');
      } else if (!p.step3.result) {
        add('step3.result', '"가중 평가 계산" 버튼을 눌러 평가 결과를 저장해 주세요.');
      }
    } else if (stepNo === 4) {
      var sim = (p.step4.similar || []).filter(function (x) { return sanitizeText(x.name, LIMITS.short); });
      if (sim.length === 0) { add('step4.similar', '유사 서비스/사례를 하나 이상 입력해 주세요.'); }
      var obj = (p.step4.objections || []).filter(function (x) {
        return sanitizeText(x.objection, LIMITS.medium) && sanitizeText(x.response, LIMITS.medium);
      });
      if (obj.length === 0) { add('step4.objections', '예상 반론과 대응을 하나 이상 입력해 주세요.'); }
    } else if (stepNo === 5) {
      var reqs = (p.step5.requirements || []).filter(function (x) { return sanitizeText(x.text, LIMITS.medium); });
      if (reqs.length === 0) { add('step5.requirements', '요구사항을 하나 이상 입력해 주세요.'); }
      var bad = (p.step5.requirements || []).filter(function (x) {
        return sanitizeText(x.text, LIMITS.medium) && sanitizeText(x.acceptance, LIMITS.medium).length < 5;
      });
      if (bad.length) { add('step5.requirements', '모든 요구사항에 수용 기준(5자 이상)을 적어 주세요.'); }
    } else if (stepNo === 6) {
      if (!p.step6.artifact || !sanitizeText(p.step6.artifact.html, 999999)) {
        add('step6.artifact', '시제품을 생성하거나 예제를 불러와 주세요.');
      }
    } else if (stepNo === 7) {
      var reviews = p.step7.reviews || [];
      if (reviews.length === 0) { add('step7.reviews', '독립 검토 결과를 한 번 이상 등록해 주세요.'); }
    } else if (stepNo === 8) {
      var loop = p.step8.loop;
      if (!loop) { add('step8.loop', '7단계에서 v1 검토 결과를 등록하면 반복 개선이 시작됩니다.'); }
    } else if (stepNo === 9) {
      var loop9 = p.step8.loop;
      if (!loop9) { add('step9', '8단계 반복 개선 기록이 있어야 요약을 내보낼 수 있습니다.'); }
      else if (loop9.status !== STATUS.APPROVED) {
        add('step9', '승인(APPROVED) 전에는 최종본을 내보낼 수 없습니다. 초안 내보내기만 가능합니다.');
      }
    }
    return { ok: errors.length === 0, errors: errors };
  }

  function stepStatusList(project) {
    return STEPS.map(function (s) {
      var r = validateStep(project, s.no);
      return { no: s.no, id: s.id, title: s.title, ok: r.ok, errorCount: r.errors.length, firstError: r.ok ? '' : r.errors[0].message };
    });
  }

  // ---------------------------------------------------------------------
  // 커스텀 주제용 시제품 생성기 — 입력 폼이 실제로 작동하는 단일 HTML
  // 모든 사용자 문자열은 이스케이프하고 스크립트에는 JSON만 안전하게 넣는다.
  // ---------------------------------------------------------------------
  function safeJsonForScript(obj) {
    return JSON.stringify(obj).replace(/</g, '\\u003c').replace(/>/g, '\\u003e')
      .replace(/&/g, '\\u0026').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');
  }

  var FIELD_TYPES = ['text', 'textarea', 'select', 'radio', 'checkbox', 'tel', 'file'];

  function normalizeCustomConfig(input) {
    var c = isPlainObject(input) ? input : {};
    var title = sanitizeText(c.title, LIMITS.short);
    if (!title) { throw new StudioError('INVALID_PROTOTYPE', '시제품 제목을 입력해 주세요.'); }
    var fieldsIn = Array.isArray(c.fields) ? c.fields : [];
    if (fieldsIn.length === 0) { throw new StudioError('INVALID_PROTOTYPE', '입력 항목을 하나 이상 추가해 주세요.'); }
    if (fieldsIn.length > 20) { throw new StudioError('INVALID_PROTOTYPE', '입력 항목은 최대 20개까지 가능합니다.'); }
    var fields = [];
    var seen = Object.create(null);
    for (var i = 0; i < fieldsIn.length; i++) {
      var f = fieldsIn[i] || {};
      var label = sanitizeText(f.label, LIMITS.short);
      if (!label) { throw new StudioError('INVALID_PROTOTYPE', '입력 항목 ' + (i + 1) + '의 이름이 비어 있습니다.'); }
      var type = FIELD_TYPES.indexOf(f.type) >= 0 ? f.type : 'text';
      var id = 'f' + (i + 1);
      if (seen[id]) { throw new StudioError('INVALID_PROTOTYPE', '항목 id 충돌'); }
      seen[id] = true;
      var options = [];
      if (type === 'select' || type === 'radio') {
        var raw = Array.isArray(f.options) ? f.options : String(f.options || '').split(',');
        for (var k = 0; k < raw.length; k++) {
          var opt = sanitizeText(raw[k], 80);
          if (opt) { options.push(opt); }
        }
        if (options.length === 0) {
          throw new StudioError('INVALID_PROTOTYPE', '"' + label + '" 항목에는 선택지가 하나 이상 필요합니다.');
        }
      }
      fields.push({
        id: id,
        label: label,
        type: type,
        required: !!f.required,
        placeholder: sanitizeText(f.placeholder, LIMITS.short),
        hint: sanitizeText(f.hint, LIMITS.short),
        options: options
      });
    }
    return {
      title: title,
      intro: sanitizeText(c.intro, LIMITS.medium),
      submitLabel: sanitizeText(c.submitLabel, 60) || '제출',
      successMessage: sanitizeText(c.successMessage, LIMITS.medium) || '접수되었습니다. (로컬 시제품)',
      fields: fields
    };
  }

  function composeCustomPrototype(input) {
    var cfg = normalizeCustomConfig(input);
    var fieldsHtml = [];
    for (var i = 0; i < cfg.fields.length; i++) {
      var f = cfg.fields[i];
      var req = f.required ? ' required' : '';
      var star = f.required ? ' <span aria-hidden="true">*</span>' : ' (선택)';
      var hint = f.hint ? '\n        <p class="hint" id="' + f.id + '-hint">' + escapeHtml(f.hint) + '</p>' : '';
      var aria = f.hint ? ' aria-describedby="' + f.id + '-hint"' : '';
      var control = '';
      if (f.type === 'textarea') {
        control = '<textarea id="' + f.id + '" name="' + f.id + '" rows="4" placeholder="' +
          escapeHtml(f.placeholder) + '"' + req + aria + '></textarea>';
      } else if (f.type === 'select') {
        control = '<select id="' + f.id + '" name="' + f.id + '"' + req + aria + '>\n          <option value="">선택해 주세요</option>\n';
        for (var s = 0; s < f.options.length; s++) {
          control += '          <option value="' + escapeHtml(f.options[s]) + '">' + escapeHtml(f.options[s]) + '</option>\n';
        }
        control += '        </select>';
      } else if (f.type === 'radio') {
        control = '<div class="options" role="radiogroup" aria-label="' + escapeHtml(f.label) + '">\n';
        for (var r = 0; r < f.options.length; r++) {
          control += '          <label class="opt"><input type="radio" name="' + f.id + '" value="' +
            escapeHtml(f.options[r]) + '"' + req + '> ' + escapeHtml(f.options[r]) + '</label>\n';
        }
        control += '        </div>';
      } else if (f.type === 'checkbox') {
        control = '<label class="opt"><input id="' + f.id + '" name="' + f.id + '" type="checkbox" value="yes"> ' +
          escapeHtml(f.label) + '</label>';
        fieldsHtml.push('      <div class="field check">\n        ' + control + hint + '\n      </div>');
        continue;
      } else if (f.type === 'file') {
        control = '<input id="' + f.id + '" name="' + f.id + '" type="file"' + aria + '>';
      } else {
        var inputType = f.type === 'tel' ? 'tel' : 'text';
        control = '<input id="' + f.id + '" name="' + f.id + '" type="' + inputType + '" autocomplete="off" placeholder="' +
          escapeHtml(f.placeholder) + '"' + req + aria + '>';
      }
      fieldsHtml.push(
        '      <div class="field">\n' +
        '        <label for="' + f.id + '">' + escapeHtml(f.label) + star + '</label>\n' +
        '        ' + control + hint + '\n' +
        '      </div>'
      );
    }
    var cfgJson = safeJsonForScript(cfg);
    var css =
      '* { box-sizing: border-box; }\n' +
      'body { margin: 0; font-family: system-ui, -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; color: #1f2933; background: #f5f7fa; line-height: 1.6; }\n' +
      '.skip { position: absolute; left: -9999px; top: 0; background: #1f6feb; color: #fff; padding: 8px 12px; }\n' +
      '.skip:focus { left: 8px; z-index: 10; }\n' +
      'main { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }\n' +
      '.card { background: #fff; border: 1px solid #d9e2ec; border-radius: 12px; padding: 24px; margin-bottom: 20px; }\n' +
      'h1 { font-size: 1.5rem; margin: 0 0 8px; }\n' +
      'h2 { font-size: 1.2rem; margin: 0 0 12px; }\n' +
      '.muted, .hint { color: #52606d; font-size: 0.9rem; }\n' +
      '.field { margin-bottom: 16px; }\n' +
      'label { font-weight: 600; display: block; margin-bottom: 6px; }\n' +
      'input[type="text"], input[type="tel"], select, textarea { width: 100%; padding: 10px 12px; border: 1px solid #9fb3c8; border-radius: 8px; font: inherit; background: #fff; }\n' +
      '.options { display: flex; flex-wrap: wrap; gap: 8px; }\n' +
      '.opt { display: inline-flex; align-items: center; gap: 6px; padding: 8px 12px; border: 1px solid #bcccdc; border-radius: 8px; font-weight: 400; }\n' +
      '.check label { display: inline-flex; align-items: center; gap: 8px; margin: 0; }\n' +
      '.actions { margin-top: 20px; }\n' +
      'button { background: #1f6feb; color: #fff; border: 0; border-radius: 8px; padding: 12px 20px; font: inherit; font-weight: 600; cursor: pointer; }\n' +
      'button:disabled { background: #8da2b5; cursor: not-allowed; }\n' +
      '.status { margin-top: 12px; min-height: 1.5em; font-weight: 600; color: #1a4d2e; }\n' +
      '.status.error { color: #8a1c1c; }\n' +
      '.invalid { border-color: #b42318 !important; }\n' +
      ':focus-visible { outline: 3px solid #0b3d91; outline-offset: 2px; }\n' +
      '@media (max-width: 640px) {\n  main { padding: 12px 10px 32px; }\n  .card { padding: 16px; }\n  button, .opt { min-height: 44px; }\n  .options { flex-direction: column; align-items: stretch; }\n}\n';

    var script =
      '(function () {\n' +
      '  var CFG = ' + cfgJson + ';\n' +
      '  var form = document.getElementById("proto-form");\n' +
      '  var statusEl = document.getElementById("proto-status");\n' +
      '  var btn = document.getElementById("proto-submit");\n' +
      '  var submitting = false;\n' +
      '  function setStatus(msg, isError) {\n' +
      '    statusEl.textContent = msg;\n' +
      '    statusEl.classList.toggle("error", !!isError);\n' +
      '  }\n' +
      '  function fieldValue(f) {\n' +
      '    if (f.type === "radio") {\n' +
      '      var c = form.querySelector(\'input[name="\' + f.id + \'"]:checked\');\n' +
      '      return c ? c.value : "";\n' +
      '    }\n' +
      '    var el = document.getElementById(f.id);\n' +
      '    if (!el) { return ""; }\n' +
      '    if (f.type === "checkbox") { return el.checked ? "yes" : ""; }\n' +
      '    if (f.type === "file") { return (el.files && el.files.length) ? el.files[0].name : ""; }\n' +
      '    return el.value || "";\n' +
      '  }\n' +
      '  form.addEventListener("submit", function (ev) {\n' +
      '    ev.preventDefault();\n' +
      '    if (submitting) { return; }\n' +
      '    var firstInvalid = null;\n' +
      '    for (var i = 0; i < CFG.fields.length; i++) {\n' +
      '      var f = CFG.fields[i];\n' +
      '      var el = document.getElementById(f.id);\n' +
      '      var v = fieldValue(f).trim();\n' +
      '      if (el && el.classList) { el.classList.toggle("invalid", !!(f.required && !v)); }\n' +
      '      if (f.required && !v) {\n' +
      '        if (!firstInvalid) { firstInvalid = (f.type === "radio") ? form.querySelector(\'input[name="\' + f.id + \'"]\') : el; }\n' +
      '        setStatus("오류: 필수 항목을 모두 입력해 주세요. (" + f.label + ")", true);\n' +
      '      }\n' +
      '    }\n' +
      '    if (firstInvalid) { if (firstInvalid.focus) { firstInvalid.focus(); } return; }\n' +
      '    submitting = true; btn.disabled = true; btn.textContent = "제출 중…";\n' +
      '    setStatus("제출 중입니다…", false);\n' +
      '    window.setTimeout(function () {\n' +
      '      submitting = false; btn.disabled = false; btn.textContent = CFG.submitLabel;\n' +
      '      setStatus(CFG.successMessage + " (로컬 시제품이라 실제 전송은 없습니다.)", false);\n' +
      '    }, 200);\n' +
      '  });\n' +
      '})();\n';

    var body =
      '<a class="skip" href="#proto-form">본문 바로가기</a>\n' +
      '<main id="main">\n' +
      '  <section class="card">\n' +
      '    <h1>' + escapeHtml(cfg.title) + '</h1>\n' +
      '    <p class="muted">오프라인 로컬 시제품 · 입력한 내용은 어디에도 전송되지 않습니다.</p>\n' +
      (cfg.intro ? '    <p>' + escapeHtml(cfg.intro) + '</p>\n' : '') +
      '    <form id="proto-form" novalidate>\n' +
      fieldsHtml.join('\n') + '\n' +
      '      <div class="actions"><button id="proto-submit" type="submit">' + escapeHtml(cfg.submitLabel) + '</button></div>\n' +
      '      <div id="proto-status" class="status" role="status" aria-live="polite"></div>\n' +
      '    </form>\n' +
      '  </section>\n' +
      '</main>';

    return '<!DOCTYPE html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n' +
      '<meta name="viewport" content="width=device-width, initial-scale=1">\n' +
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; img-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">\n' +
      '<title>' + escapeHtml(cfg.title) + ' (가상 시제품)</title>\n' +
      '<style>\n' + css + '</style>\n</head>\n<body>\n' + body + '\n<script>\n' + script + '</script>\n</body>\n</html>\n';
  }

  // ---------------------------------------------------------------------
  // 내보내기 문서 생성 (발표용 요약 · 편집 가능 원본 · JSON 기록)
  // ---------------------------------------------------------------------
  function mdCell(s) { return String(s === null || s === undefined ? '' : s).replace(/\|/g, '\\|').replace(/\s*\n\s*/g, ' '); }

  // 배정이 0건이면 빈 배열을 돌려줘 기존 문서 출력이 그대로 유지된다.
  function assignmentTableLines(project) {
    var list = assignmentsOf(project);
    if (list.length === 0) { return []; }
    // 역슬래시 뒤의 | 가 칸을 나누지 않도록 역슬래시를 먼저 두 배로 만든다.
    function cell(v) { return mdCell(oneLine(v).replace(/\\+(?=\|)/g, '$&$&')) || '-'; }
    var L = ['', '### AI 직원별 업무 배정 (수동 협업 · 상태와 증거는 사람이 기록)',
      '| 번호 | 담당 | 역할 | 할 일 | 요구사항 | 상태 | 증거 |', '|---|---|---|---|---|---|---|'];
    list.forEach(function (row, i) {
      L.push('| ' + (i + 1) + ' | ' + cell(row.owner) + ' | ' + assignmentRoleLabel(row.role) + ' | ' + cell(row.task) + ' | ' +
        (row.requirementNo || '-') + ' | ' + assignmentStatusLabel(row.status) + ' | ' + cell(row.evidence) + ' |');
    });
    var warnings = findSelfReviewWarnings(project);
    if (warnings.length) { L.push(''); }
    warnings.forEach(function (w) { L.push('- 경고: ' + w.message); });
    return L;
  }
  function assignmentSummaryLines(project) {
    var list = assignmentsOf(project);
    if (list.length === 0) { return []; }
    var L = ['## AI 직원별 업무 배정 (수동 협업)'];
    list.forEach(function (row) {
      L.push('- [' + assignmentStatusLabel(row.status) + '] ' + (oneLine(row.owner) || '(담당 미정)') + ' (' + assignmentRoleLabel(row.role) + ') — ' +
        (oneLine(row.task) || '(할 일 미작성)') + (row.requirementNo ? ' · 요구사항 ' + row.requirementNo : '') +
        ' · 증거: ' + (oneLine(row.evidence) || '없음'));
    });
    findSelfReviewWarnings(project).forEach(function (w) { L.push('- 경고: ' + w.message); });
    L.push('');
    return L;
  }

  function exportStatusLabel(project) {
    var loop = project.step8 && project.step8.loop;
    if (!loop) { return '작성 중 (반복 개선 미시작)'; }
    if (loop.status === STATUS.APPROVED) { return '승인 완료 (APPROVED)'; }
    if (loop.status === STATUS.AWAITING_APPROVAL) { return '승인 대기 (초안 — 최종본 아님)'; }
    if (loop.status === STATUS.REJECTED) { return '승인 거절 (REJECTED)'; }
    if (loop.status === STATUS.HALTED_STOP) { return 'STOP으로 중단 (HALTED_STOP)'; }
    if (loop.status === STATUS.HALTED_BUDGET) { return '예산 초과 중단 (HALTED_BUDGET)'; }
    return '진행 중 (초안)';
  }

  function buildSourceMd(project) {
    var p = project;
    var L = [];
    L.push('# ' + (sanitizeText(p.meta.title, LIMITS.short) || sanitizeText(p.step1.topic, LIMITS.short) || '(제목 없음)') + ' — 편집 가능한 원본');
    L.push('');
    L.push('> 상태: ' + exportStatusLabel(p));
    L.push('> 합성 데이터 전용 · 오프라인 · 비용 0원 · 외부 요청 0');
    L.push('');
    L.push('## 1. 주제와 관찰 근거');
    L.push('- 주제: ' + p.step1.topic);
    L.push('- 대상 사용자: ' + p.step1.targetUser);
    L.push('- 관찰 요약: ' + p.step1.observation);
    var ev = p.step1.evidence || [];
    for (var i = 0; i < ev.length; i++) { L.push('- 근거 ' + (i + 1) + ': ' + ev[i]); }
    L.push('');
    L.push('## 2. HMW 문제정의');
    L.push(p.step2.statement);
    L.push('');
    L.push('## 3. 아이디어 3개와 가중 평가');
    var crit = p.step3.criteria || [];
    L.push('| 기준 | 가중치 |');
    L.push('|---|---|');
    for (var c = 0; c < crit.length; c++) { L.push('| ' + mdCell(crit[c].name) + ' | ' + crit[c].weight + ' |'); }
    L.push('');
    var res = p.step3.result;
    var ideas = p.step3.ideas || [];
    L.push('| 아이디어 | 제목 | 가중 점수(100점) | 순위 |');
    L.push('|---|---|---|---|');
    for (var k = 0; k < ideas.length; k++) {
      var row = res ? res.rows[k] : null;
      L.push('| ' + (k + 1) + ' | ' + mdCell(ideas[k].title) + ' | ' + (row ? row.percent : '미계산') + ' | ' + (row ? row.rank : '-') + ' |');
    }
    if (res) {
      L.push('');
      L.push('계산식: ' + res.formula + ' / Σ가중치=' + res.totalWeight + ' / 선택: ' + res.winnerTitle + ' (' + res.winnerPercent + '점)');
    }
    L.push('');
    L.push('## 4. 유사 서비스와 반론');
    L.push('| 유사 서비스/사례 | 제공 기능 | 차이점·한계 |');
    L.push('|---|---|---|');
    var sim = p.step4.similar || [];
    for (var s = 0; s < sim.length; s++) { L.push('| ' + mdCell(sim[s].name) + ' | ' + mdCell(sim[s].what) + ' | ' + mdCell(sim[s].difference) + ' |'); }
    var obj = p.step4.objections || [];
    for (var o = 0; o < obj.length; o++) {
      L.push('');
      L.push('- 반론: ' + obj[o].objection);
      L.push('  - 대응: ' + obj[o].response);
    }
    L.push('');
    L.push('## 5. 요구사항과 수용기준');
    var reqs = p.step5.requirements || [];
    for (var r = 0; r < reqs.length; r++) {
      L.push((r + 1) + '. 요구사항: ' + reqs[r].text);
      L.push('   - 수용기준: ' + reqs[r].acceptance);
    }
    L = L.concat(assignmentTableLines(p));
    L.push('');
    L.push('## 6. 시제품');
    L.push('- 문제 ID: ' + (p.step6.problemId || 'custom(사용자 정의)'));
    L.push('- 기능(특징) 집합: ' + ((p.step6.features || []).join(', ') || '(없음)'));
    L.push('- 산출물 HTML 길이: ' + ((p.step6.artifact && p.step6.artifact.html || '').length) + '자');
    if (p.step6.artifact && p.step6.artifact.md) {
      L.push('');
      L.push('### 시제품 설명 문서');
      L.push(p.step6.artifact.md);
    }
    L.push('');
    L.push('## 7. 독립 검토 기록(수동 인계)');
    var rev = p.step7.reviews || [];
    for (var v = 0; v < rev.length; v++) {
      var rv = rev[v];
      L.push('### 검토 ' + (v + 1) + ' — ' + (rv.reviewer || '(검토자 미기재)') + ' / 점수 ' + rv.score + ' / ' + (rv.passed ? 'PASS' : 'FAIL'));
      var rdef = rv.defects || [];
      for (var d = 0; d < rdef.length; d++) {
        L.push('- [' + rdef[d].severity + '] `' + rdef[d].criterionId + '` ' + rdef[d].summary + (rdef[d].hint ? ' → ' + rdef[d].hint : ''));
      }
      if (rdef.length === 0) { L.push('- 결함 없음'); }
    }
    L.push('');
    L.push('## 8. 반복 개선 기록 (최대 3라운드)');
    var loop = p.step8.loop;
    if (!loop) {
      L.push('아직 반복 개선이 시작되지 않았습니다.');
    } else {
      L.push('- 상태: ' + loop.status + ' / 종료 사유: ' + (loop.outcome || '-') + ' / 실행 회차: ' + loop.roundsRun + '/' + loop.policy.maxRounds);
      L.push('- 최고 버전: v' + loop.bestVersion + ' / 최종 버전: v' + (loop.finalVersion === null ? '-' : 'v' + loop.finalVersion));
      L.push('- 롤백: ' + loop.rollbackCount + '회 / 회귀: ' + loop.regressionCount + '건 / 확정 결함 수정: ' + loop.defectsFixedTotal + '건 / 비용: ' + loop.totalCostKrw + ' ' + CURRENCY);
      L.push('');
      L.push('| 버전 | 생성 | 요청 결함 | 점수 | 남은 결함 | 회귀 | 롤백 | PASS |');
      L.push('|---|---|---|---|---|---|---|---|');
      var rds = loop.rounds || [];
      for (var x = 0; x < rds.length; x++) {
        var rec = rds[x];
        L.push('| v' + rec.version + ' | ' + rec.producedBy + ' | ' + (rec.requestedDefectIds.join(', ') || '-') + ' | ' + rec.evaluation.score +
          ' | ' + (rec.evaluation.defects.map(function (y) { return y.criterionId; }).join(', ') || '없음') + ' | ' +
          (rec.regressions.join(', ') || '없음') + ' | ' + (rec.rolledBack ? '예' : '아니오') + ' | ' + (rec.effectivePassed ? 'PASS' : 'FAIL') + ' |');
      }
      if (loop.approval) {
        L.push('');
        L.push('승인: ' + (loop.approval.approved ? '승인' : '거절') + ' / 승인자: ' + loop.approval.approver + ' / 비고: ' + (loop.approval.note || '-') + ' / 시각: ' + loop.approval.decidedAt);
      }
    }
    L.push('');
    L.push('## 9. 한계와 정직성 표기');
    L.push('- 이 기록은 오프라인 합성 예제 기준이며 실제 서비스·실제 사용자 데이터가 아닙니다.');
    L.push('- AI 자동 호출은 없습니다. 독립 검토는 수동 인계 명세에 따라 사람 또는 외부 도구가 수행합니다.');
    L.push('- 비용: 0원 (유료 API·결제·외부 전송 없음).');
    return L.join('\n') + '\n';
  }

  function buildSummaryMd(project) {
    var p = project;
    var loop = p.step8.loop;
    var res = p.step3.result;
    var L = [];
    var title = sanitizeText(p.meta.title, LIMITS.short) || sanitizeText(p.step1.topic, LIMITS.short) || '(제목 없음)';
    L.push('# ' + title + ' — 발표용 요약');
    L.push('');
    L.push('- 상태: ' + exportStatusLabel(p));
    L.push('- 비용: 0원 · 오프라인 · 외부 요청 0건 · 합성 데이터 전용');
    L.push('');
    L.push('## 한 줄 문제정의');
    L.push(p.step2.statement || '(미작성)');
    L.push('');
    L.push('## 핵심 근거');
    if (p.step1.observation) { L.push('- ' + p.step1.observation); }
    var ev = p.step1.evidence || [];
    for (var i = 0; i < ev.length; i++) { L.push('- ' + ev[i]); }
    if (!p.step1.observation && ev.length === 0) { L.push('- (미작성)'); }
    L.push('');
    L.push('## 선택한 아이디어');
    if (res) {
      L.push('- ' + res.winnerTitle + ' — 가중 점수 ' + res.winnerPercent + '점 (100점 환산, Σ가중치 ' + res.totalWeight + ')');
      var others = res.ranking.filter(function (r) { return r.rank > 1; });
      for (var k = 0; k < others.length; k++) {
        L.push('- 대안 ' + others[k].rank + '순위: ' + others[k].title + ' — ' + others[k].percent + '점');
      }
    } else {
      L.push('- (가중 평가 미계산)');
    }
    L.push('');
    L.push('## 차별점과 반론 대응');
    var sim = p.step4.similar || [];
    for (var s = 0; s < sim.length; s++) {
      L.push('- 유사: ' + sim[s].name + ' → 차이: ' + (sim[s].difference || '-'));
    }
    var obj = p.step4.objections || [];
    for (var o = 0; o < obj.length; o++) {
      L.push('- 반론: ' + obj[o].objection + ' → 대응: ' + obj[o].response);
    }
    L.push('');
    L.push('## 요구사항과 수용기준');
    var reqs = p.step5.requirements || [];
    for (var r = 0; r < reqs.length; r++) { L.push((r + 1) + '. ' + reqs[r].text + ' — ' + reqs[r].acceptance); }
    L.push('');
    L = L.concat(assignmentSummaryLines(p));
    L.push('## 시제품과 검증');
    L.push('- 시제품: 로컬 단일 HTML (' + ((p.step6.artifact && p.step6.artifact.html || '').length) + '자), 버튼·폼 동작 포함');
    if (loop) {
      L.push('- 반복 개선: ' + loop.roundsRun + '/' + loop.policy.maxRounds + '라운드, 종료=' + loop.outcome +
        ', 최종=v' + (loop.finalVersion === null ? '-' : loop.finalVersion) + ', 롤백=' + loop.rollbackCount + '회, 회귀=' + loop.regressionCount + '건');
      L.push('- 승인: ' + (loop.approval ? (loop.approval.approved ? '승인' : '거절') + ' (' + loop.approval.approver + ')' : '미승인 — 승인 대기'));
    } else {
      L.push('- 반복 개선: 미시작');
    }
    L.push('- 비용: 0원');
    L.push('');
    return L.join('\n') + '\n';
  }

  function buildSummaryHtml(project) {
    var md = buildSummaryMd(project);
    var lines = md.split('\n');
    var out = [];
    var inList = false;
    function closeList() { if (inList) { out.push('</ul>'); inList = false; } }
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (/^###? /.test(line)) {
        closeList();
        var level = line.indexOf('## ') === 0 ? 2 : 3;
        out.push('<h' + level + '>' + escapeHtml(line.replace(/^#+ /, '')) + '</h' + level + '>');
      } else if (/^# /.test(line)) {
        closeList();
        out.push('<h1>' + escapeHtml(line.slice(2)) + '</h1>');
      } else if (/^- /.test(line)) {
        if (!inList) { out.push('<ul>'); inList = true; }
        out.push('<li>' + escapeHtml(line.slice(2)) + '</li>');
      } else if (/^\d+\. /.test(line)) {
        closeList();
        out.push('<p class="num">' + escapeHtml(line) + '</p>');
      } else if (line.trim() === '') {
        closeList();
      } else {
        closeList();
        out.push('<p>' + escapeHtml(line) + '</p>');
      }
    }
    closeList();
    var title = sanitizeText(project.meta.title, LIMITS.short) || sanitizeText(project.step1.topic, LIMITS.short) || '발표용 요약';
    return '<!DOCTYPE html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n' +
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">\n' +
      '<title>' + escapeHtml(title) + ' — 발표용 요약</title>\n<style>\n' +
      'body{margin:0;font-family:system-ui,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;color:#1f2933;background:#f5f7fa;line-height:1.65}\n' +
      'main{max-width:820px;margin:0 auto;padding:28px 18px 56px}\n' +
      'h1{font-size:1.7rem;margin:0 0 12px}h2{font-size:1.2rem;margin:28px 0 10px;padding-bottom:6px;border-bottom:2px solid #d9e2ec}\n' +
      'ul{padding-left:20px}li{margin:4px 0}.num{margin:4px 0}\n' +
      'body::before{content:"가상 시제품 · 오프라인 · 비용 0원";display:block;background:#103b4a;color:#e6f4f8;padding:8px 18px;font-size:.85rem}\n' +
      '@media print{body{background:#fff}body::before{display:none}}\n</style>\n</head>\n<body>\n<main>\n' + out.join('\n') + '\n</main>\n</body>\n</html>\n';
  }

  // JSON 기록 — 승인 전에는 approved=false/status 그대로 남아 fail-closed를 드러낸다.
  // 편집 가능한 원본 Markdown(buildSourceMd)은 sourceMd(원문)와 sourceMdRef(참조 요약)로 함께 기록한다.
  // 배정이 0건이면 project.step5.assignments 키를 빼서 기존 JSON 기록과 같은 모양을 유지한다.
  function projectForRecord(project) {
    if (assignmentsOf(project).length > 0 || !project.step5 || project.step5.assignments === undefined) { return project; }
    var copy = {};
    Object.keys(project).forEach(function (k) { copy[k] = project[k]; });
    copy.step5 = {};
    Object.keys(project.step5).forEach(function (k) { if (k !== 'assignments') { copy.step5[k] = project.step5[k]; } });
    return copy;
  }

  function buildRecord(project) {
    var loop = project.step8.loop;
    var finalArtifact = null;
    if (loop && loop.finalVersion !== null) {
      var va = project.step8.versionArtifacts || {};
      finalArtifact = va[String(loop.finalVersion)] || null;
    }
    var sourceMd = buildSourceMd(project);
    return {
      schema: 'studio-mvp-01-record/1',
      exportedAt: nowIso(),
      projectSchema: project.schema,
      status: loop ? loop.status : 'NOT_STARTED',
      approved: !!(loop && loop.status === STATUS.APPROVED),
      costKrw: 0,
      currency: CURRENCY,
      stop: !!project.stop,
      syntheticOnly: true,
      externalRequests: 0,
      summary: {
        title: sanitizeText(project.meta.title, LIMITS.short) || sanitizeText(project.step1.topic, LIMITS.short),
        hmw: project.step2.statement,
        chosenIdeaId: project.step3.chosenIdeaId,
        ideaResult: project.step3.result ? {
          winnerTitle: project.step3.result.winnerTitle,
          winnerPercent: project.step3.result.winnerPercent,
          ranking: project.step3.result.ranking
        } : null,
        requirementCount: (project.step5.requirements || []).length
      },
      loop: loop,
      finalVersion: loop ? loop.finalVersion : null,
      finalArtifactRef: finalArtifact ? { key: finalArtifact.key || '', htmlChars: (finalArtifact.html || '').length, mdChars: (finalArtifact.md || '').length } : null,
      sourceMdRef: {
        generator: 'buildSourceMd',
        format: 'text/markdown',
        chars: sourceMd.length,
        lines: sourceMd.split('\n').length
      },
      sourceMd: sourceMd,
      project: projectForRecord(project)
    };
  }

  // ---------------------------------------------------------------------
  // 공개 API
  // ---------------------------------------------------------------------
  var api = {
    SCHEMA: SCHEMA,
    DATA_SCHEMA: DATA_SCHEMA,
    CURRENCY: CURRENCY,
    MAX_ROUNDS: MAX_ROUNDS,
    DEFAULT_MAX_FIXES: DEFAULT_MAX_FIXES,
    STATUS: STATUS,
    OUTCOME: OUTCOME,
    SEVERITIES: SEVERITIES,
    SEVERITY_ORDER: SEVERITY_ORDER,
    STEPS: STEPS,
    LIMITS: LIMITS,
    FIELD_TYPES: FIELD_TYPES,
    MAX_ASSIGNMENTS: IMPORT_LIMITS.assignments,
    ASSIGNMENT_OWNERS: ASSIGNMENT_OWNERS,
    ASSIGNMENT_ROLES: ASSIGNMENT_ROLES,
    ASSIGNMENT_STATUSES: ASSIGNMENT_STATUSES,
    ASSIGNMENT_TEXT_LIMITS: ASSIGNMENT_TEXT_LIMITS,
    StudioError: StudioError,
    ApprovalRequiredError: ApprovalRequiredError,
    InvalidTransitionError: InvalidTransitionError,
    escapeHtml: escapeHtml,
    sanitizeText: sanitizeText,
    findSensitive: findSensitive,
    scanSensitive: scanSensitive,
    evaluateIdeas: evaluateIdeas,
    normalizePolicy: normalizePolicy,
    normalizeEvaluation: normalizeEvaluation,
    prioritizeDefects: prioritizeDefects,
    createLoop: createLoop,
    startLoop: startLoop,
    applyFix: applyFix,
    haltByStop: haltByStop,
    decideApproval: decideApproval,
    requireApproved: requireApproved,
    createEmptyProject: createEmptyProject,
    validateProjectShape: validateProjectShape,
    normalizeProject: normalizeProject,
    addAssignment: addAssignment,
    removeAssignment: removeAssignment,
    setAssignmentField: setAssignmentField,
    removeRequirement: removeRequirement,
    assignmentRecheckNumbers: assignmentRecheckNumbers,
    findSelfReviewWarnings: findSelfReviewWarnings,
    buildAssignmentMd: buildAssignmentMd,
    validateStep: validateStep,
    stepStatusList: stepStatusList,
    normalizeCustomConfig: normalizeCustomConfig,
    composeCustomPrototype: composeCustomPrototype,
    exportStatusLabel: exportStatusLabel,
    buildSourceMd: buildSourceMd,
    buildSummaryMd: buildSummaryMd,
    buildSummaryHtml: buildSummaryHtml,
    buildRecord: buildRecord
  };

  global.StudioCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
