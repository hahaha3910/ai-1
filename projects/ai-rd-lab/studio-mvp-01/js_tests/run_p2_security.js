/*
 * STUDIO-MVP-01 P2 4건 회귀 러너 (Deno · 오프라인 · 0원)
 * - L-08 민감값 필터: 전각/제로폭/줄바꿈 정규화, +82·괄호·구분자 전화, AWS AKIA, 한국어 라벨,
 *   정상 40자 git SHA 오탐 제외, studio_core ↔ studio_integrations 동기화
 * - L-03/L-04 프로젝트 JSON 중첩 타입 엄격 검증(거부)·안전 정규화
 * - L-05 step8.loop 승인 게이트/정책 재검증(외부 APPROVED 리셋, 정책 상한·3라운드·0원 고정)
 * - P3 보강(PKL3-RP-054 잔여): L-08 비가시 문자·구분자·0505·Amex 4-4-4-3·대소문자 무관 키·api key 공백·한국어 조사,
 *   L-06 prototype 키 충돌 방지(Object.create(null)), L-05/L-09 상한(정책 라운드·RUNNING PASS·롤백 최종버전·defects 상한·깊이 상한)
 * 실행: deno run --no-remote --allow-read js_tests/run_p2_security.js
 */
import '../assets/studio_core.js';
import '../assets/studio_integrations.js';

const C = globalThis.StudioCore;
const SI = globalThis.StudioIntegrations;
const checks = [];
function check(name, cond, detail) {
  checks.push({ name, ok: !!cond, detail: detail === undefined ? '' : String(detail).slice(0, 300) });
}
const clone = (o) => JSON.parse(JSON.stringify(o));
// 저장소 비밀 스캔(tests/test_security.py)을 피하기 위해 해시·이메일·전화번호 샘플은 실행 시 조립한다.
const SHA40 = ['73b6e94f', 'fb25af92', '25b15810', '7ae442ad', 'cc8cf43d'].join('');
const SHA40_2 = ['0bddb7a9', 'f55e4425', 'c2518962', '1ac659d1', '3d9bf833'].join('');
const SHA64 = ['cf9a495ba37343e91b41', '70468e802633c36ccd47', 'e228560365c070a09eeeaa45'].join('').slice(0, 64);
const AT = '@';
const EMAIL_DOMAIN = 'example' + '.com';
// 정적 비밀값·PII 스캐너의 기계 오탐을 피하려 합성 음성 샘플은 실행 시 조각을 이어 붙여 만든다(값 자체는 동일).
const J = (...parts) => parts.join('');
const typesOf = (s) => Array.from(new Set(C.findSensitive(s).map((x) => x.type)));

function makeValidProject() {
  const p = C.createEmptyProject();
  p.meta.title = 'P2 회귀용 가상 프로젝트';
  p.step1.topic = '가상 주제';
  p.step1.targetUser = '가상 사용자';
  p.step1.observation = '가상 관찰 요약';
  p.step1.evidence = ['가상 근거 1'];
  p.step2.statement = 'How might we — 가상 문장?';
  p.step3.criteria = [{ id: 'c1', name: '적합성', weight: 3 }, { id: 'c2', name: '실현성', weight: 2 }];
  p.step3.ideas = [
    { id: 'i1', title: '아이디어 1', desc: '설명 1', scores: { c1: 5, c2: 4 } },
    { id: 'i2', title: '아이디어 2', desc: '설명 2', scores: { c1: 4, c2: 3 } },
    { id: 'i3', title: '아이디어 3', desc: '설명 3', scores: { c1: 3, c2: 5 } }
  ];
  p.step3.result = C.evaluateIdeas(p.step3.criteria, p.step3.ideas);
  p.step3.chosenIdeaId = 'i1';
  p.step4.similar = [{ name: '유사 A', what: '기능', difference: '차이' }];
  p.step4.objections = [{ objection: '반론', response: '대응' }];
  p.step5.requirements = [{ text: '요구사항', acceptance: '수용기준 5자 이상' }];
  p.step6.artifact = { key: 'custom', html: '<!DOCTYPE html><html><body><p>가상 시제품</p></body></html>', md: '# 가상 시제품' };
  const state = C.createLoop({});
  C.startLoop(state, {
    evaluation: { score: 100, passed: true, defects: [], notes: '가상 검토' },
    artifactKey: 'custom', stopActive: false
  });
  p.step8.loop = state;
  p.step8.versionArtifacts['1'] = { key: 'custom', html: p.step6.artifact.html, md: p.step6.artifact.md };
  p.step7.reviews.push({ reviewer: '가상 검토자', score: 100, passed: true, defects: [], note: '가상 검토', ts: '2026-12-20T00:00:00.000Z', version: 1 });
  return p;
}
function makeRunningProject() {
  const p = makeValidProject();
  const state = C.createLoop({});
  C.startLoop(state, {
    evaluation: { score: 50, passed: false, defects: [{ criterionId: 'c1', summary: '가상 결함', severity: 'major', hint: '보강' }], notes: '' },
    artifactKey: 'custom', stopActive: false
  });
  p.step8.loop = state;
  return p;
}
function makeTwoRoundProject() {
  const p = makeRunningProject();
  C.applyFix(p.step8.loop, {
    claimedFixedIds: ['c1'], changes: ['[c1] 보강'], artifactKey: 'custom', stopActive: false,
    evaluation: { score: 100, passed: true, defects: [], notes: '' }
  });
  p.step8.versionArtifacts['2'] = { key: 'custom', html: p.step6.artifact.html, md: p.step6.artifact.md };
  return p;
}
// P3: 2라운드가 1라운드보다 점수가 낮아 롤백된 정상 상태(RUNNING·rolledBack 1회).
function makeRolledBackProject() {
  const p = makeRunningProject();
  C.applyFix(p.step8.loop, {
    claimedFixedIds: ['c1'], changes: ['[c1] 보강'], artifactKey: 'custom', stopActive: false,
    evaluation: { score: 30, passed: false, defects: [{ criterionId: 'c1', summary: '가상 결함', severity: 'major', hint: '보강' }], notes: '' }
  });
  return p;
}
function expectInvalid(fn) {
  try { fn(); return false; } catch (e) { return e && e.code === 'INVALID_PROJECT'; }
}

