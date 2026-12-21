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

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping

from lab.errors import NotFoundError, ValidationError

from . import schema
from .profile import PreferenceStore

EVAL_SCHEMA = "quality-04-evaluation/1"
APPLY_SCHEMA = "quality-04-apply-result/1"
CHECK_SCHEMA = "quality-04-evaluation-check/1"

PREFER_WEIGHT = 10
AVOID_WEIGHT = -15

# P3 B3-18: a result may not claim an evaluated_at far ahead of the
# verification reference time (allows small clock skew only).
MAX_EVAL_FUTURE_SKEW_SECONDS = 300
# P3 B5-04: service-epoch floor for evaluated_at.  QUALITY-04 was introduced in
# December 2026; a result claiming an evaluation before this floor is malformed.
# It covers projects that have no records and no approval history yet, where the
# project-specific floor (earliest record/approval) has nothing to anchor to.
MIN_EVALUATED_AT = "2026-01-01T00:00:00+09:00"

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

_CANDIDATE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,63}\Z")
_RECORD_ID_RE = re.compile(r"\Apref-[0-9a-f]{12}\Z")
_VALID_STATUSES = (STATUS_BASELINE, "AWAITING_APPROVAL", "EMPTY", "APPLICABLE")

_CODE_PRECEDENCE = (
    CODE_WITHDRAWN,
    CODE_DELETED,
    CODE_REVISED,
    CODE_EXPIRED,
    CODE_UNCONFIRMED,
    CODE_APPROVAL_REVOKED,
    CODE_RESULT_INVALID,
)


def _canonical_digest(result: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical result body (tamper-evident, offline)."""
    payload = {key: value for key, value in result.items() if key != "result_digest"}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _early_invalid() -> dict[str, Any]:
    return {
        "schema": CHECK_SCHEMA,
        "valid": False,
        "reasons": [CODE_RESULT_INVALID],
        "blocked_record_ids": [],
        "checked": 0,
    }


def validate_candidate(candidate: Any) -> dict[str, Any]:
    if not isinstance(candidate, Mapping):
        raise ValidationError("CANDIDATE_INVALID: mapping required")
    candidate_id = candidate.get("candidate_id")
    if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.fullmatch(candidate_id):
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


def _build_rows(
    candidates: Iterable[Mapping[str, Any]],
    applied: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Deterministically score cleaned candidates against validated applied entries."""
    candidate_list = list(candidates)
    applied_list = list(applied)
    rows: list[dict[str, Any]] = [
        {
            "candidate_id": candidate["candidate_id"],
            "base_score": candidate["base_score"],
            "adjustment": 0,
            "final_score": float(candidate["base_score"]),
            "matched_prefer": [],
            "matched_avoid": [],
        }
        for candidate in candidate_list
    ]
    by_id = {row["candidate_id"]: row for row in rows}
    for entry in applied_list:
        weight = PREFER_WEIGHT if entry["polarity"] == "prefer" else AVOID_WEIGHT
        bucket = "matched_prefer" if weight > 0 else "matched_avoid"
        for candidate in candidate_list:
            options = candidate["attributes"].get(entry["domain"], ())
            if entry["option_id"] in options:
                row = by_id[candidate["candidate_id"]]
                row["adjustment"] += weight
                row[bucket].append(
                    {
                        "record_id": entry["record_id"],
                        "domain": entry["domain"],
                        "option_id": entry["option_id"],
                    }
                )
    if applied_list:
        for row in rows:
            row["final_score"] = round(row["base_score"] + row["adjustment"], 2)
    return _rank_rows(rows)


def _candidate_snapshot(cleaned: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "candidate_id": candidate["candidate_id"],
            "base_score": candidate["base_score"],
            "attributes": {
                domain: list(options) for domain, options in candidate["attributes"].items()
            },
        }
        for candidate in cleaned
    ]


def _num_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
        return False
    return float(left) == float(right)


def _matches_equal(expected: list[dict[str, Any]], actual: Any) -> bool:
    if not isinstance(actual, list) or len(expected) != len(actual):
        return False
    for exp, act in zip(expected, actual):
        if not isinstance(act, Mapping) or set(act.keys()) != {"record_id", "domain", "option_id"}:
            return False
        if (
            act.get("record_id") != exp["record_id"]
            or act.get("domain") != exp["domain"]
            or act.get("option_id") != exp["option_id"]
        ):
            return False
    return True


