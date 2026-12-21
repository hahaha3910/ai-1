"""Apply explicit preferences to synthetic candidate evaluation (offline).

Scoring is deterministic and transparent:

* every candidate carries a ``base_score`` (synthetic rubric value 0..100);
* a ``prefer`` preference matching a candidate attribute adds ``+10``;
* an ``avoid`` preference matching a candidate attribute adds ``-15``;
* nothing else changes the score.

Revocation is fail-closed: an evaluation result remembers the record id and
version it used.  ``validate_evaluation_result`` / ``apply_evaluation_result``
re-check the store at application time, so a withdrawn, deleted, revised or
expired preference blocks that result immediately.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from lab.errors import NotFoundError, ValidationError

from . import schema
from .profile import PreferenceStore

EVAL_SCHEMA = "quality-04-evaluation/1"
APPLY_SCHEMA = "quality-04-apply-result/1"

PREFER_WEIGHT = 10
AVOID_WEIGHT = -15

MODE_BASELINE = "baseline"
MODE_WITH_PREFERENCES = "with_preferences"

STATUS_BASELINE = "BASELINE"

CODE_APPLIED = "APPLIED"
CODE_RESULT_INVALID = "RESULT_INVALID"
CODE_WITHDRAWN = "PREFERENCE_WITHDRAWN"
CODE_DELETED = "PREFERENCE_DELETED"
CODE_REVISED = "PREFERENCE_REVISED"
CODE_EXPIRED = "PREFERENCE_EXPIRED"
CODE_UNCONFIRMED = "PREFERENCE_UNCONFIRMED"
CODE_APPROVAL_REVOKED = "PROJECT_APPROVAL_REVOKED"

_CANDIDATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

_CODE_PRECEDENCE = (
    CODE_WITHDRAWN,
    CODE_DELETED,
    CODE_REVISED,
    CODE_EXPIRED,
    CODE_UNCONFIRMED,
    CODE_APPROVAL_REVOKED,
    CODE_RESULT_INVALID,
)


def validate_candidate(candidate: Any) -> dict[str, Any]:
    if not isinstance(candidate, Mapping):
        raise ValidationError("CANDIDATE_INVALID: mapping required")
    candidate_id = candidate.get("candidate_id")
    if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.match(candidate_id):
        raise ValidationError("CANDIDATE_ID_INVALID: lowercase slug required")
    base = candidate.get("base_score")
    if isinstance(base, bool) or not isinstance(base, (int, float)):
        raise ValidationError("CANDIDATE_BASE_SCORE_INVALID: number required")
    if not 0 <= float(base) <= 100:
        raise ValidationError("CANDIDATE_BASE_SCORE_INVALID: expected 0..100")
    attributes = candidate.get("attributes", {})
    if not isinstance(attributes, Mapping):
        raise ValidationError("CANDIDATE_ATTRIBUTES_INVALID: mapping required")
    cleaned_attributes: dict[str, tuple[str, ...]] = {}
    for domain, options in attributes.items():
        if domain not in schema.DOMAINS:
            raise ValidationError(f"CANDIDATE_DOMAIN_INVALID: {domain!r}")
        if not isinstance(options, (list, tuple)):
            raise ValidationError("CANDIDATE_ATTRIBUTES_INVALID: option list required")
        cleaned = []
        for option in options:
            cleaned.append(schema.validate_option(domain, option))
        cleaned_attributes[domain] = tuple(dict.fromkeys(cleaned))
    return {
        "candidate_id": candidate_id,
        "base_score": base,
        "attributes": cleaned_attributes,
    }


def validate_candidates(candidates: Iterable[Any]) -> list[dict[str, Any]]:
    if isinstance(candidates, (str, bytes, Mapping)):
        raise ValidationError("CANDIDATES_INVALID: list required")
    rows = [validate_candidate(item) for item in candidates]
    if not rows:
        raise ValidationError("CANDIDATES_EMPTY: at least one candidate required")
    ids = [row["candidate_id"] for row in rows]
    if len(set(ids)) != len(ids):
        raise ValidationError("CANDIDATE_ID_DUPLICATE")
    return rows


def _rank_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(rows, key=lambda row: (-row["final_score"], row["candidate_id"]))
    for index, row in enumerate(ordered, 1):
        row["rank"] = index
    return ordered


def evaluate_candidates(
    store: PreferenceStore,
    project_id: str,
    candidates: Iterable[Any],
    *,
    task_id: str | None = None,
    at: str | None = None,
    use_preferences: bool = True,
    include_shared: bool = False,
) -> dict[str, Any]:
    """Evaluate synthetic candidates with (or without) the project's preferences."""
    project = schema.validate_project_id(project_id)
    cleaned = validate_candidates(candidates)
    context = store.active_for_application(
        project, task_id=task_id, at=at, include_shared=include_shared
    )
    applied: list[dict[str, Any]] = []
    excluded = list(context["excluded"])
    status = context["status"]
    mode = MODE_WITH_PREFERENCES if use_preferences else MODE_BASELINE
    if not use_preferences:
        status = STATUS_BASELINE
        excluded = []

    rows: list[dict[str, Any]] = []
    for candidate in cleaned:
        rows.append(
            {
                "candidate_id": candidate["candidate_id"],
                "base_score": candidate["base_score"],
                "adjustment": 0,
                "final_score": float(candidate["base_score"]),
                "matched_prefer": [],
                "matched_avoid": [],
            }
        )
    by_id = {row["candidate_id"]: row for row in rows}

    if use_preferences and context["status"] == "APPLICABLE":
        for item in context["items"]:
            weight = PREFER_WEIGHT if item["polarity"] == "prefer" else AVOID_WEIGHT
            applied.append(
                {
                    "record_id": item["record_id"],
                    "version": item["version"],
                    "domain": item["domain"],
                    "option_id": item["option_id"],
                    "polarity": item["polarity"],
                }
            )
            for candidate in cleaned:
                options = candidate["attributes"].get(item["domain"], ())
                if item["option_id"] in options:
                    row = by_id[candidate["candidate_id"]]
                    row["adjustment"] += weight
                    key = "matched_prefer" if weight > 0 else "matched_avoid"
                    row[key].append(
                        {
                            "record_id": item["record_id"],
                            "domain": item["domain"],
                            "option_id": item["option_id"],
                        }
                    )
        for row in rows:
            row["final_score"] = round(row["base_score"] + row["adjustment"], 2)

    ordered = _rank_rows(rows)
    ranking = [row["candidate_id"] for row in ordered]
    data_origins = sorted({item["data_origin"] for item in context["items"]})
    return {
        "schema": EVAL_SCHEMA,
        "project_id": project,
        "task_id": schema.validate_task_id(task_id) if task_id else "",
        "evaluated_at": context["evaluated_at"],
        "mode": mode,
        "status": status,
        "approved": context["approved"],
        "applied_preferences": applied,
        "preference_versions": {entry["record_id"]: entry["version"] for entry in applied},
        "excluded": excluded,
        "rows": ordered,
        "ranking": ranking,
        "recommendation": ranking[0] if ranking else "",
        "data_origins": data_origins,
        "stop_locked": True,
        "cost_krw": 0,
        "network_calls": 0,
    }


