/*
 * 합성 문제 3종 완주/회귀 러너 (Deno, 오프라인·0원).
 * 사용: deno run --no-remote --allow-read --allow-write js_tests/run_synthetic.js <outDir>
 *
 * - QUALITY-02의 가상 문제 3종 데이터(studio_data.js)를 JS StudioCore 엔진에 통과시킨다.
 * - 문제 1(캠퍼스 시설 신고)은 "최초 완주 예제"로, 문제 2·3은 회귀 테스트로 실행한다.
 * - 결과(HTML/MD/JSON/로그)를 <outDir>/<problem-folder>/ 에 저장한다.
 */
import '../assets/studio_core.js';
import '../assets/studio_data.js';
import '../assets/synthetic_scenarios.js';

const C = globalThis.StudioCore;
const DATA = globalThis.STUDIO_DATA;
const SCEN = globalThis.STUDIO_SCENARIOS.scenarios;
const outDir = Deno.args[0];
if (!outDir) {
  console.error('usage: run_synthetic.js <outDir>');
  Deno.exit(2);
}

function writeText(path, text) {
  const idx = path.lastIndexOf('/');
  if (idx > 0) { Deno.mkdirSync(path.slice(0, idx), { recursive: true }); }
  Deno.writeTextFileSync(path, text);
}

function snap(problem, key) {
  const sub = problem.subsets[key];
  return { key: key, html: sub.html, md: sub.md };
}

function buildProject(problem, scenario) {
  const p = C.createEmptyProject();
  p.meta = { title: scenario.meta.title, author: scenario.meta.author, syntheticOnly: true };
  p.step1 = JSON.parse(JSON.stringify(scenario.step1));
  p.step2 = JSON.parse(JSON.stringify(scenario.step2));
  p.step3.criteria = JSON.parse(JSON.stringify(scenario.step3.criteria));
  p.step3.ideas = JSON.parse(JSON.stringify(scenario.step3.ideas));
  const res = C.evaluateIdeas(p.step3.criteria, p.step3.ideas);
  p.step3.result = res;
  p.step3.chosenIdeaId = 'i' + (res.winnerIndex + 1);
  p.step4 = JSON.parse(JSON.stringify(scenario.step4));
  p.step5 = JSON.parse(JSON.stringify(scenario.step5));
  p.step6.problemId = problem.id;
  p.step6.features = [];
  p.step6.artifactKey = '';
  p.step6.artifact = { key: '', html: problem.subsets[''].html, md: problem.subsets[''].md };
  return p;
}

const summaryAll = [];
let allOk = true;

