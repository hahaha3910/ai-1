"""Budget counter schema, high-water witness and rollback rules (shared).

``PKL1-RP-P0-04`` (피클 3 `REPORT PKL3-RP-006`) found that the *same* validation
had been implemented once, inside ``lab/orchestrator.BudgetGuard``, and that
every other path which could put a counter file back on disk — the
whole-snapshot restore of ``worker/backup.py`` and ``scripts/backup_state.py`` —
had no way to reuse it.  That is how N1 happened: ``recover()`` rolled the whole
state directory back, including ``orchestrator_budget.json``, with no witness or
schema check.

This module is that single source of truth, with no side effects and no imports
from ``worker`` (so ``worker/backup.py`` can use it without a cycle):

* ``check_budget_state`` / ``validate_budget_state`` — the counter schema,
* ``parse_budget_date`` / ``as_budget_counter`` — the strict field rules,
* ``high_water_name`` / ``read_high_water`` — the monotonic witness next to the
  counter (``<counter>.hw.json``),
* ``restore_candidate_reason`` — the one rule set a counter file must pass
  before it may replace the live one, whichever code path does the restoring.

``PKL1-RP-OPS-001`` (GPT-LAB-1218-21-06): the witness now records every usage
counter (``total_calls``, ``blocked_calls``, ``paid_api_blocked`` and the
per-agent breakdown), not just ``total_calls``; and ``witness_regressions``
names every counter a candidate would roll backwards on the same day.  A
whole-snapshot restore refuses such a candidate (``require_no_decrease=True``)
instead of writing a lower usage count onto disk.

Nothing here reads the network, spawns a process or writes a file.
"""
from __future__ import annotations

import json
import re
from datetime import date as _Date
from pathlib import Path
from typing import Any

# PKL1-RP-P0-02 (GPT-TEST-1217-15): the counter file is only accepted when its
# schema is complete.  A bare ``{}`` or a dict with a missing / wrong-typed field
# used to be merged onto a blank state, which silently handed out a fresh daily
# cap.  Numbers are never coerced or reset to 0 — that is damage, not a fresh day.
BUDGET_STATE_REQUIRED_KEYS = (
    "date",
    "total_calls",
    "calls_by_agent",
    "blocked_calls",
    "paid_api_blocked",
    "cost_krw",
)
BUDGET_COUNTER_FIELDS = ("total_calls", "blocked_calls", "paid_api_blocked")
BUDGET_HIGH_WATER_SUFFIX = ".hw.json"
BUDGET_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Usage counters that the monotonic witness tracks (PKL1-RP-OPS-001).
WITNESS_SCALAR_FIELDS = ("total_calls", "blocked_calls", "paid_api_blocked")
WITNESS_SCHEMA = 2


class BudgetStateError(RuntimeError):
    """The budget counter payload does not satisfy the ledger schema."""


def parse_budget_date(value: Any) -> str | None:
    """Return ``value`` when it is a real calendar day in ``YYYY-MM-DD`` form.

    ``PKL3-RP-002`` K3: the regex alone accepted ``2026-13-45`` (no such day) and
    ``2026-12-20`` (a future day whose rollover handed the cap back).  The regex
    keeps the shape, ``date.fromisoformat`` proves the day exists, and the
    isoformat round-trip rejects forms such as ``20261220`` that Python also
    parses.
    """
    if not isinstance(value, str) or not BUDGET_DATE_RE.match(value):
        return None
    try:
        parsed = _Date.fromisoformat(value)
    except ValueError:
        return None
    if parsed.isoformat() != value:
        return None
    return value


