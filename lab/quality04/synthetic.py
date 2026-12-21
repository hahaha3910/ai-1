"""Synthetic evaluation set for QUALITY-04 (no real user data).

Every project, candidate and selection here is fictional and labeled
``synthetic_fixture``.  The three comparison cases exercise:

1. record -> explicit approval -> evaluation reflection (baseline vs applied);
2. revision -> old result blocked -> re-evaluation with the new version;
3. withdrawal / deletion -> immediate application block -> baseline restored.

No real personal preference data is embedded or inferred.  All numbers in the
returned report are measured live from the module functions.
"""
from __future__ import annotations

from typing import Any

from . import evaluation, schema
from .profile import PreferenceStore

REPORT_SCHEMA = "quality-04-synthetic-eval/1"
ORIGIN = schema.ORIGIN_SYNTHETIC

T0 = "2026-12-21T10:00:00+09:00"
T1 = "2026-12-21T10:05:00+09:00"
T2 = "2026-12-21T10:10:00+09:00"
T3 = "2026-12-21T10:15:00+09:00"
T4 = "2026-12-21T10:20:00+09:00"
T5 = "2026-12-21T10:25:00+09:00"

# Fictional candidate sets (rubric base scores are synthetic inputs).
CASE1_PROJECT = "syn-space-guide"
CASE1_CANDIDATES = (
    {
        "candidate_id": "cand-grid-guide",
        "base_score": 70,
        "attributes": {
            "design_style": ["structured_grid"],
            "readability": ["bullet_first"],
            "feature_completeness": ["single_screen_summary"],
        },
    },
    {
        "candidate_id": "cand-clean-story",
        "base_score": 74,
        "attributes": {
            "design_style": ["clean_minimal"],
            "readability": ["short_sentences"],
            "feature_completeness": ["step_by_step_wizard"],
        },
    },
    {
        "candidate_id": "cand-editorial-dense",
        "base_score": 62,
        "attributes": {
            "design_style": ["editorial_typographic"],
            "readability": ["clear_heading_levels"],
            "feature_completeness": ["offline_first"],
        },
    },
)

CASE2_PROJECT = "syn-workshop-recap"
CASE2_CANDIDATES = (
    {
        "candidate_id": "cand-fast-cuts",
        "base_score": 66,
        "attributes": {
            "video_direction": ["fast_cuts"],
            "video_consistency": ["strict_shot_duration"],
        },
    },
    {
        "candidate_id": "cand-measured",
        "base_score": 72,
        "attributes": {
            "video_direction": ["measured_pacing"],
            "video_consistency": ["same_camera_grammar"],
        },
    },
    {
        "candidate_id": "cand-caption",
        "base_score": 70,
        "attributes": {
            "video_direction": ["caption_emphasis"],
            "video_consistency": ["consistent_color_palette"],
        },
    },
)

CASE3_PROJECT = "syn-team-schedule-ui"
CASE3_CANDIDATES = (
    {
        "candidate_id": "cand-high-contrast",
        "base_score": 71,
        "attributes": {
            "design_style": ["bold_high_contrast"],
            "feature_completeness": ["single_screen_summary"],
        },
    },
    {
        "candidate_id": "cand-soft-cards",
        "base_score": 73,
        "attributes": {
            "design_style": ["soft_muted"],
            "feature_completeness": ["explicit_error_states"],
        },
    },
    {
        "candidate_id": "cand-grid-wizard",
        "base_score": 68,
        "attributes": {
            "design_style": ["structured_grid"],
            "feature_completeness": ["step_by_step_wizard"],
        },
    },
)

ISOLATION_PROJECT = "syn-other-project"
ISOLATION_CANDIDATES = (
    {
        "candidate_id": "cand-isolation-a",
        "base_score": 60,
        "attributes": {"design_style": ["soft_muted", "structured_grid"]},
    },
    {
        "candidate_id": "cand-isolation-b",
        "base_score": 65,
        "attributes": {"design_style": ["clean_minimal"]},
    },
)


def _check(checks: list[dict[str, Any]], name: str, condition: bool, detail: Any = None) -> None:
    entry: dict[str, Any] = {"name": name, "pass": bool(condition)}
    if detail is not None:
        entry["detail"] = detail
    checks.append(entry)