def validate_evaluation_result(
    store: PreferenceStore,
    result: Mapping[str, Any],
    *,
    at: str | None = None,
) -> dict[str, Any]:
    """Re-check an evaluation result against the current store state."""
    if not isinstance(result, Mapping) or result.get("schema") != EVAL_SCHEMA:
        return {
            "schema": "quality-04-evaluation-check/1",
            "valid": False,
            "reasons": [CODE_RESULT_INVALID],
            "blocked_record_ids": [],
            "checked": 0,
        }
    project_id = result.get("project_id")
    try:
        schema.validate_project_id(project_id)
    except ValidationError:
        return {
            "schema": "quality-04-evaluation-check/1",
            "valid": False,
            "reasons": [CODE_RESULT_INVALID],
            "blocked_record_ids": [],
            "checked": 0,
        }
    applied = result.get("applied_preferences") or []
    if not isinstance(applied, list):
        return {
            "schema": "quality-04-evaluation-check/1",
            "valid": False,
            "reasons": [CODE_RESULT_INVALID],
            "blocked_record_ids": [],
            "checked": 0,
        }
    when = at if at else result.get("evaluated_at") or store._at(None)
    reasons: list[str] = []
    blocked: list[str] = []
    for entry in applied:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("record_id"), str):
            if CODE_RESULT_INVALID not in reasons:
                reasons.append(CODE_RESULT_INVALID)
            continue
        record_id = entry["record_id"]
        try:
            record = store.get(record_id, project_id=project_id)
        except NotFoundError:
            blocked.append(record_id)
            if CODE_DELETED not in reasons:
                reasons.append(CODE_DELETED)
            continue
        if record["withdrawn"] or not record["active"]:
            blocked.append(record_id)
            if CODE_WITHDRAWN not in reasons:
                reasons.append(CODE_WITHDRAWN)
            continue
        if record["version"] != entry.get("version"):
            blocked.append(record_id)
            if CODE_REVISED not in reasons:
                reasons.append(CODE_REVISED)
            continue
        if record["confirmation"] != schema.CONFIRMED:
            blocked.append(record_id)
            if CODE_UNCONFIRMED not in reasons:
                reasons.append(CODE_UNCONFIRMED)
            continue
        if store._is_expired(record, when):
            blocked.append(record_id)
            if CODE_EXPIRED not in reasons:
                reasons.append(CODE_EXPIRED)
            continue
    approval = store.project_approval(project_id)
    if applied and not approval["approved"]:
        if CODE_APPROVAL_REVOKED not in reasons:
            reasons.append(CODE_APPROVAL_REVOKED)
    return {
        "schema": "quality-04-evaluation-check/1",
        "valid": not reasons,
        "reasons": reasons,
        "blocked_record_ids": sorted(set(blocked)),
        "checked": len(applied),
    }


