"""반복 개선 워크플로 격리 PoC (GPT-LAB-1220-QUALITY-02).

워크플로: 명세 -> 초안 -> 독립 평가 -> 결함별 수정 -> 회귀 테스트 -> 승인 대기

핵심 정책
----------
* ``MAX_ROUNDS = 3`` 하드 상한(최대 후보 버전 v1~v3). 3회를 넘겨 요청하면 거부한다.
* 평가가 PASS이면 남은 회차를 건너뛰고 조기 종료한다(단, 승인 게이트는 통과해야 한다).
* 품질 점수가 직전 최고 버전보다 하락(악화)하면 그 후보를 폐기하고 직전 최고 버전으로
  롤백해 보존한다. 다음 수정은 롤백된 최고 버전의 결함 목록을 기준으로 한다.
* STOP(``STOP=TRUE`` 환경변수·STOP 파일·주입된 stop_check)이나 예산 초과 시 즉시 중단한다.
  중단은 fail-closed이며, 그때까지의 최고 버전은 감사용으로 보존한다.
* PASS여도 자동 승인/발행하지 않는다. 항상 ``AWAITING_APPROVAL`` 상태로 멈추고,
  명시적인 사용자 승인(``decide_approval``)을 받은 뒤에만 ``APPROVED``가 된다.

이 모듈은 표준 라이브러리만 사용한다. 네트워크·외부 패키지·유료 API 호출이 없고
기본 정책의 비용은 0원이다. 모든 시간/비용은 주입 가능한 시계와 타이머로 측정한다.
"""
from __future__ import annotations

import copy
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
MAX_ROUNDS = 3
DEFAULT_MAX_FIXES_PER_ROUND = 3
COST_CURRENCY = "KRW"

STATUS_RUNNING = "RUNNING"
STATUS_AWAITING_APPROVAL = "AWAITING_APPROVAL"
STATUS_APPROVED = "APPROVED"
STATUS_REJECTED = "REJECTED"
STATUS_HALTED_STOP = "HALTED_STOP"
STATUS_HALTED_BUDGET = "HALTED_BUDGET"

OUTCOME_PASS = "PASS"
OUTCOME_MAX_ROUNDS = "MAX_ROUNDS"
OUTCOME_STOP = "STOP"
OUTCOME_BUDGET = "BUDGET"

SEVERITY_ORDER: dict[str, int] = {"critical": 0, "major": 1, "minor": 2}
STOP_ENV_KEYS: tuple[str, ...] = ("STOP", "QUALITY_LOOP_STOP")

__all__ = [
    "MAX_ROUNDS",
    "DEFAULT_MAX_FIXES_PER_ROUND",
    "COST_CURRENCY",
    "STATUS_RUNNING",
    "STATUS_AWAITING_APPROVAL",
    "STATUS_APPROVED",
    "STATUS_REJECTED",
    "STATUS_HALTED_STOP",
    "STATUS_HALTED_BUDGET",
    "OUTCOME_PASS",
    "OUTCOME_MAX_ROUNDS",
    "OUTCOME_STOP",
    "OUTCOME_BUDGET",
    "Spec",
    "Criterion",
    "Defect",
    "Artifact",
    "Evaluation",
    "FixOutcome",
    "LoopPolicy",
    "VersionRecord",
    "LoopResult",
    "RubricEvaluator",
    "InvalidTransitionError",
    "ApprovalRequiredError",
    "stop_requested",
    "prioritize_defects",
    "run_quality_loop",
    "decide_approval",
    "require_approved",
    "result_to_dict",
]


# ---------------------------------------------------------------------------
# 데이터 모델
# ---------------------------------------------------------------------------
@dataclass
class Spec:
    """작업 명세. 드래프터·평가자·수정자는 모두 이 명세를 입력으로 받는다."""

    spec_id: str
    title: str
    statement: str = ""
    requirements: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Criterion:
    """평가 루브릭의 단일 기준."""

    id: str
    title: str
    weight: float
    severity: str
    check: Callable[[Spec, "Artifact"], bool]
    defect_summary: str = ""
    fix_hint: str = ""


