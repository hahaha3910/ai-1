"""Explicit-only preference store with version history, withdrawal and isolation.

Design rules (QUALITY-04, TASK 198):

* Only what the user explicitly selected is stored.  Unconfirmed selections are
  kept as ``HYPOTHESIS`` and never applied to evaluation.
* Every edit/confirmation/withdrawal appends an immutable history entry and
  increments ``version``; withdrawing blocks application immediately.
* Records are isolated by ``project_id`` (required) and optional ``task_id``.
  Cross-project reads raise ``NotFoundError`` — no preference bleeds between
  projects by default.
* Applying preferences to a project requires explicit project-level approval
  (``approve_project``); the default is ``AWAITING_APPROVAL``.
* No network, no file/process access, 0 KRW, ``STOP=TRUE``.  State can be
  serialized to/from a JSON string via ``to_json``/``from_json``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime
from typing import Any, Callable, Mapping

from lab.errors import ConflictError, NotFoundError, ValidationError

from . import schema
from .schema import (
    CONFIRMED,
    DATA_ORIGINS,
    HYPOTHESIS,
    ORIGIN_SYNTHETIC,
    ORIGIN_USER,
    RECORD_SCHEMA,
    SCHEMA_VERSION,
)

APPLICATION_SCHEMA = "quality-04-application-context/1"

STATUS_APPLICABLE = "APPLICABLE"
STATUS_AWAITING_APPROVAL = "AWAITING_APPROVAL"
STATUS_EMPTY = "EMPTY"

EXCLUDE_WITHDRAWN = "WITHDRAWN"
EXCLUDE_HYPOTHESIS = "HYPOTHESIS_NOT_CONFIRMED"
EXCLUDE_EXPIRED = "EXPIRED"
EXCLUDE_TASK_SCOPE = "TASK_SCOPE_MISMATCH"
EXCLUDE_SHARED = "SHARED_OPT_IN_REQUIRED"
EXCLUDE_AWAITING_APPROVAL = "AWAITING_PROJECT_APPROVAL"

_RECORD_ID_RE = re.compile(r"^pref-[0-9a-f]{12}$")
_REVISABLE_FIELDS = frozenset(
    {"option_id", "polarity", "reason_code", "reason_text", "expires_at", "task_id"}
)


class PreferenceStateError(ConflictError):
    """Raised for invalid state transitions (revising a withdrawn record, etc.)."""


def _parse_iso(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{field.upper()}_INVALID: ISO-8601 timestamp required")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"{field.upper()}_INVALID: not ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"{field.upper()}_INVALID: timezone offset required")
    return parsed


def _now(clock: Callable[[], str] | None) -> str:
    if clock is not None:
        value = clock()
        _parse_iso(value, "at")
        return value
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _snapshot(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "domain": record["domain"],
        "option_id": record["option_id"],
        "polarity": record["polarity"],
        "reason_code": record["reason_code"],
        "reason_text": record["reason_text"],
        "task_id": record["task_id"],
        "confirmation": record["confirmation"],
        "expires_at": record["expires_at"],
        "active": record["active"],
        "withdrawn": record["withdrawn"],
        "withdrawn_at": record["withdrawn_at"],
        "shared": record["shared"],
    }


class PreferenceStore:
    """In-memory (JSON-serializable) explicit preference store."""

    def __init__(self, *, clock: Callable[[], str] | None = None) -> None:
        self._records: dict[str, dict[str, Any]] = {}
        self._tombstones: dict[str, dict[str, Any]] = {}
        self._project_approvals: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._clock = clock

    # -- helpers ---------------------------------------------------------
    def _at(self, at: str | None) -> str:
        value = at if at else _now(self._clock)
        _parse_iso(value, "at")
        return value

    def _require(self, record_id: Any, project_id: Any) -> dict[str, Any]:
        project = schema.validate_project_id(project_id)
        if not isinstance(record_id, str) or not _RECORD_ID_RE.match(record_id):
            raise NotFoundError("PREFERENCE_NOT_FOUND")
        record = self._records.get(record_id)
        # Cross-project access is indistinguishable from a missing record.
        if record is None or record["project_id"] != project:
            raise NotFoundError("PREFERENCE_NOT_FOUND")
        return record

    def _check_conflict(
        self,
        *,
        project_id: str,
        task_id: str,
        domain: str,
        option_id: str,
        polarity: str,
        exclude_id: str | None = None,
    ) -> None:
        for record in self._records.values():
            if exclude_id is not None and record["record_id"] == exclude_id:
                continue
            if not record["active"] or record["withdrawn"]:
                continue
            if record["project_id"] != project_id or record["task_id"] != task_id:
                continue
            if record["domain"] != domain or record["option_id"] != option_id:
                continue
            if record["polarity"] == polarity:
                raise ConflictError("DUPLICATE_PREFERENCE: active selection already exists")
            raise ConflictError(
                "CONFLICTING_POLARITY: opposite selection exists; use revise()"
            )

    def _new_record_id(self, seed: str) -> str:
        while True:
            self._seq += 1
            digest = hashlib.sha256(f"{seed}|{self._seq}".encode("utf-8")).hexdigest()
            candidate = "pref-" + digest[:12]
            if candidate not in self._records and candidate not in self._tombstones:
                return candidate

    @staticmethod
    def _is_expired(record: Mapping[str, Any], at: str) -> bool:
        expires_at = record.get("expires_at") or ""
        if not expires_at:
            return False
        try:
            return _parse_iso(expires_at, "expires_at") <= _parse_iso(at, "at")
        except ValidationError:
            # A malformed expiry must never keep a preference alive (fail-closed).
            return True

    # -- project approval ------------------------------------------------
    def approve_project(
        self,
        project_id: str,
        *,
        approved: bool = True,
        at: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        project = schema.validate_project_id(project_id)
        when = self._at(at)
        clean_note = schema.validate_reason_text(note)
        record = {
            "project_id": project,
            "approved": bool(approved),
            "approved_at": when if approved else "",
            "decided_at": when,
            "note": clean_note,
        }
        self._project_approvals[project] = record
        return copy.deepcopy(record)

    def revoke_project_approval(
        self, project_id: str, *, at: str | None = None, note: str = ""
    ) -> dict[str, Any]:
        return self.approve_project(project_id, approved=False, at=at, note=note)

    def project_approval(self, project_id: str) -> dict[str, Any]:
        project = schema.validate_project_id(project_id)
        record = self._project_approvals.get(project)
        if record is None:
            return {
                "project_id": project,
                "approved": False,
                "approved_at": "",
                "decided_at": "",
                "note": "",
            }
        return copy.deepcopy(record)

    # -- create / confirm / revise / withdraw / delete -------------------
    def record_selection(
        self,
        *,
        project_id: str,
        domain: str,
        option_id: str,
        polarity: str,
        reason_code: str = "clarity",
        reason_text: str = "",
        task_id: str = "",
        user_confirmed: bool = True,
        at: str | None = None,
        expires_at: str = "",
        data_origin: str = ORIGIN_USER,
        shared: bool = False,
        record_id: str | None = None,
    ) -> dict[str, Any]:
        """Record one explicit selection (choice-based input from the form)."""
        project = schema.validate_project_id(project_id)
        task = schema.validate_task_id(task_id)
        dom = schema.validate_domain(domain)
        option = schema.validate_option(dom, option_id)
        pol = schema.validate_polarity(polarity)
        reason = schema.validate_reason_code(reason_code)
        text = schema.validate_reason_text(reason_text)
        expiry = schema.validate_expires_at(expires_at)
        if data_origin not in DATA_ORIGINS:
            raise ValidationError(f"DATA_ORIGIN_INVALID: {data_origin!r}")
        if not isinstance(user_confirmed, bool):
            raise ValidationError("USER_CONFIRMED_INVALID: boolean required")
        if not isinstance(shared, bool):
            raise ValidationError("SHARED_INVALID: boolean required")
        when = self._at(at)
        if len(self._records) >= schema.MAX_RECORDS_PER_STORE:
            raise ConflictError("STORE_FULL: record cap reached")

        self._check_conflict(
            project_id=project,
            task_id=task,
            domain=dom,
            option_id=option,
            polarity=pol,
        )
        if record_id is None:
            new_id = self._new_record_id(
                f"{project}|{task}|{dom}|{option}|{pol}|{when}"
            )
        else:
            if not isinstance(record_id, str) or not _RECORD_ID_RE.match(record_id):
                raise ValidationError("RECORD_ID_INVALID: expected pref-<12 hex>")
            if record_id in self._records or record_id in self._tombstones:
                raise ConflictError("RECORD_ID_DUPLICATE")
            new_id = record_id

        confirmation = CONFIRMED if user_confirmed else HYPOTHESIS
        record: dict[str, Any] = {
            "schema": RECORD_SCHEMA,
            "record_id": new_id,
            "project_id": project,
            "task_id": task,
            "domain": dom,
            "option_id": option,
            "polarity": pol,
            "reason_code": reason,
            "reason_text": text,
            "confirmation": confirmation,
            "confirmed_at": when if user_confirmed else "",
            "data_origin": data_origin,
            "synthetic": data_origin == ORIGIN_SYNTHETIC,
            "user_confirmed": user_confirmed,
            "created_at": when,
            "updated_at": when,
            "version": 1,
            "active": True,
            "withdrawn": False,
            "withdrawn_at": "",
            "expires_at": expiry,
            "shared": shared,
            "history": [],
        }
        record["history"].append(
            {"version": 1, "action": "create", "at": when, "snapshot": _snapshot(record)}
        )
        self._records[new_id] = record
        return copy.deepcopy(record)

    def confirm_hypothesis(
        self,
        record_id: str,
        *,
        project_id: str,
        user_confirmed: bool = True,
        at: str | None = None,
    ) -> dict[str, Any]:
        """Promote a HYPOTHESIS to CONFIRMED only after an explicit user confirmation."""
        if user_confirmed is not True:
            raise ValidationError("USER_CONFIRMATION_REQUIRED: explicit confirmation needed")
        record = self._require(record_id, project_id)
        if record["withdrawn"] or not record["active"]:
            raise PreferenceStateError("PREFERENCE_WITHDRAWN: cannot confirm")
        if record["confirmation"] == CONFIRMED:
            raise PreferenceStateError("ALREADY_CONFIRMED")
        when = self._at(at)
        self._check_conflict(
            project_id=record["project_id"],
            task_id=record["task_id"],
            domain=record["domain"],
            option_id=record["option_id"],
            polarity=record["polarity"],
            exclude_id=record_id,
        )
        record["confirmation"] = CONFIRMED
        record["user_confirmed"] = True
        record["confirmed_at"] = when
        record["updated_at"] = when
        record["version"] += 1
        record["history"].append(
            {"version": record["version"], "action": "confirm", "at": when,
             "snapshot": _snapshot(record)}
        )
        return copy.deepcopy(record)

    def revise(
        self,
        record_id: str,
        *,
        project_id: str,
        changes: Mapping[str, Any],
        at: str | None = None,
        user_confirmed: bool = True,
    ) -> dict[str, Any]:
        """Revise a record; appends version+1 history and keeps earlier snapshots."""
        record = self._require(record_id, project_id)
        if record["withdrawn"] or not record["active"]:
            raise PreferenceStateError("PREFERENCE_WITHDRAWN: cannot revise")
        if not isinstance(changes, Mapping) or not changes:
            raise ValidationError("NO_CHANGES: changes must be a non-empty mapping")
        unknown = sorted(set(changes) - _REVISABLE_FIELDS)
        if unknown:
            raise ValidationError("FIELD_NOT_REVISABLE: " + ",".join(unknown))
        if not isinstance(user_confirmed, bool):
            raise ValidationError("USER_CONFIRMED_INVALID: boolean required")
        when = self._at(at)

        new_values = {
            "option_id": record["option_id"],
            "polarity": record["polarity"],
            "reason_code": record["reason_code"],
            "reason_text": record["reason_text"],
            "expires_at": record["expires_at"],
            "task_id": record["task_id"],
        }
        for key, value in changes.items():
            new_values[key] = value
        new_option = schema.validate_option(record["domain"], new_values["option_id"])
        new_polarity = schema.validate_polarity(new_values["polarity"])
        new_reason = schema.validate_reason_code(new_values["reason_code"])
        new_text = schema.validate_reason_text(new_values["reason_text"])
        new_expiry = schema.validate_expires_at(new_values["expires_at"])
        new_task = schema.validate_task_id(new_values["task_id"])

        self._check_conflict(
            project_id=record["project_id"],
            task_id=new_task,
            domain=record["domain"],
            option_id=new_option,
            polarity=new_polarity,
            exclude_id=record_id,
        )

        changed_keys = [
            key
            for key, value in {
                "option_id": new_option,
                "polarity": new_polarity,
                "reason_code": new_reason,
                "reason_text": new_text,
                "expires_at": new_expiry,
                "task_id": new_task,
            }.items()
            if record[key] != value
        ]
        if not changed_keys:
            raise ValidationError("NO_CHANGES: values are identical to the current version")

        record["option_id"] = new_option
        record["polarity"] = new_polarity
        record["reason_code"] = new_reason
        record["reason_text"] = new_text
        record["expires_at"] = new_expiry
        record["task_id"] = new_task
        record["confirmation"] = CONFIRMED if user_confirmed else HYPOTHESIS
        record["user_confirmed"] = user_confirmed
        record["confirmed_at"] = when if user_confirmed else ""
        record["updated_at"] = when
        record["version"] += 1
        record["history"].append(
            {
                "version": record["version"],
                "action": "revise",
                "at": when,
                "changed_fields": sorted(changed_keys),
                "snapshot": _snapshot(record),
            }
        )
        return copy.deepcopy(record)

    def withdraw(
        self,
        record_id: str,
        *,
        project_id: str,
        at: str | None = None,
        reason_code: str = "",
    ) -> dict[str, Any]:
        """Withdraw a preference immediately (blocks every later application)."""
        record = self._require(record_id, project_id)
        if record["withdrawn"] or not record["active"]:
            raise PreferenceStateError("ALREADY_WITHDRAWN")
        if reason_code:
            schema.validate_reason_code(reason_code)
        when = self._at(at)
        record["active"] = False
        record["withdrawn"] = True
        record["withdrawn_at"] = when
        record["updated_at"] = when
        record["version"] += 1
        entry: dict[str, Any] = {
            "version": record["version"],
            "action": "withdraw",
            "at": when,
            "snapshot": _snapshot(record),
        }
        if reason_code:
            entry["reason_code"] = reason_code
        record["history"].append(entry)
        return copy.deepcopy(record)

    def delete(
        self, record_id: str, *, project_id: str, at: str | None = None
    ) -> dict[str, Any]:
        """Delete a record; only a content-free tombstone remains."""
        record = self._require(record_id, project_id)
        when = self._at(at)
        tombstone = {
            "record_id": record_id,
            "project_id": record["project_id"],
            "deleted_at": when,
            "last_version": record["version"],
            "history_entries": len(record["history"]),
        }
        del self._records[record_id]
        self._tombstones[record_id] = tombstone
        return copy.deepcopy(tombstone)

    # -- reads / isolation ----------------------------------------------
    def get(self, record_id: str, *, project_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._require(record_id, project_id))

    def history(self, record_id: str, *, project_id: str) -> list[dict[str, Any]]:
        record = self._require(record_id, project_id)
        return copy.deepcopy(record["history"])

    def tombstones(self, project_id: str) -> list[dict[str, Any]]:
        project = schema.validate_project_id(project_id)
        return [
            copy.deepcopy(item)
            for item in self._tombstones.values()
            if item["project_id"] == project
        ]

    def list_records(
        self,
        project_id: str,
        *,
        task_id: str | None = None,
        include_inactive: bool = True,
        include_hypotheses: bool = True,
        include_shared: bool = True,
        include_synthetic: bool = True,
    ) -> list[dict[str, Any]]:
        """Administrative listing scoped to one project (never crosses projects)."""
        project = schema.validate_project_id(project_id)
        task = schema.validate_task_id(task_id) if task_id is not None else None
        items = []
        for record in self._records.values():
            if record["project_id"] != project:
                continue
            if task is not None and record["task_id"] not in ("", task):
                continue
            if not include_inactive and (not record["active"] or record["withdrawn"]):
                continue
            if not include_hypotheses and record["confirmation"] != CONFIRMED:
                continue
            if not include_shared and record["shared"]:
                continue
            if not include_synthetic and record["synthetic"]:
                continue
            items.append(copy.deepcopy(record))
        items.sort(key=lambda item: (item["created_at"], item["record_id"]))
        return items

    def active_for_application(
        self,
        project_id: str,
        *,
        task_id: str | None = None,
        at: str | None = None,
        include_shared: bool = False,
    ) -> dict[str, Any]:
        """Resolve which preferences may be applied at ``at`` (fail-closed).

        Rules: project approval required; only CONFIRMED records; project-level
        records plus records of the requested ``task_id``; withdrawn, expired,
        hypothesis, other-task and unshared records are excluded with a reason.
        """
        project = schema.validate_project_id(project_id)
        task = schema.validate_task_id(task_id) if task_id else ""
        when = self._at(at)
        approval = self.project_approval(project)
        eligible: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        for record in sorted(
            self._records.values(), key=lambda item: (item["created_at"], item["record_id"])
        ):
            if record["project_id"] != project:
                continue
            if record["withdrawn"] or not record["active"]:
                excluded.append({"record_id": record["record_id"], "reason": EXCLUDE_WITHDRAWN})
                continue
            if record["confirmation"] != CONFIRMED:
                excluded.append(
                    {"record_id": record["record_id"], "reason": EXCLUDE_HYPOTHESIS}
                )
                continue
            if record["task_id"] != "" and record["task_id"] != task:
                excluded.append(
                    {"record_id": record["record_id"], "reason": EXCLUDE_TASK_SCOPE}
                )
                continue
            if record["shared"] and not include_shared:
                excluded.append({"record_id": record["record_id"], "reason": EXCLUDE_SHARED})
                continue
            if self._is_expired(record, when):
                excluded.append({"record_id": record["record_id"], "reason": EXCLUDE_EXPIRED})
                continue
            eligible.append(record)

        if not approval["approved"]:
            for record in eligible:
                excluded.append(
                    {"record_id": record["record_id"], "reason": EXCLUDE_AWAITING_APPROVAL}
                )
            items: list[dict[str, Any]] = []
            status = STATUS_AWAITING_APPROVAL
        elif not eligible:
            items = []
            status = STATUS_EMPTY
        else:
            items = [copy.deepcopy(record) for record in eligible]
            status = STATUS_APPLICABLE

        return {
            "schema": APPLICATION_SCHEMA,
            "project_id": project,
            "task_id": task,
            "evaluated_at": when,
            "approved": approval["approved"],
            "status": status,
            "items": items,
            "excluded": excluded,
            "stop_locked": True,
            "cost_krw": 0,
            "network_calls": 0,
        }

    # -- serialization ---------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "records": copy.deepcopy(list(self._records.values())),
            "tombstones": copy.deepcopy(self._tombstones),
            "project_approvals": copy.deepcopy(self._project_approvals),
            "sequence": self._seq,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)

    @classmethod
    def from_json(
        cls, payload: str, *, clock: Callable[[], str] | None = None
    ) -> "PreferenceStore":
        try:
            data = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise ValidationError("STORE_PAYLOAD_INVALID: not valid JSON") from exc
        if not isinstance(data, dict) or data.get("schema") != SCHEMA_VERSION:
            raise ValidationError("STORE_PAYLOAD_INVALID: schema mismatch")
        store = cls(clock=clock)
        records = data.get("records")
        tombstones = data.get("tombstones")
        approvals = data.get("project_approvals")
        sequence = data.get("sequence")
        if (
            not isinstance(records, list)
            or not isinstance(tombstones, dict)
            or not isinstance(approvals, dict)
            or not isinstance(sequence, int)
            or sequence < 0
        ):
            raise ValidationError("STORE_PAYLOAD_INVALID: malformed sections")
        for record in records:
            if not isinstance(record, dict) or record.get("schema") != RECORD_SCHEMA:
                raise ValidationError("STORE_PAYLOAD_INVALID: record schema mismatch")
            record_id = record.get("record_id")
            if not isinstance(record_id, str) or not _RECORD_ID_RE.match(record_id):
                raise ValidationError("STORE_PAYLOAD_INVALID: bad record_id")
            schema.validate_project_id(record.get("project_id"))
            if record_id in store._records:
                raise ValidationError("STORE_PAYLOAD_INVALID: duplicate record_id")
            store._records[record_id] = copy.deepcopy(record)
        for key, item in tombstones.items():
            if not isinstance(item, dict) or item.get("record_id") != key:
                raise ValidationError("STORE_PAYLOAD_INVALID: malformed tombstone")
            store._tombstones[key] = copy.deepcopy(item)
        for key, item in approvals.items():
            if not isinstance(item, dict) or item.get("project_id") != key:
                raise ValidationError("STORE_PAYLOAD_INVALID: malformed approval")
            store._project_approvals[key] = copy.deepcopy(item)
        store._seq = sequence
        return store