def _primary_code(reasons: list[str]) -> str:
    for code in _CODE_PRECEDENCE:
        if code in reasons:
            return code
    return CODE_RESULT_INVALID


def apply_evaluation_result(
    store: PreferenceStore,
    result: Mapping[str, Any],
    *,
    at: str | None = None,
) -> dict[str, Any]:
    """Apply a previously computed evaluation, or block it fail-closed."""
    check = validate_evaluation_result(store, result, at=at)
    if not check["valid"]:
        return {
            "schema": APPLY_SCHEMA,
            "applied": False,
            "code": _primary_code(list(check["reasons"])),
            "reasons": list(check["reasons"]),
            "blocked_record_ids": list(check["blocked_record_ids"]),
            "ranking": [],
            "recommendation": "",
            "stop_locked": True,
            "cost_krw": 0,
            "network_calls": 0,
        }
    return {
        "schema": APPLY_SCHEMA,
        "applied": True,
        "code": CODE_APPLIED,
        "reasons": [],
        "blocked_record_ids": [],
        "ranking": list(result.get("ranking") or []),
        "recommendation": result.get("recommendation", ""),
        "applied_preferences": list(result.get("applied_preferences") or []),
        "stop_locked": True,
        "cost_krw": 0,
        "network_calls": 0,
    }


def compare_results(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Compare two evaluation results (ranking + per-candidate final scores)."""
    before_ranking = list(before.get("ranking") or [])
    after_ranking = list(after.get("ranking") or [])
    before_scores = {
        row["candidate_id"]: row["final_score"] for row in before.get("rows") or []
    }
    after_scores = {
        row["candidate_id"]: row["final_score"] for row in after.get("rows") or []
    }
    changes = {}
    for candidate_id in sorted(set(before_scores) | set(after_scores)):
        previous = before_scores.get(candidate_id)
        current = after_scores.get(candidate_id)
        if previous != current:
            changes[candidate_id] = {
                "before": previous,
                "after": current,
                "delta": round((current or 0) - (previous or 0), 2),
            }
    return {
        "before_ranking": before_ranking,
        "after_ranking": after_ranking,
        "before_recommendation": before.get("recommendation", ""),
        "after_recommendation": after.get("recommendation", ""),
        "ranking_changed": before_ranking != after_ranking,
        "score_changes": changes,
    }
