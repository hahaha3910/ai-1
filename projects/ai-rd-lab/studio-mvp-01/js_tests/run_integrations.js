/*
 * STUDIO-MVP-01 연동 슬롯 계약 검증 러너 (Deno · 오프라인 · 0원)
 * - 스킬 카드 6종 검증/적용/파싱/내보내기 (STUDIO-MVP-03 수용 슬롯)
 * - 외부 도구 MOCK adapter 상태 계약/게이트/전이 (STUDIO-MVP-04 수용 슬롯)
 * 실행: deno run --no-remote --allow-read js_tests/run_integrations.js
 */
import '../assets/studio_integrations.js';

const SI = globalThis.StudioIntegrations;
const checks = [];
function check(name, cond, detail) {
  checks.push({ name, ok: !!cond, detail: detail === undefined ? '' : String(detail).slice(0, 300) });
}
const clone = (o) => JSON.parse(JSON.stringify(o));
const DRAFT = 'DRAFT (SYNTHETIC)';
const REQUIRED_KINDS = ['empathy-problem', 'similar-differentiation', 'mvp-requirements', 'ui-ux-accessibility', 'qa-debug', 'pitch-storyboard'];
const REQUIRED_STATES = ['UNCONNECTED', 'AUTH_REQUIRED', 'ZERO_COST_BLOCKED', 'SIMULATED', 'APPROVAL_REQUIRED'];
const REQUIRED_TOOLS = ['Higgsfield', 'CapCut', 'Skydive', 'FFmpeg'];

// ---------------------------------------------------------------------
// 계약 공통
// ---------------------------------------------------------------------
check('contract_api_exports',
  !!SI && ['validateSkillCardBundle', 'applySkillCardToStep', 'parseSkillCardBundleText', 'exportSkillCardBundleMd',
    'getDefaultSkillBundle', 'evaluateAdapterGate', 'transitionAdapterState', 'createAdapterRegistry',
    'getIntegrationSummary', 'MOCK_ADAPTER_STATES', 'MOCK_TOOLS'].every((k) => typeof SI[k] !== 'undefined'),
  SI ? Object.keys(SI).join(',') : 'missing');

const summary = SI.getIntegrationSummary();
check('contract_summary_zero_cost_stop',
  summary.externalCalls === 0 && summary.installCode === false && summary.costLimitKrw === 0 &&
  summary.stopDefault === true && summary.draftLabel === DRAFT && summary.tools.length === 4 && summary.adapterStates.length === 5,
  JSON.stringify(summary));

// ---------------------------------------------------------------------
// 1. 스킬 카드 6종 (STUDIO-MVP-03 슬롯)
// ---------------------------------------------------------------------
const b0 = SI.getDefaultSkillBundle();
const v0 = SI.validateSkillCardBundle(b0);
check('skill_default_bundle_valid', v0.ok && v0.cardCount === 6 && v0.label === DRAFT && v0.operational === false && v0.draftOnly === true,
  JSON.stringify({ ok: v0.ok, code: v0.code, count: v0.cardCount, errors: v0.errors.slice(0, 3) }));
check('skill_default_clone_isolated', (() => {
  const a = SI.getDefaultSkillBundle();
  a.cards[0].title = 'MUTATED';
  const b = SI.getDefaultSkillBundle();
  return b.cards[0].title !== 'MUTATED';
})());
check('skill_kinds_exact_six',
  SI.SKILL_CARD_KINDS.map((k) => k.id).join(',') === REQUIRED_KINDS.join(',') &&
  v0.bundle.cards.map((c) => c.id).join(',') === REQUIRED_KINDS.join(','),
  v0.bundle ? v0.bundle.cards.map((c) => c.id).join(',') : 'none');
check('skill_steps_cover_1_to_9', (() => {
  for (let step = 1; step <= 9; step++) {
    const r = SI.applySkillCardToStep(b0, step);
    if (!r.ok || r.cards.length !== 1 || r.label !== DRAFT || r.operational !== false) { return false; }
    if (r.handoffText.indexOf('[' + DRAFT + ']') !== 0) { return false; }
    if (r.handoffText.indexOf(r.card.prompt) < 0) { return false; }
  }
  return true;
})());
check('skill_validate_rejects_non_object',
  !SI.validateSkillCardBundle(null).ok && !SI.validateSkillCardBundle([]).ok && !SI.validateSkillCardBundle('x').ok);