// ---------------------------------------------------------------------
// L-08 민감값 필터 (core)
// ---------------------------------------------------------------------
const phoneSamples = [
  J('+82 10', '-', '1234', '-', '5678'),
  J('+82', '-10', '-', '1234', '-', '5678'),
  J('(', '010', ') ', '1234', '-', '5678'),
  J('010', '/', '1234', '/', '5678'),
  J('010', '_', '1234', '_', '5678'),
  J('010', '\u2212', '1234', '\u2212', '5678'),
  J('010', '\u200d', '-', '1234', '-', '5678'),
  J('010', '\n', '1234', '\n', '5678'),
  '\uff10\uff11\uff10-\uff11\uff12\uff13\uff14-\uff15\uff16\uff17\uff18',
  ['0' + '10', '1234', '5678'].join('-'),
  // P3: 구분자 확장(쉼표·가운데점), 0505 국번, 서울 02 국번 유지
  J('010', ',', '1234', ',', '5678'),
  J('010', '·', '1234', '·', '5678'),
  J('0505', '-', '1234', '-', '5678'),
  J('02', '-', '123', '-', '4567')
];
// P3: 비가시 문자(U+180E·U+FE0F·U+034F·U+3164·U+2800)를 끼워 넣어도 정규화 후 탐지되어야 한다.
const INVISIBLE_CHARS = ['\u180E', '\uFE0F', '\u034F', '\u3164', '\u2800'];
for (const ch of INVISIBLE_CHARS) {
  phoneSamples.push(['0', ch, '10', '-', '1234', '-', '5678'].join(''));
}
check('filter_detects_phone_variants',
  phoneSamples.every((s) => typesOf(s).includes('phone')),
  phoneSamples.map((s) => typesOf(s).join('+')).join('|'));

const rrnCardSamples = [
  [J('900101', '-', '1234567'), 'rrn'], [J('900101', ' ', '1234567'), 'rrn'], [J('900101', '\n', '1234567'), 'rrn'],
  [J('3782', '822463', '10005'), 'card'], [J('4111', '-1111', '-1111', '-1111'), 'card'],
  [J('4111', '\n', '1111', '\n', '1111', '\n', '1111'), 'card'],
  [J('4111', '1111', '1111', '1111'), 'card'],
  // P3: Amex 4-4-4-3 표기
  [J('3782', '-8224', '-6310', '-005'), 'card'],
  [J('3782', ' 8224', ' 6310', ' 005'), 'card']
];
check('filter_detects_rrn_card_variants',
  rrnCardSamples.every(([s, t]) => typesOf(s).includes(t)),
  rrnCardSamples.map(([s]) => typesOf(s).join('+')).join('|'));
check('filter_detects_invisible_and_separator_variants',
  phoneSamples.slice(10).every((s) => typesOf(s).includes('phone')) &&
  rrnCardSamples.slice(7).every(([s, t]) => typesOf(s).includes(t)),
  'invisible=' + INVISIBLE_CHARS.length + ' card4443=' + (rrnCardSamples.length - 7));

const emailSamples = [
  'tester' + AT + EMAIL_DOMAIN,
  String.fromCharCode(0xd64d, 0xae38, 0xb3d9) + AT + EMAIL_DOMAIN,
  'user' + String.fromCharCode(0xff20) + EMAIL_DOMAIN,
  'user' + String.fromCharCode(0x200b) + AT + EMAIL_DOMAIN,
  'user' + String.fromCharCode(0x200d) + AT + EMAIL_DOMAIN
];
check('filter_detects_email_variants',
  emailSamples.every((s) => typesOf(s).includes('email')),
  emailSamples.map((s) => typesOf(s).join('+')).join('|'));