def _scores(result: dict[str, Any]) -> dict[str, float]:
    return {row["candidate_id"]: row["final_score"] for row in result["rows"]}


def run_case_1(store: PreferenceStore) -> dict[str, Any]:
    """Record -> approval gate -> evaluation reflection."""
    project = CASE1_PROJECT
    checks: list[dict[str, Any]] = []
    hypothesis = store.record_selection(
        project_id=project,
        domain="feature_completeness",
        option_id="single_screen_summary",
        polarity="prefer",
        reason_code="speed",
        user_confirmed=False,
        at=T0,
        data_origin=ORIGIN,
    )
    pref_design = store.record_selection(
        project_id=project,
        domain="design_style",
        option_id="structured_grid",
        polarity="prefer",
        reason_code="clarity",
        user_confirmed=True,
        at=T0,
        data_origin=ORIGIN,
    )
    pref_read = store.record_selection(
        project_id=project,
        domain="readability",
        option_id="bullet_first",
        polarity="prefer",
        reason_code="speed",
        user_confirmed=True,
        at=T0,
        data_origin=ORIGIN,
    )
    baseline = evaluation.evaluate_candidates(
        store, project, CASE1_CANDIDATES, at=T1, use_preferences=False
    )
    before_approval = evaluation.evaluate_candidates(
        store, project, CASE1_CANDIDATES, at=T1
    )
    approval = store.approve_project(project, approved=True, at=T1, note="합성 시나리오 승인")
    after = evaluation.evaluate_candidates(
        store, project, CASE1_CANDIDATES, at=T2
    )
    applied = evaluation.apply_evaluation_result(store, after, at=T2)
    comparison = evaluation.compare_results(baseline, after)

    _check(checks, "hypothesis_kept_separate", hypothesis["confirmation"] == schema.HYPOTHESIS
           and hypothesis["confirmed_at"] == "")
    _check(checks, "explicit_records_confirmed",
           pref_design["confirmation"] == schema.CONFIRMED
           and pref_read["confirmation"] == schema.CONFIRMED)
    _check(checks, "awaiting_approval_blocks_application",
           before_approval["status"] == "AWAITING_APPROVAL"
           and before_approval["applied_preferences"] == []
           and before_approval["ranking"] == baseline["ranking"])
    _check(checks, "approval_recorded", approval["approved"] is True)
    _check(checks, "applied_only_confirmed_preferences",
           len(after["applied_preferences"]) == 2
           and all(entry["record_id"] != hypothesis["record_id"]
                   for entry in after["applied_preferences"]))
    _check(checks, "hypothesis_excluded_with_reason",
           any(item["record_id"] == hypothesis["record_id"]
               and item["reason"] == "HYPOTHESIS_NOT_CONFIRMED"
               for item in after["excluded"]))
    _check(checks, "ranking_reflects_preferences",
           baseline["ranking"][0] == "cand-clean-story"
           and after["ranking"][0] == "cand-grid-guide"
           and comparison["ranking_changed"] is True,
           {"baseline": baseline["ranking"], "after": after["ranking"]})
    _check(checks, "result_application_allowed", applied["applied"] is True
           and applied["code"] == evaluation.CODE_APPLIED)
    _check(checks, "synthetic_origin_marked", after["data_origins"] == [ORIGIN])
    _check(checks, "stored_records_are_synthetic",
           all(record["synthetic"] is True and record["data_origin"] == ORIGIN
               for record in store.list_records(project)))
    return {
        "case_id": "case-1-record-apply",
        "title": "기록 → 사용자 승인 → 추천/평가 반영 (baseline 대비)",
        "project_id": project,
        "data_origin": ORIGIN,
        "steps": [
            "미확인 선택 1건(HYPOTHESIS)과 명시 선택 2건(CONFIRMED) 기록",
            "프로젝트 승인 전 평가: AWAITING_APPROVAL로 반영 차단",
            "프로젝트 승인 후 평가: 확인된 2건만 반영, 가설은 제외",
            "baseline(취향 미반영) vs after(취향 반영) 순위·점수 비교",
        ],
        "measurements": {
            "baseline_ranking": baseline["ranking"],
            "baseline_scores": _scores(baseline),
            "before_approval_status": before_approval["status"],
            "after_ranking": after["ranking"],
            "after_scores": _scores(after),
            "preference_delta": comparison["score_changes"],
            "applied_preference_count": len(after["applied_preferences"]),
            "excluded_reason_hypothesis": "HYPOTHESIS_NOT_CONFIRMED",
            "apply_code": applied["code"],
        },
        "checks": checks,
        "passed": all(item["pass"] for item in checks),
    }