const bSchema = clone(b0); bSchema.schema = 'other/1';
check('skill_validate_rejects_wrong_schema', !SI.validateSkillCardBundle(bSchema).ok);

const bMissing = clone(b0); bMissing.cards = bMissing.cards.slice(0, 5);
check('skill_validate_rejects_missing_card', !SI.validateSkillCardBundle(bMissing).ok);

const bDup = clone(b0); bDup.cards[1].id = bDup.cards[0].id;
check('skill_validate_rejects_duplicate_id', !SI.validateSkillCardBundle(bDup).ok);
const bUnknown = clone(b0); bUnknown.cards[0].id = 'unknown-card';
check('skill_validate_rejects_unknown_id', !SI.validateSkillCardBundle(bUnknown).ok);

const bEmptyPrompt = clone(b0); bEmptyPrompt.cards[0].prompt = '   ';
check('skill_validate_rejects_empty_prompt', !SI.validateSkillCardBundle(bEmptyPrompt).ok);

const bStep0 = clone(b0); bStep0.cards[0].steps = [0];
const bStep10 = clone(b0); bStep10.cards[0].steps = [10];
const bStepStr = clone(b0); bStepStr.cards[0].steps = ['x'];
check('skill_validate_rejects_bad_steps',
  !SI.validateSkillCardBundle(bStep0).ok && !SI.validateSkillCardBundle(bStep10).ok && !SI.validateSkillCardBundle(bStepStr).ok);

const bOp = clone(b0); bOp.status = 'OPERATIONAL';
const bOp2 = clone(b0); bOp2.operational = true;
const bOp3 = clone(b0); bOp3.approvedForOps = true;
const bOp4 = clone(b0); bOp4.status = 'APPROVED';
check('skill_validate_rejects_operational_promotion',
  !SI.validateSkillCardBundle(bOp).ok && SI.validateSkillCardBundle(bOp).code === 'OPERATIONAL_PROMOTION_BLOCKED' &&
  !SI.validateSkillCardBundle(bOp2).ok && !SI.validateSkillCardBundle(bOp3).ok &&
  !SI.validateSkillCardBundle(bOp4).ok && SI.validateSkillCardBundle(bOp4).code === 'OPERATIONAL_PROMOTION_BLOCKED');

const bSynth = clone(b0); bSynth.syntheticOnly = false;
check('skill_validate_rejects_synthetic_false', !SI.validateSkillCardBundle(bSynth).ok);

const fakeEmail = ['tester', 'example'].join('@') + '.' + 'com';
const bEmail = clone(b0); bEmail.cards[0].prompt += ' ' + fakeEmail;
const fakePhone = ['0' + '10', '0000', '0000'].join('-');
const bPhone = clone(b0); bPhone.cards[0].questions.push(fakePhone);
check('skill_validate_rejects_sensitive_value',
  !SI.validateSkillCardBundle(bEmail).ok && SI.validateSkillCardBundle(bEmail).code === 'SENSITIVE_BLOCKED' &&
  !SI.validateSkillCardBundle(bPhone).ok && SI.validateSkillCardBundle(bPhone).code === 'SENSITIVE_BLOCKED');

check('skill_apply_invalid_step',
  !SI.applySkillCardToStep(b0, 0).ok && SI.applySkillCardToStep(b0, 0).code === 'INVALID_STEP' &&
  !SI.applySkillCardToStep(b0, 10).ok && !SI.applySkillCardToStep(b0, '1').ok && !SI.applySkillCardToStep(b0, 1.5).ok);
