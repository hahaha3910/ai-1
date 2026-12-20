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
  var DEFAULT_MAX_FIXES = 3;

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
  // 민감값(개인정보·비밀) 감지 — 저장/내보내기 fail-closed 차단용
  // 값 자체는 절대 로그/화면에 다시 쓰지 않고 유형만 보고한다.
  // ---------------------------------------------------------------------
  var SENSITIVE_PATTERNS = [
    { type: 'email', re: /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g },
    { type: 'rrn', re: /\b\d{6}[- ]?\d{7}\b/g },
    { type: 'card', re: /\b(?:\d{4}[- ]?){3}\d{4}\b/g },
    { type: 'phone', re: /(?:\+?82[- ]?)?0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}/g },
    { type: 'api_key', re: /(?:ghp_|gho_|ghs_|github_pat_|sk-|AIza)[A-Za-z0-9_\-]{10,}/g },
    { type: 'long_token', re: /\b[A-Za-z0-9]{32,}\b/g },
    { type: 'secret_kv', re: /(?:password|passwd|secret|token)\s*[:=]\s*\S{4,}/gi }
  ];

  function findSensitive(text) {
    var out = [];
    if (typeof text !== 'string' || text.length === 0) { return out; }
    for (var i = 0; i < SENSITIVE_PATTERNS.length; i++) {
      var pat = SENSITIVE_PATTERNS[i];
      pat.re.lastIndex = 0;
      var m;
      while ((m = pat.re.exec(text)) !== null) {
        out.push({ type: pat.type, index: m.index, length: m[0].length });
        if (m[0].length === 0) { pat.re.lastIndex++; }
      }
    }
    return out;
  }

  function collectStrings(value, path, out) {
    if (typeof value === 'string') {
      if (value.length > 0) { out.push({ path: path, text: value }); }
    } else if (Array.isArray(value)) {
      for (var i = 0; i < value.length; i++) {
        collectStrings(value[i], path + '[' + i + ']', out);
      }
    } else if (value && typeof value === 'object') {
      var keys = Object.keys(value);
      for (var k = 0; k < keys.length; k++) {
        collectStrings(value[keys[k]], path ? path + '.' + keys[k] : keys[k], out);
      }
    }
  }

  // 프로젝트(또는 임의 객체) 전체에서 민감해 보이는 문자열을 찾는다.
  // 반환: { ok, findings: [{ path, type }] } — 원문 값은 담지 않는다.
  function scanSensitive(value) {
    var strings = [];
    collectStrings(value, '', strings);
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
    var seen = {};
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
      var scores = idea.scores || {};
      var raw = 0;
      var breakdown = [];
      for (var k = 0; k < criteria.length; k++) {
        var crit = criteria[k];
        var sv = scores[crit.id];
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
    var defects = [];
    var seen = {};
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
      step5: { requirements: [] },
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

  // 외부 JSON 불러오기 검증 — 스키마·필수 구조가 다르면 거부한다.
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
    if (!Array.isArray(p.step3.criteria) || !Array.isArray(p.step3.ideas)) {
      throw new StudioError('INVALID_PROJECT', 'step3 기준/아이디어 형식이 잘못되었습니다.');
    }
    if (!Array.isArray(p.step7.reviews)) {
      throw new StudioError('INVALID_PROJECT', 'step7.reviews 형식이 잘못되었습니다.');
    }
    return true;
  }

  // 불러온 프로젝트를 빈 프로젝트 기본값 위에 안전하게 병합(누락 키 보완).
  function normalizeProject(input) {
    validateProjectShape(input);
    var base = createEmptyProject();
    var out = JSON.parse(JSON.stringify(input));
    var keys = Object.keys(base);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (out[k] === undefined || out[k] === null) { out[k] = base[k]; continue; }
      if (isPlainObject(base[k]) && isPlainObject(out[k])) {
        var sub = Object.keys(base[k]);
        for (var j = 0; j < sub.length; j++) {
          if (out[k][sub[j]] === undefined) { out[k][sub[j]] = base[k][sub[j]]; }
        }
      }
    }
    out.schema = SCHEMA;
    return out;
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
    var seen = {};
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
      project: project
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