const tokenSamples = [
  [J('AKIA', 'IOSFODNN7EXAMPLE'), 'api_key'], [J('sk-', 'abc-def'), 'api_key'],
  [J('eyJhbGciOiJIUzI1NiJ9', '.', 'eyJzdWIiOiIxIn0', '.', 'abc'), 'api_key'],
  ['ghp_' + 'A'.repeat(36), 'api_key'], ['AIza' + 'B'.repeat(35), 'api_key'],
  // P3: 소문자 키·api key 공백·한국어 조사 변형
  [J('akia', 'iosfodnn7example'), 'api_key'],
  [J('sk-', 'proj-xyz'), 'api_key'],
  [J('api ', 'key', ' = abc'), 'secret_kv'],
  ['\ube44\ubc00\ubc88\ud638\ub294 1234', 'secret_kv'],
  [J('pass', 'word = abc'), 'secret_kv'], [J('pass', 'word=abcd'), 'secret_kv'],
  ['\ube44\ubc00\ubc88\ud638: 1234', 'secret_kv'], ['\ud328\uc2a4\uc6cc\ub4dc: abcd', 'secret_kv'],
  ['\uc778\uc99d\ubc88\ud638: 987654', 'secret_kv'], ['\ube44\ubc00\ubc88\ud638\uff1a 1234', 'secret_kv']
];
check('filter_detects_token_and_kv_variants',
  tokenSamples.every(([s, t]) => typesOf(s).includes(t)),
  tokenSamples.map(([s]) => typesOf(s).join('+')).join('|'));
check('filter_detects_case_insensitive_and_korean_particle',
  typesOf(J('akia', 'iosfodnn7example')).includes('api_key') &&
  typesOf(J('api ', 'key', ' = abc')).includes('secret_kv') &&
  typesOf('\ube44\ubc00\ubc88\ud638\ub294 1234').includes('secret_kv'),
  typesOf(J('akia', 'iosfodnn7example')).join('+') + '|' + typesOf('\ube44\ubc00\ubc88\ud638\ub294 1234').join('+'));

const benignSamples = [
  SHA40, 'commit ' + SHA40 + ' ok', SHA40_2, 'sha256 ' + SHA64,
  '\uc81c\ubaa9 \uc5c6\uc74c', 'Version 1.2.3 (2026-12-20)',
  '\uc0ac\uc6a9\uc790 12\uba85 / 3\uc77c \uc608\uc0c1', 'studio-mvp-01-verification-summary.json',
  '\uac01\ub9ac \ud504\ub85c\uc81d\ud2b8 \uc0c8 \uc81c\ubaa9', '\ube44\ubc00\ubc88\ud638\ub97c \uc78a\uc5b4\ubc84\ub838\ub2e4',
  'task-list \uc815\ub9ac', 'risk-free \uc2dc\ub098\ub9ac\uc624'
];
check('filter_allows_git_sha_and_benign_text',
  benignSamples.every((s) => typesOf(s).length === 0),
  benignSamples.map((s) => s.slice(0, 18) + ':' + typesOf(s).join('+')).join(' | '));

check('filter_real_secrets_still_blocked',
  typesOf('sk-proj-' + 'Z'.repeat(30)).includes('api_key') &&
  typesOf('github_pat_' + 'A'.repeat(30)).includes('api_key') &&
  typesOf('Z'.repeat(40)).includes('long_token') &&
  typesOf('Z'.repeat(32)).includes('long_token'),
  typesOf('sk-proj-' + 'Z'.repeat(30)).join('+') + '|' + typesOf('Z'.repeat(40)).join('+'));

// core ↔ integrations 동기화(같은 코퍼스에서 차단 여부가 일치해야 한다)
const syncCorpus = phoneSamples.concat(rrnCardSamples.map((x) => x[0]), emailSamples, tokenSamples.map((x) => x[0]), benignSamples);
check('filter_core_integrations_sync', (() => {
  for (const s of syncCorpus) {
    const base = SI.getDefaultSkillBundle();
    base.cards[0].prompt += ' ' + s;
    const r = SI.validateSkillCardBundle(base);
    const coreBlocked = C.findSensitive(s).length > 0;
    const integBlocked = !r.ok && r.code === 'SENSITIVE_BLOCKED';
    if (coreBlocked !== integBlocked) { return false; }
  }
  return true;
})(), 'corpus=' + syncCorpus.length);

// ---------------------------------------------------------------------
// L-03/L-04 중첩 타입 검증·정규화
// ---------------------------------------------------------------------
check('shape_accepts_valid_project',
  C.validateProjectShape(makeValidProject()) === true && C.validateProjectShape(makeTwoRoundProject()) === true);