check('skill_apply_invalid_bundle', (() => {
  const r = SI.applySkillCardToStep(bEmptyPrompt, 1);
  return !r.ok && r.code === 'INVALID_BUNDLE' && r.label === DRAFT && r.operational === false;
})());
check('skill_apply_xss_text_literal', (() => {
  const bx = clone(b0);
  bx.cards[0].title = '<img src=x onerror=window.__slotXss=1>';
  bx.cards[0].prompt = '<script>window.__slotXss=2</scr' + 'ipt> ' + bx.cards[0].prompt;
  const r = SI.applySkillCardToStep(bx, 1);
  return r.ok && r.handoffText.indexOf('<script>') >= 0 && r.handoffText.indexOf('<img src=x') >= 0 &&
    r.label === DRAFT && r.operational === false;
})());

const jsonParsed = SI.parseSkillCardBundleText(JSON.stringify(b0), 'json');
check('skill_parse_json_roundtrip', jsonParsed.ok && jsonParsed.format === 'json' && jsonParsed.bundle.cards.length === 6 && jsonParsed.label === DRAFT,
  jsonParsed.code + ' ' + JSON.stringify((jsonParsed.errors || []).slice(0, 2)));

const mdText = SI.exportSkillCardBundleMd(b0);
const mdParsed = SI.parseSkillCardBundleText(mdText, 'md');
check('skill_export_md_contains_draft_label', mdText.indexOf(DRAFT) >= 0 && mdText.indexOf('## [empathy-problem]') >= 0 && mdText.indexOf('### 질문') >= 0);
check('skill_parse_md_roundtrip', (() => {
  if (!mdParsed.ok || mdParsed.format !== 'md') { return false; }
  const a = v0.bundle.cards; const b = mdParsed.bundle.cards;
  if (a.length !== 6 || b.length !== 6) { return false; }
  for (let i = 0; i < 6; i++) {
    if (a[i].id !== b[i].id || a[i].prompt !== b[i].prompt || a[i].title !== b[i].title) { return false; }
    if (a[i].steps.join(',') !== b[i].steps.join(',')) { return false; }
    if (a[i].questions.join('|') !== b[i].questions.join('|')) { return false; }
  }
  return SI.applySkillCardToStep(mdParsed.bundle, 5).ok;
})(), mdParsed.code + ' ' + JSON.stringify((mdParsed.errors || []).slice(0, 2)));

check('skill_parse_rejects_malformed_json', (() => {
  const r = SI.parseSkillCardBundleText('{ bad json', 'json');
  return !r.ok && r.code === 'INVALID_JSON';
})());
check('skill_parse_rejects_markdown_without_cards', (() => {
  const r = SI.parseSkillCardBundleText('# 빈 문서\n- schema: x', 'md');
  return !r.ok && r.code === 'INVALID_MARKDOWN';
})());
check('skill_parse_rejects_oversized', (() => {
  const r = SI.parseSkillCardBundleText('x'.repeat(SI.MAX_BUNDLE_CHARS + 1), 'json');
  return !r.ok && r.code === 'BUNDLE_TOO_LARGE';
})());
check('skill_parse_rejects_operational_json', (() => {
  const r = SI.parseSkillCardBundleText(JSON.stringify(bOp), 'json');
  return !r.ok && r.code === 'OPERATIONAL_PROMOTION_BLOCKED';
})());
check('skill_export_rejects_invalid_bundle', (() => {
  try { SI.exportSkillCardBundleMd({}); return false; } catch (e) { return e && e.code === 'INVALID_BUNDLE'; }
})());

// ---------------------------------------------------------------------
// 2. MOCK adapter 상태 계약 (STUDIO-MVP-04 슬롯)
// ---------------------------------------------------------------------
check('adapter_states_exact_five',
  Object.keys(SI.MOCK_ADAPTER_STATES).sort().join(',') === REQUIRED_STATES.slice().sort().join(',') &&
  SI.MOCK_ADAPTER_STATE_ORDER.slice().sort().join(',') === REQUIRED_STATES.slice().sort().join(',') &&
  REQUIRED_STATES.every((s) => SI.MOCK_ADAPTER_STATES[s].code === s && typeof SI.MOCK_ADAPTER_STATES[s].label === 'string' &&
    typeof SI.MOCK_ADAPTER_STATES[s].blocked === 'boolean' && typeof SI.MOCK_ADAPTER_STATES[s].description === 'string'));