@dataclass(frozen=True)
class Defect:
    """평가에서 발견된 결함 1건. 기준 id로 결함을 추적한다."""

    criterion_id: str
    summary: str
    severity: str = "major"
    hint: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "criterion_id": self.criterion_id,
            "summary": self.summary,
            "severity": self.severity,
            "hint": self.hint,
        }


@dataclass
class Artifact:
    """초안/개선본 산출물. content는 마크다운/텍스트, html은 선택적 시제품 HTML."""

    content: str
    html: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Evaluation:
    """독립 평가 결과."""

    score: float
    passed: bool
    defects: list[Defect] = field(default_factory=list)
    notes: str = ""


@dataclass
class FixOutcome:
    """결함별 수정 결과. 수정자가 어떤 결함을 고쳤다고 주장하는지 기록한다."""

    artifact: Artifact
    fixed_defect_ids: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    cost: float = 0.0


@dataclass(frozen=True)
class LoopPolicy:
    """반복 정책. max_rounds는 MAX_ROUNDS(3)를 넘을 수 없다."""

    max_rounds: int = MAX_ROUNDS
    max_fixes_per_round: int = DEFAULT_MAX_FIXES_PER_ROUND
    budget_limit: float = 0.0  # KRW. 연구소 기본은 0원
    round_cost: float = 0.0  # KRW/회차. 연구소 기본은 0원
    rollback_tolerance: float = 0.0  # 이 값보다 크게 점수가 떨어지면 악화로 본다
    pass_early_exit: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.max_rounds, bool) or not isinstance(self.max_rounds, int):
            raise ValueError(f"max_rounds must be an int (got {self.max_rounds!r})")
        if self.max_rounds < 1:
            raise ValueError(f"max_rounds must be >= 1 (got {self.max_rounds!r})")
        if self.max_rounds > MAX_ROUNDS:
            raise ValueError(
                f"max_rounds={self.max_rounds} exceeds hard cap MAX_ROUNDS={MAX_ROUNDS}"
            )
        if isinstance(self.max_fixes_per_round, bool) or not isinstance(
            self.max_fixes_per_round, int
        ):
            raise ValueError("max_fixes_per_round must be an int")
        if self.max_fixes_per_round < 1:
            raise ValueError("max_fixes_per_round must be >= 1")
        if self.budget_limit < 0 or self.round_cost < 0:
            raise ValueError("budget_limit and round_cost must be >= 0")
        if self.rollback_tolerance < 0:
            raise ValueError("rollback_tolerance must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_rounds": self.max_rounds,
            "max_fixes_per_round": self.max_fixes_per_round,
            "budget_limit": self.budget_limit,
            "round_cost": self.round_cost,
            "rollback_tolerance": self.rollback_tolerance,
            "pass_early_exit": self.pass_early_exit,
            "currency": COST_CURRENCY,
        }


@dataclass
class VersionRecord:
    """평가된 후보 버전 1개의 기록."""

    version: int
    round_no: int
    produced_by: str  # "draft" | "fix"
    artifact: Artifact
    evaluation: Evaluation
    requested_defect_ids: list[str] = field(default_factory=list)
    claimed_fixed_ids: list[str] = field(default_factory=list)
    fix_changes: list[str] = field(default_factory=list)
    regressions: list[str] = field(default_factory=list)
    degraded: bool = False
    rolled_back: bool = False
    effective_passed: bool = False
    cost: float = 0.0
    duration_sec: float = 0.0

    def summary_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "round_no": self.round_no,
            "produced_by": self.produced_by,
            "requested_defect_ids": list(self.requested_defect_ids),
            "claimed_fixed_ids": list(self.claimed_fixed_ids),
            "fix_changes": list(self.fix_changes),
            "regressions": list(self.regressions),
            "degraded": self.degraded,
            "rolled_back": self.rolled_back,
            "effective_passed": self.effective_passed,
            "cost_krw": round(self.cost, 6),
            "duration_sec": round(self.duration_sec, 6),
            "gate_score_internal": self.evaluation.score,
            "evaluator_passed": self.evaluation.passed,
            "defects": [d.to_dict() for d in self.evaluation.defects],
            "artifact_chars": len(self.artifact.content),
            "html_chars": len(self.artifact.html or ""),
        }