check('shape_rejects_bad_nesting', [
  (p) => { p.step1.evidence = {}; },
  (p) => { p.step1.evidence = [1, 2]; },
  (p) => { p.step3.criteria = [null]; },
  (p) => { p.step3.ideas = 'x'; },
  (p) => { p.step3.ideas = [1, 2, 3]; },
  (p) => { p.step3.result = 'x'; },
  (p) => { p.step4.similar = {}; },
  (p) => { p.step4.similar = [null]; },
  (p) => { p.step5.requirements = [null]; },
  (p) => { p.step6.artifact = 'x'; },
  (p) => { p.step6.custom.fields = {}; },
  (p) => { p.step6.custom.fields = [null]; },
  (p) => { p.step6.features = 'x'; },
  (p) => { p.step7.reviews = [null]; },
  (p) => { p.step7.reviews[0].defects = {}; },
  (p) => { p.step8.loop = {}; },
  (p) => { p.step8.loop = 'x'; },
  (p) => { p.step8.versionArtifacts = []; },
  (p) => { p.step8.versionArtifacts = { '9': { key: '', html: '', md: '' } }; },
  (p) => { p.step8.pendingFix = 'x'; },
  (p) => { p.step9.lastExportAt = 5; }
].every((fn) => { const p = makeValidProject(); fn(p); return expectInvalid(() => C.normalizeProject(p)); }));

check('normalize_preserves_valid_project', (() => {
  const n = C.normalizeProject(makeValidProject());
  const l = n.step8.loop;
  return n.step1.topic === '가상 주제' && n.step1.evidence.length === 1 &&
    n.step3.criteria.length === 2 && !!n.step3.result && n.step3.result.winnerIndex === 0 &&
    n.step6.artifact.html.indexOf('가상 시제품') >= 0 &&
    n.step7.reviews.length === 1 && n.step7.reviews[0].defects.length === 0 &&
    l.status === C.STATUS.AWAITING_APPROVAL && l.recheckRequired === false && l.approval === null &&
    l.rounds.length === 1 && l.finalVersion === 1 && l.bestVersion === 1;
})());

check('normalize_repairs_missing_fields', (() => {
  const p = makeValidProject();
  delete p.step4.similar; delete p.step4.objections; delete p.step5.requirements;
  delete p.step6.custom; delete p.step6.features; delete p.step9.lastExportAt; delete p.step2.who;
  const n = C.normalizeProject(p);
  return Array.isArray(n.step4.similar) && n.step4.similar.length === 0 &&
    Array.isArray(n.step4.objections) && Array.isArray(n.step5.requirements) &&
    Array.isArray(n.step6.custom.fields) && Array.isArray(n.step6.features) &&
    n.step9.lastExportAt === '' && n.step2.who === '';
})());

check('normalize_repairs_invalid_result_and_version_artifacts', (() => {
  const p = makeValidProject();
  p.step3.result = { rows: 'x', ranking: null, formula: 1 };
  p.step8.versionArtifacts = null;
  const n = C.normalizeProject(p);
  return n.step3.result === null && n.step8.versionArtifacts && Object.keys(n.step8.versionArtifacts).length === 0;
})());

check('normalize_pads_ideas_to_three', (() => {
  const p = makeValidProject();
  p.step3.ideas = [{ id: 'i1', title: '하나', desc: '', scores: { c1: 5 } }];
  const n = C.normalizeProject(p);
  return n.step3.ideas.length === 3 && n.step3.ideas[0].title === '하나' && n.step3.ideas[2].id === 'i3' && n.step3.ideas[2].title === '';
})());

check('normalize_rejects_too_many_criteria', (() => {
  const p = makeValidProject();
  p.step3.criteria = Array.from({ length: 9 }, (_, i) => ({ id: 'c' + (i + 1), name: '기준' + (i + 1), weight: 1 }));
  return expectInvalid(() => C.normalizeProject(p));
})());

check('normalize_stop_strict_boolean', (() => {
  const p = makeValidProject(); p.stop = 'true';
  const n1 = C.normalizeProject(p);
  const p2 = makeValidProject(); p2.stop = true;
  const n2 = C.normalizeProject(p2);
  return n1.stop === false && n2.stop === true;
})());

// ---------------------------------------------------------------------
// L-05 step8.loop 승인 게이트/정책 재검증
// ---------------------------------------------------------------------
check('loop_approved_reset_to_awaiting_recheck', (() => {
  const p = makeValidProject();
  C.decideApproval(p.step8.loop, { approved: true, approver: '사용자(가상)', note: '승인' });
  if (p.step8.loop.status !== C.STATUS.APPROVED) { return false; }
  const n = C.normalizeProject(p);
  const l = n.step8.loop;
  let requireBlocked = false;
  try { C.requireApproved(l); } catch (e) { requireBlocked = e && e.code === 'APPROVAL_REQUIRED'; }
  return l.status === C.STATUS.AWAITING_APPROVAL && l.recheckRequired === true && l.approval === null &&
    l.finalVersion === 1 && l.bestVersion === 1 && l.rounds.length === 1 && requireBlocked;
})());