for (const problem of DATA.problems) {
  const scenario = SCEN[problem.id];
  const p = buildProject(problem, scenario);
  const checks = {};

  const stepValidity = {};
  for (let s = 1; s <= 6; s++) { stepValidity[s] = C.validateStep(p, s).ok; }
  checks.steps_1_to_6_valid = Object.values(stepValidity).every(Boolean);
  checks.weighted_winner = p.step3.result.winnerTitle;
  checks.weighted_percent = p.step3.result.winnerPercent;
  checks.weighted_formula = p.step3.result.formula;
  checks.weighted_ok = p.step3.result.winnerIndex === 0 && p.step3.result.winnerPercent === 92;

  const loop = C.createLoop({});
  p.step8.loop = loop;
  p.step8.versionArtifacts = {};
  const scores = [];
  const defectSeq = [];
  const reviews = [];

  // v1 (초안)
  const key0 = '';
  const ev0 = problem.subsets[key0].eval;
  C.startLoop(loop, { evaluation: ev0, artifactKey: key0, stopActive: false });
  p.step8.versionArtifacts['1'] = snap(problem, key0);
  p.step7.reviews.push({ reviewer: '가상 검토자 (QUALITY-02 루브릭)', score: ev0.score, passed: ev0.passed, defects: ev0.defects, note: 'v1', ts: new Date().toISOString(), version: 1 });
  scores.push(ev0.score);
  defectSeq.push(ev0.defects.map((d) => d.criterionId).sort());
  reviews.push({ version: 1, score: ev0.score, passed: ev0.passed, defects: ev0.defects.length });

  let guard = 0;
  while (loop.status === C.STATUS.RUNNING && guard < 6) {
    guard++;
    const ids = loop.pendingDefectIds.slice();
    const feats = (p.step6.features || []).slice();
    ids.forEach((id) => { if (feats.indexOf(id) < 0) { feats.push(id); } });
    const cf = problem.features.filter((f) => feats.indexOf(f) >= 0);
    const key = cf.join('|');
    const sub = problem.subsets[key];
    if (!sub) { throw new Error('subset missing: ' + key); }
    p.step6.features = cf;
    p.step6.artifactKey = key;
    p.step6.artifact = { key: key, html: sub.html, md: sub.md };
    const version = loop.rounds.length + 1;
    const changes = ids.map((id) => '[' + id + '] ' + (problem.changeNotes[id] || '수정'));
    C.applyFix(loop, { claimedFixedIds: ids, changes: changes, evaluation: sub.eval, artifactKey: key, stopActive: false });
    p.step8.versionArtifacts[String(version)] = snap(problem, key);
    p.step7.reviews.push({ reviewer: '가상 검토자 (QUALITY-02 루브릭)', score: sub.eval.score, passed: sub.eval.passed, defects: sub.eval.defects, note: 'v' + version, ts: new Date().toISOString(), version: version });
    scores.push(sub.eval.score);
    defectSeq.push(sub.eval.defects.map((d) => d.criterionId).sort());
    reviews.push({ version: version, score: sub.eval.score, passed: sub.eval.passed, defects: sub.eval.defects.length });
  }

  checks.loop_status = loop.status;
  checks.loop_outcome = loop.outcome;
  checks.rounds_run = loop.roundsRun;
  checks.revision_count = loop.revisionCount;
  checks.defects_fixed_total = loop.defectsFixedTotal;
  checks.rollback_count = loop.rollbackCount;
  checks.regression_count = loop.regressionCount;
  checks.best_version = loop.bestVersion;
  checks.final_version = loop.finalVersion;
  checks.total_cost_krw = loop.totalCostKrw;
  checks.scores = scores;
  checks.defect_sequence = defectSeq;
  checks.loop_ok = loop.status === C.STATUS.AWAITING_APPROVAL && loop.outcome === C.OUTCOME.PASS &&
    loop.roundsRun === 3 && loop.revisionCount === 2 && loop.defectsFixedTotal === 6 &&
    loop.bestVersion === 3 && loop.finalVersion === 3 && loop.totalCostKrw === 0 &&
    scores.length === 3 && scores[0] === 0 && scores[1] === 50 && scores[2] === 100 &&
    loop.approval === null;

  // 승인 게이트 검증
  let requireBefore = 'NO_ERROR';
  try { C.requireApproved(loop); } catch (e) { requireBefore = e.name; }
  checks.require_approved_before_approval = requireBefore;
  let noNameErr = 'NO_ERROR';
  try { C.decideApproval(loop, { approved: true, approver: '   ', stopActive: false }); } catch (e) { noNameErr = e.code; }
  checks.approval_requires_named_approver = noNameErr;
  let approveResult = null;
  try {
    approveResult = C.decideApproval(loop, { approved: true, approver: '연수 담당 교사(가상 예제)', note: '완주 예제 승인', stopActive: false, now: '2026-12-20T00:00:00.000Z' });
  } catch (e) { approveResult = { error: e.code }; }
  checks.approval_status_after = loop.status;
  checks.approval_ok = requireBefore === 'ApprovalRequiredError' && noNameErr === 'APPROVER_REQUIRED' && loop.status === C.STATUS.APPROVED;
  let finalVersionAfter = null;
  try { finalVersionAfter = C.requireApproved(loop); } catch (e) { finalVersionAfter = null; }
  checks.final_version_after_approval = finalVersionAfter;

  p.step9.lastExportAt = new Date().toISOString();
  const sourceMd = C.buildSourceMd(p);
  const record = C.buildRecord(p);

  const dir = outDir + '/' + problem.folder;
  writeText(dir + '/prototype-v1.html', p.step8.versionArtifacts['1'].html);
  writeText(dir + '/prototype-v2.html', p.step8.versionArtifacts['2'].html);
  writeText(dir + '/prototype-v3.html', p.step8.versionArtifacts['3'].html);
  writeText(dir + '/prototype-v1.md', p.step8.versionArtifacts['1'].md);
  writeText(dir + '/prototype-v2.md', p.step8.versionArtifacts['2'].md);
  writeText(dir + '/prototype-v3.md', p.step8.versionArtifacts['3'].md);
  writeText(dir + '/summary.md', C.buildSummaryMd(p));
  writeText(dir + '/summary.html', C.buildSummaryHtml(p));
  writeText(dir + '/source.md', C.buildSourceMd(p));
  writeText(dir + '/record.json', JSON.stringify(record, null, 2) + '\n');
  writeText(dir + '/handoff.md', buildHandoffForTest(p, problem));

  checks.record_status = record.status;
  checks.record_approved = record.approved;
  checks.record_cost = record.costKrw;
  checks.record_source_md_ok = typeof record.sourceMd === 'string' && record.sourceMd === sourceMd && record.sourceMd.length > 0 &&
    !!record.sourceMdRef && record.sourceMdRef.generator === 'buildSourceMd' &&
    record.sourceMdRef.format === 'text/markdown' && record.sourceMdRef.chars === sourceMd.length;
  checks.record_ok = record.status === 'APPROVED' && record.approved === true && record.costKrw === 0;

  const problemOk = Object.values(checks).every((v) => v !== false);
  checks.problem_ok = problemOk;
  if (!problemOk) { allOk = false; }
  writeText(dir + '/run.json', JSON.stringify({ schema: 'studio-mvp-01-three-problem-run/1', syntheticOnly: true, problem: problem.id, role: scenario.roleLabel, checks }, null, 2) + '\n');
  summaryAll.push({ id: problem.id, folder: problem.folder, role: scenario.roleLabel, ok: problemOk, checks });

  // --- 회귀 시나리오: 같은 문제에 STOP을 주입하면 fail-closed이어야 한다 ---
  const pStop = buildProject(problem, scenario);
  const loopStop = C.createLoop({});
  pStop.step8.loop = loopStop;
  C.startLoop(loopStop, { evaluation: problem.subsets[''].eval, artifactKey: '', stopActive: false });
  const stopRes = C.applyFix(loopStop, { claimedFixedIds: [], changes: [], evaluation: problem.subsets[''].eval, artifactKey: '', stopActive: true });
  let approveWhileStopped = null;
  if (loopStop.status === C.STATUS.AWAITING_APPROVAL) {
    // not reached; halted before approval
    approveWhileStopped = 'UNEXPECTED';
  } else {
    try { C.decideApproval(loopStop, { approved: true, approver: '사용자(가상)', stopActive: false }); approveWhileStopped = loopStop.status; }
    catch (e) { approveWhileStopped = e.name; }
  }
  const stopOk = stopRes.event === 'stop' && loopStop.status === C.STATUS.HALTED_STOP && loopStop.outcome === C.OUTCOME.STOP &&
    loopStop.haltReason === 'stop_before_round_2' && loopStop.roundsRun === 1 && loopStop.totalCostKrw === 0 &&
    approveWhileStopped === 'InvalidTransitionError';
  if (!stopOk) { allOk = false; }
  writeText(dir + '/stop_check.json', JSON.stringify({ schema: 'studio-mvp-01-stop-check/1', syntheticOnly: true, stop_ok: stopOk, stopRes, status: loopStop.status, outcome: loopStop.outcome, haltReason: loopStop.haltReason, roundsRun: loopStop.roundsRun, approveWhileStopped }, null, 2) + '\n');
  summaryAll[summaryAll.length - 1].stop_ok = stopOk;
}