def _rows_equal(expected: list[dict[str, Any]], actual: Any) -> bool:
    if not isinstance(actual, list) or len(expected) != len(actual):
        return False
    for exp, act in zip(expected, actual):
        if not isinstance(act, Mapping):
            return False
        if act.get("candidate_id") != exp["candidate_id"]:
            return False
        if not _num_equal(act.get("base_score"), exp["base_score"]):
            return False
        if not _num_equal(act.get("adjustment"), exp["adjustment"]):
            return False
        if not _num_equal(act.get("final_score"), exp["final_score"]):
            return False
        rank = act.get("rank")
        if isinstance(rank, bool) or not isinstance(rank, int) or rank != exp["rank"]:
            return False
        if not _matches_equal(exp["matched_prefer"], act.get("matched_prefer")):
            return False
        if not _matches_equal(exp["matched_avoid"], act.get("matched_avoid")):
            return False
    return True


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
    include_shared_flag = include_shared is True
    context = store.active_for_application(
        project, task_id=task_id, at=at, include_shared=include_shared_flag
    )
    applied: list[dict[str, Any]] = []
    excluded = list(context["excluded"])
    status = context["status"]
    mode = MODE_WITH_PREFERENCES if use_preferences else MODE_BASELINE
    if not use_preferences:
        status = STATUS_BASELINE
        excluded = []

    if use_preferences and context["status"] == "APPLICABLE":
        for item in context["items"]:
            applied.append(
                {
                    "record_id": item["record_id"],
                    "version": item["version"],
                    "domain": item["domain"],
                    "option_id": item["option_id"],
                    "polarity": item["polarity"],
                }
            )

    ordered = _build_rows(cleaned, applied)
    ranking = [row["candidate_id"] for row in ordered]
    # P3 B3-16: data_origins reflects only the records actually applied.
    applied_ids = {entry["record_id"] for entry in applied}
    data_origins = sorted(
        {item["data_origin"] for item in context["items"] if item["record_id"] in applied_ids}
    )
    result: dict[str, Any] = {
        "schema": EVAL_SCHEMA,
        "project_id": project,
        "task_id": schema.validate_task_id(task_id) if task_id else "",
        "evaluated_at": context["evaluated_at"],
        "mode": mode,
        "status": status,
        "approved": context["approved"],
        "include_shared": include_shared_flag,
        "applied_preferences": applied,
        "preference_versions": {entry["record_id"]: entry["version"] for entry in applied},
        "excluded": excluded,
        "candidates": _candidate_snapshot(cleaned),
        "rows": ordered,
        "ranking": ranking,
        "recommendation": ranking[0] if ranking else "",
        "data_origins": data_origins,
        "stop_locked": True,
        "cost_krw": 0,
        "network_calls": 0,
    }
    result["result_digest"] = _canonical_digest(result)
    # P3 B3-19: bind the issued digest to the caller-supplied include_shared
    # opt-in inside the store (outside the result body).
    store._register_issued_result(
        result["result_digest"],
        include_shared=include_shared_flag,
        project_id=project,
        task_id=result["task_id"],
        evaluated_at=result["evaluated_at"],
        mode=mode,
        status=status,
    )
    return result


def _row_adjustment_ok(
    row: Mapping[str, Any], applied_lookup: Mapping[str, Mapping[str, Any]]
) -> bool:
    matched_prefer = row["matched_prefer"]
    matched_avoid = row["matched_avoid"]
    if float(row["adjustment"]) != float(
        PREFER_WEIGHT * len(matched_prefer) + AVOID_WEIGHT * len(matched_avoid)
    ):
        return False
    if float(row["final_score"]) != round(float(row["base_score"]) + float(row["adjustment"]), 2):
        return False
    seen_matches: set[str] = set()
    for bucket, polarity in ((matched_prefer, "prefer"), (matched_avoid, "avoid")):
        for match in bucket:
            if not isinstance(match, Mapping):
                return False
            record_id = match.get("record_id")
            ref = applied_lookup.get(record_id) if isinstance(record_id, str) else None
            if (
                ref is None
                or ref.get("polarity") != polarity
                or ref.get("domain") != match.get("domain")
                or ref.get("option_id") != match.get("option_id")
            ):
                return False
            if record_id in seen_matches:
                return False
            seen_matches.add(record_id)
    return True