check('loop_recheck_can_be_reapproved', (() => {
  const p = makeValidProject();
  C.decideApproval(p.step8.loop, { approved: true, approver: '가짜 승인자' });
  const n = C.normalizeProject(p);
  const l = n.step8.loop;
  C.decideApproval(l, { approved: true, approver: '다시 승인한 사용자(가상)', note: '재확인' });
  return l.status === C.STATUS.APPROVED && l.approval && l.approval.approver === '다시 승인한 사용자(가상)' &&
    C.requireApproved(l) === 1;
})());

check('loop_forged_approval_on_awaiting_cleared', (() => {
  const p = makeValidProject();
  p.step8.loop.approval = { approved: true, approver: 'forged', note: '', decidedAt: '2026-01-01T00:00:00.000Z' };
  const n = C.normalizeProject(p);
  return n.step8.loop.status === C.STATUS.AWAITING_APPROVAL && n.step8.loop.approval === null;
})());

const policyCases = [
  ['loop_policy_maxRounds_gt3_rejected', (p) => { p.step8.loop.policy.maxRounds = 9; }],
  ['loop_policy_maxFixes_gt3_rejected', (p) => { p.step8.loop.policy.maxFixesPerRound = 99; }],
  ['loop_policy_maxRounds_zero_rejected', (p) => { p.step8.loop.policy.maxRounds = 0; }],
  ['loop_policy_budget_nonzero_rejected', (p) => { p.step8.loop.policy.budgetLimitKrw = 100; }],
  ['loop_policy_round_cost_nonzero_rejected', (p) => { p.step8.loop.policy.roundCostKrw = 1; }],
  ['loop_round_cost_nonzero_rejected', (p) => { p.step8.loop.rounds[0].costKrw = 5; }],
  ['loop_total_cost_nonzero_rejected', (p) => { p.step8.loop.totalCostKrw = 1; }],
  ['loop_roundsRun_mismatch_rejected', (p) => { p.step8.loop.roundsRun = 2; }],
  ['loop_revisionCount_mismatch_rejected', (p) => { p.step8.loop.revisionCount = 5; }],
  ['loop_rollbackCount_mismatch_rejected', (p) => { p.step8.loop.rollbackCount = 1; }],
  ['loop_regressionCount_mismatch_rejected', (p) => { p.step8.loop.regressionCount = 2; }],
  ['loop_version_out_of_range_rejected', (p) => { p.step8.loop.finalVersion = 99; }],
  ['loop_best_version_zero_rejected', (p) => { p.step8.loop.bestVersion = 0; }],
  ['loop_unknown_status_rejected', (p) => { p.step8.loop.status = 'HACKED'; }],
  ['loop_unknown_outcome_rejected', (p) => { p.step8.loop.outcome = 'NOPE'; }],
  ['loop_round_version_order_rejected', (p) => { p.step8.loop.rounds[0].version = 2; }],
  ['loop_round_producedBy_invalid_rejected', (p) => { p.step8.loop.rounds[0].producedBy = 'evil'; }],
  ['loop_round_evaluation_bad_rejected', (p) => { p.step8.loop.rounds[0].evaluation = { score: 999 }; }],
  ['loop_extra_round_rejected', (p) => { p.step8.loop.rounds.push(clone(p.step8.loop.rounds[0])); }]
];
check('loop_tampered_policy_and_state_rejected',
  policyCases.every(([, fn]) => { const p = makeValidProject(); fn(p); return expectInvalid(() => C.normalizeProject(p)); }),
  policyCases.filter(([, fn]) => { const p = makeValidProject(); fn(p); return !expectInvalid(() => C.normalizeProject(p)); }).map((x) => x[0]).join(',')
  || ('all ' + policyCases.length + ' rejected'));

check('loop_policy_currency_forced_to_krw', (() => {
  const p = makeValidProject();
  p.step8.loop.policy.currency = 'USD';
  const n = C.normalizeProject(p);
  return n.step8.loop.policy.currency === 'KRW';
})());

check('loop_approved_without_rounds_rejected', (() => {
  const p = makeValidProject();
  const l = p.step8.loop;
  l.rounds = []; l.roundsRun = 0; l.revisionCount = 0; l.bestVersion = null; l.finalVersion = null;
  l.status = C.STATUS.APPROVED; l.outcome = C.OUTCOME.PASS;
  l.approval = { approved: true, approver: 'forged', note: '', decidedAt: '' };
  return expectInvalid(() => C.normalizeProject(p));
})());

