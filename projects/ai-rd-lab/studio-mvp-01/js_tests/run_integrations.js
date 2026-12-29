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
// 1-2. muse-1 스킬 카드 스키마(studio-mvp-01-skill-cards/1) 6종 호환 픽스처
//   MUSE1-MSG-055의 6종 id·DRAFT/operational:false·확장 메타데이터(최소 입력·실패 예·수용기준·버전/출처/라이선스/의존성/충돌)를
//   담은 합성 샘플. 파서/검증기/단계별 적용이 그대로 수용하고 운영 승격·민감값은 거부하는지 확인한다.
// ---------------------------------------------------------------------
const FIXTURE_URL = new URL('./fixtures/muse1_skill_cards_draft_sample.json', import.meta.url);
const FIXTURE_TEXT = await Deno.readTextFile(FIXTURE_URL);
const fixtureRaw = JSON.parse(FIXTURE_TEXT);
const fixtureParsed = SI.parseSkillCardBundleText(FIXTURE_TEXT, 'json');
const fixtureValidated = SI.validateSkillCardBundle(fixtureRaw);

check('skill_fixture_raw_schema_and_meta', (() => {
  if (fixtureRaw.schema !== 'studio-mvp-01-skill-cards/1') { return false; }
  if (fixtureRaw.status !== 'DRAFT' || fixtureRaw.operational !== false || fixtureRaw.syntheticOnly !== true) { return false; }
  if (!Array.isArray(fixtureRaw.cards) || fixtureRaw.cards.length !== 6) { return false; }
  if (fixtureRaw.cards.map((c) => c.id).join(',') !== REQUIRED_KINDS.join(',')) { return false; }
  const steps = new Set();
  for (const c of fixtureRaw.cards) {
    for (const k of ['minInput', 'prompt', 'outputFormat', 'version', 'source', 'license']) {
      if (typeof c[k] !== 'string' || !c[k].trim()) { return false; }
    }
    for (const k of ['failureExamples', 'acceptanceCriteria', 'dependencies', 'conflicts']) {
      if (!Array.isArray(c[k])) { return false; }
    }
    if (c.operational !== false || c.effectVerified !== false) { return false; }
    for (const st of c.steps) { steps.add(st); }
  }
  return [1, 2, 3, 4, 5, 6, 7, 8, 9].every((n) => steps.has(n));
})(), 'fixture raw schema/meta');

check('skill_fixture_parse_and_validate_ok',
  fixtureParsed.ok === true && fixtureParsed.format === 'json' && fixtureParsed.label === DRAFT &&
  fixtureValidated.ok === true && fixtureValidated.cardCount === 6 && fixtureValidated.operational === false &&
  fixtureValidated.draftOnly === true && fixtureParsed.bundle.cards.map((c) => c.id).join(',') === REQUIRED_KINDS.join(',') &&
  fixtureValidated.warnings.length === 0,
  JSON.stringify({ parseOk: fixtureParsed.ok, code: fixtureParsed.code, errors: (fixtureParsed.errors || []).slice(0, 3), warnings: fixtureValidated.warnings.slice(0, 3) }));

check('skill_fixture_cards_whitelisted_preserved', (() => {
  const allowed = ['checklist', 'dependencies', 'effectVerified', 'guardrails', 'id', 'kindTitle', 'license', 'operational', 'outputFormat', 'overlapNote', 'prompt', 'questions', 'source', 'sourceLabel', 'status', 'steps', 'title', 'version'];
  for (let i = 0; i < 6; i++) {
    const src = fixtureRaw.cards[i];
    const out = fixtureValidated.bundle.cards[i];
    if (Object.keys(out).sort().join(',') !== allowed.join(',')) { return false; }
    if (out.prompt !== src.prompt || out.title !== src.title || out.outputFormat !== src.outputFormat) { return false; }
    if (out.steps.join(',') !== src.steps.join(',')) { return false; }
    if (out.questions.join('|') !== src.questions.join('|')) { return false; }
    if (out.checklist.join('|') !== src.checklist.join('|')) { return false; }
    if (out.guardrails.join('|') !== src.guardrails.join('|')) { return false; }
    if (out.sourceLabel !== DRAFT) { return false; }
  }
  return true;
})());