def validate_evaluation_result(
    store: PreferenceStore,
    result: Mapping[str, Any],
    *,
    at: str | None = None,
    include_shared: bool | None = None,
) -> dict[str, Any]:
    """Re-check an evaluation result against the current store state (fail-closed).

    ``include_shared`` (optional) is an external binding for the shared-preference
    opt-in: when supplied it must be a literal bool equal to the result's own flag.
    When omitted, a result claiming ``include_shared=True`` is accepted only if its
    digest was issued by this store with the opt-in (see ``evaluate_candidates``).
    """
    if not isinstance(result, Mapping) or result.get("schema") != EVAL_SCHEMA:
        return _early_invalid()
    project_id = result.get("project_id")
    try:
        if schema.validate_project_id(project_id) != project_id:
            return _early_invalid()
    except ValidationError:
        return _early_invalid()
    applied_raw = result.get("applied_preferences")
    if not isinstance(applied_raw, list):
        return _early_invalid()
    preference_versions = result.get("preference_versions")
    if not isinstance(preference_versions, Mapping):
        return _early_invalid()

    # With no explicit ``at`` the check uses the current time (never the result's
    # evaluated_at), so expired preferences fail closed at apply time.
    # P3 O5-03: an explicitly supplied empty/non-string ``at`` is a caller error,
    # not "omitted"; only ``None`` falls back to the store clock.
    at_invalid = at is not None and (not isinstance(at, str) or not at)
    when = store._at(None) if at is None else at
    reasons: list[str] = []
    blocked: list[str] = []

    def add_reason(code: str) -> None:
        if code not in reasons:
            reasons.append(code)

    if at_invalid:
        add_reason(CODE_RESULT_INVALID)

    # 1) Result integrity: digest + structural consistency (blocks stripped results).
    digest = result.get("result_digest")
    try:
        digest_ok = isinstance(digest, str) and digest == _canonical_digest(result)
    except (TypeError, ValueError):
        digest_ok = False
    if not digest_ok:
        add_reason(CODE_RESULT_INVALID)

    mode = result.get("mode")
    status = result.get("status")
    approved_flag = result.get("approved")
    include_shared_value = result.get("include_shared")
    if mode not in (MODE_BASELINE, MODE_WITH_PREFERENCES) or status not in _VALID_STATUSES:
        add_reason(CODE_RESULT_INVALID)
    if not isinstance(approved_flag, bool) or not isinstance(include_shared_value, bool):
        add_reason(CODE_RESULT_INVALID)
    # P3 B3-19: do not trust the result's self-reported include_shared opt-in.
    if include_shared is not None:
        if include_shared is not True and include_shared is not False:
            add_reason(CODE_RESULT_INVALID)
        elif include_shared_value is not include_shared:
            add_reason(CODE_RESULT_INVALID)
    elif include_shared_value is True:
        receipt = (
            store._issued_results.get(digest)
            if digest_ok and isinstance(digest, str)
            else None
        )
        if not isinstance(receipt, Mapping) or receipt.get("include_shared") is not True:
            add_reason(CODE_RESULT_INVALID)
    if (
        result.get("stop_locked") is not True
        or result.get("cost_krw") != 0
        or result.get("network_calls") != 0
    ):
        add_reason(CODE_RESULT_INVALID)
    task_id_value = result.get("task_id")
    try:
        if not isinstance(task_id_value, str) or schema.validate_task_id(task_id_value) != task_id_value:
            add_reason(CODE_RESULT_INVALID)
    except ValidationError:
        add_reason(CODE_RESULT_INVALID)
    evaluated_at = result.get("evaluated_at")
    evaluated_dt: datetime | None = None
    try:
        if not isinstance(evaluated_at, str) or not evaluated_at:
            raise ValidationError("EVALUATED_AT_INVALID")
        schema.validate_expires_at(evaluated_at)
        evaluated_dt = datetime.fromisoformat(evaluated_at)
    except (ValidationError, ValueError):
        evaluated_dt = None
        add_reason(CODE_RESULT_INVALID)
    origins = result.get("data_origins")
    if not isinstance(origins, list) or any(
        not isinstance(origin, str) or origin not in schema.DATA_ORIGINS
        for origin in origins
    ):
        add_reason(CODE_RESULT_INVALID)
    excluded = result.get("excluded")
    if not isinstance(excluded, list) or any(
        not isinstance(item, Mapping)
        or set(item.keys()) != {"record_id", "reason"}
        or not isinstance(item.get("record_id"), str)
        or not isinstance(item.get("reason"), str)
        for item in excluded
    ):
        add_reason(CODE_RESULT_INVALID)

    # 2) Re-check each applied preference against the live store.
    applied_entries: list[dict[str, Any]] = []
    applied_versions: dict[str, int] = {}
    seen_ids: set[str] = set()
    applied_origins: set[str] = set()
    evaluated_lower_bounds: list[datetime] = []
    for entry in applied_raw:
        if not isinstance(entry, Mapping):
            add_reason(CODE_RESULT_INVALID)
            continue
        record_id = entry.get("record_id")
        if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id):
            add_reason(CODE_RESULT_INVALID)
            continue
        version = entry.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            add_reason(CODE_RESULT_INVALID)
            continue
        try:
            schema.validate_domain(entry.get("domain"))
            schema.validate_option(entry.get("domain"), entry.get("option_id"))
            schema.validate_polarity(entry.get("polarity"))
        except ValidationError:
            add_reason(CODE_RESULT_INVALID)
            continue
        if record_id in seen_ids:
            add_reason(CODE_RESULT_INVALID)
            continue
        seen_ids.add(record_id)
        applied_versions[record_id] = version
        applied_entries.append(dict(entry))

        try:
            record = store.get(record_id, project_id=project_id)
        except NotFoundError:
            blocked.append(record_id)
            add_reason(CODE_DELETED)
            continue
        applied_origins.add(record["data_origin"])
        try:
            # P3 B3-18: evaluated_at cannot predate the applied record's
            # creation or last change (it did not exist in that shape yet).
            evaluated_lower_bounds.append(datetime.fromisoformat(record["created_at"]))
            evaluated_lower_bounds.append(datetime.fromisoformat(record["updated_at"]))
        except (TypeError, ValueError):
            pass
        if (
            record["domain"] != entry["domain"]
            or record["option_id"] != entry["option_id"]
            or record["polarity"] != entry["polarity"]
        ):
            add_reason(CODE_RESULT_INVALID)
        if record["withdrawn"] or not record["active"]:
            blocked.append(record_id)
            add_reason(CODE_WITHDRAWN)
            continue
        if record["version"] != version:
            blocked.append(record_id)
            add_reason(CODE_REVISED)
            continue
        if record["confirmation"] != schema.CONFIRMED:
            blocked.append(record_id)
            add_reason(CODE_UNCONFIRMED)
            continue
        if not at_invalid and store._is_expired(record, when):
            blocked.append(record_id)
            add_reason(CODE_EXPIRED)
            continue

    # 3) applied_preferences <-> preference_versions consistency.
    versions_valid = all(
        isinstance(key, str)
        and _RECORD_ID_RE.fullmatch(key)
        and isinstance(value, int)
        and not isinstance(value, bool)
        and value >= 1
        for key, value in preference_versions.items()
    )
    if (
        not versions_valid
        or set(preference_versions.keys()) != set(applied_versions)
        or any(preference_versions[key] != value for key, value in applied_versions.items())
        or len(applied_entries) != len(applied_raw)
    ):
        add_reason(CODE_RESULT_INVALID)

    # 4) mode / status / approval / applied consistency.
    if mode == MODE_BASELINE:
        if status != STATUS_BASELINE or applied_raw or preference_versions:
            add_reason(CODE_RESULT_INVALID)
    elif mode == MODE_WITH_PREFERENCES:
        if status == STATUS_BASELINE:
            add_reason(CODE_RESULT_INVALID)
        elif status == "APPLICABLE":
            if approved_flag is not True or not applied_raw:
                add_reason(CODE_RESULT_INVALID)
        elif status == "EMPTY":
            if approved_flag is not True or applied_raw:
                add_reason(CODE_RESULT_INVALID)
        elif status == "AWAITING_APPROVAL":
            if approved_flag is not False or applied_raw:
                add_reason(CODE_RESULT_INVALID)

    approval = store.project_approval(project_id)

    # 4b) Recompute the store's application context at evaluated_at once: it is
    # the reference for the applied list, the excluded list, data_origins and
    # the time bounds (never the result body alone).
    live_context: dict[str, Any] | None = None
    if (
        isinstance(include_shared_value, bool)
        and isinstance(task_id_value, str)
        and isinstance(evaluated_at, str)
        and evaluated_dt is not None
    ):
        try:
            live_context = store.active_for_application(
                project_id,
                task_id=task_id_value if task_id_value else None,
                at=evaluated_at,
                include_shared=include_shared_value,
            )
        except ValidationError:
            live_context = None

    # P3 B3-16: data_origins must equal the provenance set of applied records.
    if (
        isinstance(origins, list)
        and all(isinstance(origin, str) and origin in schema.DATA_ORIGINS for origin in origins)
        and origins != sorted(applied_origins)
    ):
        add_reason(CODE_RESULT_INVALID)

    # P3 B3-17: excluded must equal the records the store excludes at evaluated_at.
    if (
        isinstance(excluded, list)
        and all(
            isinstance(item, Mapping)
            and set(item.keys()) == {"record_id", "reason"}
            and isinstance(item.get("record_id"), str)
            and isinstance(item.get("reason"), str)
            for item in excluded
        )
    ):
        actual_excluded = [(item["record_id"], item["reason"]) for item in excluded]
        if mode == MODE_BASELINE:
            expected_excluded: list[tuple[str, str]] = []
        elif live_context is not None:
            expected_excluded = [
                (item["record_id"], item["reason"]) for item in live_context["excluded"]
            ]
        else:
            expected_excluded = []
            add_reason(CODE_RESULT_INVALID)
        if actual_excluded != expected_excluded:
            add_reason(CODE_RESULT_INVALID)

    # P3 B3-18 / C4-03: evaluated_at sanity bounds (past: applied records'
    # creation/last change, or for results without applied records the
    # project's earliest record creation / approval decision; future: small
    # clock-skew allowance past the verification time).
    # A later approval decision does not invalidate an old result: the existing
    # contract re-allows a revoked-then-approved result (probe ae66b38 C-08).
    if evaluated_dt is not None:
        if evaluated_dt < datetime.fromisoformat(MIN_EVALUATED_AT):
            add_reason(CODE_RESULT_INVALID)
        if any(evaluated_dt < bound for bound in evaluated_lower_bounds):
            add_reason(CODE_RESULT_INVALID)
        if not applied_entries:
            project_floor: list[datetime] = []
            for record in store.list_records(
                project_id,
                include_inactive=True,
                include_hypotheses=True,
                include_shared=True,
                include_synthetic=True,
            ):
                try:
                    project_floor.append(datetime.fromisoformat(record["created_at"]))
                except (TypeError, ValueError):
                    pass
            for decision in approval.get("history") or []:
                if not isinstance(decision, Mapping):
                    continue
                decided_at = decision.get("decided_at")
                if isinstance(decided_at, str) and decided_at:
                    try:
                        project_floor.append(datetime.fromisoformat(decided_at))
                    except (TypeError, ValueError):
                        pass
            if project_floor and evaluated_dt < min(project_floor):
                add_reason(CODE_RESULT_INVALID)
        try:
            parsed_when = datetime.fromisoformat(when)
        except (TypeError, ValueError):
            parsed_when = None
        if parsed_when is None or parsed_when.tzinfo is None or evaluated_dt.tzinfo is None:
            # P3 C4-04: a naive/malformed verification time (or evaluated_at)
            # must fail closed as RESULT_INVALID, not raise TypeError when
            # offset-naive and offset-aware datetimes are compared.
            add_reason(CODE_RESULT_INVALID)
        elif evaluated_dt > parsed_when + timedelta(
            seconds=MAX_EVAL_FUTURE_SKEW_SECONDS
        ):
            add_reason(CODE_RESULT_INVALID)

    # 4c) APPLICABLE results must list exactly the preferences the live store
    # would apply at evaluated_at (blocks silently dropping an applied entry).
    if mode == MODE_WITH_PREFERENCES and status == "APPLICABLE":
        if live_context is None or live_context["status"] != "APPLICABLE":
            add_reason(CODE_RESULT_INVALID)
        else:
            expected_entries = [
                (
                    item["record_id"],
                    item["version"],
                    item["domain"],
                    item["option_id"],
                    item["polarity"],
                )
                for item in live_context["items"]
            ]
            actual_entries = [
                (
                    entry.get("record_id"),
                    entry.get("version"),
                    entry.get("domain"),
                    entry.get("option_id"),
                    entry.get("polarity"),
                )
                for entry in applied_entries
            ]
            if expected_entries != actual_entries:
                add_reason(CODE_RESULT_INVALID)

    # 5) Rows / ranking / recommendation must match the applied preferences.
    rows = result.get("rows")
    ranking = result.get("ranking")
    recommendation = result.get("recommendation")
    if not isinstance(rows, list) or not rows or not isinstance(ranking, list):
        add_reason(CODE_RESULT_INVALID)
    else:
        applied_lookup = {entry["record_id"]: entry for entry in applied_entries}
        row_lookup: dict[str, Mapping[str, Any]] = {}
        rows_ok = True
        for row in rows:
            if not isinstance(row, Mapping):
                rows_ok = False
                continue
            candidate_id = row.get("candidate_id")
            if not isinstance(candidate_id, str) or not _CANDIDATE_ID_RE.fullmatch(candidate_id):
                rows_ok = False
                continue
            if candidate_id in row_lookup:
                rows_ok = False
                continue
            base_score = row.get("base_score")
            adjustment = row.get("adjustment")
            final_score = row.get("final_score")
            rank = row.get("rank")
            if (
                isinstance(base_score, bool)
                or not isinstance(base_score, (int, float))
                or not 0 <= float(base_score) <= 100
                or isinstance(adjustment, bool)
                or not isinstance(adjustment, (int, float))
                or isinstance(final_score, bool)
                or not isinstance(final_score, (int, float))
                or not isinstance(rank, int)
                or isinstance(rank, bool)
                or not isinstance(row.get("matched_prefer"), list)
                or not isinstance(row.get("matched_avoid"), list)
            ):
                rows_ok = False
                continue
            row_lookup[candidate_id] = row
            if not _row_adjustment_ok(row, applied_lookup):
                rows_ok = False
        if not rows_ok or len(row_lookup) != len(rows):
            add_reason(CODE_RESULT_INVALID)
        else:
            ordered_ids = sorted(
                row_lookup, key=lambda cid: (-float(row_lookup[cid]["final_score"]), cid)
            )
            if ranking != ordered_ids or [row.get("candidate_id") for row in rows] != ranking:
                add_reason(CODE_RESULT_INVALID)
            if [row.get("rank") for row in rows] != list(range(1, len(rows) + 1)):
                add_reason(CODE_RESULT_INVALID)
            expected_recommendation = ranking[0] if ranking else ""
            if recommendation != expected_recommendation:
                add_reason(CODE_RESULT_INVALID)

    # 5b) Candidate snapshot + full deterministic re-scoring (blocks inflated,
    # duplicated, dropped or base_score-tampered rows even with a fresh digest).
    candidates_raw = result.get("candidates")
    snapshot_candidates: list[dict[str, Any]] | None = None
    if not isinstance(candidates_raw, list) or not candidates_raw:
        add_reason(CODE_RESULT_INVALID)
    else:
        try:
            snapshot_candidates = validate_candidates(candidates_raw)
        except (ValidationError, TypeError, ValueError):
            snapshot_candidates = None
            add_reason(CODE_RESULT_INVALID)
    if snapshot_candidates is not None and isinstance(rows, list) and rows:
        expected_rows = _build_rows(snapshot_candidates, applied_entries)
        if not _rows_equal(expected_rows, rows):
            add_reason(CODE_RESULT_INVALID)

    if applied_entries and not approval["approved"]:
        add_reason(CODE_APPROVAL_REVOKED)
    return {
        "schema": CHECK_SCHEMA,
        "valid": not reasons,
        "reasons": reasons,
        "blocked_record_ids": sorted(set(blocked)),
        "checked": len(applied_raw),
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
    include_shared: bool | None = None,
) -> dict[str, Any]:
    """Apply a previously computed evaluation, or block it fail-closed."""
    check = validate_evaluation_result(store, result, at=at, include_shared=include_shared)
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