check('adapter_tools_exact_four',
  SI.MOCK_TOOLS.map((t) => t.name).join(',') === REQUIRED_TOOLS.join(',') &&
  SI.MOCK_TOOLS.every((t) => t.initialState === 'UNCONNECTED' && typeof t.manualFallback === 'string' && t.manualFallback.length >= 10));

const reg = SI.createAdapterRegistry();
check('adapter_registry_default_stop',
  reg.stop === true && reg.externalCalls === 0 && reg.installCode === false && reg.sessionMinutes === undefined &&
  REQUIRED_TOOLS.every((n) => { const t = SI.MOCK_TOOLS.find((x) => x.name === n); return reg.states[t.id] === 'UNCONNECTED'; }));

check('adapter_gate_default_context_blocks_all', (() => {
  for (const tool of SI.MOCK_TOOLS) {
    for (const st of REQUIRED_STATES) {
      const r = SI.evaluateAdapterGate(tool.id, st);
      if (r.allowed !== false || r.externalCalls !== 0 || r.costKrw !== 0 || r.stop !== true || r.installCode !== false) { return false; }
    }
  }
  return true;
})());

const gStop = SI.evaluateAdapterGate('higgsfield', 'SIMULATED', { stop: true, approved: true, costKrw: 0, budgetLimitKrw: 0 });
check('adapter_gate_stop_blocks_simulated_even_approved',
  gStop.allowed === false && gStop.code === 'STOP_ACTIVE' && gStop.blockedBy.includes('STOP_ACTIVE') && gStop.externalCalls === 0, JSON.stringify(gStop.blockedBy));
const gDefault = SI.evaluateAdapterGate('capcut', 'SIMULATED', { approved: true });
check('adapter_gate_stop_default_when_omitted', gDefault.allowed === false && gDefault.blockedBy.includes('STOP_ACTIVE'));

const gUnapproved = SI.evaluateAdapterGate('skydive', 'SIMULATED', { stop: false, approved: false });
check('adapter_gate_unapproved_simulated_blocked',
  gUnapproved.allowed === false && gUnapproved.blockedBy.includes('APPROVAL_REQUIRED') && gUnapproved.code === 'APPROVAL_REQUIRED');

const gAllowed = SI.evaluateAdapterGate('ffmpeg', 'SIMULATED', { stop: false, approved: true, costKrw: 0, budgetLimitKrw: 0 });
check('adapter_gate_simulated_allowed_only_full_guard',
  gAllowed.allowed === true && gAllowed.code === 'SIMULATED_OK' && gAllowed.simulated === true && gAllowed.externalCalls === 0 && gAllowed.costKrw === 0);

const gCost = SI.evaluateAdapterGate('ffmpeg', 'SIMULATED', { stop: false, approved: true, costKrw: 1, budgetLimitKrw: 0 });
check('adapter_gate_cost_blocks_zero_budget', gCost.allowed === false && gCost.blockedBy.includes('ZERO_COST_BLOCKED'));
const gNeg = SI.evaluateAdapterGate('ffmpeg', 'SIMULATED', { stop: false, approved: true, costKrw: -1, budgetLimitKrw: 0 });
check('adapter_gate_negative_cost_blocked', gNeg.allowed === false && gNeg.blockedBy.includes('INVALID_COST'));

check('adapter_gate_non_simulated_states_blocked', REQUIRED_STATES.filter((s) => s !== 'SIMULATED').every((st) => {
  const r = SI.evaluateAdapterGate('higgsfield', st, { stop: false, approved: true, costKrw: 0, budgetLimitKrw: 0 });
  return r.allowed === false && r.blockedBy.includes(st);
}));

check('adapter_gate_unknown_tool_and_state',
  SI.evaluateAdapterGate('unknown-tool', 'SIMULATED', { stop: false, approved: true }).code === 'UNKNOWN_TOOL' &&
  SI.evaluateAdapterGate('higgsfield', 'CONNECTED', { stop: false, approved: true }).code === 'INVALID_STATE' &&
  SI.evaluateAdapterGate('higgsfield', 'SIMULATED', { stop: false, approved: true }).allowed === true);