check('skill_fixture_applies_all_steps_1_to_9', (() => {
  const expected = {
    1: 'empathy-problem', 2: 'empathy-problem', 3: 'similar-differentiation', 4: 'similar-differentiation',
    5: 'mvp-requirements', 6: 'ui-ux-accessibility', 7: 'qa-debug', 8: 'qa-debug', 9: 'pitch-storyboard'
  };
  const before = JSON.stringify(fixtureParsed.bundle);
  for (let step = 1; step <= 9; step++) {
    const r = SI.applySkillCardToStep(fixtureParsed.bundle, step);
    if (!r.ok || r.label !== DRAFT || r.operational !== false || r.draftOnly !== true || r.cards.length !== 1) { return false; }
    if (!r.card || r.card.id !== expected[step]) { return false; }
    if (r.handoffText.indexOf('[' + DRAFT + ']') !== 0) { return false; }
    if (r.handoffText.indexOf('▶ 프롬프트') < 0 || r.handoffText.indexOf(r.card.prompt) < 0) { return false; }
    if (r.handoffText.indexOf('※ 이 카드는 ' + DRAFT + ' 초안입니다. 운영 승격 금지 · 외부 호출 0건 · 비용 0원 · STOP=TRUE.') < 0) { return false; }
  }
  return JSON.stringify(fixtureParsed.bundle) === before;
})(), 'apply 1..9 map and immutability');

check('skill_fixture_md_roundtrip', (() => {
  const md = SI.exportSkillCardBundleMd(fixtureParsed.bundle);
  const mdBack = SI.parseSkillCardBundleText(md, 'md');
  if (!mdBack.ok || mdBack.format !== 'md' || mdBack.bundle.cards.length !== 6) { return false; }
  if (md.indexOf(DRAFT) < 0 || md.indexOf('## [empathy-problem]') < 0) { return false; }
  for (let i = 0; i < 6; i++) {
    if (mdBack.bundle.cards[i].id !== fixtureParsed.bundle.cards[i].id) { return false; }
    if (mdBack.bundle.cards[i].prompt !== fixtureParsed.bundle.cards[i].prompt) { return false; }
    if (mdBack.bundle.cards[i].steps.join(',') !== fixtureParsed.bundle.cards[i].steps.join(',')) { return false; }
  }
  const applyBack = SI.applySkillCardToStep(mdBack.bundle, 5);
  return applyBack.ok && applyBack.label === DRAFT && applyBack.operational === false && applyBack.card.id === 'mvp-requirements';
})());

check('skill_fixture_promotion_blocked', (() => {
  const op1 = clone(fixtureRaw); op1.operational = true;
  const op2 = clone(fixtureRaw); op2.status = 'OPERATIONAL';
  const op3 = clone(fixtureRaw); op3.approvedForOps = true;
  const op4 = clone(fixtureRaw); op4.production = true;
  const op5 = clone(fixtureRaw); op5.status = 'APPROVED';
  const r1 = SI.validateSkillCardBundle(op1); const r2 = SI.validateSkillCardBundle(op2);
  const r3 = SI.validateSkillCardBundle(op3); const r4 = SI.validateSkillCardBundle(op4); const r5 = SI.validateSkillCardBundle(op5);
  const p2 = SI.parseSkillCardBundleText(JSON.stringify(op2), 'json');
  return !r1.ok && r1.code === 'OPERATIONAL_PROMOTION_BLOCKED' && !r2.ok && r2.code === 'OPERATIONAL_PROMOTION_BLOCKED' &&
    !r3.ok && !r4.ok && !r5.ok && r5.code === 'OPERATIONAL_PROMOTION_BLOCKED' &&
    !p2.ok && p2.code === 'OPERATIONAL_PROMOTION_BLOCKED' && p2.bundle === null;
})());