// --- 공통 엔진 주입 검증 (예산·STOP 시작·최대 라운드 상한·롤백) ---
const engine = {};
{
  const s = C.createLoop({ roundCostKrw: 1, budgetLimitKrw: 0 });
  const r = C.startLoop(s, { evaluation: { score: 50, passed: false, defects: [{ criterionId: 'a', severity: 'major', summary: 's', hint: 'h' }] }, artifactKey: '', stopActive: false });
  engine.budget_ok = r.event === 'budget' && s.status === C.STATUS.HALTED_BUDGET && s.outcome === C.OUTCOME.BUDGET && s.totalCostKrw === 0;
}
{
  const s = C.createLoop({});
  const r = C.startLoop(s, { evaluation: { score: 50, passed: false, defects: [] }, artifactKey: '', stopActive: true });
  engine.stop_before_round1_ok = r.event === 'stop' && s.status === C.STATUS.HALTED_STOP && s.haltReason === 'stop_before_round_1';
}
{
  let threw = null;
  try { C.createLoop({ maxRounds: 4 }); } catch (e) { threw = e.code; }
  engine.max_rounds_cap_ok = threw === 'INVALID_POLICY';
}
{
  // 품질 악화 시 롤백
  const s = C.createLoop({});
  C.startLoop(s, { evaluation: { score: 60, passed: false, defects: [{ criterionId: 'd1', severity: 'major', summary: 'x', hint: 'y' }] }, artifactKey: 'v1', stopActive: false });
  const r = C.applyFix(s, { claimedFixedIds: ['d1'], changes: ['try'], evaluation: { score: 40, passed: false, defects: [{ criterionId: 'd1', severity: 'major', summary: 'x', hint: 'y' }] }, artifactKey: 'v2', stopActive: false });
  engine.degrade_rollback_ok = r.event === 'rollback' && s.rollbackCount === 1 && s.rounds[1].rolledBack === true && s.bestVersion === 1 && s.rounds[1].degraded === true;
}
{
  // 조기 종료(PASS 1라운드)
  const s = C.createLoop({});
  C.startLoop(s, { evaluation: { score: 100, passed: true, defects: [] }, artifactKey: 'v1', stopActive: false });
  engine.early_exit_ok = s.status === C.STATUS.AWAITING_APPROVAL && s.outcome === C.OUTCOME.PASS && s.roundsRun === 1 && s.finalVersion === 1 && s.approval === null;
}
{
  // 회귀 시 PASS 불인정
  const s = C.createLoop({});
  C.startLoop(s, { evaluation: { score: 50, passed: false, defects: [{ criterionId: 'a', severity: 'major', summary: 'x', hint: 'y' }, { criterionId: 'b', severity: 'minor', summary: 'x', hint: 'y' }] }, artifactKey: 'v1', stopActive: false });
  C.applyFix(s, { claimedFixedIds: ['a'], changes: ['a'], evaluation: { score: 66, passed: false, defects: [{ criterionId: 'b', severity: 'minor', summary: 'x', hint: 'y' }, { criterionId: 'c', severity: 'minor', summary: 'x', hint: 'y' }] }, artifactKey: 'v2', stopActive: false });
  C.applyFix(s, { claimedFixedIds: ['b', 'c'], changes: ['b', 'c'], evaluation: { score: 100, passed: true, defects: [{ criterionId: 'a', severity: 'major', summary: 'x', hint: 'y' }] }, artifactKey: 'v3', stopActive: false });
  engine.regression_blocks_pass_ok = s.rounds[2].rolledBack === true && s.rounds[2].effectivePassed === false && s.outcome === C.OUTCOME.MAX_ROUNDS && s.finalVersion === 2 && s.regressionCount === 1;
}
if (!Object.values(engine).every(Boolean)) { allOk = false; }