def as_budget_counter(value: Any, field: str) -> int:
    """Return a non-negative int counter, or raise ``BudgetStateError``.

    Deliberately strict (PKL1-RP-P0-02): ``True`` / ``"5"`` / ``None`` / ``5.5``
    are schema damage, not something to coerce to 0.  A reset to 0 would lift the
    daily cap, which is exactly the hole this closes.
    """
    if isinstance(value, bool):
        raise BudgetStateError(field + " must be an integer, got bool")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    else:
        raise BudgetStateError(field + " must be an integer, got " + type(value).__name__)
    if number < 0:
        raise BudgetStateError(field + " must be >= 0, got " + str(number))
    return number


def check_budget_state(payload: Any, *, today: str | None = None) -> None:
    """Raise ``BudgetStateError`` unless ``payload`` is a complete counter state.

    ``today`` (an ISO day string) adds the K3 future-date rule: a counter dated
    after today is damage, because ``_roll`` would replace it with a blank
    counter and hand the whole daily cap back.
    """
    if not isinstance(payload, dict):
        raise BudgetStateError("state is not a JSON object: " + type(payload).__name__)
    if not payload:
        raise BudgetStateError("state is an empty object (required keys missing)")
    missing = [key for key in BUDGET_STATE_REQUIRED_KEYS if key not in payload]
    if missing:
        raise BudgetStateError("missing required keys: " + ", ".join(missing))
    date = parse_budget_date(payload.get("date"))
    if date is None:
        raise BudgetStateError("date must be a real calendar day as a YYYY-MM-DD string")
    if today is not None and date > today:
        raise BudgetStateError("date " + date + " is in the future (today is " + today + ")")
    for field in BUDGET_COUNTER_FIELDS:
        as_budget_counter(payload[field], field)
    agents = payload.get("calls_by_agent")
    if not isinstance(agents, dict):
        raise BudgetStateError("calls_by_agent must be a JSON object")
    for key, value in agents.items():
        if not isinstance(key, str):
            raise BudgetStateError("calls_by_agent key must be a string")
        as_budget_counter(value, "calls_by_agent[" + str(key) + "]")
    cost = payload.get("cost_krw")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or float(cost) != 0.0:
        raise BudgetStateError("cost_krw must be 0 (0원 원칙)")


def validate_budget_state(payload: Any, *, today: str | None = None) -> str | None:
    """``restore_file()`` validator form: return a reason when the state is invalid."""
    try:
        check_budget_state(payload, today=today)
    except BudgetStateError as exc:
        return str(exc)
    return None


def high_water_name(path: str | Path) -> str:
    """Witness file name next to the counter (``orchestrator_budget.hw.json``)."""
    name = Path(path).name
    stem = name[:-5] if name.endswith(".json") else name
    return stem + BUDGET_HIGH_WATER_SUFFIX