@dataclass
class LoopResult:
    """워크플로 1회 실행 결과 전체."""

    spec_id: str
    status: str
    outcome: str
    policy: LoopPolicy
    history: list[VersionRecord] = field(default_factory=list)
    log: list[dict[str, Any]] = field(default_factory=list)
    best_version: int | None = None
    final_version: int | None = None
    best_artifact: Artifact | None = None
    final_artifact: Artifact | None = None
    final_evaluation: Evaluation | None = None
    approval: dict[str, Any] | None = None
    total_cost: float = 0.0
    total_duration_sec: float = 0.0
    rounds_run: int = 0
    revision_count: int = 0
    defects_fixed_total: int = 0
    rollback_count: int = 0
    regression_count: int = 0
    halt_reason: str | None = None

    @property
    def approved(self) -> bool:
        return self.status == STATUS_APPROVED

    @property
    def publishable(self) -> bool:
        return self.status == STATUS_APPROVED and self.final_artifact is not None

    def metrics(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "outcome": self.outcome,
            "rounds_run": self.rounds_run,
            "versions": self.rounds_run,
            "revision_count": self.revision_count,
            "defects_fixed_total": self.defects_fixed_total,
            "rollback_count": self.rollback_count,
            "regression_count": self.regression_count,
            "best_version": self.best_version,
            "final_version": self.final_version,
            "halt_reason": self.halt_reason,
            "approved": self.approved,
            "publishable": self.publishable,
            "total_cost_krw": round(self.total_cost, 6),
            "currency": COST_CURRENCY,
            "total_duration_sec": round(self.total_duration_sec, 6),
        }


# ---------------------------------------------------------------------------
# 프로토콜(역할 계약) — MetaGPT SOP/인계 계약에서 착안한 최소 인터페이스
# ---------------------------------------------------------------------------
@runtime_checkable
class Drafter(Protocol):
    def draft(self, spec: Spec) -> Artifact: ...


@runtime_checkable
class Evaluator(Protocol):
    def evaluate(self, spec: Spec, artifact: Artifact) -> Evaluation: ...


@runtime_checkable
class Fixer(Protocol):
    def fix(self, spec: Spec, artifact: Artifact, defects: Sequence[Defect]) -> FixOutcome: ...


# ---------------------------------------------------------------------------
# 루브릭 평가자 (독립 평가: spec과 artifact의 공개 텍스트/HTML만 검사)
# ---------------------------------------------------------------------------
class RubricEvaluator:
    """선언형 루브릭으로 산출물을 독립 평가하는 기본 평가자.

    평가자는 드래프터/수정자의 내부 상태(metadata 포함)를 읽지 않고 명세와 산출물의
    공개 content/html만 검사한다. 검사 함수가 예외를 내면 안전하게 미충족(fail-closed)으로 본다.
    """

    def __init__(self, criteria: Sequence[Criterion]) -> None:
        self.criteria = list(criteria)
        if not self.criteria:
            raise ValueError("at least one criterion is required")
        seen: set[str] = set()
        for c in self.criteria:
            if c.id in seen:
                raise ValueError(f"duplicate criterion id: {c.id}")
            seen.add(c.id)
            if c.severity not in SEVERITY_ORDER:
                raise ValueError(f"unknown severity {c.severity!r} for {c.id}")
            if c.weight <= 0:
                raise ValueError(f"weight must be > 0 for {c.id}")
        self._total_weight = float(sum(c.weight for c in self.criteria))

    def evaluate(self, spec: Spec, artifact: Artifact) -> Evaluation:
        defects: list[Defect] = []
        earned = 0.0
        for c in self.criteria:
            try:
                ok = bool(c.check(spec, artifact))
            except Exception as exc:  # fail-closed
                ok = False
                note = f" (검사 오류: {type(exc).__name__})"
            else:
                note = ""
            if ok:
                earned += c.weight
            else:
                defects.append(
                    Defect(
                        criterion_id=c.id,
                        summary=(c.defect_summary or f"{c.title} 미충족") + note,
                        severity=c.severity,
                        hint=c.fix_hint,
                    )
                )
        score = round(100.0 * earned / self._total_weight, 2)
        return Evaluation(score=score, passed=not defects, defects=defects)