def run_case_2(store: PreferenceStore) -> dict[str, Any]:
    """Revision -> version history -> old result blocked -> re-evaluation."""
    project = CASE2_PROJECT
    checks: list[dict[str, Any]] = []
    pref = store.record_selection(
        project_id=project,
        domain="video_direction",
        option_id="fast_cuts",
        polarity="prefer",
        reason_code="speed",
        user_confirmed=True,
        at=T0,
        data_origin=ORIGIN,
    )
    store.approve_project(project, approved=True, at=T0, note="합성 시나리오 승인")
    baseline = evaluation.evaluate_candidates(
        store, project, CASE2_CANDIDATES, at=T1, use_preferences=False
    )
    first_result = evaluation.evaluate_candidates(store, project, CASE2_CANDIDATES, at=T1)
    revised = store.revise(
        pref["record_id"],
        project_id=project,
        changes={"option_id": "measured_pacing", "reason_code": "aesthetics"},
        at=T2,
    )
    old_check = evaluation.validate_evaluation_result(store, first_result, at=T2)
    old_apply = evaluation.apply_evaluation_result(store, first_result, at=T2)
    second_result = evaluation.evaluate_candidates(store, project, CASE2_CANDIDATES, at=T3)
    second_apply = evaluation.apply_evaluation_result(store, second_result, at=T3)
    history = store.history(pref["record_id"], project_id=project)
    comparison = evaluation.compare_results(first_result, second_result)

    _check(checks, "version_incremented", revised["version"] == 2 and pref["version"] == 1)
    _check(checks, "history_keeps_both_versions",
           len(history) == 2
           and history[0]["action"] == "create"
           and history[0]["snapshot"]["option_id"] == "fast_cuts"
           and history[1]["action"] == "revise"
           and history[1]["snapshot"]["option_id"] == "measured_pacing"
           and history[1]["changed_fields"] == ["option_id", "reason_code"])
    _check(checks, "first_result_reflects_v1",
           first_result["ranking"][0] == "cand-fast-cuts"
           and first_result["preference_versions"][pref["record_id"]] == 1)
    _check(checks, "old_result_invalidated_after_revision",
           old_check["valid"] is False and evaluation.CODE_REVISED in old_check["reasons"])
    _check(checks, "old_result_application_blocked",
           old_apply["applied"] is False and old_apply["code"] == evaluation.CODE_REVISED
           and pref["record_id"] in old_apply["blocked_record_ids"])
    _check(checks, "new_result_uses_v2",
           second_result["ranking"][0] == "cand-measured"
           and second_result["preference_versions"][pref["record_id"]] == 2
           and second_apply["applied"] is True)
    _check(checks, "ranking_changed_by_revision",
           comparison["ranking_changed"] is True
           and first_result["ranking"] != baseline["ranking"],
           {"v1": first_result["ranking"], "v2": second_result["ranking"]})
    return {
        "case_id": "case-2-revise-reevaluate",
        "title": "수정(정정) → 이전 결과 차단 → 새 버전으로 재평가",
        "project_id": project,
        "data_origin": ORIGIN,
        "steps": [
            "video_direction fast_cuts 선호 기록(v1) 후 평가",
            "measured_pacing으로 수정(v2) — 이전 버전 스냅샷 보존",
            "v1 결과 validate/apply 시 PREFERENCE_REVISED로 차단",
            "v2로 재평가·적용 및 순위 변화 비교",
        ],
        "measurements": {
            "baseline_ranking": baseline["ranking"],
            "v1_ranking": first_result["ranking"],
            "v1_scores": _scores(first_result),
            "v2_ranking": second_result["ranking"],
            "v2_scores": _scores(second_result),
            "history_versions": [entry["version"] for entry in history],
            "old_result_apply_code": old_apply["code"],
            "new_result_apply_code": second_apply["code"],
            "ranking_changed": comparison["ranking_changed"],
        },
        "checks": checks,
        "passed": all(item["pass"] for item in checks),
    }