def read_high_water(path: str | Path, *, today: str | None = None) -> tuple[str, dict[str, Any] | None, str | None]:
    """Return ``(status, payload, reason)`` with status ``ok|missing|corrupt``."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return "missing", None, None
    except (OSError, UnicodeDecodeError) as exc:
        return "corrupt", None, type(exc).__name__ + ": " + str(exc)[:120]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return "corrupt", None, "JSONDecodeError: " + str(exc)[:120]
    if not isinstance(data, dict):
        return "corrupt", None, "high-water state is not a JSON object"
    date = parse_budget_date(data.get("date"))
    if date is None:
        return "corrupt", None, "high-water date must be a real calendar day as a YYYY-MM-DD string"
    if today is not None and date > today:
        return "corrupt", None, "high-water date " + date + " is in the future (today is " + today + ")"
    try:
        total = as_budget_counter(data.get("total_calls"), "high_water.total_calls")
        witness_payload: dict[str, Any] = {"date": date, "total_calls": total}
        # PKL1-RP-OPS-001: schema-1 witnesses only had total_calls.  The other
        # counters default to 0 / {} so an old witness file stays readable.
        for field in ("blocked_calls", "paid_api_blocked"):
            witness_payload[field] = as_budget_counter(data.get(field, 0), "high_water." + field)
        agents = data.get("calls_by_agent", {})
        if not isinstance(agents, dict):
            raise BudgetStateError("high_water.calls_by_agent must be a JSON object")
        parsed_agents: dict[str, int] = {}
        for key, value in agents.items():
            if not isinstance(key, str):
                raise BudgetStateError("high_water.calls_by_agent key must be a string")
            parsed_agents[key] = as_budget_counter(value, "high_water.calls_by_agent[" + key + "]")
        witness_payload["calls_by_agent"] = parsed_agents
    except BudgetStateError as exc:
        return "corrupt", None, str(exc)
    return "ok", witness_payload, None


def witness_regressions(payload: dict[str, Any], witness: dict[str, Any]) -> list[dict[str, Any]]:
    """List every counter where ``payload`` is below the witness (same day).

    ``payload`` must already be schema-valid.  A different day is not a
    regression (the witness only speaks for its own day); the returned list is
    empty then.
    """
    if str(payload.get("date")) != str(witness.get("date")):
        return []
    regressions: list[dict[str, Any]] = []
    for field in WITNESS_SCALAR_FIELDS:
        candidate = int(payload.get(field) or 0)
        recorded = int(witness.get(field) or 0)
        if candidate < recorded:
            regressions.append({"field": field, "candidate": candidate, "recorded": recorded})
    candidate_agents = payload.get("calls_by_agent") if isinstance(payload.get("calls_by_agent"), dict) else {}
    witness_agents = witness.get("calls_by_agent") if isinstance(witness.get("calls_by_agent"), dict) else {}
    for agent in sorted(witness_agents):
        recorded = int(witness_agents.get(agent) or 0)
        candidate = int(candidate_agents.get(agent) or 0)
        if candidate < recorded:
            regressions.append(
                {"field": "calls_by_agent[" + str(agent) + "]", "candidate": candidate, "recorded": recorded}
            )
    return regressions


def restore_candidate_reason(
    payload: Any,
    *,
    today: str | None = None,
    witness_status: str = "missing",
    witness: dict[str, Any] | None = None,
    witness_reason: str = "",
    require_no_decrease: bool = True,
) -> str | None:
    """Return why ``payload`` may not replace the live counter, or ``None``.

    One rule set for every restoring path (``BudgetGuard``'s single-file restore
    and the whole-snapshot restore in ``worker/backup.py``):

    1. the payload must satisfy the counter schema (and not be future-dated);
    2. a *missing* witness makes the rollback unprovable, so the candidate is
       refused (``PKL3-RP-002`` K2) — a previous day's snapshot restored without a
       witness would hand the whole cap back at the midnight rollover;
    3. a *corrupt* witness is refused for the same reason;
    4. a candidate dated before the recorded counter day would reset today's cap;
    5. (``PKL1-RP-OPS-001``, ``require_no_decrease``) a candidate dated the same
       day whose usage counters are below the witness would lower recorded usage.
    """
    reason = validate_budget_state(payload, today=today)
    if reason is not None:
        return reason
    if witness_status == "missing":
        return (
            "high-water witness is missing, cannot prove the candidate does not reset "
            "today's cap (fail-closed)"
        )
    if witness_status != "ok" or witness is None:
        return (
            "high-water witness unreadable, cannot prove the counter does not roll back: "
            + str(witness_reason or "")
        )
    if str(payload["date"]) < str(witness["date"]):
        return (
            "backup day "
            + str(payload["date"])
            + " is older than the recorded counter day "
            + str(witness["date"])
            + " (would reset today's cap)"
        )
    if require_no_decrease:
        regressions = witness_regressions(payload, witness)
        if regressions:
            first = regressions[0]
            return (
                "candidate would decrease recorded usage: "
                + str(first["field"])
                + " "
                + str(first["candidate"])
                + " < recorded "
                + str(first["recorded"])
                + (" (+%d more)" % (len(regressions) - 1) if len(regressions) > 1 else "")
            )
    return None