# ---------------------------------------------------------------------------
# 중단(STOP) / 예산 / 유틸
# ---------------------------------------------------------------------------
def stop_requested(
    stop_flag: bool = False,
    env: Mapping[str, str] | None = None,
    stop_file: str | os.PathLike[str] | None = None,
) -> bool:
    """STOP 요청 여부를 fail-closed로 판정한다.

    * ``stop_flag=True`` -> 중단
    * 환경변수 ``STOP`` 또는 ``QUALITY_LOOP_STOP`` 이 ``TRUE``(대소문자/공백 무시) -> 중단
    * ``stop_file`` 이 존재 -> 중단. 존재 확인 중 OSError가 나면 중단(fail-closed).
    """

    if stop_flag:
        return True
    source: Mapping[str, str] = os.environ if env is None else env
    for key in STOP_ENV_KEYS:
        value = source.get(key)
        if value is not None and str(value).strip().upper() == "TRUE":
            return True
    if stop_file is not None:
        try:
            if Path(stop_file).exists():
                return True
        except OSError:
            return True
    return False


def prioritize_defects(
    defects: Sequence[Defect], max_count: int | None = None
) -> list[Defect]:
    """결함을 심각도(critical -> major -> minor) 순, 동률은 원래 순서대로 정렬한다."""

    ordered = [
        d
        for _, d in sorted(
            enumerate(defects),
            key=lambda pair: (SEVERITY_ORDER.get(pair[1].severity, 99), pair[0]),
        )
    ]
    if max_count is not None:
        return ordered[:max_count]
    return ordered


def _validate_components(drafter: Any, evaluator: Any, fixer: Any) -> None:
    for role, obj, method in (
        ("drafter", drafter, "draft"),
        ("evaluator", evaluator, "evaluate"),
        ("fixer", fixer, "fix"),
    ):
        if not callable(getattr(obj, method, None)):
            raise TypeError(f"{role} must provide a callable {method}() method")