def run_case_3(store: PreferenceStore) -> dict[str, Any]:
    """Withdrawal / deletion -> immediate block -> baseline restored."""
    project = CASE3_PROJECT
    checks: list[dict[str, Any]] = []
    avoid_pref = store.record_selection(
        project_id=project,
        domain="design_style",
        option_id="bold_high_contrast",
        polarity="avoid",
        reason_code="clarity",
        user_confirmed=True,
        at=T0,
        data_origin=ORIGIN,
    )
    prefer_pref = store.record_selection(
        project_id=project,
        domain="feature_completeness",
        option_id="single_screen_summary",
        polarity="prefer",
        reason_code="speed",
        user_confirmed=True,
        at=T0,
        data_origin=ORIGIN,
    )
    store.approve_project(project, approved=True, at=T0, note="합성 시나리오 승인")
    baseline = evaluation.evaluate_candidates(
        store, project, CASE3_CANDIDATES, at=T1, use_preferences=False
    )
    before = evaluation.evaluate_candidates(store, project, CASE3_CANDIDATES, at=T1)
    withdrawn = store.withdraw(
        avoid_pref["record_id"], project_id=project, at=T2, reason_code="clarity"
    )
    old_check = evaluation.validate_evaluation_result(store, before, at=T2)
    old_apply = evaluation.apply_evaluation_result(store, before, at=T2)
    after_withdraw = evaluation.evaluate_candidates(store, project, CASE3_CANDIDATES, at=T2)
    deleted = store.delete(prefer_pref["record_id"], project_id=project, at=T3)
    after_delete_result = evaluation.validate_evaluation_result(
        store, after_withdraw, at=T3
    )
    after_delete_apply = evaluation.apply_evaluation_result(
        store, after_withdraw, at=T3
    )
    final = evaluation.evaluate_candidates(store, project, CASE3_CANDIDATES, at=T4)

    _check(checks, "withdraw_marks_record",
           withdrawn["withdrawn"] is True and withdrawn["active"] is False
           and withdrawn["withdrawn_at"] == T2 and withdrawn["version"] == 2)
    _check(checks, "before_result_uses_both_preferences",
           len(before["applied_preferences"]) == 2
           and before["ranking"][0] == "cand-soft-cards")
    _check(checks, "withdraw_invalidates_old_result",
           old_check["valid"] is False
           and evaluation.CODE_WITHDRAWN in old_check["reasons"])
    _check(checks, "withdraw_blocks_application_immediately",
           old_apply["applied"] is False
           and old_apply["code"] == evaluation.CODE_WITHDRAWN
           and avoid_pref["record_id"] in old_apply["blocked_record_ids"])
    _check(checks, "new_evaluation_excludes_withdrawn",
           len(after_withdraw["applied_preferences"]) == 1
           and all(entry["record_id"] != avoid_pref["record_id"]
                   for entry in after_withdraw["applied_preferences"])
           and any(item["record_id"] == avoid_pref["record_id"]
                   and item["reason"] == "WITHDRAWN"
                   for item in after_withdraw["excluded"]),
           {"ranking": after_withdraw["ranking"]})
    _check(checks, "withdraw_changes_outcome",
           after_withdraw["ranking"] != before["ranking"])
    _check(checks, "delete_leaves_only_tombstone",
           deleted["record_id"] == prefer_pref["record_id"]
           and deleted["last_version"] == 1
           and store.tombstones(project)[0]["record_id"] == prefer_pref["record_id"])
    _check(checks, "delete_blocks_application",
           after_delete_result["valid"] is False
           and evaluation.CODE_DELETED in after_delete_result["reasons"]
           and after_delete_apply["applied"] is False
           and after_delete_apply["code"] == evaluation.CODE_DELETED)
    _check(checks, "final_evaluation_returns_to_baseline",
           final["status"] == "EMPTY"
           and final["ranking"] == baseline["ranking"]
           and final["recommendation"] == baseline["recommendation"])
    return {
        "case_id": "case-3-withdraw-delete",
        "title": "철회·삭제 → 즉시 반영 차단 → 기준선 복귀",
        "project_id": project,
        "data_origin": ORIGIN,
        "steps": [
            "design_style bold_high_contrast 비선호 + feature_completeness single_screen_summary 선호 기록",
            "평가 결과에 2건 반영 확인",
            "비선호 1건 철회 → 이전 결과 validate/apply 즉시 차단(PREFERENCE_WITHDRAWN)",
            "다른 1건 삭제 → 이전 결과 차단(PREFERENCE_DELETED), 재평가는 기준선과 동일",
        ],
        "measurements": {
            "baseline_ranking": baseline["ranking"],
            "before_ranking": before["ranking"],
            "before_scores": _scores(before),
            "after_withdraw_ranking": after_withdraw["ranking"],
            "after_withdraw_scores": _scores(after_withdraw),
            "withdraw_apply_code": old_apply["code"],
            "delete_apply_code": after_delete_apply["code"],
            "final_status": final["status"],
            "final_ranking": final["ranking"],
            "final_equals_baseline": final["ranking"] == baseline["ranking"],
        },
        "checks": checks,
        "passed": all(item["pass"] for item in checks),
    }


