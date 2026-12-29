/*
 * AI-LAB Offline Studio — STUDIO-MVP-01 연동 슬롯 계약 (DRAFT · 오프라인 모의)
 *
 *  1) 스킬 카드 6종 수동 인계 슬롯 (STUDIO-MVP-03 / muse-1)
 *     - validateSkillCardBundle / parseSkillCardBundleText / applySkillCardToStep / exportSkillCardBundleMd
 *     - 모든 번들은 DRAFT (SYNTHETIC) 초안으로만 라벨링하며 운영 승격을 거부한다.
 *  2) 외부 도구 MOCK adapter 상태 계약 (STUDIO-MVP-04 / vooy-1)
 *     - MOCK_ADAPTER_STATES / MOCK_TOOLS / evaluateAdapterGate / transitionAdapterState
 *     - 실제 외부 호출·설치 코드 0줄. STOP=TRUE·미승인·유료 경로는 항상 차단(fail-closed).
 *
 * 순수 오프라인 모듈: 통신 API·외부 주소·설치/실행 코드 없음. DOM도 다루지 않는다.
 * 브라우저에서는 index.html의 <script src>로, Deno 테스트에서는 같은 전역(globalThis.StudioIntegrations)으로 쓴다.
 */
(function (global) {
  'use strict';

  var SCHEMA = 'studio-mvp-01-integrations/1';
  var SKILL_BUNDLE_SCHEMA = 'studio-mvp-01-skill-cards/1';
  var ADAPTER_SCHEMA = 'studio-mvp-01-mock-adapter/1';
  var DRAFT_LABEL = 'DRAFT (SYNTHETIC)';
  var MAX_BUNDLE_CHARS = 60000;
  var MAX_LIST_ITEMS = 20;
  var TEXT_LIMITS = { title: 200, prompt: 4000, item: 500, id: 120, author: 120, meta: 300, note: 1000 };

  // ---------------------------------------------------------------------
  // 공통 도우미
  // ---------------------------------------------------------------------
  function IntegrationError(code, message) {
    this.name = 'IntegrationError';
    this.code = code;
    this.message = message || code;
    if (Error.captureStackTrace) { Error.captureStackTrace(this, IntegrationError); }
  }
  IntegrationError.prototype = Object.create(Error.prototype);
  IntegrationError.prototype.constructor = IntegrationError;

  function isPlainObject(v) { return !!v && typeof v === 'object' && !Array.isArray(v); }

  function textOf(v) {
    if (typeof v !== 'string') { return ''; }
    return v.replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '').trim();
  }

  function clone(obj) { return JSON.parse(JSON.stringify(obj)); }

  function flattenLine(s) { return String(s || '').replace(/\s*\n\s*/g, ' ').trim(); }

  // ---------------------------------------------------------------------
  // 민감값 감지 (번들 가져오기 fail-closed 차단용 — 값은 담지 않고 유형만)
  // L-08 보강: studio_core.js의 normalizeSensitiveText/SENSITIVE_PATTERNS와 같은 규칙을 쓴다.
  // (NFKC 전각→ASCII · 제로폭/포맷 문자 제거 · 대시 통일 · 줄바꿈/공백 압축 · 40자 git SHA 제외)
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
  function isBenignHexDigest(token) {
    return (token.length === 40 || token.length === 64) && /^[0-9a-fA-F]+$/.test(token);
  }

  function containsSensitive(value) {
    var strings = [];
    var depthExceeded = false;
    (function walk(v, depth) {
      if (depth > SENSITIVE_SCAN_MAX_DEPTH) { depthExceeded = true; return; }
      if (typeof v === 'string') { if (v.length > 0) { strings.push(v); } return; }
      if (Array.isArray(v)) { for (var i = 0; i < v.length; i++) { walk(v[i], depth + 1); } return; }
      if (v && typeof v === 'object') {
        var keys = Object.keys(v);
        for (var k = 0; k < keys.length; k++) { walk(v[keys[k]], depth + 1); }
      }
    })(value, 0);
    var found = Object.create(null);
    if (depthExceeded) { found.nesting_depth = true; }
    for (var s = 0; s < strings.length; s++) {
      var scan = normalizeSensitiveText(strings[s]);
      for (var p = 0; p < SENSITIVE_PATTERNS.length; p++) {
        var pat = SENSITIVE_PATTERNS[p];
        pat.re.lastIndex = 0;
        var m;
        while ((m = pat.re.exec(scan)) !== null) {
          if (m[0].length === 0) { pat.re.lastIndex++; continue; }
          if (pat.type === 'long_token' && isBenignHexDigest(m[0])) { continue; }
          found[pat.type] = true;
        }
      }
    }
    return Object.keys(found).sort();
  }

  // ---------------------------------------------------------------------
  // 1. 스킬 카드 6종 스키마 (STUDIO-MVP-03 수용 슬롯)
  // ---------------------------------------------------------------------
  var SKILL_CARD_KINDS = [
    { id: 'empathy-problem', title: '공감/문제 정의', steps: [1, 2] },
    { id: 'similar-differentiation', title: '유사 서비스 선조사·차별화', steps: [3, 4] },
    { id: 'mvp-requirements', title: 'MVP 요구사항/수용테스트', steps: [5] },
    { id: 'ui-ux-accessibility', title: 'UI/UX/접근성', steps: [6] },
    { id: 'qa-debug', title: '기능 검증·디버깅', steps: [7, 8] },
    { id: 'pitch-storyboard', title: '발표/스토리보드', steps: [9] }
  ];

  var KIND_BY_ID = Object.create(null);
  (function () {
    for (var i = 0; i < SKILL_CARD_KINDS.length; i++) { KIND_BY_ID[SKILL_CARD_KINDS[i].id] = SKILL_CARD_KINDS[i]; }
  })();

  function normalizeSteps(card) {
    var raw = card && Array.isArray(card.steps) ? card.steps : (card && card.step !== undefined ? [card.step] : []);
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      var n = raw[i];
      if (typeof n === 'string' && /^\d+$/.test(n.trim())) { n = Number(n.trim()); }
      if (typeof n !== 'number' || Math.floor(n) !== n || n < 1 || n > 9) { return null; }
      if (out.indexOf(n) < 0) { out.push(n); }
    }
    out.sort(function (a, b) { return a - b; });
    return out.length ? out : null;
  }

  function normalizeStringList(value, path, errors) {
    if (value === undefined || value === null) { return []; }
    if (!Array.isArray(value)) { errors.push(path + '는 문자열 배열이어야 합니다.'); return []; }
    if (value.length > MAX_LIST_ITEMS) { errors.push(path + '는 최대 ' + MAX_LIST_ITEMS + '개까지입니다.'); return []; }
    var out = [];
    for (var i = 0; i < value.length; i++) {
      var item = textOf(value[i]);
      if (!item) { continue; }
      if (item.length > TEXT_LIMITS.item) { errors.push(path + '[' + i + '] 항목이 너무 깁니다(최대 ' + TEXT_LIMITS.item + '자).'); continue; }
      out.push(item);
    }
    return out;
  }

  // 필드명 브리지(memo c): 계약 정본 필드가 없으면 muse-1 원본 스키마의 별칭 필드를 읽는다.
  function pickAliasField(card, primary, aliases) {
    if (card[primary] !== undefined && card[primary] !== null) { return card[primary]; }
    for (var i = 0; i < aliases.length; i++) {
      var key = aliases[i];
      if (card[key] !== undefined && card[key] !== null) { return card[key]; }
    }
    return undefined;
  }

  function normalizeBridgeList(value, path, errors) {
    if (typeof value === 'string') { return normalizeStringList([value], path, errors); }
    return normalizeStringList(value, path, errors);
  }

  function failureGuardrails(card) {
    var raw = pickAliasField(card, 'failure_example', ['failureExamples']);
    var items = [];
    if (typeof raw === 'string') { items.push(raw); }
    else if (Array.isArray(raw)) { for (var i = 0; i < raw.length; i++) { items.push(raw[i]); } }
    var out = [];
    for (var j = 0; j < items.length && j < MAX_LIST_ITEMS; j++) {
      var t = textOf(items[j]);
      if (t) { out.push(('실패 예: ' + t).slice(0, TEXT_LIMITS.item)); }
    }
    return out;
  }

  // 화이트리스트 메타 정규화(memo b): 허용 키만 평범한 값(문자열·유한 숫자·불리언·문자열 배열)으로 복사한다.
  var BUNDLE_META_KEYS = {
    evidence_round2: ['source', 'skill_avg', 'general_avg', 'delta_avg', 'n', 'limits', 'adjudication_pending', 'acceptance', 'agreement'],
    slot_compat: ['derived_from', 'mapping', 'note']
  };

  function normalizeMetaObject(value, allowedKeys, path, errors) {
    if (value === undefined || value === null) { return null; }
    if (!isPlainObject(value)) { errors.push(path + '는 객체여야 합니다.'); return null; }
    var out = {};
    for (var i = 0; i < allowedKeys.length; i++) {
      var key = allowedKeys[i];
      if (!Object.prototype.hasOwnProperty.call(value, key)) { continue; }
      var item = value[key];
      if (typeof item === 'string') { out[key] = textOf(item).slice(0, TEXT_LIMITS.meta); }
      else if (typeof item === 'number' && isFinite(item)) { out[key] = item; }
      else if (typeof item === 'boolean') { out[key] = item; }
      else if (Array.isArray(item)) {
        var list = [];
        for (var j = 0; j < item.length && j < MAX_LIST_ITEMS; j++) {
          if (typeof item[j] === 'string') { var t = textOf(item[j]); if (t) { list.push(t.slice(0, TEXT_LIMITS.meta)); } }
        }
        out[key] = list;
      } else { errors.push(path + '.' + key + ' 값 형식이 지원되지 않습니다.'); }
    }
    return out;
  }

  // 번들 구조·6종 카드 완성도·운영 승격 금지·민감값을 검증한다.
  function validateSkillCardBundle(input) {
    var errors = [];
    var warnings = [];
    var result = {
      ok: false, code: 'INVALID_BUNDLE', errors: errors, warnings: warnings,
      label: DRAFT_LABEL, operational: false, draftOnly: true, bundle: null, cardCount: 0
    };
    if (!isPlainObject(input)) {
      errors.push('스킬 카드 번들은 객체(JSON object)여야 합니다.');
      return result;
    }
    if (input.operational === true || input.approvedForOps === true || input.production === true) {
      errors.push('운영 승격 금지: 이 슬롯은 ' + DRAFT_LABEL + ' 초안만 수용합니다.');
      result.code = 'OPERATIONAL_PROMOTION_BLOCKED';
    }
    var status = typeof input.status === 'string' && input.status.trim() ? input.status.trim().toUpperCase() : 'DRAFT';
    if (['APPROVED', 'OPERATIONAL', 'PRODUCTION', 'LIVE', 'RELEASED'].indexOf(status) >= 0) {
      errors.push('운영 상태 번들은 거부됩니다(운영 승격 금지): ' + status);
      result.code = 'OPERATIONAL_PROMOTION_BLOCKED';
    }
    if (input.syntheticOnly === false) {
      errors.push('합성(가상) 데이터 번들만 수용합니다: syntheticOnly는 true여야 합니다.');
    }
    if (input.schema !== SKILL_BUNDLE_SCHEMA) {
      errors.push('지원하지 않는 스킬 카드 번들 스키마입니다: ' + String(input.schema));
    }
    var sensitiveTypes = containsSensitive(input);
    if (sensitiveTypes.length) {
      errors.push('민감해 보이는 값이 감지되어 번들을 거부했습니다: ' + sensitiveTypes.join(', '));
      result.code = 'SENSITIVE_BLOCKED';
    }
    if (!Array.isArray(input.cards)) {
      errors.push('cards 배열이 필요합니다.');
      return result;
    }
    if (input.cards.length !== SKILL_CARD_KINDS.length) {
      errors.push('스킬 카드는 정확히 6장이어야 합니다. (현재 ' + input.cards.length + '장)');
    }
    var seen = Object.create(null);
    var stepCoverage = Object.create(null);
    var cards = [];
    for (var i = 0; i < input.cards.length; i++) {
      var card = input.cards[i];
      var prefix = 'cards[' + i + ']';
      if (!isPlainObject(card)) { errors.push(prefix + '는 객체여야 합니다.'); continue; }
      var id = textOf(card.id);
      if (!KIND_BY_ID[id]) {
        errors.push(prefix + '.id가 6종 스킬 카드에 없습니다: ' + (id || '(비어 있음)'));
        continue;
      }
      if (seen[id]) { errors.push('중복된 스킬 카드 id입니다: ' + id); continue; }
      seen[id] = true;
      var title = textOf(card.title);
      if (!title) { errors.push(prefix + ' (' + id + ') 제목이 비어 있습니다.'); }
      else if (title.length > TEXT_LIMITS.title) { errors.push(prefix + ' (' + id + ') 제목이 너무 깁니다.'); }
      var prompt = textOf(card.prompt);
      if (!prompt) { errors.push(prefix + ' (' + id + ') prompt가 비어 있습니다.'); }
      else if (prompt.length > TEXT_LIMITS.prompt) { errors.push(prefix + ' (' + id + ') prompt가 너무 깁니다(최대 ' + TEXT_LIMITS.prompt + '자).'); }
      var steps = normalizeSteps(card);
      if (!steps) { errors.push(prefix + ' (' + id + ') steps는 1~9 정수 배열이어야 합니다.'); }
      var outputFormat = textOf(pickAliasField(card, 'outputFormat', ['output_format']));
      if (outputFormat.length > TEXT_LIMITS.item) { errors.push(prefix + ' (' + id + ') outputFormat이 너무 깁니다.'); }
      var questions = normalizeBridgeList(pickAliasField(card, 'questions', ['min_input', 'minInput']), prefix + ' (' + id + ') questions', errors);
      var checklist = normalizeBridgeList(pickAliasField(card, 'checklist', ['acceptance', 'acceptanceCriteria']), prefix + ' (' + id + ') checklist', errors);
      var guardrailsRaw = pickAliasField(card, 'guardrails', []);
      var guardrails = guardrailsRaw === undefined ? failureGuardrails(card) : normalizeBridgeList(guardrailsRaw, prefix + ' (' + id + ') guardrails', errors);
      var dependencies = normalizeStringList(pickAliasField(card, 'dependencies', []), prefix + ' (' + id + ') dependencies', errors);
      var version = textOf(card.version).slice(0, TEXT_LIMITS.meta);
      var source = textOf(card.source).slice(0, TEXT_LIMITS.meta);
      var license = textOf(card.license).slice(0, TEXT_LIMITS.meta);
      var overlapNote = textOf(pickAliasField(card, 'overlap_note', ['overlapNote'])).slice(0, TEXT_LIMITS.meta);
      // 형식은 통과해도 내용이 비면 품질을 판단할 수 없다 — 거부하지 않고 드러낸다.
      var lacking = [];
      if (!version) { lacking.push('버전'); }
      if (!source) { lacking.push('출처'); }
      if (!license) { lacking.push('라이선스'); }
      if (!checklist.length) { lacking.push('체크리스트'); }
      if (lacking.length) { warnings.push('[' + id + '] ' + lacking.join('·') + '이(가) 비어 있습니다.'); }
      if (steps) {
        for (var s = 0; s < steps.length; s++) {
          if (stepCoverage[steps[s]]) { warnings.push(steps[s] + '단계에 스킬 카드가 2장 이상 연결됩니다(첫 카드 사용).'); }
          stepCoverage[steps[s]] = id;
        }
      }
      cards.push({
        id: id,
        kindTitle: KIND_BY_ID[id].title,
        title: title || KIND_BY_ID[id].title,
        steps: steps || [],
        prompt: prompt,
        questions: questions,
        checklist: checklist,
        guardrails: guardrails,
        outputFormat: outputFormat,
        version: version,
        source: source,
        license: license,
        dependencies: dependencies,
        overlapNote: overlapNote,
        status: 'DRAFT',
        operational: false,
        effectVerified: card.effectVerified === true,
        sourceLabel: DRAFT_LABEL
      });
    }
    var missing = [];
    for (var k = 0; k < SKILL_CARD_KINDS.length; k++) {
      if (!seen[SKILL_CARD_KINDS[k].id]) { missing.push(SKILL_CARD_KINDS[k].title + ' (' + SKILL_CARD_KINDS[k].id + ')'); }
    }
    if (missing.length) { errors.push('필수 스킬 카드가 빠졌습니다: ' + missing.join(', ')); }
    var uncovered = [];
    for (var d = 1; d <= 9; d++) { if (!stepCoverage[d]) { uncovered.push(d); } }
    if (uncovered.length) { warnings.push('스킬 카드가 연결되지 않은 단계: ' + uncovered.join(', ')); }
    var bundleMeta = {
      version: textOf(input.version).slice(0, TEXT_LIMITS.meta),
      effectVerified: input.effectVerified === true,
      note: textOf(input.note).slice(0, TEXT_LIMITS.note),
      evidenceRound2: normalizeMetaObject(pickAliasField(input, 'evidence_round2', ['evidenceRound2']), BUNDLE_META_KEYS.evidence_round2, 'evidence_round2', errors),
      slotCompat: normalizeMetaObject(pickAliasField(input, 'slot_compat', ['slotCompat']), BUNDLE_META_KEYS.slot_compat, 'slot_compat', errors)
    };
    if (errors.length) { return result; }
    // 6종 정본 순서로 정렬해 돌려준다(입력 순서와 무관하게 안정적).
    var order = Object.create(null);
    for (var o = 0; o < SKILL_CARD_KINDS.length; o++) { order[SKILL_CARD_KINDS[o].id] = o; }
    cards.sort(function (a, b) { return order[a.id] - order[b.id]; });
    result.ok = true;
    result.code = 'OK';
    result.cardCount = cards.length;
    result.bundle = {
      schema: SKILL_BUNDLE_SCHEMA,
      bundleId: textOf(input.bundleId).slice(0, TEXT_LIMITS.id) || 'imported-draft',
      title: textOf(input.title).slice(0, TEXT_LIMITS.title) || '스킬 카드 번들',
      author: textOf(input.author).slice(0, TEXT_LIMITS.author) || '(미기재)',
      status: 'DRAFT',
      label: DRAFT_LABEL,
      syntheticOnly: true,
      operational: false,
      draftOnly: true,
      version: bundleMeta.version,
      effectVerified: bundleMeta.effectVerified,
      note: bundleMeta.note,
      evidenceRound2: bundleMeta.evidenceRound2,
      slotCompat: bundleMeta.slotCompat,
      cards: cards
    };
    return result;
  }

  // 기본 내장 샘플 (가상 · DRAFT (SYNTHETIC)). muse-1의 STUDIO-MVP-03 산출물로 교체할 자리다.
  var DEFAULT_SKILL_BUNDLE = {
    schema: SKILL_BUNDLE_SCHEMA,
    bundleId: 'studio-mvp-03-skill-draft',
    title: 'STUDIO-MVP-03 스킬 카드 6종 — 기본 내장 샘플',
    author: 'STUDIO-MVP-03 슬롯 기본 샘플 (교체 예정)',
    status: 'DRAFT',
    label: DRAFT_LABEL,
    syntheticOnly: true,
    operational: false,
    cards: [
      {
        id: 'empathy-problem',
        title: '공감/문제 정의',
        steps: [1, 2],
        prompt: '가상의 사용자를 정하고, 그 사람이 겪는 불편을 관찰한 사실과 추측을 구분해 적는다. 관찰 근거를 2개 이상 쓰고, "누가 / 무엇을 할 수 있도록 / 어떤 변화"의 HMW 문장 초안을 만든다. 실제 개인정보는 쓰지 않는다.',
        questions: ['누가 언제 가장 불편을 느끼는가? (가상 사용자)', '직접 본 것과 추측한 것은 각각 무엇인가?', '성공하면 사용자의 행동이 어떻게 바뀌는가?'],
        checklist: ['관찰 근거가 2개 이상 있다', '가상 사용자와 상황이 구체적이다', 'HMW 문장이 한 문장으로 읽힌다'],
        guardrails: ['실제 사람의 이름·연락처 등 개인정보 금지', '확인하지 않은 수치·후기 생성 금지'],
        outputFormat: '1단계 표(주제·대상·관찰 근거), 2단계 HMW 문장'
      },
      {
        id: 'similar-differentiation',
        title: '유사 서비스 선조사·차별화',
        steps: [3, 4],
        prompt: '이미 있는 서비스·사례를 최소 2개 적고(가상 예시 가능), 제공 기능과 한계를 비교해 우리 아이디어의 차별점을 한 문장으로 정한다. 예상 반론 2개와 대응을 함께 적고 가중 평가로 사용할 아이디어 1개를 고른다.',
        questions: ['이미 있는 대안은 무엇이며 왜 충분하지 않은가?', '우리 차별점은 한 문장으로 무엇인가?', '가장 강한 반론은 무엇이고 어떻게 답할 것인가?'],
        checklist: ['유사 사례 2개 이상 비교', '차별점 1문장', '반론과 대응 2쌍', '가중 평가 계산 완료'],
        guardrails: ['경쟁 서비스에 대한 확인되지 않은 주장 금지', '합성 예시는 가상 표시'],
        outputFormat: '3단계 가중 평가 표, 4단계 유사 서비스·반론 표'
      },
      {
        id: 'mvp-requirements',
        title: 'MVP 요구사항/수용테스트',
        steps: [5],
        prompt: '핵심 기능을 요구사항 3~5개로 쪼개고, 각 요구사항마다 "무엇이 보이면 통과인지" 숫자나 문장으로 검증 가능한 수용기준을 붙인다. 범위 밖 기능은 명시적으로 제외한다.',
        questions: ['이번 MVP에 반드시 있어야 하는 기능은?', '각 요구사항을 어떻게 시험해 통과를 판정할 것인가?', '이번에 하지 않을 일은 무엇인가?'],
        checklist: ['요구사항 3개 이상', '모든 요구사항에 수용기준(5자 이상)', '빈 상태·오류 상태 수용기준 포함'],
        guardrails: ['검증할 수 없는 형용사만 쓰지 않는다', '과금 기능은 0원 원칙상 제외'],
        outputFormat: '5단계 요구사항·수용기준 목록'
      },
      {
        id: 'ui-ux-accessibility',
        title: 'UI/UX/접근성',
        steps: [6],
        prompt: '한 화면에서 핵심 과업을 끝낼 수 있게 화면 흐름을 그리고, 버튼·폼·오류 안내·빈 상태를 실제로 동작하는 로컬 HTML 시제품으로 만든다. 키보드 이동, 레이블, 대비, 44px 터치 영역을 확인한다.',
        questions: ['첫 화면에서 사용자가 바로 할 수 있는 행동은?', '빈 상태·오류 상태를 어떻게 안내하는가?', '키보드만으로 끝까지 사용할 수 있는가?'],
        checklist: ['레이블과 aria-label이 있다', '오류 안내가 구체적이다', '색만으로 상태를 구분하지 않는다', '외부 요청 0건'],
        guardrails: ['외부 스크립트·외부 자원 금지', '사용자 입력은 textContent로만 표시'],
        outputFormat: '6단계 로컬 HTML 시제품, 설명 MD'
      },
      {
        id: 'qa-debug',
        title: '기능 검증·디버깅',
        steps: [7, 8],
        prompt: '수용기준으로 시제품을 독립 검토자 입장에서 시험하고, 결함을 심각도(critical/major/minor)와 기준 ID로 기록한다. 우선순위대로 회당 최대 3개를 고쳐 최대 3라운드 안에서 재검토하고, 회귀·점수 하락 시 직전 최고 버전으로 롤백한다.',
        questions: ['수용기준 중 실패한 항목은 무엇인가?', '가장 심각한 결함은 무엇인가?', '고친 뒤 이전에 통과한 기준이 다시 깨지지 않았는가?'],
        checklist: ['결함마다 기준 ID·심각도·요약', '회차당 최대 3개 수정', '회귀 검사', 'PASS여도 승인 전에는 최종본 아님'],
        guardrails: ['자기 채점 금지(작성자와 검토자 분리)', '외부 AI 자동 호출 금지'],
        outputFormat: '7단계 검토 기록, 8단계 버전별 기록 표'
      },
      {
        id: 'pitch-storyboard',
        title: '발표/스토리보드',
        steps: [9],
        prompt: '문제→근거→해결 아이디어→시제품→검증 결과→다음 단계 순서로 발표 요약을 만들고, 각 장면의 화면과 말할 내용을 스토리보드 표로 정리한다. 확인되지 않은 수치나 후기는 쓰지 않는다.',
        questions: ['청중이 기억해야 할 한 문장은 무엇인가?', '검증 결과를 어떤 숫자와 화면으로 보여 줄 것인가?', '다음 단계에서 무엇을 시험할 것인가?'],
        checklist: ['발표 요약 MD/HTML 내보내기', '모든 수치에 출처 또는 가상 표시', '스토리보드 장면 5개 내외'],
        guardrails: ['허위 수치·지어낸 후기 금지', '실제 개인정보·비밀값 금지'],
        outputFormat: '9단계 발표용 요약 MD/HTML, 장면별 스토리보드 표'
      }
    ]
  };

  function getDefaultSkillBundle() {
    return clone(DEFAULT_SKILL_BUNDLE);
  }

  // Markdown("## [카드id] 제목" + "- steps:" + "### 질문/체크리스트/가드레일") 형식 파서
  function parseSkillCardMd(md) {
    var lines = String(md).replace(/\r\n?/g, '\n').split('\n');
    var meta = {};
    var cards = [];
    var cur = null;
    var section = null;
    var sectionKey = { '질문': 'questions', '체크리스트': 'checklist', '가드레일': 'guardrails' };
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (!line) { continue; }
      var m;
      if ((m = /^##\s+\[([a-z0-9\-]+)\]\s*(.*)$/i.exec(line))) {
        cur = { id: m[1].toLowerCase(), title: m[2].trim(), steps: [], prompt: '', outputFormat: '', questions: [], checklist: [], guardrails: [] };
        cards.push(cur);
        section = null;
        continue;
      }
      if (/^###\s+/.test(line)) {
        var h = line.replace(/^###\s+/, '').trim();
        section = sectionKey[h] || null;
        continue;
      }
      if (!cur) {
        if (line.charAt(0) === '-') {
          var mm = /^-\s*([A-Za-z][A-Za-z0-9]*)\s*:\s*(.*)$/.exec(line);
          if (mm) { meta[mm[1]] = mm[2].trim(); }
        }
        continue;
      }
      if (section) {
        if (line.charAt(0) === '-') {
          var item = line.slice(1).trim();
          if (item && item !== '(없음)') { cur[section].push(item); }
        }
        continue;
      }
      if (line.charAt(0) === '-') {
        var kv = /^-\s*([A-Za-z][A-Za-z0-9]*)\s*:\s*(.*)$/.exec(line);
        if (kv) {
          var key = kv[1];
          var val = kv[2].trim();
          if (key === 'steps') {
            var parts = val.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
            cur.steps = parts.map(function (x) { return /^\d+$/.test(x) ? Number(x) : x; });
          } else if (key === 'prompt') {
            cur.prompt = val;
          } else if (key === 'outputFormat' || key === 'version' || key === 'source' || key === 'license' || key === 'overlapNote') {
            cur[key] = val;
          } else if (key === 'dependencies') {
            cur.dependencies = val.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
          }
        }
      }
    }
    if (cards.length === 0) {
      return { ok: false, errors: ['Markdown에서 "## [카드id] 제목" 형식의 카드 섹션을 찾지 못했습니다.'] };
    }
    return {
      ok: true,
      bundle: {
        schema: meta.schema || SKILL_BUNDLE_SCHEMA,
        bundleId: meta.bundleId || 'imported-md-draft',
        title: meta.title || '가져온 스킬 카드 번들',
        author: meta.author || '',
        version: meta.version || '',
        note: meta.note || '',
        status: meta.status || 'DRAFT',
        syntheticOnly: meta.syntheticOnly === 'false' ? false : true,
        cards: cards
      }
    };
  }

  function parseSkillCardBundleText(text, format) {
    if (typeof text !== 'string') {
      return { ok: false, code: 'INVALID_TEXT', format: '', errors: ['번들 텍스트가 문자열이 아닙니다.'], bundle: null };
    }
    if (text.length > MAX_BUNDLE_CHARS) {
      return { ok: false, code: 'BUNDLE_TOO_LARGE', format: '', errors: ['번들 텍스트가 너무 큽니다(최대 ' + MAX_BUNDLE_CHARS + '자).'], bundle: null };
    }
    var trimmed = text.replace(/^\uFEFF/, '').trim();
    if (!trimmed) {
      return { ok: false, code: 'EMPTY_TEXT', format: '', errors: ['번들 텍스트가 비어 있습니다.'], bundle: null };
    }
    var fmt = format === 'json' || format === 'md' ? format : (trimmed.charAt(0) === '{' || trimmed.charAt(0) === '[' ? 'json' : 'md');
    var parsed = null;
    if (fmt === 'json') {
      try {
        parsed = JSON.parse(trimmed);
      } catch (e) {
        return { ok: false, code: 'INVALID_JSON', format: 'json', errors: ['JSON 구문 오류: ' + (e && e.message ? e.message : '')], bundle: null };
      }
    } else {
      var mdRes = parseSkillCardMd(trimmed);
      if (!mdRes.ok) {
        return { ok: false, code: 'INVALID_MARKDOWN', format: 'md', errors: mdRes.errors, bundle: null };
      }
      parsed = mdRes.bundle;
    }
    var v = validateSkillCardBundle(parsed);
    if (!v.ok) {
      return { ok: false, code: v.code || 'INVALID_BUNDLE', format: fmt, errors: v.errors, validation: v, bundle: null };
    }
    return { ok: true, code: 'OK', format: fmt, bundle: v.bundle, validation: v, label: DRAFT_LABEL, errors: [] };
  }

  function exportSkillCardBundleMd(bundle) {
    var v = validateSkillCardBundle(bundle);
    if (!v.ok) { throw new IntegrationError(v.code || 'INVALID_BUNDLE', v.errors.join(' / ')); }
    var b = v.bundle;
    var L = [];
    L.push('# ' + b.title + ' — ' + DRAFT_LABEL);
    L.push('');
    L.push('> ' + DRAFT_LABEL + ' 오프라인 수동 인계용 초안입니다. 운영 승격하지 마세요. 외부 호출 0건 · 비용 0원.');
    L.push('');
    L.push('- schema: ' + SKILL_BUNDLE_SCHEMA);
    L.push('- bundleId: ' + b.bundleId);
    L.push('- title: ' + flattenLine(b.title));
    L.push('- author: ' + flattenLine(b.author));
    if (b.version) { L.push('- version: ' + flattenLine(b.version)); }
    if (b.note) { L.push('- note: ' + flattenLine(b.note)); }
    L.push('- status: DRAFT');
    L.push('- syntheticOnly: true');
    L.push('');
    for (var i = 0; i < b.cards.length; i++) {
      var c = b.cards[i];
      L.push('## [' + c.id + '] ' + flattenLine(c.title));
      L.push('- steps: ' + c.steps.join(','));
      L.push('- prompt: ' + flattenLine(c.prompt));
      L.push('- outputFormat: ' + flattenLine(c.outputFormat));
      ['version', 'source', 'license', 'overlapNote'].forEach(function (k) { if (c[k]) { L.push('- ' + k + ': ' + flattenLine(c[k])); } });
      if (c.dependencies.length) { L.push('- dependencies: ' + c.dependencies.map(flattenLine).join(', ')); }
      L.push('### 질문');
      if (c.questions.length) { for (var q = 0; q < c.questions.length; q++) { L.push('- ' + flattenLine(c.questions[q])); } } else { L.push('- (없음)'); }
      L.push('### 체크리스트');
      if (c.checklist.length) { for (var k = 0; k < c.checklist.length; k++) { L.push('- ' + flattenLine(c.checklist[k])); } } else { L.push('- (없음)'); }
      L.push('### 가드레일');
      if (c.guardrails.length) { for (var g = 0; g < c.guardrails.length; g++) { L.push('- ' + flattenLine(c.guardrails[g])); } } else { L.push('- (없음)'); }
      L.push('');
    }
    return L.join('\n') + '\n';
  }

  // 번들 → 해당 단계의 스킬 카드 프롬프트 인계문을 만든다. 항상 DRAFT (SYNTHETIC) 라벨을 붙인다.
  function applySkillCardToStep(bundle, stepNo, options) {
    var base = {
      ok: false, code: '', step: stepNo, label: DRAFT_LABEL, operational: false, draftOnly: true,
      card: null, cards: [], handoffText: '', errors: []
    };
    if (typeof stepNo !== 'number' || Math.floor(stepNo) !== stepNo || stepNo < 1 || stepNo > 9) {
      base.code = 'INVALID_STEP';
      base.errors.push('단계 번호는 1~9 정수여야 합니다.');
      return base;
    }
    var v = validateSkillCardBundle(bundle);
    if (!v.ok) {
      base.code = 'INVALID_BUNDLE';
      base.errors = v.errors.slice();
      return base;
    }
    var matches = [];
    for (var i = 0; i < v.bundle.cards.length; i++) {
      if (v.bundle.cards[i].steps.indexOf(stepNo) >= 0) { matches.push(v.bundle.cards[i]); }
    }
    if (matches.length === 0) {
      base.code = 'NO_CARD_FOR_STEP';
      base.errors.push(stepNo + '단계에 연결된 스킬 카드가 없습니다.');
      return base;
    }
    var card = matches[0];
    var L = [];
    L.push('[' + DRAFT_LABEL + '] ' + card.title + ' — ' + stepNo + '단계 프롬프트 (오프라인 수동 인계 · 외부 호출 없음)');
    L.push('');
    L.push('▶ 프롬프트');
    L.push(card.prompt);
    if (card.questions.length) {
      L.push('');
      L.push('▶ 질문');
      for (var q = 0; q < card.questions.length; q++) { L.push((q + 1) + '. ' + card.questions[q]); }
    }
    if (card.checklist.length) {
      L.push('');
      L.push('▶ 체크리스트');
      for (var c = 0; c < card.checklist.length; c++) { L.push('- [ ] ' + card.checklist[c]); }
    }
    if (card.outputFormat) {
      L.push('');
      L.push('▶ 출력 형식');
      L.push(card.outputFormat);
    }
    if (card.guardrails.length) {
      L.push('');
      L.push('▶ 가드레일');
      for (var g = 0; g < card.guardrails.length; g++) { L.push('- ' + card.guardrails[g]); }
    }
    L.push('');
    L.push('※ 이 카드는 ' + DRAFT_LABEL + ' 초안입니다. 운영 승격 금지 · 외부 호출 0건 · 비용 0원 · STOP=TRUE.');
    base.ok = true;
    base.code = 'OK';
    base.card = card;
    base.cards = matches;
    base.handoffText = L.join('\n');
    return base;
  }

  // ---------------------------------------------------------------------
  // 2. 외부 도구 MOCK adapter 상태 계약 (STUDIO-MVP-04 수용 슬롯)
  // ---------------------------------------------------------------------
  var MOCK_ADAPTER_STATES = {
    UNCONNECTED: {
      code: 'UNCONNECTED', label: '미연결', blocked: true, requiresAuth: false,
      description: '외부 도구가 연결되지 않은 초기 상태입니다. 실제 연결 코드는 없습니다.'
    },
    AUTH_REQUIRED: {
      code: 'AUTH_REQUIRED', label: '인증 필요', blocked: true, requiresAuth: true,
      description: '실제 연결에는 인증이 필요하지만 오프라인·0원 원칙상 인증 호출을 하지 않습니다.'
    },
    ZERO_COST_BLOCKED: {
      code: 'ZERO_COST_BLOCKED', label: '0원 원칙 차단', blocked: true, requiresAuth: false,
      description: '과금·유료 호출이 필요한 경로는 0원 한도(0원)로 차단합니다.'
    },
    SIMULATED: {
      code: 'SIMULATED', label: '모의 실행', blocked: false, requiresAuth: false,
      description: '외부 호출 없이 화면 상태만 모의로 보여 주는 상태입니다. STOP 해제·명시 승인 전에는 실행이 차단됩니다.'
    },
    APPROVAL_REQUIRED: {
      code: 'APPROVAL_REQUIRED', label: '승인 대기', blocked: true, requiresAuth: false,
      description: '모의 결과를 실제 반영처럼 쓰려면 사용자 명시 승인이 필요합니다.'
    }
  };

  var MOCK_ADAPTER_STATE_ORDER = ['UNCONNECTED', 'AUTH_REQUIRED', 'ZERO_COST_BLOCKED', 'SIMULATED', 'APPROVAL_REQUIRED'];

  var MOCK_TOOLS = [
    {
      id: 'higgsfield', name: 'Higgsfield', category: 'AI 영상 생성(외부 서비스)',
      purpose: 'AI 영상 생성 도구 — 이 슬롯은 모의 상태 계약만 다룹니다.',
      initialState: 'UNCONNECTED',
      manualFallback: '외부 호출 없이 스토리보드·샷 목록을 수동 작성하고, 영상 클립은 합성 예시 자료로 대체합니다.'
    },
    {
      id: 'capcut', name: 'CapCut', category: '영상 편집(설치형·앱)',
      purpose: '영상 편집 도구 — 설치·로그인 없이 모의 상태만 표시합니다.',
      initialState: 'UNCONNECTED',
      manualFallback: '설치·로그인 없이 6단계 로컬 HTML 시제품과 발표용 요약 MD로 대체합니다.'
    },
    {
      id: 'skydive', name: 'Skydive', category: '외부 연동 도구(모의)',
      purpose: '외부 연동 도구 — 실제 호출 0건.',
      initialState: 'UNCONNECTED',
      manualFallback: '수동 인계서와 체크리스트로 대체하고, 결과 점수는 3단계 가중 평가 표에 기록합니다.'
    },
    {
      id: 'ffmpeg', name: 'FFmpeg', category: '로컬 영상 변환(설치 필요)',
      purpose: '로컬 영상 변환 도구 — 설치·실행 코드 0줄.',
      initialState: 'UNCONNECTED',
      manualFallback: '설치·변환 없이 브라우저 미리보기와 HTML/MD 산출물 다운로드로 대체합니다.'
    }
  ];

  var MOCK_TRANSITIONS = {
    UNCONNECTED: ['AUTH_REQUIRED', 'ZERO_COST_BLOCKED', 'APPROVAL_REQUIRED'],
    AUTH_REQUIRED: ['UNCONNECTED', 'ZERO_COST_BLOCKED'],
    ZERO_COST_BLOCKED: ['UNCONNECTED', 'APPROVAL_REQUIRED'],
    APPROVAL_REQUIRED: ['SIMULATED', 'UNCONNECTED'],
    SIMULATED: ['APPROVAL_REQUIRED', 'UNCONNECTED']
  };

  function findTool(toolId) {
    for (var i = 0; i < MOCK_TOOLS.length; i++) {
      if (MOCK_TOOLS[i].id === toolId || MOCK_TOOLS[i].name === toolId) { return MOCK_TOOLS[i]; }
    }
    return null;
  }

  function normalizeAdapterContext(context) {
    var c = isPlainObject(context) ? context : {};
    var stop = typeof c.stop === 'boolean' ? c.stop : true; // 기본값 STOP=TRUE (fail-closed)
    var approved = c.approved === true;
    var cost = c.costKrw === undefined ? 0 : c.costKrw;
    var budget = c.budgetLimitKrw === undefined ? 0 : c.budgetLimitKrw;
    var invalidCost = typeof cost !== 'number' || !isFinite(cost) || cost < 0;
    var invalidBudget = typeof budget !== 'number' || !isFinite(budget) || budget < 0;
    return {
      stop: stop,
      approved: approved,
      costKrw: invalidCost ? 0 : cost,
      budgetLimitKrw: invalidBudget ? 0 : budget,
      invalidCost: invalidCost,
      invalidBudget: invalidBudget
    };
  }

  function createAdapterRegistry() {
    var states = {};
    for (var i = 0; i < MOCK_TOOLS.length; i++) { states[MOCK_TOOLS[i].id] = MOCK_TOOLS[i].initialState; }
    return {
      schema: ADAPTER_SCHEMA,
      stop: true,
      approved: false,
      budgetLimitKrw: 0,
      externalCalls: 0,
      installCode: false,
      states: states
    };
  }

  // 게이트 판정: 차단 사유를 모두 모아 blockedBy에 넣고, 하나라도 있으면 allowed=false.
  function evaluateAdapterGate(toolId, state, context) {
    var tool = findTool(toolId);
    var ctx = normalizeAdapterContext(context);
    var out = {
      schema: ADAPTER_SCHEMA,
      toolId: tool ? tool.id : String(toolId),
      toolName: tool ? tool.name : '(알 수 없음)',
      state: state,
      stateLabel: '',
      allowed: false,
      code: '',
      blockedBy: [],
      simulated: false,
      externalCalls: 0,
      costKrw: 0,
      budgetLimitKrw: ctx.budgetLimitKrw,
      stop: ctx.stop,
      approved: ctx.approved,
      installCode: false,
      manualFallback: tool ? tool.manualFallback : '알 수 없는 도구는 실행·대체 안내를 제공하지 않습니다.',
      reason: ''
    };
    if (!tool) {
      out.code = 'UNKNOWN_TOOL';
      out.blockedBy = ['UNKNOWN_TOOL'];
      out.reason = '등록되지 않은 도구입니다(4종: Higgsfield, CapCut, Skydive, FFmpeg).';
      return out;
    }
    if (!MOCK_ADAPTER_STATES[state]) {
      out.code = 'INVALID_STATE';
      out.blockedBy = ['INVALID_STATE'];
      out.stateLabel = '(알 수 없는 상태)';
      out.reason = 'MOCK adapter 계약에 없는 상태입니다.';
      return out;
    }
    var meta = MOCK_ADAPTER_STATES[state];
    out.stateLabel = meta.label;
    var blockedBy = [];
    if (state !== 'SIMULATED') { blockedBy.push(state); }
    if (ctx.stop) { blockedBy.push('STOP_ACTIVE'); }
    if (ctx.invalidCost || ctx.invalidBudget) { blockedBy.push('INVALID_COST'); }
    else if (ctx.costKrw > ctx.budgetLimitKrw) { blockedBy.push('ZERO_COST_BLOCKED'); }
    if (!ctx.approved && (state === 'SIMULATED' || state === 'APPROVAL_REQUIRED')) { blockedBy.push('APPROVAL_REQUIRED'); }
    // 중복 제거(순서 유지)
    var uniq = [];
    for (var i = 0; i < blockedBy.length; i++) { if (uniq.indexOf(blockedBy[i]) < 0) { uniq.push(blockedBy[i]); } }
    out.blockedBy = uniq;
    if (uniq.length === 0) {
      out.allowed = true;
      out.code = 'SIMULATED_OK';
      out.simulated = true;
      out.reason = '승인된 모의 표시만 허용됩니다. 외부 호출 0건 · 비용 0원.';
    } else {
      out.code = uniq[0];
      var reasons = {
        UNCONNECTED: '미연결 상태입니다. 수동 대체 안내를 사용하세요.',
        AUTH_REQUIRED: '인증이 필요한 상태입니다. 오프라인에서는 인증할 수 없습니다.',
        ZERO_COST_BLOCKED: '0원 한도를 넘는 경로라 차단합니다.',
        APPROVAL_REQUIRED: '명시 승인이 없어 차단합니다.',
        STOP_ACTIVE: 'STOP=TRUE — 연구소 전역 중단 상태에서는 실행이 차단됩니다.',
        INVALID_COST: '비용·한도 값이 올바르지 않아 차단합니다.'
      };
      out.reason = reasons[uniq[0]] || '차단되었습니다.';
    }
    return out;
  }

  // 상태 전이: STOP=TRUE이면 전이 자체를 차단하고, SIMULATED 진입은 승인·0원일 때만 허용한다.
  function transitionAdapterState(toolId, fromState, toState, context) {
    var tool = findTool(toolId);
    var ctx = normalizeAdapterContext(context);
    var out = { ok: false, code: '', toolId: tool ? tool.id : String(toolId), from: fromState, to: toState, state: fromState, allowed: false, stop: ctx.stop, approved: ctx.approved, externalCalls: 0 };
    if (!tool) { out.code = 'UNKNOWN_TOOL'; return out; }
    if (!MOCK_ADAPTER_STATES[fromState] || !MOCK_ADAPTER_STATES[toState]) { out.code = 'INVALID_STATE'; return out; }
    if (ctx.stop) { out.code = 'STOP_ACTIVE'; return out; }
    var allowedNext = MOCK_TRANSITIONS[fromState] || [];
    if (fromState === toState || allowedNext.indexOf(toState) < 0) { out.code = 'INVALID_TRANSITION'; return out; }
    if (toState === 'SIMULATED') {
      if (ctx.invalidCost || ctx.invalidBudget || ctx.costKrw > ctx.budgetLimitKrw) { out.code = 'ZERO_COST_BLOCKED'; return out; }
      if (!ctx.approved) { out.code = 'APPROVAL_REQUIRED'; return out; }
    }
    out.ok = true;
    out.code = 'OK';
    out.state = toState;
    out.allowed = toState === 'SIMULATED';
    return out;
  }

  function getIntegrationSummary() {
    return {
      schema: SCHEMA,
      draftLabel: DRAFT_LABEL,
      skillCardKinds: SKILL_CARD_KINDS.map(function (k) { return { id: k.id, title: k.title, steps: k.steps.slice() }; }),
      adapterStates: MOCK_ADAPTER_STATE_ORDER.slice(),
      tools: MOCK_TOOLS.map(function (t) { return t.name; }),
      stopDefault: true,
      costLimitKrw: 0,
      externalCalls: 0,
      installCode: false
    };
  }

  var api = {
    SCHEMA: SCHEMA,
    SKILL_BUNDLE_SCHEMA: SKILL_BUNDLE_SCHEMA,
    ADAPTER_SCHEMA: ADAPTER_SCHEMA,
    DRAFT_LABEL: DRAFT_LABEL,
    MAX_BUNDLE_CHARS: MAX_BUNDLE_CHARS,
    SKILL_CARD_KINDS: SKILL_CARD_KINDS,
    MOCK_ADAPTER_STATES: MOCK_ADAPTER_STATES,
    MOCK_ADAPTER_STATE_ORDER: MOCK_ADAPTER_STATE_ORDER,
    MOCK_TOOLS: MOCK_TOOLS,
    MOCK_TRANSITIONS: MOCK_TRANSITIONS,
    IntegrationError: IntegrationError,
    validateSkillCardBundle: validateSkillCardBundle,
    getDefaultSkillBundle: getDefaultSkillBundle,
    parseSkillCardBundleText: parseSkillCardBundleText,
    exportSkillCardBundleMd: exportSkillCardBundleMd,
    applySkillCardToStep: applySkillCardToStep,
    createAdapterRegistry: createAdapterRegistry,
    normalizeAdapterContext: normalizeAdapterContext,
    evaluateAdapterGate: evaluateAdapterGate,
    transitionAdapterState: transitionAdapterState,
    getIntegrationSummary: getIntegrationSummary
  };

  global.StudioIntegrations = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