# ---------------------------------------------------------------------------
# 메인 루프
# ---------------------------------------------------------------------------
def run_quality_loop(
    spec: Spec,
    drafter: Drafter,
    evaluator: Evaluator,
    fixer: Fixer,
    *,
    policy: LoopPolicy | None = None,
    stop_check: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] | None = None,
    timer: Callable[[], float] | None = None,
) -> LoopResult:
    """명세 -> 초안 -> 독립 평가 -> 결함별 수정 -> 회귀 테스트 -> 승인 대기.

    반환 상태:
      * ``AWAITING_APPROVAL`` — 정상 종료(PASS 조기 종료 또는 MAX_ROUNDS 도달).
        PASS여도 자동 승인하지 않는다.
      * ``HALTED_STOP`` — STOP 요청으로 즉시 중단.
      * ``HALTED_BUDGET`` — 예산 초과로 즉시 중단.
    """

    if not isinstance(spec, Spec):
        raise TypeError("spec must be a Spec")
    _validate_components(drafter, evaluator, fixer)
    policy = policy or LoopPolicy()
    clock = clock or (lambda: datetime.now(timezone.utc))
    timer = timer or time.perf_counter
    stop_check = stop_check or (lambda: stop_requested())

    log: list[dict[str, Any]] = []

    def emit(stage: str, **fields: Any) -> None:
        event: dict[str, Any] = {
            "seq": len(log) + 1,
            "ts": clock().isoformat(),
            "stage": stage,
        }
        event.update(fields)
        log.append(event)

    result = LoopResult(
        spec_id=spec.spec_id,
        status=STATUS_RUNNING,
        outcome="",
        policy=policy,
        log=log,
    )
    history = result.history

    t_start = timer()
    emit(
        "spec_received",
        spec_id=spec.spec_id,
        title=spec.title,
        requirement_count=len(spec.requirements),
        policy=policy.to_dict(),
    )

    total_cost = 0.0
    rounds_run = 0
    revision_count = 0
    defects_fixed_total = 0
    rollback_count = 0
    regression_count = 0
    halt_status: str | None = None
    halt_reason: str | None = None
    outcome = ""

    best_record: VersionRecord | None = None
    best_score: float | None = None
    accepted_record: VersionRecord | None = None
    baseline_defect_ids: set[str] = set()
    fixed_ever: set[str] = set()
    working_artifact: Artifact | None = None
    pending_defects: list[Defect] = []
    final_record: VersionRecord | None = None

    def _stop_active(stage: str) -> bool:
        try:
            active = bool(stop_check())
        except Exception:  # fail-closed
            active = True
        emit("stop_check", at=stage, active=active)
        return active

    def _halt(status: str, reason: str, at_stage: str, **extra: Any) -> None:
        nonlocal halt_status, halt_reason
        halt_status = status
        halt_reason = reason
        emit("halted", status=status, reason=reason, at=at_stage, **extra)

    while rounds_run < policy.max_rounds:
        round_no = rounds_run + 1

        if _stop_active(f"before_round_{round_no}"):
            _halt(STATUS_HALTED_STOP, f"stop_before_round_{round_no}", f"before_round_{round_no}")
            break

        next_total_cost = round(total_cost + policy.round_cost, 6)
        if next_total_cost > policy.budget_limit + 1e-9:
            _halt(
                STATUS_HALTED_BUDGET,
                f"budget_exceeded_before_round_{round_no}",
                f"before_round_{round_no}",
                spent_krw=round(total_cost, 6),
                next_cost_krw=policy.round_cost,
                budget_limit_krw=policy.budget_limit,
            )
            break

        total_cost = next_total_cost
        round_start = timer()
        emit(
            "round_start",
            round=round_no,
            version=round_no,
            cost_charged_krw=policy.round_cost,
            total_cost_krw=total_cost,
        )

        requested_ids: list[str] = []
        claimed_ids: list[str] = []
        fix_changes: list[str] = []

        if round_no == 1:
            emit("draft_start", round=round_no)
            d0 = timer()
            artifact = drafter.draft(spec)
            if not isinstance(artifact, Artifact):
                raise TypeError("drafter.draft() must return an Artifact")
            produce_ms = (timer() - d0) * 1000.0
            produced_by = "draft"
            emit(
                "draft_done",
                round=round_no,
                content_chars=len(artifact.content),
                html_chars=len(artifact.html or ""),
                duration_ms=round(produce_ms, 3),
            )
        else:
            if _stop_active(f"before_fix_{round_no}"):
                _halt(STATUS_HALTED_STOP, f"stop_before_fix_{round_no}", f"before_fix_{round_no}")
                break
            if working_artifact is None or accepted_record is None:
                raise RuntimeError("internal state error: no working artifact for fix")
            requested_ids = [d.criterion_id for d in pending_defects]
            emit(
                "fix_start",
                round=round_no,
                base_version=accepted_record.version,
                target_defect_ids=requested_ids,
            )
            f0 = timer()
            fix_outcome = fixer.fix(
                spec, copy.deepcopy(working_artifact), copy.deepcopy(list(pending_defects))
            )
            if not isinstance(fix_outcome, FixOutcome):
                raise TypeError("fixer.fix() must return a FixOutcome")
            produce_ms = (timer() - f0) * 1000.0
            artifact = fix_outcome.artifact
            claimed_ids = list(fix_outcome.fixed_defect_ids)
            fix_changes = list(fix_outcome.changes)
            produced_by = "fix"
            revision_count += 1
            out_of_scope = [i for i in claimed_ids if i not in set(requested_ids)]
            emit(
                "fix_done",
                round=round_no,
                target_defect_ids=requested_ids,
                claimed_fixed_ids=claimed_ids,
                changes=fix_changes,
                out_of_scope_claims=out_of_scope,
                duration_ms=round(produce_ms, 3),
            )

        if _stop_active(f"before_evaluate_{round_no}"):
            _halt(
                STATUS_HALTED_STOP,
                f"stop_before_evaluate_{round_no}",
                f"before_evaluate_{round_no}",
                preserved_best_version=best_record.version if best_record else None,
            )
            break

        emit(
            "evaluate_start",
            round=round_no,
            version=round_no,
            evaluator=type(evaluator).__name__,
        )
        e0 = timer()
        evaluation = evaluator.evaluate(spec, copy.deepcopy(artifact))
        if not isinstance(evaluation, Evaluation):
            raise TypeError("evaluator.evaluate() must return an Evaluation")
        eval_ms = (timer() - e0) * 1000.0

        cur_ids = {d.criterion_id for d in evaluation.defects}
        regressions = sorted(cur_ids & fixed_ever)
        # PASS는 평가자의 passed 플래그뿐 아니라 잔여 결함 0건·회귀 0건일 때만 인정한다.
        effective_passed = bool(evaluation.passed) and not cur_ids and not regressions

        round_duration = timer() - round_start
        record = VersionRecord(
            version=round_no,
            round_no=round_no,
            produced_by=produced_by,
            artifact=copy.deepcopy(artifact),
            evaluation=copy.deepcopy(evaluation),
            requested_defect_ids=requested_ids,
            claimed_fixed_ids=claimed_ids,
            fix_changes=fix_changes,
            regressions=regressions,
            effective_passed=effective_passed,
            cost=policy.round_cost,
            duration_sec=round_duration,
        )
        history.append(record)
        rounds_run += 1

        if regressions:
            regression_count += len(regressions)
            emit(
                "regression_detected",
                round=round_no,
                version=round_no,
                regressed_defect_ids=regressions,
                evaluator_passed=bool(evaluation.passed),
                effective_passed=effective_passed,
            )

        emit(
            "evaluate_done",
            round=round_no,
            version=round_no,
            gate_score_internal=evaluation.score,
            evaluator_passed=bool(evaluation.passed),
            effective_passed=effective_passed,
            defect_ids=sorted(cur_ids),
            defects=[d.to_dict() for d in evaluation.defects],
            duration_ms=round(eval_ms, 3),
        )

        if effective_passed:
            newly_fixed = baseline_defect_ids - cur_ids
            if newly_fixed:
                defects_fixed_total += len(newly_fixed)
                fixed_ever |= newly_fixed
                emit(
                    "defects_resolved_confirmed",
                    round=round_no,
                    version=round_no,
                    resolved_defect_ids=sorted(newly_fixed),
                )
            baseline_defect_ids = set(cur_ids)
            accepted_record = record
            working_artifact = record.artifact
            if best_record is None or (not best_record.effective_passed) or evaluation.score > (best_score or 0.0):
                best_record = record
                best_score = evaluation.score
            final_record = record
            outcome = OUTCOME_PASS
            emit(
                "early_exit_pass",
                round=round_no,
                version=round_no,
                remaining_rounds=policy.max_rounds - rounds_run,
            )
            break

        # 회귀 감지: 이전에 고친 결함이 다시 나타나면 PASS로 인정하지 않고
        # 직전 최고 버전으로 롤백해 보존한다(점수와 무관하게 회귀를 우선 차단).
        if regressions:
            if best_record is not None:
                record.degraded = True
                record.rolled_back = True
                rollback_count += 1
                emit(
                    "quality_degraded",
                    round=round_no,
                    version=round_no,
                    reason="regression",
                    gate_score_internal=evaluation.score,
                    best_score=best_score,
                    best_version=best_record.version,
                    regressed_defect_ids=regressions,
                )
                emit(
                    "rollback",
                    from_version=round_no,
                    to_version=best_record.version,
                    reason="regression",
                    preserved_artifact_version=best_record.version,
                )
                accepted_record = best_record
                working_artifact = best_record.artifact
                baseline_defect_ids = {
                    d.criterion_id for d in best_record.evaluation.defects
                }
                pending_defects = prioritize_defects(
                    best_record.evaluation.defects, policy.max_fixes_per_round
                )
                emit(
                    "rollback_applied",
                    round=round_no,
                    working_base_version=best_record.version,
                    reason="regression",
                    next_target_defect_ids=[d.criterion_id for d in pending_defects],
                )
                continue

        # 품질 악화 판정: 직전 최고 점수보다 tolerance 이상 떨어지면 롤백/보존
        if best_record is not None and evaluation.score < (best_score or 0.0) - policy.rollback_tolerance:
            record.degraded = True
            record.rolled_back = True
            rollback_count += 1
            emit(
                "quality_degraded",
                round=round_no,
                version=round_no,
                gate_score_internal=evaluation.score,
                best_score=best_score,
                best_version=best_record.version,
                tolerance=policy.rollback_tolerance,
            )
            emit(
                "rollback",
                from_version=round_no,
                to_version=best_record.version,
                preserved_artifact_version=best_record.version,
            )
            accepted_record = best_record
            working_artifact = best_record.artifact
            baseline_defect_ids = {d.criterion_id for d in best_record.evaluation.defects}
            pending_defects = prioritize_defects(
                best_record.evaluation.defects, policy.max_fixes_per_round
            )
            emit(
                "rollback_applied",
                round=round_no,
                working_base_version=best_record.version,
                next_target_defect_ids=[d.criterion_id for d in pending_defects],
            )
            continue

        # 개선 또는 동점(비악화) 수용
        newly_fixed = baseline_defect_ids - cur_ids
        if newly_fixed:
            defects_fixed_total += len(newly_fixed)
            fixed_ever |= newly_fixed
            emit(
                "defects_resolved_confirmed",
                round=round_no,
                version=round_no,
                resolved_defect_ids=sorted(newly_fixed),
            )
        baseline_defect_ids = set(cur_ids)
        accepted_record = record
        working_artifact = record.artifact

        better_than_best = best_record is None or _is_better_candidate(best_record, record)
        if better_than_best:
            best_record = record
            best_score = evaluation.score
            emit("new_best", round=round_no, version=round_no, gate_score_internal=best_score)

        pending_defects = prioritize_defects(
            evaluation.defects, policy.max_fixes_per_round
        )
        emit(
            "next_fix_targets",
            round=round_no,
            target_defect_ids=[d.criterion_id for d in pending_defects],
        )

    if halt_status is not None:
        result.status = halt_status
        result.outcome = OUTCOME_STOP if halt_status == STATUS_HALTED_STOP else OUTCOME_BUDGET
    else:
        if outcome == "":
            outcome = OUTCOME_MAX_ROUNDS
            final_record = best_record
            emit(
                "max_rounds_reached",
                max_rounds=policy.max_rounds,
                rounds_run=rounds_run,
                best_version=best_record.version if best_record else None,
            )
        result.outcome = outcome
        result.status = STATUS_AWAITING_APPROVAL
        final = final_record or best_record
        if final is not None:
            result.final_version = final.version
            result.final_artifact = copy.deepcopy(final.artifact)
            result.final_evaluation = copy.deepcopy(final.evaluation)
        emit(
            "approval_gate",
            status=STATUS_AWAITING_APPROVAL,
            outcome=result.outcome,
            final_version=result.final_version,
            auto_approve=False,
            note="사용자 승인 전에는 발행/반영할 수 없습니다",
        )

    if best_record is not None:
        result.best_version = best_record.version
        result.best_artifact = copy.deepcopy(best_record.artifact)

    result.rounds_run = rounds_run
    result.revision_count = revision_count
    result.defects_fixed_total = defects_fixed_total
    result.rollback_count = rollback_count
    result.regression_count = regression_count
    result.total_cost = round(total_cost, 6)
    result.halt_reason = halt_reason
    result.total_duration_sec = timer() - t_start

    emit(
        "run_finished",
        status=result.status,
        outcome=result.outcome,
        rounds_run=rounds_run,
        revision_count=revision_count,
        defects_fixed_total=defects_fixed_total,
        rollback_count=rollback_count,
        regression_count=regression_count,
        best_version=result.best_version,
        final_version=result.final_version,
        total_cost_krw=result.total_cost,
        total_duration_sec=round(result.total_duration_sec, 6),
    )
    return result