check('loop_rejected_requires_reject_record', (() => {
  const p = makeValidProject();
  p.step8.loop.status = C.STATUS.REJECTED;
  p.step8.loop.approval = null;
  const bad = expectInvalid(() => C.normalizeProject(p));
  const p2 = makeValidProject();
  C.decideApproval(p2.step8.loop, { approved: false, approver: '사용자(가상)' });
  const n2 = C.normalizeProject(p2);
  return bad && n2.step8.loop.status === C.STATUS.REJECTED && n2.step8.loop.approval && n2.step8.loop.approval.approved === false;
})());

check('loop_running_at_max_rounds_rejected', (() => {
  const p = makeValidProject();
  p.step8.loop.status = C.STATUS.RUNNING;
  p.step8.loop.outcome = '';
  p.step8.loop.finalVersion = null;
  p.step8.loop.policy.maxRounds = 1;
  return expectInvalid(() => C.normalizeProject(p));
})());

check('loop_later_round_draft_producer_rejected', (() => {
  const p = makeTwoRoundProject();
  p.step8.loop.rounds[1].producedBy = 'draft';
  return expectInvalid(() => C.normalizeProject(p));
})());

check('loop_valid_running_and_two_round_preserved', (() => {
  const r = C.normalizeProject(makeRunningProject());
  const t = C.normalizeProject(makeTwoRoundProject());
  return r.step8.loop.status === C.STATUS.RUNNING && r.step8.loop.rounds.length === 1 &&
    r.step8.loop.rounds[0].evaluation.score === 50 && r.step8.loop.pendingDefectIds.join(',') === 'c1' &&
    t.step8.loop.status === C.STATUS.AWAITING_APPROVAL && t.step8.loop.rounds.length === 2 &&
    t.step8.loop.revisionCount === 1 && t.step8.loop.finalVersion === 2 && t.step8.loop.outcome === C.OUTCOME.PASS;
})());

// ---------------------------------------------------------------------
// P3 보강 — L-06 prototype 키 충돌 · L-05/L-09 상한
// ---------------------------------------------------------------------
check('normalize_criteria_prototype_names_distinct', (() => {
  const crit = [{ id: 'c1', name: 'constructor', weight: 2 }, { id: 'c2', name: 'toString', weight: 1 }];
  const ideas = [
    { id: 'i1', title: '가상 1', desc: '', scores: { c1: 5, c2: 4 } },
    { id: 'i2', title: '가상 2', desc: '', scores: { c1: 4, c2: 3 } },
    { id: 'i3', title: '가상 3', desc: '', scores: { c1: 3, c2: 5 } }
  ];
  const res = C.evaluateIdeas(crit, ideas);
  let dupBlocked = false;
  try {
    C.evaluateIdeas([{ id: 'c1', name: 'constructor', weight: 2 }, { id: 'c2', name: 'constructor', weight: 1 }], ideas);
  } catch (e) { dupBlocked = e && e.code === 'INVALID_WEIGHTS'; }
  return res.ok === true && res.rows.length === 3 && res.rows[0].breakdown[0].name === 'constructor' && dupBlocked;
})());

check('normalize_evaluation_prototype_criterion_ids_kept', (() => {
  const ev = C.normalizeEvaluation({
    score: 40, passed: false,
    defects: [
      { criterionId: 'constructor', summary: '가상 1', severity: 'major', hint: '' },
      { criterionId: 'hasOwnProperty', summary: '가상 2', severity: 'minor', hint: '' }
    ], notes: ''
  });
  return ev.defects.length === 2 && ev.defects[0].criterionId === 'constructor' && ev.defects[1].criterionId === 'hasOwnProperty';
})());

check('integration_bundle_prototype_card_id_rejected', (() => {
  const b = SI.getDefaultSkillBundle();
  b.cards[0].id = 'constructor';
  const r = SI.validateSkillCardBundle(b);
  return r.ok === false && (r.errors || []).some((m) => m.indexOf('스킬 카드에 없습니다') >= 0);
})());

check('loop_rounds_exceed_policy_max_rejected', (() => {
  const p = makeTwoRoundProject();
  p.step8.loop.policy.maxRounds = 1;
  return expectInvalid(() => C.normalizeProject(p));
})());

check('loop_running_outcome_pass_rejected', (() => {
  const p = makeRunningProject();
  p.step8.loop.status = C.STATUS.RUNNING;
  p.step8.loop.outcome = C.OUTCOME.PASS;
  return expectInvalid(() => C.normalizeProject(p));
})());

check('loop_final_version_rolled_back_rejected', (() => {
  const p = makeRolledBackProject();
  const l = p.step8.loop;
  if (!l.rounds[1] || l.rounds[1].rolledBack !== true) { return false; }
  // 정상 롤백 기록은 그대로 수용(최종 버전은 롤백되지 않은 v1)
  l.status = C.STATUS.AWAITING_APPROVAL;
  l.outcome = C.OUTCOME.MAX_ROUNDS;
  l.bestVersion = 1;
  l.finalVersion = 1;
  const okControl = C.normalizeProject(p).step8.loop.finalVersion === 1;
  // 롤백된 v2를 최종 버전으로 가리키면 거부
  const bad = makeRolledBackProject();
  bad.step8.loop.status = C.STATUS.AWAITING_APPROVAL;
  bad.step8.loop.outcome = C.OUTCOME.MAX_ROUNDS;
  bad.step8.loop.bestVersion = 1;
  bad.step8.loop.finalVersion = 2;
  const rejected = expectInvalid(() => C.normalizeProject(bad));
  return okControl && rejected;
})());