function buildHandoffForTest(p, problem) {
  return [
    '# 독립 검토 인계서 — ' + p.meta.title,
    '',
    '- 역할: 의뢰자(작성자, 자기 채점 금지) / 독립 검토자(작성자와 분리, 승인 권한 없음) / 승인자(사용자 본인, 이름 명시)',
    '- 입력: HMW 문제정의, 요구사항/수용기준 ' + p.step5.requirements.length + '건, 시제품 HTML, 평가 기준 ' + problem.criteria.length + '개',
    '- 출력: JSON {reviewer, score(0~100), passed, defects[{criterionId, severity, summary, hint}], note}',
    '- 수용 테스트: 외부 요청 0, 버튼/폼 작동, 빈 상태/오류 안내, XSS 이스케이프, 민감값 미포함/차단, 요구사항별 수용기준 충족',
    '- 승인: PASS여도 자동 승인 없음(AWAITING_APPROVAL). 승인자 이름 있는 명시적 승인 후에만 최종본 열람/내보내기. STOP 시 거부, 비용 0원 고정.',
    ''
  ].join('\n');
}

const result = { schema: 'studio-mvp-01-synthetic-js-summary/1', syntheticOnly: true, ok: allOk, problems: summaryAll.map((x) => ({ id: x.id, folder: x.folder, role: x.role, ok: x.ok, stop_ok: x.stop_ok })), engine, generatedAt: new Date().toISOString() };
writeText(outDir + '/summary.json', JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify(result));
if (!allOk) { Deno.exit(1); }