def _is_better_candidate(best: VersionRecord, candidate: VersionRecord) -> bool:
    """동점일 때는 더 적은 결함 -> 더 늦은 버전 순으로 최고 후보를 고른다."""

    if candidate.evaluation.score > best.evaluation.score:
        return True
    if candidate.evaluation.score < best.evaluation.score:
        return False
    if len(candidate.evaluation.defects) < len(best.evaluation.defects):
        return True
    if len(candidate.evaluation.defects) > len(best.evaluation.defects):
        return False
    return candidate.version > best.version


# ---------------------------------------------------------------------------
# 사용자 승인 게이트
# ---------------------------------------------------------------------------
class InvalidTransitionError(ValueError):
    """허용되지 않는 상태 전이."""


class ApprovalRequiredError(PermissionError):
    """승인 전 산출물을 꺼내려 할 때 발생."""


def decide_approval(
    result: LoopResult,
    *,
    approved: bool,
    approver: str,
    note: str = "",
    stop_check: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> LoopResult:
    """``AWAITING_APPROVAL`` 상태의 결과에 사용자 승인/거절을 적용한다.

    승인은 명시적인 approver(예: 사용자 식별자)가 있어야 하며, STOP이 켜진 상태에서는
    승인 대신 즉시 HALTED_STOP로 전환한다. 다른 상태에서 승인을 시도하면 거부한다.
    """

    if result.status != STATUS_AWAITING_APPROVAL:
        raise InvalidTransitionError(
            f"approval is only allowed in {STATUS_AWAITING_APPROVAL} (current={result.status})"
        )
    if not isinstance(approver, str) or not approver.strip():
        raise ValueError("approver is required: 사용자 승인 게이트는 익명 자동 승인을 허용하지 않습니다")
    clock = clock or (lambda: datetime.now(timezone.utc))
    sc = stop_check or (lambda: stop_requested())
    try:
        active = bool(sc())
    except Exception:  # fail-closed
        active = True
    if active:
        result.status = STATUS_HALTED_STOP
        result.outcome = OUTCOME_STOP
        result.halt_reason = "stop_during_approval"
        result.log.append(
            {
                "seq": len(result.log) + 1,
                "ts": clock().isoformat(),
                "stage": "halted",
                "status": STATUS_HALTED_STOP,
                "reason": result.halt_reason,
                "context": "approval",
            }
        )
        return result

    result.status = STATUS_APPROVED if approved else STATUS_REJECTED
    result.approval = {
        "approved": bool(approved),
        "approver": approver.strip(),
        "note": note,
        "decided_at": clock().isoformat(),
    }
    result.log.append(
        {
            "seq": len(result.log) + 1,
            "ts": clock().isoformat(),
            "stage": "approval_decision",
            "status": result.status,
            **result.approval,
        }
    )
    return result


def require_approved(result: LoopResult) -> Artifact:
    """승인된 결과에서만 최종 산출물을 꺼낸다. 승인 전이면 예외."""

    if result.status != STATUS_APPROVED or result.final_artifact is None:
        raise ApprovalRequiredError(
            f"final artifact requires explicit approval (status={result.status}, "
            f"approval={'present' if result.approval else 'none'})"
        )
    return result.final_artifact


# ---------------------------------------------------------------------------
# 직렬화(로그 저장용)
# ---------------------------------------------------------------------------
def result_to_dict(result: LoopResult, *, include_artifacts: bool = False) -> dict[str, Any]:
    """LoopResult를 JSON 직렬화 가능한 dict로 변환한다."""

    def _artifact(a: Artifact | None) -> dict[str, Any] | None:
        if a is None:
            return None
        data: dict[str, Any] = {
            "content_chars": len(a.content),
            "html_chars": len(a.html or ""),
        }
        if include_artifacts:
            data["content"] = a.content
            data["html"] = a.html
        return data

    return {
        "spec_id": result.spec_id,
        "status": result.status,
        "outcome": result.outcome,
        "policy": result.policy.to_dict(),
        "metrics": result.metrics(),
        "approval": result.approval,
        "best_version": result.best_version,
        "final_version": result.final_version,
        "best_artifact": _artifact(result.best_artifact),
        "final_artifact": _artifact(result.final_artifact),
        "final_evaluation": (
            {
                "score": result.final_evaluation.score,
                "passed": result.final_evaluation.passed,
                "defects": [d.to_dict() for d in result.final_evaluation.defects],
            }
            if result.final_evaluation is not None
            else None
        ),
        "history": [r.summary_dict() for r in result.history],
        "log": result.log,
    }


def dumps_result(result: LoopResult, *, include_artifacts: bool = False, indent: int = 2) -> str:
    return json.dumps(
        result_to_dict(result, include_artifacts=include_artifacts),
        ensure_ascii=False,
        indent=indent,
    )