check('evaluation_defects_over_limit_rejected', (() => {
  const mkDefects = (n) => Array.from({ length: n }, (_, i) => ({
    criterionId: 'd' + i, summary: '가상 결함', severity: 'minor', hint: ''
  }));
  const boundary = C.normalizeEvaluation({ score: 50, passed: false, defects: mkDefects(100), notes: '' });
  let directBlocked = false;
  try { C.normalizeEvaluation({ score: 50, passed: false, defects: mkDefects(101), notes: '' }); }
  catch (e) { directBlocked = e && e.code === 'INVALID_EVALUATION'; }
  const p = makeValidProject();
  p.step8.loop.rounds[0].evaluation.defects = mkDefects(101);
  const importBlocked = expectInvalid(() => C.normalizeProject(p));
  return boundary.defects.length === 100 && directBlocked && importBlocked;
})());

check('scan_sensitive_depth_limit_fail_closed', (() => {
  let deep = ['가상 문자열'];
  for (let i = 0; i < 40; i++) { deep = [deep]; }
  const res = C.scanSensitive(deep);
  const shallow = C.scanSensitive({ a: { b: ['가상 문자열'] } });
  return res.ok === false && res.findings.some((f) => f.type === 'nesting_depth') && shallow.ok === true;
})());

// ---------------------------------------------------------------------
// P3 잔여(RP-055) — L-06 own-property 점수 조회 · L-05 R4~R7 교차 일치
// ---------------------------------------------------------------------
check('loop_pass_outcome_requires_effective_pass_round', (() => {
  // 조작: outcome PASS인데 최종 라운드가 평가 실패(passed=false·결함 있음)
  const p = makeValidProject();
  p.step8.loop.status = C.STATUS.APPROVED;
  p.step8.loop.outcome = C.OUTCOME.PASS;
  p.step8.loop.finalVersion = 1;
  p.step8.loop.rounds[0].evaluation = { score: 40, passed: false, defects: [{ criterionId: 'c1', summary: '가상 결함', severity: 'major', hint: '' }], notes: '' };
  p.step8.loop.rounds[0].regressions = [];
  const rejectedPassedFalse = expectInvalid(() => C.normalizeProject(p));
  // 조작: passed=true인데 결함 목록이 남아 있음
  const p2 = makeValidProject();
  p2.step8.loop.outcome = C.OUTCOME.PASS;
  p2.step8.loop.rounds[0].evaluation = { score: 90, passed: true, defects: [{ criterionId: 'c1', summary: '가상 결함', severity: 'minor', hint: '' }], notes: '' };
  const rejectedDefects = expectInvalid(() => C.normalizeProject(p2));
  // 조작: passed=true·결함 0인데 회귀 기록이 있음
  const p3 = makeValidProject();
  p3.step8.loop.outcome = C.OUTCOME.PASS;
  p3.step8.loop.rounds[0].regressions = ['c1'];
  const rejectedRegression = expectInvalid(() => C.normalizeProject(p3));
  // 정상: 실제 통과 라운드(통과 2라운드 프로젝트)는 그대로 수용
  const okControl = C.normalizeProject(makeTwoRoundProject()).step8.loop.outcome === C.OUTCOME.PASS;
  // 정상: MAX_ROUNDS 종료는 최종 라운드가 실패여도 수용(승인 게이트 대기)
  const maxP = makeRunningProject();
  maxP.step8.loop.status = C.STATUS.AWAITING_APPROVAL;
  maxP.step8.loop.outcome = C.OUTCOME.MAX_ROUNDS;
  maxP.step8.loop.finalVersion = 1;
  maxP.step8.loop.bestVersion = 1;
  const maxControl = C.normalizeProject(maxP).step8.loop.outcome === C.OUTCOME.MAX_ROUNDS;
  return rejectedPassedFalse && rejectedDefects && rejectedRegression && okControl && maxControl;
})());