check('skill_fixture_sensitive_blocked', (() => {
  const fakeEmail = ['fixture', 'example'].join('@') + '.' + 'com';
  const fakePhone = ['0' + '10', '9876', '5432'].join('-');
  const b1 = clone(fixtureRaw); b1.cards[4].prompt += ' 문의 ' + fakeEmail;
  const b2 = clone(fixtureRaw); b2.cards[5].failureExamples.push(fakePhone);
  const r1 = SI.validateSkillCardBundle(b1); const r2 = SI.validateSkillCardBundle(b2);
  const p1 = SI.parseSkillCardBundleText(JSON.stringify(b1), 'json');
  return !r1.ok && r1.code === 'SENSITIVE_BLOCKED' && !r2.ok && r2.code === 'SENSITIVE_BLOCKED' &&
    !p1.ok && p1.code === 'SENSITIVE_BLOCKED' && p1.bundle === null;
})());

check('skill_fixture_rejects_missing_duplicate_unknown_kind', (() => {
  const missing = clone(fixtureRaw); missing.cards = missing.cards.slice(0, 5);
  const dup = clone(fixtureRaw); dup.cards[1].id = dup.cards[0].id;
  const unknown = clone(fixtureRaw); unknown.cards[0].id = 'toString';
  return !SI.validateSkillCardBundle(missing).ok && !SI.validateSkillCardBundle(dup).ok && !SI.validateSkillCardBundle(unknown).ok;
})());

// ---------------------------------------------------------------------
// 1-3. MUSE1-RP-031 skill_cards_v2_slot.json 통합 픽스처 + 메타 보강·화이트리스트 메타 정규화·필드명 브리지
//   - raw: work/_studio_slot_load_1221 추출 원본 그대로(22,269B, 필드 추가 0)
//   - 통합본: 원본 필드 전부 보존 + syntheticOnly/effectVerified/bundleId/title 메타 추가
// ---------------------------------------------------------------------
const SLOT_RAW_URL = new URL('./fixtures/muse1_skill_cards_v2_slot_1221.raw.json', import.meta.url);
const SLOT_URL = new URL('./fixtures/muse1_skill_cards_v2_slot_1221.json', import.meta.url);
const slotRawText = await Deno.readTextFile(SLOT_RAW_URL);
const slotText = await Deno.readTextFile(SLOT_URL);
const slotRaw = JSON.parse(slotRawText);
const slotDoc = JSON.parse(slotText);
const slotParsed = SI.parseSkillCardBundleText(slotText, 'json');
const slotValidated = SI.validateSkillCardBundle(slotDoc);

check('skill_slot_raw_metadata', (() => {
  if (slotRaw.schema !== 'studio-mvp-01-skill-cards/1') { return false; }
  if (slotRaw.status !== 'DRAFT' || slotRaw.operational !== false) { return false; }
  if ('bundleId' in slotRaw || 'title' in slotRaw || 'syntheticOnly' in slotRaw || 'effectVerified' in slotRaw) { return false; }
  if (!Array.isArray(slotRaw.cards) || slotRaw.cards.length !== 6) { return false; }
  if (slotRaw.cards.map((c) => c.id).join(',') !== REQUIRED_KINDS.join(',')) { return false; }
  if (!slotRaw.evidence_round2 || slotRaw.evidence_round2.n !== 3 || slotRaw.evidence_round2.skill_avg !== 59.33) { return false; }
  if (!slotRaw.slot_compat || slotRaw.slot_compat.derived_from.indexOf('skill_cards_v2_draft.json') < 0) { return false; }
  const steps = new Set();
  for (const c of slotRaw.cards) {
    for (const st of c.steps) { steps.add(st); }
    if (c.status !== 'DRAFT' || c.operational !== false) { return false; }
    if (!Array.isArray(c.min_input) || !Array.isArray(c.acceptance) || typeof c.failure_example !== 'string') { return false; }
  }
  return [1, 2, 3, 4, 5, 6, 7, 8, 9].every((n) => steps.has(n));
})(), 'raw slot metadata');

