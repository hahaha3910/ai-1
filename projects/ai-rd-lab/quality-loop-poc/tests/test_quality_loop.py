"""QUALITY-02 반복 개선 워크플로 단위 테스트 (stdlib unittest + pytest 호환).

실행:
    python3 -m unittest discover -s projects/ai-rd-lab/quality-loop-poc/tests -p "test_*.py" -v
    python3 -m pytest projects/ai-rd-lab/quality-loop-poc/tests -v

외부 패키지·네트워크·실제 시계 없이 표준 라이브러리만 사용한다.
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quality_loop import (  # noqa: E402
    ApprovalRequiredError,
    Artifact,
    Criterion,
    Defect,
    Evaluation,
    FixOutcome,
    InvalidTransitionError,
    LoopPolicy,
    MAX_ROUNDS,
    OUTCOME_BUDGET,
    OUTCOME_MAX_ROUNDS,
    OUTCOME_PASS,
    OUTCOME_STOP,
    RubricEvaluator,
    STATUS_APPROVED,
    STATUS_AWAITING_APPROVAL,
    STATUS_HALTED_BUDGET,
    STATUS_HALTED_STOP,
    STATUS_REJECTED,
    Spec,
    decide_approval,
    dumps_result,
    prioritize_defects,
    require_approved,
    result_to_dict,
    run_quality_loop,
    stop_requested,
)
from sample_problems import evaluate_all_features, get_bundles  # noqa: E402


# ---------------------------------------------------------------------------
# 테스트 더블
# ---------------------------------------------------------------------------
def make_defect(cid: str, severity: str = "major", summary: str = "defect") -> Defect:
    return Defect(criterion_id=cid, summary=summary, severity=severity)


def make_eval(score: float, passed: bool, defects: list[Defect] | None = None) -> Evaluation:
    return Evaluation(score=score, passed=passed, defects=list(defects or []))


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


class FakeTimer:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        self.t += 0.001
        return self.t


class RecordingDrafter:
    def __init__(self, artifact: Artifact | None = None) -> None:
        self.artifact = artifact or Artifact(content="v1", html="<p>v1</p>", metadata={"n": 1})
        self.calls = 0
        self.specs: list[str] = []

    def draft(self, spec: Spec) -> Artifact:
        self.calls += 1
        self.specs.append(spec.spec_id)
        return copy.deepcopy(self.artifact)


class ScriptedEvaluator:
    def __init__(
        self,
        evaluations: list[Evaluation],
        on_after: callable | None = None,
    ) -> None:
        self.evaluations = list(evaluations)
        self.on_after = on_after
        self.seen: list[str] = []
        self.seen_specs: list[str] = []

    def evaluate(self, spec: Spec, artifact: Artifact) -> Evaluation:
        idx = len(self.seen)
        self.seen.append(artifact.content)
        self.seen_specs.append(spec.spec_id)
        evaluation = copy.deepcopy(self.evaluations[min(idx, len(self.evaluations) - 1)])
        if self.on_after is not None:
            self.on_after(idx, evaluation)
        return evaluation


class RecordingFixer:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def fix(self, spec: Spec, artifact: Artifact, defects) -> FixOutcome:
        ids = [d.criterion_id for d in defects]
        call_no = len(self.calls) + 1
        self.calls.append({"base": artifact.content, "ids": ids, "spec_id": spec.spec_id})
        content = artifact.content + f"|fix#{call_no}:" + ",".join(ids)
        return FixOutcome(
            artifact=Artifact(content=content, html=artifact.html, metadata={"fix_call": call_no}),
            fixed_defect_ids=ids,
            changes=[f"fixed {cid}" for cid in ids],
        )


def make_spec() -> Spec:
    return Spec(spec_id="TEST-SPEC", title="테스트 명세", statement="s", requirements=["요구1"])


# ---------------------------------------------------------------------------
# 1. 상수 / 정책
# ---------------------------------------------------------------------------
class PolicyAndConstantsTests(unittest.TestCase):
    def test_max_rounds_constant_is_three(self) -> None:
        self.assertEqual(MAX_ROUNDS, 3)
        self.assertEqual(LoopPolicy().max_rounds, MAX_ROUNDS)

    def test_awaiting_approval_status_constant(self) -> None:
        self.assertEqual(STATUS_AWAITING_APPROVAL, "AWAITING_APPROVAL")

    def test_policy_rejects_more_than_hard_cap(self) -> None:
        with self.assertRaises(ValueError):
            LoopPolicy(max_rounds=MAX_ROUNDS + 1)
        with self.assertRaises(ValueError):
            LoopPolicy(max_rounds=10)

    def test_policy_rejects_invalid_values(self) -> None:
        for kwargs in (
            {"max_rounds": 0},
            {"max_rounds": -1},
            {"max_rounds": True},
            {"max_rounds": 2.5},
            {"max_fixes_per_round": 0},
            {"budget_limit": -1.0},
            {"round_cost": -0.1},
            {"rollback_tolerance": -0.1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    LoopPolicy(**kwargs)

    def test_default_policy_is_zero_cost(self) -> None:
        policy = LoopPolicy()
        self.assertEqual(policy.budget_limit, 0.0)
        self.assertEqual(policy.round_cost, 0.0)
        self.assertTrue(policy.pass_early_exit)

    def test_prioritize_defects_orders_by_severity_and_keeps_order(self) -> None:
        defects = [
            make_defect("m1", "major"),
            make_defect("c1", "critical"),
            make_defect("n1", "minor"),
            make_defect("c2", "critical"),
            make_defect("m2", "major"),
        ]
        ordered = [d.criterion_id for d in prioritize_defects(defects)]
        self.assertEqual(ordered, ["c1", "c2", "m1", "m2", "n1"])
        self.assertEqual(
            [d.criterion_id for d in prioritize_defects(defects, 2)], ["c1", "c2"]
        )


# ---------------------------------------------------------------------------
# 2. STOP / 예산
# ---------------------------------------------------------------------------
class StopAndBudgetTests(unittest.TestCase):
    def test_stop_requested_flag_env_and_file(self) -> None:
        self.assertTrue(stop_requested(stop_flag=True))
        self.assertFalse(stop_requested(stop_flag=False, env={}))
        self.assertTrue(stop_requested(env={"STOP": "TRUE"}))
        self.assertTrue(stop_requested(env={"STOP": " true "}))
        self.assertTrue(stop_requested(env={"QUALITY_LOOP_STOP": "True"}))
        self.assertFalse(stop_requested(env={"STOP": "FALSE"}))
        self.assertFalse(stop_requested(env={"STOP": "1"}))
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "STOP"
            self.assertFalse(stop_requested(env={}, stop_file=missing))
            missing.write_text("stop", encoding="utf-8")
            self.assertTrue(stop_requested(env={}, stop_file=missing))

    def test_stop_at_start_halts_immediately_without_calls(self) -> None:
        drafter = RecordingDrafter()
        evaluator = ScriptedEvaluator([make_eval(100, True)])
        fixer = RecordingFixer()
        result = run_quality_loop(
            make_spec(),
            drafter,
            evaluator,
            fixer,
            stop_check=lambda: True,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        self.assertEqual(result.status, STATUS_HALTED_STOP)
        self.assertEqual(result.outcome, OUTCOME_STOP)
        self.assertEqual(result.rounds_run, 0)
        self.assertEqual(drafter.calls, 0)
        self.assertEqual(len(evaluator.seen), 0)
        self.assertEqual(len(fixer.calls), 0)
        self.assertIsNone(result.best_artifact)
        self.assertIsNone(result.final_artifact)
        self.assertEqual(result.total_cost, 0.0)
        self.assertIn("halted", [e["stage"] for e in result.log])

    def test_stop_mid_loop_preserves_best_and_halts_before_fix(self) -> None:
        controller = {"stop": False}
        drafter = RecordingDrafter()
        evaluator = ScriptedEvaluator(
            [make_eval(50, False, [make_defect("c1", "critical")])],
            on_after=lambda idx, ev: controller.__setitem__("stop", True),
        )
        fixer = RecordingFixer()
        result = run_quality_loop(
            make_spec(),
            drafter,
            evaluator,
            fixer,
            stop_check=lambda: controller["stop"],
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        self.assertEqual(result.status, STATUS_HALTED_STOP)
        self.assertEqual(result.outcome, OUTCOME_STOP)
        self.assertEqual(result.rounds_run, 1)
        self.assertEqual(drafter.calls, 1)
        self.assertEqual(len(evaluator.seen), 1)
        self.assertEqual(len(fixer.calls), 0)
        self.assertEqual(result.best_version, 1)
        self.assertEqual(result.best_artifact.content, "v1")
        self.assertIsNone(result.final_artifact)
        self.assertIsNone(result.approval)
        self.assertIn("stop_before_round_2", result.halt_reason or "")

    def test_budget_exceeded_halts_before_first_round(self) -> None:
        drafter = RecordingDrafter()
        evaluator = ScriptedEvaluator([make_eval(100, True)])
        fixer = RecordingFixer()
        result = run_quality_loop(
            make_spec(),
            drafter,
            evaluator,
            fixer,
            policy=LoopPolicy(budget_limit=0.0, round_cost=1.0),
            stop_check=lambda: False,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        self.assertEqual(result.status, STATUS_HALTED_BUDGET)
        self.assertEqual(result.outcome, OUTCOME_BUDGET)
        self.assertEqual(result.rounds_run, 0)
        self.assertEqual(drafter.calls, 0)
        self.assertEqual(result.total_cost, 0.0)

    def test_budget_exhausted_after_first_round_halts_immediately(self) -> None:
        drafter = RecordingDrafter()
        evaluator = ScriptedEvaluator([make_eval(20, False, [make_defect("c1")])])
        fixer = RecordingFixer()
        result = run_quality_loop(
            make_spec(),
            drafter,
            evaluator,
            fixer,
            policy=LoopPolicy(max_rounds=3, budget_limit=1.0, round_cost=1.0),
            stop_check=lambda: False,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        self.assertEqual(result.status, STATUS_HALTED_BUDGET)
        self.assertEqual(result.rounds_run, 1)
        self.assertEqual(len(fixer.calls), 0)
        self.assertEqual(result.total_cost, 1.0)
        self.assertEqual(result.best_version, 1)
        with self.assertRaises(InvalidTransitionError):
            decide_approval(result, approved=True, approver="user")

    def test_default_run_reports_zero_cost(self) -> None:
        result = run_quality_loop(
            make_spec(),
            RecordingDrafter(),
            ScriptedEvaluator([make_eval(100, True)]),
            RecordingFixer(),
            stop_check=lambda: False,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        self.assertEqual(result.total_cost, 0.0)
        self.assertEqual(result.metrics()["currency"], "KRW")
        self.assertEqual(result.metrics()["total_cost_krw"], 0.0)


# ---------------------------------------------------------------------------
# 3. 워크플로 핵심 동작
# ---------------------------------------------------------------------------
class LoopWorkflowTests(unittest.TestCase):
    def _run(
        self,
        evaluations: list[Evaluation],
        *,
        policy: LoopPolicy | None = None,
        on_after=None,
        drafter_artifact: Artifact | None = None,
        stop_check=lambda: False,
    ):
        drafter = RecordingDrafter(drafter_artifact)
        evaluator = ScriptedEvaluator(evaluations, on_after=on_after)
        fixer = RecordingFixer()
        result = run_quality_loop(
            make_spec(),
            drafter,
            evaluator,
            fixer,
            policy=policy or LoopPolicy(),
            stop_check=stop_check,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        return result, drafter, evaluator, fixer

    def test_pass_early_exit_in_first_round_still_awaits_approval(self) -> None:
        result, drafter, evaluator, fixer = self._run([make_eval(100, True)])
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertEqual(result.outcome, OUTCOME_PASS)
        self.assertEqual(result.rounds_run, 1)
        self.assertEqual(result.revision_count, 0)
        self.assertEqual(drafter.calls, 1)
        self.assertEqual(len(evaluator.seen), 1)
        self.assertEqual(len(fixer.calls), 0)
        self.assertEqual(result.final_version, 1)
        self.assertEqual(result.final_artifact.content, "v1")
        self.assertFalse(result.approved)
        self.assertIsNone(result.approval)
        self.assertFalse(result.publishable)
        stages = [e["stage"] for e in result.log if e["stage"] != "stop_check"]
        self.assertIn("early_exit_pass", stages)
        self.assertIn("approval_gate", stages)
        self.assertEqual(stages[-1], "run_finished")
        self.assertEqual(stages[-2], "approval_gate")
        self.assertLess(stages.index("early_exit_pass"), stages.index("approval_gate"))

    def test_defect_by_defect_fix_sequence_v1_v2_v3(self) -> None:
        evals = [
            make_eval(33.0, False, [make_defect("c1", "critical"), make_defect("c2", "major")]),
            make_eval(66.0, False, [make_defect("c2", "major")]),
            make_eval(100.0, True, []),
        ]
        result, drafter, evaluator, fixer = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=1)
        )
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertEqual(result.outcome, OUTCOME_PASS)
        self.assertEqual(result.rounds_run, 3)
        self.assertEqual(result.revision_count, 2)
        self.assertEqual(result.defects_fixed_total, 2)
        self.assertEqual(drafter.calls, 1)
        self.assertEqual(len(evaluator.seen), 3)
        self.assertEqual([c["ids"] for c in fixer.calls], [["c1"], ["c2"]])
        self.assertEqual(fixer.calls[0]["base"], "v1")
        self.assertEqual(fixer.calls[1]["base"], "v1|fix#1:c1")
        self.assertEqual(evaluator.seen[1], "v1|fix#1:c1")
        self.assertEqual(evaluator.seen[2], "v1|fix#1:c1|fix#2:c2")
        self.assertEqual(result.final_version, 3)
        self.assertEqual(result.best_version, 3)
        self.assertEqual(
            result.final_artifact.content, "v1|fix#1:c1|fix#2:c2"
        )
        self.assertEqual(len(result.history), 3)
        self.assertEqual([r.produced_by for r in result.history], ["draft", "fix", "fix"])
        stages = [e["stage"] for e in result.log if e["stage"] != "stop_check"]
        self.assertEqual(stages.count("evaluate_done"), 3)
        self.assertEqual(stages.count("fix_done"), 2)
        self.assertEqual(stages.count("approval_gate"), 1)

    def test_max_fixes_per_round_limits_scope(self) -> None:
        defects = [
            make_defect("m1", "major"),
            make_defect("c1", "critical"),
            make_defect("c2", "critical"),
        ]
        evals = [
            make_eval(0, False, defects),
            make_eval(50, False, defects),
            make_eval(100, True, []),
        ]
        result, _, _, fixer = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=2)
        )
        self.assertEqual(fixer.calls[0]["ids"], ["c1", "c2"])
        self.assertEqual(fixer.calls[1]["ids"], ["c1", "c2"])
        self.assertEqual(result.rounds_run, 3)
        self.assertEqual(result.outcome, OUTCOME_PASS)

    def test_max_rounds_exhausted_preserves_best_and_awaits_approval(self) -> None:
        evals = [
            make_eval(10.0, False, [make_defect("c1"), make_defect("c2"), make_defect("c3")]),
            make_eval(30.0, False, [make_defect("c2"), make_defect("c3")]),
            make_eval(60.0, False, [make_defect("c3")]),
        ]
        result, drafter, evaluator, fixer = self._run(evals)
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertEqual(result.outcome, OUTCOME_MAX_ROUNDS)
        self.assertEqual(result.rounds_run, 3)
        self.assertEqual(result.revision_count, 2)
        self.assertEqual(drafter.calls, 1)
        self.assertEqual(len(evaluator.seen), 3)
        self.assertEqual(len(fixer.calls), 2)  # 마지막 회차 뒤에는 수정하지 않는다
        self.assertEqual(result.best_version, 3)
        self.assertEqual(result.final_version, 3)
        self.assertEqual(
            result.final_artifact.content, "v1|fix#1:c1,c2,c3|fix#2:c2,c3"
        )
        self.assertFalse(result.approved)
        self.assertFalse(result.publishable)
        self.assertIn("max_rounds_reached", [e["stage"] for e in result.log])

    def test_quality_degradation_rolls_back_to_previous_best(self) -> None:
        evals = [
            make_eval(80.0, False, [make_defect("d1"), make_defect("d2")]),
            make_eval(50.0, False, [make_defect("d1"), make_defect("d2"), make_defect("d3")]),
            make_eval(95.0, True, []),
        ]
        result, _, evaluator, fixer = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=2)
        )
        self.assertEqual(result.rounds_run, 3)
        self.assertEqual(result.outcome, OUTCOME_PASS)
        self.assertEqual(result.rollback_count, 1)
        self.assertTrue(result.history[1].degraded)
        self.assertTrue(result.history[1].rolled_back)
        self.assertFalse(result.history[0].rolled_back)
        # 두 번째 fix는 악화된 v2가 아니라 최고 버전 v1을 기반으로 해야 한다
        self.assertEqual(fixer.calls[1]["base"], "v1")
        self.assertEqual(fixer.calls[1]["ids"], ["d1", "d2"])
        self.assertEqual(result.final_version, 3)
        self.assertEqual(result.best_version, 3)
        self.assertEqual(result.final_artifact.content, "v1|fix#2:d1,d2")
        stages = [e["stage"] for e in result.log]
        self.assertIn("quality_degraded", stages)
        self.assertIn("rollback", stages)
        self.assertIn("rollback_applied", stages)

    def test_degradation_on_final_round_keeps_best_version(self) -> None:
        evals = [
            make_eval(80.0, False, [make_defect("d1")]),
            make_eval(50.0, False, [make_defect("d1"), make_defect("d2")]),
            make_eval(40.0, False, [make_defect("d1"), make_defect("d2"), make_defect("d3")]),
        ]
        result, _, _, _ = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=1)
        )
        self.assertEqual(result.outcome, OUTCOME_MAX_ROUNDS)
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertEqual(result.rollback_count, 2)
        self.assertEqual(result.best_version, 1)
        self.assertEqual(result.final_version, 1)
        self.assertEqual(result.final_artifact.content, "v1")
        self.assertEqual(result.best_artifact.content, "v1")

    def test_regression_blocks_pass_and_rolls_back(self) -> None:
        evals = [
            make_eval(40.0, False, [make_defect("c1"), make_defect("c2")]),
            make_eval(70.0, False, [make_defect("c2")]),
            # 평가자가 실수로 passed=True를 보냈지만 이전에 고친 c1이 다시 나타남
            make_eval(100.0, True, [make_defect("c1"), make_defect("c2")]),
        ]
        result, _, _, fixer = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=1)
        )
        self.assertEqual(result.outcome, OUTCOME_MAX_ROUNDS)
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertEqual(result.regression_count, 1)
        self.assertEqual(result.rollback_count, 1)
        self.assertTrue(result.history[2].degraded)
        self.assertTrue(result.history[2].rolled_back)
        self.assertEqual(result.history[2].regressions, ["c1"])
        self.assertFalse(result.history[2].effective_passed)
        self.assertEqual(result.best_version, 2)
        self.assertEqual(result.final_version, 2)
        self.assertEqual(result.final_artifact.content, "v1|fix#1:c1")
        self.assertEqual(len(fixer.calls), 2)
        events = {e["stage"]: e for e in result.log if e["stage"] == "regression_detected"}
        self.assertTrue(events["regression_detected"]["evaluator_passed"])
        self.assertFalse(events["regression_detected"]["effective_passed"])
        self.assertEqual(events["regression_detected"]["regressed_defect_ids"], ["c1"])

    def test_inconsistent_evaluator_pass_with_defects_is_not_accepted(self) -> None:
        # passed=True라도 결함 목록이 비어 있지 않으면 PASS로 인정하지 않는다
        evals = [
            make_eval(100.0, True, [make_defect("c1")]),
            make_eval(100.0, True, []),
        ]
        result, _, _, fixer = self._run(
            evals, policy=LoopPolicy(max_rounds=3, max_fixes_per_round=1)
        )
        self.assertFalse(result.history[0].effective_passed)
        self.assertEqual(result.outcome, OUTCOME_PASS)
        self.assertEqual(result.final_version, 2)
        self.assertEqual(len(fixer.calls), 1)
        self.assertEqual(fixer.calls[0]["ids"], ["c1"])

    def test_spec_is_passed_to_all_roles_and_artifact_inputs_are_isolated(self) -> None:
        artifact = Artifact(content="v1", html="<p>1</p>", metadata={"owner": "drafter"})
        evals = [make_eval(50, False, [make_defect("c1")]), make_eval(100, True, [])]
        result, drafter, evaluator, fixer = self._run(evals, drafter_artifact=artifact)
        self.assertEqual(drafter.specs, ["TEST-SPEC"])
        self.assertEqual(evaluator.seen_specs, ["TEST-SPEC", "TEST-SPEC"])
        self.assertEqual(fixer.calls[0]["spec_id"], "TEST-SPEC")
        # 엔진이 원본 Artifact를 복사해 넘기므로 수정자가 입력을 바꿔도 기록은 안전하다
        self.assertEqual(result.history[0].artifact.metadata, {"owner": "drafter"})
        self.assertEqual(result.history[0].artifact.content, "v1")

    def test_invalid_components_rejected(self) -> None:
        with self.assertRaises(TypeError):
            run_quality_loop(make_spec(), object(), ScriptedEvaluator([]), RecordingFixer())
        with self.assertRaises(TypeError):
            run_quality_loop(make_spec(), RecordingDrafter(), object(), RecordingFixer())
        with self.assertRaises(TypeError):
            run_quality_loop(make_spec(), RecordingDrafter(), ScriptedEvaluator([]), object())
        with self.assertRaises(TypeError):
            run_quality_loop("not-a-spec", RecordingDrafter(), ScriptedEvaluator([]), RecordingFixer())

    def test_drafter_returning_wrong_type_raises(self) -> None:
        class BadDrafter:
            def draft(self, spec):
                return "not-artifact"

        with self.assertRaises(TypeError):
            run_quality_loop(
                make_spec(), BadDrafter(), ScriptedEvaluator([make_eval(100, True)]), RecordingFixer()
            )


# ---------------------------------------------------------------------------
# 4. 승인 게이트
# ---------------------------------------------------------------------------
class ApprovalGateTests(unittest.TestCase):
    def _passed_result(self):
        result = run_quality_loop(
            make_spec(),
            RecordingDrafter(),
            ScriptedEvaluator([make_eval(100, True)]),
            RecordingFixer(),
            stop_check=lambda: False,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        return result

    def test_pass_still_requires_explicit_approval(self) -> None:
        result = self._passed_result()
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
        self.assertFalse(result.approved)
        self.assertFalse(result.publishable)
        with self.assertRaises(ApprovalRequiredError):
            require_approved(result)
        clock = FakeClock()
        returned = decide_approval(result, approved=True, approver="user", note="확인", clock=clock)
        self.assertIs(returned, result)
        self.assertEqual(result.status, STATUS_APPROVED)
        self.assertTrue(result.approved)
        self.assertTrue(result.publishable)
        self.assertEqual(result.approval["approver"], "user")
        self.assertTrue(result.approval["approved"])
        self.assertEqual(result.approval["note"], "확인")
        self.assertEqual(require_approved(result).content, "v1")
        self.assertEqual(result.log[-1]["stage"], "approval_decision")

    def test_reject_transitions_to_rejected(self) -> None:
        result = self._passed_result()
        decide_approval(result, approved=False, approver="user", note="보류")
        self.assertEqual(result.status, STATUS_REJECTED)
        self.assertFalse(result.approved)
        self.assertFalse(result.publishable)
        with self.assertRaises(ApprovalRequiredError):
            require_approved(result)

    def test_approval_requires_named_approver(self) -> None:
        result = self._passed_result()
        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    decide_approval(result, approved=True, approver=bad)
        self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)

    def test_approval_only_allowed_in_awaiting_approval(self) -> None:
        result = self._passed_result()
        decide_approval(result, approved=True, approver="user")
        with self.assertRaises(InvalidTransitionError):
            decide_approval(result, approved=True, approver="user")
        halted = run_quality_loop(
            make_spec(),
            RecordingDrafter(),
            ScriptedEvaluator([make_eval(100, True)]),
            RecordingFixer(),
            stop_check=lambda: True,
        )
        with self.assertRaises(InvalidTransitionError):
            decide_approval(halted, approved=True, approver="user")

    def test_stop_during_approval_halts_instead_of_approving(self) -> None:
        result = self._passed_result()
        decide_approval(
            result,
            approved=True,
            approver="user",
            stop_check=lambda: True,
            clock=FakeClock(),
        )
        self.assertEqual(result.status, STATUS_HALTED_STOP)
        self.assertEqual(result.outcome, OUTCOME_STOP)
        self.assertEqual(result.halt_reason, "stop_during_approval")
        self.assertIsNone(result.approval)
        self.assertFalse(result.publishable)
        self.assertEqual(result.log[-1]["stage"], "halted")


# ---------------------------------------------------------------------------
# 5. 루브릭 평가자
# ---------------------------------------------------------------------------
class RubricEvaluatorTests(unittest.TestCase):
    def _crit(self, cid: str, check, weight: float = 1.0, severity: str = "major") -> Criterion:
        return Criterion(cid, cid, weight, severity, check, defect_summary=f"{cid} missing")

    def test_rubric_scores_and_collects_defects(self) -> None:
        evaluator = RubricEvaluator(
            [
                self._crit("a", lambda s, art: "A" in art.content, weight=2.0, severity="critical"),
                self._crit("b", lambda s, art: "B" in art.content, weight=1.0),
                self._crit("c", lambda s, art: "C" in art.content, weight=1.0),
            ]
        )
        spec = make_spec()
        good = evaluator.evaluate(spec, Artifact(content="A B C"))
        self.assertTrue(good.passed)
        self.assertEqual(good.score, 100.0)
        self.assertEqual(good.defects, [])
        partial = evaluator.evaluate(spec, Artifact(content="A"))
        self.assertFalse(partial.passed)
        self.assertEqual(partial.score, 50.0)
        self.assertEqual([d.criterion_id for d in partial.defects], ["b", "c"])
        self.assertEqual(partial.defects[0].summary, "b missing")

    def test_rubric_check_exception_fails_closed(self) -> None:
        def boom(spec, artifact):
            raise RuntimeError("boom")

        evaluator = RubricEvaluator([self._crit("x", boom)])
        evaluation = evaluator.evaluate(make_spec(), Artifact(content="ok"))
        self.assertFalse(evaluation.passed)
        self.assertEqual(evaluation.score, 0.0)
        self.assertEqual(len(evaluation.defects), 1)
        self.assertIn("검사 오류", evaluation.defects[0].summary)

    def test_rubric_validates_criteria(self) -> None:
        with self.assertRaises(ValueError):
            RubricEvaluator([])
        with self.assertRaises(ValueError):
            RubricEvaluator(
                [self._crit("a", lambda s, a: True), self._crit("a", lambda s, a: True)]
            )
        with self.assertRaises(ValueError):
            RubricEvaluator([self._crit("a", lambda s, a: True, severity="blocker")])
        with self.assertRaises(ValueError):
            RubricEvaluator([self._crit("a", lambda s, a: True, weight=0)])


# ---------------------------------------------------------------------------
# 6. 직렬화 및 샘플 번들 회귀
# ---------------------------------------------------------------------------
class SerializationAndSampleTests(unittest.TestCase):
    def test_result_to_dict_is_json_serializable(self) -> None:
        result = run_quality_loop(
            make_spec(),
            RecordingDrafter(),
            ScriptedEvaluator([make_eval(100, True)]),
            RecordingFixer(),
            stop_check=lambda: False,
            clock=FakeClock(),
            timer=FakeTimer(),
        )
        data = result_to_dict(result)
        dumped = json.dumps(data, ensure_ascii=False)
        self.assertIn("AWAITING_APPROVAL", dumped)
        self.assertNotIn("final_artifact", json.dumps(data["final_artifact"]))
        self.assertNotIn("content", data["final_artifact"])
        with_content = result_to_dict(result, include_artifacts=True)
        self.assertEqual(with_content["final_artifact"]["content"], "v1")
        self.assertEqual(with_content["final_artifact"]["html"], "<p>v1</p>")
        self.assertTrue(json.loads(dumps_result(result, indent=None)).get("spec_id") == "TEST-SPEC")

    def test_sample_bundles_all_features_pass_rubric(self) -> None:
        bundles = get_bundles()
        self.assertEqual(len(bundles), 3)
        seen_ids = set()
        for bundle in bundles:
            with self.subTest(problem=bundle.id):
                self.assertNotIn(bundle.id, seen_ids)
                seen_ids.add(bundle.id)
                ev = evaluate_all_features(bundle)
                self.assertTrue(ev.passed, msg=f"defects={[d.criterion_id for d in ev.defects]}")
                self.assertEqual(ev.score, 100.0)
                self.assertEqual(len(bundle.criteria), 6)
                # 모든 기능 id가 루브릭 기준 id와 일치해야 한다
                self.assertEqual(
                    {c.id for c in bundle.criteria}, set(bundle.change_notes.keys())
                )

    def test_sample_bundles_oneshot_and_base_have_expected_defects(self) -> None:
        for bundle in get_bundles():
            with self.subTest(problem=bundle.id):
                evaluator = bundle.evaluator()
                oneshot_eval = evaluator.evaluate(bundle.spec, bundle.oneshot())
                self.assertFalse(oneshot_eval.passed)
                self.assertEqual(len(oneshot_eval.defects), 4)
                base_eval = evaluator.evaluate(bundle.spec, bundle.composer(set()))
                self.assertFalse(base_eval.passed)
                self.assertEqual(len(base_eval.defects), 6)

    def test_sample_bundles_full_loop_reaches_pass_v3_awaiting_approval_zero_cost(self) -> None:
        for bundle in get_bundles():
            with self.subTest(problem=bundle.id):
                result = run_quality_loop(
                    bundle.spec,
                    bundle.drafter(),
                    bundle.evaluator(),
                    bundle.fixer(),
                    policy=LoopPolicy(max_rounds=3, max_fixes_per_round=3),
                    stop_check=lambda: False,
                    clock=FakeClock(),
                    timer=FakeTimer(),
                )
                self.assertEqual(result.status, STATUS_AWAITING_APPROVAL)
                self.assertEqual(result.outcome, OUTCOME_PASS)
                self.assertEqual(result.rounds_run, 3)
                self.assertEqual(result.revision_count, 2)
                self.assertEqual(result.defects_fixed_total, 6)
                self.assertEqual(result.rollback_count, 0)
                self.assertEqual(result.regression_count, 0)
                self.assertEqual(result.final_version, 3)
                self.assertEqual(result.best_version, 3)
                self.assertEqual(result.total_cost, 0.0)
                self.assertIsNone(result.approval)
                self.assertFalse(result.approved)
                self.assertNotEqual(result.final_artifact.content, bundle.oneshot().content)
                self.assertIn("<!DOCTYPE html>", result.final_artifact.html or "")
                self.assertNotIn("http://", result.final_artifact.html or "")
                self.assertNotIn("https://", result.final_artifact.html or "")
                # v1→v2→v3: 회차마다 요청 결함이 최대 3개씩, 중복 없이 단계적으로 해소
                self.assertEqual(
                    [len(r.requested_defect_ids) for r in result.history[1:]], [3, 3]
                )
                self.assertEqual(
                    [len(r.evaluation.defects) for r in result.history], [6, 3, 0]
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
