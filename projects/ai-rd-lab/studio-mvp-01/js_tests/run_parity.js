/*
 * JS 엔진 패리티 러너 (Deno, 오프라인) — tools/parity.py 가 만든 픽스처를 실행한다.
 * 사용: deno run --no-remote --allow-read js_tests/run_parity.js js_tests/parity_fixtures.json
 */
import '../assets/studio_core.js';

const C = globalThis.StudioCore;
const fixturesPath = Deno.args[0];
if (!fixturesPath) {
  console.error('usage: run_parity.js <fixtures.json>');
  Deno.exit(2);
}
const fixtures = JSON.parse(Deno.readTextFileSync(fixturesPath));

function mapPolicy(p) {
  return {
    maxRounds: p.max_rounds,
    maxFixesPerRound: p.max_fixes_per_round,
    budgetLimitKrw: p.budget_limit,
    roundCostKrw: p.round_cost,
    rollbackTolerance: p.rollback_tolerance,
    passEarlyExit: p.pass_early_exit
  };
}

const out = {};
for (const scenario of fixtures.scenarios) {
  const versions = scenario.versions;
  const state = C.createLoop(mapPolicy(scenario.policy));
  let error = null;
  try {
    const stop1 = scenario.stop_before_round === 1;
    C.startLoop(state, { evaluation: versions[0].evaluation, artifactKey: 'v1', stopActive: stop1 });
    let vi = 1;
    while (state.status === C.STATUS.RUNNING && vi < versions.length) {
      const v = versions[vi];
      const fix = v.fix || {};
      const stopActive = scenario.stop_before_round === vi + 1;
      C.applyFix(state, {
        claimedFixedIds: fix.fixed_defect_ids || [],
        changes: fix.changes || [],
        evaluation: v.evaluation,
        artifactKey: 'v' + (vi + 1),
        stopActive: stopActive,
        costKrw: fix.cost || 0
      });
      vi++;
    }
  } catch (e) {
    error = e.code || e.name || String(e);
  }
  const preStatus = state.status;
  const preOutcome = state.outcome;
  const preHaltReason = state.haltReason;
  let approvalStatus = null;
  let approvalError = null;
  let approval = null;
  if (scenario.approval) {
    try {
      C.decideApproval(state, {
        approved: !!scenario.approval.approved,
        approver: scenario.approval.approver,
        note: scenario.approval.note || '',
        stopActive: !!scenario.approval.stop_check,
        now: '2026-12-20T00:00:00.000Z'
      });
      approvalStatus = state.status;
      approval = state.approval;
    } catch (e) {
      approvalError = e.name;
    }
  }
  out[scenario.name] = {
    status: preStatus,
    outcome: preOutcome,
    rounds_run: state.roundsRun,
    revision_count: state.revisionCount,
    defects_fixed_total: state.defectsFixedTotal,
    rollback_count: state.rollbackCount,
    regression_count: state.regressionCount,
    best_version: state.bestVersion,
    final_version: state.finalVersion,
    halt_reason: preHaltReason,
    total_cost_krw: state.totalCostKrw,
    rounds: state.rounds.map((r) => ({
      version: r.version,
      produced_by: r.producedBy,
      requested_defect_ids: r.requestedDefectIds,
      claimed_fixed_ids: r.claimedFixedIds,
      regressions: r.regressions,
      degraded: r.degraded,
      rolled_back: r.rolledBack,
      effective_passed: r.effectivePassed,
      score: r.evaluation.score,
      defect_ids: r.evaluation.defects.map((d) => d.criterionId).sort()
    })),
    error: error,
    approval_status: approvalStatus,
    approval_error: approvalError,
    approval: approval
  };
}
console.log(JSON.stringify(out));