check('skill_slot_integrated_metadata', (() => {
  if (slotDoc.syntheticOnly !== true || slotDoc.effectVerified !== false) { return false; }
  if (slotDoc.bundleId !== 'muse1-skill-cards-v2-slot-1221-0.2.0-draft') { return false; }
  if (typeof slotDoc.title !== 'string' || slotDoc.title.indexOf('MUSE1-RP-031') < 0) { return false; }
  if (slotDoc.version !== '0.2.0-draft' || slotDoc.author !== 'muse-1') { return false; }
  for (const k of Object.keys(slotRaw)) {
    if (k === 'cards' || k === 'evidence_round2' || k === 'slot_compat') { continue; }
    if (slotDoc[k] !== slotRaw[k]) { return false; }
  }
  return JSON.stringify(slotDoc.cards) === JSON.stringify(slotRaw.cards) &&
    JSON.stringify(slotDoc.evidence_round2) === JSON.stringify(slotRaw.evidence_round2) &&
    JSON.stringify(slotDoc.slot_compat) === JSON.stringify(slotRaw.slot_compat);
})(), 'integrated slot metadata');

check('skill_slot_parse_and_validate_ok',
  slotParsed.ok === true && slotParsed.label === DRAFT && slotValidated.ok === true && slotValidated.cardCount === 6 &&
  slotValidated.operational === false && slotValidated.draftOnly === true && slotValidated.warnings.length === 0 &&
  slotParsed.bundle.cards.map((c) => c.id).join(',') === REQUIRED_KINDS.join(','),
  JSON.stringify({ ok: slotParsed.ok, code: slotParsed.code, errors: (slotParsed.errors || []).slice(0, 3), warnings: slotValidated.warnings.slice(0, 3) }));

check('skill_slot_bundle_meta_preserved', (() => {
  const b = slotValidated.bundle;
  if (b.bundleId !== 'muse1-skill-cards-v2-slot-1221-0.2.0-draft') { return false; }
  if (b.title.indexOf('MUSE1-RP-031') < 0 || b.author !== 'muse-1') { return false; }
  if (b.version !== '0.2.0-draft' || b.effectVerified !== false || b.status !== 'DRAFT') { return false; }
  if (b.syntheticOnly !== true || b.operational !== false || b.draftOnly !== true) { return false; }
  if (typeof b.note !== 'string' || b.note.indexOf('Round2') < 0) { return false; }
  if (JSON.stringify(b.evidenceRound2) !== JSON.stringify(slotRaw.evidence_round2)) { return false; }
  if (JSON.stringify(b.slotCompat) !== JSON.stringify(slotRaw.slot_compat)) { return false; }
  for (let i = 0; i < 6; i++) {
    const src = slotRaw.cards[i]; const out = b.cards[i];
    if (out.version !== src.version || out.source !== src.source || out.license !== src.license) { return false; }
    if (out.overlapNote !== src.overlap_note || JSON.stringify(out.dependencies) !== JSON.stringify(src.dependencies)) { return false; }
    if (out.status !== 'DRAFT' || out.operational !== false || out.effectVerified !== false) { return false; }
    if (out.questions.join('|') !== src.min_input.join('|')) { return false; }
    if (out.checklist.join('|') !== src.acceptance.join('|')) { return false; }
    if (out.outputFormat !== src.output_format) { return false; }
    if (out.guardrails.join('|') !== src.guardrails.join('|')) { return false; }
    if (out.sourceLabel !== DRAFT) { return false; }
  }
  return true;
})(), 'slot bundle metadata');