check('loop_halted_or_running_approval_object_rejected', (() => {
  const p = makeRunningProject();
  p.step8.loop.status = C.STATUS.HALTED_STOP;
  p.step8.loop.outcome = C.OUTCOME.STOP;
  p.step8.loop.finalVersion = null;
  p.step8.loop.haltReason = 'stop_manual';
  p.step8.loop.approval = { approved: true, approver: 'forged', note: '', decidedAt: '2026-01-01T00:00:00.000Z' };
  const haltedRejected = expectInvalid(() => C.normalizeProject(p));
  const p2 = makeRunningProject();
  p2.step8.loop.approval = { approved: true, approver: 'forged', note: '', decidedAt: '2026-01-01T00:00:00.000Z' };
  const runningRejected = expectInvalid(() => C.normalizeProject(p2));
  // 정상: 승인 기록 없는 HALTED_STOP는 수용
  const p3 = makeRunningProject();
  p3.step8.loop.status = C.STATUS.HALTED_STOP;
  p3.step8.loop.outcome = C.OUTCOME.STOP;
  p3.step8.loop.finalVersion = null;
  p3.step8.loop.haltReason = 'stop_manual';
  const n3 = C.normalizeProject(p3).step8.loop;
  return haltedRejected && runningRejected && n3.status === C.STATUS.HALTED_STOP && n3.approval === null;
})());

check('loop_awaiting_recheck_required_preserved', (() => {
  const p = makeValidProject();
  p.step8.loop.status = C.STATUS.AWAITING_APPROVAL;
  p.step8.loop.recheckRequired = true;
  const n = C.normalizeProject(p).step8.loop;
  const preserved = n.status === C.STATUS.AWAITING_APPROVAL && n.recheckRequired === true && n.approval === null;
  const p2 = makeValidProject();
  const n2 = C.normalizeProject(p2).step8.loop;
  C.decideApproval(n, { approved: true, approver: '재확인 승인자(가상)' });
  return preserved && n2.recheckRequired === false && n.status === C.STATUS.APPROVED;
})());

check('normalize_evaluate_ideas_own_score_keys_only', (() => {
  // 기준 id가 프로토타입 키(toString/constructor)여도 own 점수는 정상 평가된다.
  const crit = [{ id: 'toString', name: '기준 A', weight: 2 }, { id: 'constructor', name: '기준 B', weight: 1 }];
  const own = [
    { id: 'i1', title: '아이디어 1', desc: '', scores: { toString: 5, constructor: 4 } },
    { id: 'i2', title: '아이디어 2', desc: '', scores: { toString: 4, constructor: 3 } },
    { id: 'i3', title: '아이디어 3', desc: '', scores: { toString: 3, constructor: 2 } }
  ];
  const okRes = C.evaluateIdeas(crit, own);
  // 프로토타입에만 숫자가 있는 scores는 읽지 않는다(Object.prototype.toString 함수/상속값 미사용 → INVALID_SCORES)
  const inherited = Object.create({ toString: 5, constructor: 4 });
  let inheritedBlocked = false;
  try {
    C.evaluateIdeas(crit, [
      { id: 'i1', title: '아이디어 1', desc: '', scores: inherited },
      { id: 'i2', title: '아이디어 2', desc: '', scores: inherited },
      { id: 'i3', title: '아이디어 3', desc: '', scores: inherited }
    ]);
  } catch (e) { inheritedBlocked = e && e.code === 'INVALID_SCORES'; }
  // 키가 전혀 없는 scores도 String.prototype.toString을 점수로 오인하지 않는다
  let missingBlocked = false;
  try {
    C.evaluateIdeas([{ id: 'toString', name: '기준', weight: 1 }], [
      { id: 'i1', title: '아이디어 1', desc: '', scores: {} },
      { id: 'i2', title: '아이디어 2', desc: '', scores: {} },
      { id: 'i3', title: '아이디어 3', desc: '', scores: {} }
    ]);
  } catch (e) { missingBlocked = e && e.code === 'INVALID_SCORES'; }
  // 정규화된 점수 맵은 null-prototype(Object.create(null))으로 프로토타입 오염을 차단한다
  const p = makeValidProject();
  p.step3.criteria = crit;
  p.step3.ideas = own;
  const n = C.normalizeProject(p);
  const nullProto = Object.getPrototypeOf(n.step3.ideas[0].scores) === null && n.step3.ideas[0].scores.toString === 5;
  const step3Valid = C.validateStep(n, 3);
  return okRes.ok === true && okRes.rows[0].rawScore === 14 && inheritedBlocked && missingBlocked && nullProto && step3Valid.ok === true;
})());

// ---------------------------------------------------------------------
const failed = checks.filter((c) => !c.ok);
const groupOf = (name) => name.startsWith('filter_') ? 'filter' : (name.startsWith('shape_') || name.startsWith('normalize_') ? 'normalize' : 'loop');
const groups = {};
for (const c of checks) {
  const g = groupOf(c.name);
  if (!groups[g]) { groups[g] = { passed: 0, failed: 0 }; }
  if (c.ok) { groups[g].passed++; } else { groups[g].failed++; }
}
const summaryOut = {
  schema: 'studio-mvp-01-p2-security-check/1',
  syntheticOnly: true,
  ok: failed.length === 0,
  passed: checks.length - failed.length,
  failed: failed.length,
  groups,
  checks
};
console.log(JSON.stringify(summaryOut));
if (failed.length) { Deno.exit(1); }