def run_isolation_check(store: PreferenceStore) -> dict[str, Any]:
    """Verify cross-project isolation on the synthetic datasets."""
    other_pref = store.record_selection(
        project_id=ISOLATION_PROJECT,
        domain="design_style",
        option_id="soft_muted",
        polarity="prefer",
        reason_code="aesthetics",
        user_confirmed=True,
        at=T4,
        data_origin=ORIGIN,
    )
    store.approve_project(ISOLATION_PROJECT, approved=True, at=T4, note="합성 시나리오 승인")
    case3_context = store.active_for_application(CASE3_PROJECT, at=T5)
    other_result = evaluation.evaluate_candidates(
        store, ISOLATION_PROJECT, ISOLATION_CANDIDATES, at=T5
    )
    leaks = [
        item["record_id"]
        for item in case3_context["items"]
        if item["project_id"] != CASE3_PROJECT
    ] + [
        entry["record_id"]
        for entry in other_result["applied_preferences"]
        if entry["record_id"] != other_pref["record_id"]
    ]
    checks = [
        {"name": "no_cross_project_records", "pass": len(leaks) == 0, "detail": leaks},
        {
            "name": "other_project_only_own_preferences",
            "pass": [entry["record_id"] for entry in other_result["applied_preferences"]]
            == [other_pref["record_id"]]
            and other_result["ranking"][0] == "cand-isolation-a",
            "detail": other_result["ranking"],
        },
    ]
    return {
        "case_id": "isolation-check",
        "title": "프로젝트 간 취향 격리(오염 방지) 확인",
        "data_origin": ORIGIN,
        "checks": checks,
        "passed": all(item["pass"] for item in checks),
        "cross_project_leaks": leaks,
    }


def run_synthetic_evaluation() -> dict[str, Any]:
    """Run all 3 comparison cases + isolation check on an in-memory store."""
    store = PreferenceStore()
    cases = [run_case_1(store), run_case_2(store), run_case_3(store)]
    isolation = run_isolation_check(store)
    all_checks = [check for case in cases for check in case["checks"]]
    all_checks.extend(isolation["checks"])
    passed_cases = sum(1 for case in cases if case["passed"])
    return {
        "schema": REPORT_SCHEMA,
        "data_origin": ORIGIN,
        "contains_real_user_data": False,
        "cases": cases,
        "isolation_check": isolation,
        "summary": {
            "cases": len(cases),
            "cases_passed": passed_cases,
            "cases_failed": len(cases) - passed_cases,
            "checks": len(all_checks),
            "checks_passed": sum(1 for item in all_checks if item["pass"]),
            "isolation_passed": isolation["passed"],
            "all_passed": passed_cases == len(cases) and isolation["passed"],
            "cost_krw": 0,
            "network_calls": 0,
            "stop_locked": True,
        },
    }