check('skill_slot_applies_all_steps_1_to_9', (() => {
  const expected = {
    1: 'empathy-problem', 2: 'empathy-problem', 3: 'similar-differentiation', 4: 'similar-differentiation',
    5: 'mvp-requirements', 6: 'ui-ux-accessibility', 7: 'qa-debug', 8: 'qa-debug', 9: 'pitch-storyboard'
  };
  const before = JSON.stringify(slotValidated.bundle);
  for (let step = 1; step <= 9; step++) {
    const r = SI.applySkillCardToStep(slotValidated.bundle, step);
    if (!r.ok || r.label !== DRAFT || r.operational !== false || r.cards.length !== 1 || r.card.id !== expected[step]) { return false; }
    if (r.handoffText.indexOf('[' + DRAFT + ']') !== 0 || r.handoffText.indexOf(r.card.prompt) < 0) { return false; }
    for (const q of r.card.questions) { if (r.handoffText.indexOf(q) < 0) { return false; } }
    for (const c of r.card.checklist) { if (r.handoffText.indexOf(c) < 0) { return false; } }
    if (r.handoffText.indexOf('※ 이 카드는 ' + DRAFT + ' 초안입니다. 운영 승격 금지 · 외부 호출 0건 · 비용 0원 · STOP=TRUE.') < 0) { return false; }
  }
  return JSON.stringify(slotValidated.bundle) === before;
})(), 'slot apply 1..9');

check('skill_slot_md_roundtrip', (() => {
  const md = SI.exportSkillCardBundleMd(slotValidated.bundle);
  const back = SI.parseSkillCardBundleText(md, 'md');
  if (!back.ok || back.format !== 'md' || back.bundle.cards.length !== 6) { return false; }
  if (md.indexOf(DRAFT) < 0 || md.indexOf('## [empathy-problem]') < 0) { return false; }
  for (let i = 0; i < 6; i++) {
    const a = slotValidated.bundle.cards[i]; const b = back.bundle.cards[i];
    if (b.id !== a.id || b.prompt !== a.prompt || b.title !== a.title) { return false; }
    if (b.steps.join(',') !== a.steps.join(',')) { return false; }
    if (b.questions.join('|') !== a.questions.join('|')) { return false; }
    if (b.checklist.join('|') !== a.checklist.join('|')) { return false; }
    if (b.guardrails.join('|') !== a.guardrails.join('|')) { return false; }
  }
  const applied = SI.applySkillCardToStep(back.bundle, 5);
  return applied.ok && applied.label === DRAFT && applied.operational === false && applied.card.id === 'mvp-requirements';
})(), 'slot md roundtrip');

check('skill_slot_promotion_blocked', (() => {
  const v1 = clone(slotDoc); v1.operational = true;
  const v2 = clone(slotDoc); v2.status = ' operational ';
  const v3 = clone(slotDoc); v3.approvedForOps = true;
  const v4 = clone(slotDoc); v4.production = true;
  const v5 = clone(slotDoc); v5.status = 'APPROVED';
  const v6 = clone(slotDoc); v6.syntheticOnly = false;
  const v7 = clone(slotDoc); v7.cards[2].operational = true;
  const r2 = SI.parseSkillCardBundleText(JSON.stringify(v2), 'json');
  const r5 = SI.validateSkillCardBundle(v5);
  const r6 = SI.validateSkillCardBundle(v6);
  const r7 = SI.validateSkillCardBundle(v7);
  return !SI.validateSkillCardBundle(v1).ok && r2.ok === false && r2.code === 'OPERATIONAL_PROMOTION_BLOCKED' &&
    !SI.validateSkillCardBundle(v3).ok && !SI.validateSkillCardBundle(v4).ok &&
    r5.ok === false && r5.code === 'OPERATIONAL_PROMOTION_BLOCKED' &&
    r6.ok === false && r6.code === 'INVALID_BUNDLE' &&
    r7.ok === true && r7.bundle.cards[2].operational === false && r7.bundle.cards[2].status === 'DRAFT';
})(), 'slot promotion blocked');

check('skill_slot_sensitive_blocked', (() => {
  const fakeEmail = ['slot', 'example'].join('@') + '.' + 'com';
  const fakePhone = ['0' + '10', '2468', '1357'].join('-');
  const b1 = clone(slotDoc); b1.cards[0].prompt += ' 문의 ' + fakeEmail;
  const b2 = clone(slotDoc); b2.note += ' 연락 ' + fakePhone;
  const r1 = SI.validateSkillCardBundle(b1); const r2 = SI.validateSkillCardBundle(b2);
  const p1 = SI.parseSkillCardBundleText(JSON.stringify(b1), 'json');
  return !r1.ok && r1.code === 'SENSITIVE_BLOCKED' && !r2.ok && r2.code === 'SENSITIVE_BLOCKED' &&
    !p1.ok && p1.code === 'SENSITIVE_BLOCKED' && p1.bundle === null;
})(), 'slot sensitive blocked');