check('adapter_transition_stop_blocks_all', (() => {
  for (const from of Object.keys(SI.MOCK_TRANSITIONS)) {
    for (const to of SI.MOCK_TRANSITIONS[from]) {
      const r = SI.transitionAdapterState('higgsfield', from, to, { stop: true, approved: true });
      if (r.ok !== false || r.code !== 'STOP_ACTIVE' || r.state !== from || r.externalCalls !== 0) { return false; }
    }
  }
  return true;
})());
check('adapter_transition_stop_default',
  SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'AUTH_REQUIRED').ok === false &&
  SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'AUTH_REQUIRED').code === 'STOP_ACTIVE');

check('adapter_transition_valid_path_with_approval', (() => {
  if (!SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'AUTH_REQUIRED', { stop: false }).ok) { return false; }
  if (!SI.transitionAdapterState('higgsfield', 'AUTH_REQUIRED', 'ZERO_COST_BLOCKED', { stop: false }).ok) { return false; }
  if (!SI.transitionAdapterState('higgsfield', 'ZERO_COST_BLOCKED', 'APPROVAL_REQUIRED', { stop: false }).ok) { return false; }
  const noApprove = SI.transitionAdapterState('higgsfield', 'APPROVAL_REQUIRED', 'SIMULATED', { stop: false, approved: false });
  if (noApprove.ok !== false || noApprove.code !== 'APPROVAL_REQUIRED') { return false; }
  const withApprove = SI.transitionAdapterState('higgsfield', 'APPROVAL_REQUIRED', 'SIMULATED', { stop: false, approved: true, costKrw: 0, budgetLimitKrw: 0 });
  if (!withApprove.ok || withApprove.state !== 'SIMULATED' || withApprove.allowed !== true) { return false; }
  const back = SI.transitionAdapterState('higgsfield', 'SIMULATED', 'APPROVAL_REQUIRED', { stop: false, approved: true });
  return back.ok && back.state === 'APPROVAL_REQUIRED';
})());

check('adapter_transition_illegal_blocked',
  SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'SIMULATED', { stop: false, approved: true }).code === 'INVALID_TRANSITION' &&
  SI.transitionAdapterState('higgsfield', 'ZERO_COST_BLOCKED', 'SIMULATED', { stop: false, approved: true }).code === 'INVALID_TRANSITION' &&
  SI.transitionAdapterState('higgsfield', 'AUTH_REQUIRED', 'SIMULATED', { stop: false, approved: true }).code === 'INVALID_TRANSITION' &&
  SI.transitionAdapterState('higgsfield', 'SIMULATED', 'AUTH_REQUIRED', { stop: false, approved: true }).code === 'INVALID_TRANSITION' &&
  SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'UNCONNECTED', { stop: false }).code === 'INVALID_TRANSITION');

check('adapter_transition_simulated_cost_blocked',
  SI.transitionAdapterState('higgsfield', 'APPROVAL_REQUIRED', 'SIMULATED', { stop: false, approved: true, costKrw: 5, budgetLimitKrw: 0 }).code === 'ZERO_COST_BLOCKED');

check('adapter_transition_unknown_tool_state',
  SI.transitionAdapterState('nope', 'UNCONNECTED', 'AUTH_REQUIRED', { stop: false }).code === 'UNKNOWN_TOOL' &&
  SI.transitionAdapterState('higgsfield', 'UNCONNECTED', 'CONNECTED', { stop: false }).code === 'INVALID_STATE');

// ---------------------------------------------------------------------
const failed = checks.filter((c) => !c.ok);
const groupOf = (name) => name.startsWith('skill_') ? 'skill' : (name.startsWith('adapter_') ? 'adapter' : 'contract');
const groups = {};
for (const c of checks) {
  const g = groupOf(c.name);
  if (!groups[g]) { groups[g] = { passed: 0, failed: 0 }; }
  if (c.ok) { groups[g].passed++; } else { groups[g].failed++; }
}
const summaryOut = {
  schema: 'studio-mvp-01-integrations-check/1',
  syntheticOnly: true,
  ok: failed.length === 0,
  passed: checks.length - failed.length,
  failed: failed.length,
  groups,
  checks
};
console.log(JSON.stringify(summaryOut));
if (failed.length) { Deno.exit(1); }