// 필드명 브리지(memo c): 계약 정본 필드가 없을 때 muse-1 원본 스키마 별칭에서 정규화한다.
check('skill_field_bridge_slot_aliases', (() => {
  const b = clone(slotRaw);
  for (const c of b.cards) { delete c.questions; delete c.checklist; delete c.guardrails; delete c.outputFormat; }
  const r = SI.validateSkillCardBundle(b);
  if (!r.ok) { return false; }
  for (let i = 0; i < 6; i++) {
    const src = slotRaw.cards[i]; const out = r.bundle.cards[i];
    if (out.questions.join('|') !== src.min_input.join('|')) { return false; }
    if (out.checklist.join('|') !== src.acceptance.join('|')) { return false; }
    if (out.outputFormat !== src.output_format) { return false; }
    if (out.guardrails.join('|') !== ('실패 예: ' + src.failure_example).slice(0, 500)) { return false; }
  }
  return true;
})(), 'slot aliases bridge');

check('skill_field_bridge_fixture_aliases', (() => {
  const b = clone(fixtureRaw);
  for (const c of b.cards) {
    delete c.questions; delete c.checklist; delete c.guardrails;
    c.output_format = c.outputFormat; delete c.outputFormat;
  }
  const r = SI.validateSkillCardBundle(b);
  if (!r.ok) { return false; }
  for (let i = 0; i < 6; i++) {
    const src = fixtureRaw.cards[i]; const out = r.bundle.cards[i];
    if (out.questions.join('|') !== src.minInput) { return false; }
    if (out.checklist.join('|') !== src.acceptanceCriteria.join('|')) { return false; }
    if (out.outputFormat !== src.outputFormat) { return false; }
    if (out.guardrails.length !== src.failureExamples.length) { return false; }
    for (let j = 0; j < src.failureExamples.length; j++) {
      if (out.guardrails[j] !== ('실패 예: ' + src.failureExamples[j]).slice(0, 500)) { return false; }
    }
  }
  return true;
})(), 'fixture aliases bridge');

check('skill_field_bridge_primary_precedence', (() => {
  const b = clone(slotRaw);
  b.cards[0].questions = ['정본 질문 1', '정본 질문 2', '정본 질문 3'];
  b.cards[1].outputFormat = '정본 출력 형식';
  const r = SI.validateSkillCardBundle(b);
  return r.ok && r.bundle.cards[0].questions.join('|') === '정본 질문 1|정본 질문 2|정본 질문 3' &&
    r.bundle.cards[1].outputFormat === '정본 출력 형식';
})(), 'primary precedence');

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

check('skill_md_roundtrip_keeps_provenance', (() => {
  const back = SI.parseSkillCardBundleText(SI.exportSkillCardBundleMd(slotValidated.bundle), 'md');
  if (!back.ok || back.validation.warnings.length || back.bundle.version !== slotValidated.bundle.version) { return false; }
  return back.bundle.cards.every((c, i) => ['version', 'source', 'license', 'overlapNote'].every((k) => c[k] === slotValidated.bundle.cards[i][k]) &&
    JSON.stringify(c.dependencies) === JSON.stringify(slotValidated.bundle.cards[i].dependencies));
})());
check('skill_empty_card_is_warned_not_silent', (() => {
  const b = clone(slotDoc);
  Object.assign(b.cards[0], { version: '', source: '', license: '', acceptance: [], checklist: [] });
  const w = SI.validateSkillCardBundle(b);
  return w.ok === true && w.warnings.length === 1 && ['버전', '출처', '라이선스', '체크리스트'].every((t) => w.warnings[0].includes(t));
})());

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
