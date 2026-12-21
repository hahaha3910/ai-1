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
    LEGACY_RECORD_SCHEMAS,
    LEGACY_SCHEMA_VERSIONS,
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

_RECORD_ID_RE = re.compile(r"\Apref-[0-9a-f]{12}\Z")
_REVISABLE_FIELDS = frozenset(
    {"option_id", "polarity", "reason_code", "reason_text", "expires_at", "task_id"}
)
_SNAPSHOT_KEYS = (
    "record_id",
    "project_id",
    "data_origin",
    "synthetic",
    "domain",
    "option_id",
    "polarity",
    "reason_code",
    "reason_text",
    "task_id",
    "confirmation",
    "expires_at",
    "active",
    "withdrawn",
    "withdrawn_at",
    "shared",
)
_RECORD_REQUIRED_KEYS = (
    "schema",
    "record_id",
    "project_id",
    "task_id",
    "domain",
    "option_id",
    "polarity",
    "reason_code",
    "reason_text",
    "confirmation",
    "confirmed_at",
    "data_origin",
    "synthetic",
    "user_confirmed",
    "created_at",
    "updated_at",
    "version",
    "active",
    "withdrawn",
    "withdrawn_at",
    "expires_at",
    "shared",
    "history",
)
_HISTORY_REQUIRED_KEYS = ("version", "action", "at", "snapshot")
_APPROVAL_REQUIRED_KEYS = ("project_id", "approved", "approved_at", "decided_at", "note", "history")
_DECISION_REQUIRED_KEYS = ("seq", "approved", "decided_at", "note")
_TOMBSTONE_REQUIRED_KEYS = (
    "record_id",
    "project_id",
    "deleted_at",
    "last_version",
    "history_entries",
)
_HISTORY_ACTIONS = ("create", "confirm", "revise", "withdraw")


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
        "record_id": record["record_id"],
        "project_id": record["project_id"],
        "data_origin": record["data_origin"],
        "synthetic": record["synthetic"],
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


def _payload_error(message: str) -> ValidationError:
    return ValidationError(f"STORE_PAYLOAD_INVALID: {message}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_iso_payload(value: Any, field: str) -> datetime:
    try:
        return _parse_iso(value, field)
    except ValidationError as exc:
        raise _payload_error(f"{field} must be an ISO-8601 timestamp with timezone") from exc


def _validate_snapshot_payload(snapshot: Any, domain: str, shared: bool) -> Mapping[str, Any]:
    if not isinstance(snapshot, Mapping):
        raise _payload_error("history snapshot must be an object")
    if any(key not in snapshot for key in _SNAPSHOT_KEYS):
        raise _payload_error("history snapshot missing field")
    snap_record_id = snapshot["record_id"]
    if not isinstance(snap_record_id, str) or not _RECORD_ID_RE.fullmatch(snap_record_id):
        raise _payload_error("snapshot record_id invalid")
    snap_project_id = snapshot["project_id"]
    try:
        schema.validate_project_id(snap_project_id)
    except ValidationError as exc:
        raise _payload_error("snapshot project_id invalid") from exc
    snap_origin = snapshot["data_origin"]
    if snap_origin not in DATA_ORIGINS:
        raise _payload_error("snapshot data_origin invalid")
    snap_synthetic = snapshot["synthetic"]
    if not isinstance(snap_synthetic, bool) or snap_synthetic != (snap_origin == ORIGIN_SYNTHETIC):
        raise _payload_error("snapshot synthetic flag mismatch")
    if snapshot["domain"] != domain:
        raise _payload_error("snapshot domain mismatch")
    schema.validate_option(domain, snapshot["option_id"])
    schema.validate_polarity(snapshot["polarity"])
    schema.validate_reason_code(snapshot["reason_code"])
    snap_reason = snapshot["reason_text"]
    if not isinstance(snap_reason, str) or schema.validate_reason_text(snap_reason) != snap_reason:
        raise _payload_error("snapshot reason_text invalid")
    snap_task = snapshot["task_id"]
    if not isinstance(snap_task, str):
        raise _payload_error("snapshot task_id invalid")
    schema.validate_task_id(snap_task)
    if snapshot["confirmation"] not in (CONFIRMED, HYPOTHESIS):
        raise _payload_error("snapshot confirmation invalid")
    snap_expiry = snapshot["expires_at"]
    if not isinstance(snap_expiry, str):
        raise _payload_error("snapshot expires_at invalid")
    schema.validate_expires_at(snap_expiry)
    snap_active = snapshot["active"]
    snap_withdrawn = snapshot["withdrawn"]
    snap_withdrawn_at = snapshot["withdrawn_at"]
    if not isinstance(snap_active, bool) or not isinstance(snap_withdrawn, bool):
        raise _payload_error("snapshot active/withdrawn invalid")
    if snap_withdrawn == snap_active:
        raise _payload_error("snapshot active/withdrawn inconsistent")
    if not isinstance(snap_withdrawn_at, str):
        raise _payload_error("snapshot withdrawn_at invalid")
    if snap_withdrawn:
        _parse_iso_payload(snap_withdrawn_at, "snapshot.withdrawn_at")
    elif snap_withdrawn_at != "":
        raise _payload_error("snapshot withdrawn_at must be empty")
    if not isinstance(snapshot["shared"], bool) or snapshot["shared"] != shared:
        raise _payload_error("snapshot shared mismatch")
    return snapshot


def _validate_record_payload(record: Any) -> dict[str, Any] | None:
    """Re-validate a serialized record; return None to drop an unrecognized state."""
    if not isinstance(record, Mapping):
        raise _payload_error("record must be an object")
    missing = [key for key in _RECORD_REQUIRED_KEYS if key not in record]
    if missing:
        raise _payload_error("missing record field(s): " + ",".join(missing))
    if record["schema"] != RECORD_SCHEMA:
        raise _payload_error("record schema mismatch")
    record_id = record["record_id"]
    if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id):
        raise _payload_error("bad record_id")
    schema.validate_project_id(record["project_id"])
    task_id = record["task_id"]
    if not isinstance(task_id, str):
        raise _payload_error("task_id must be a string")
    schema.validate_task_id(task_id)
    domain = schema.validate_domain(record["domain"])
    schema.validate_option(domain, record["option_id"])
    schema.validate_polarity(record["polarity"])
    schema.validate_reason_code(record["reason_code"])
    reason_text = record["reason_text"]
    if not isinstance(reason_text, str) or schema.validate_reason_text(reason_text) != reason_text:
        raise _payload_error("reason_text invalid")
    expires_at = record["expires_at"]
    if not isinstance(expires_at, str):
        raise _payload_error("expires_at must be a string")
    schema.validate_expires_at(expires_at)
    data_origin = record["data_origin"]
    if data_origin not in DATA_ORIGINS:
        raise _payload_error("bad data_origin")
    if not isinstance(record["synthetic"], bool) or record["synthetic"] != (
        data_origin == ORIGIN_SYNTHETIC
    ):
        raise _payload_error("synthetic flag mismatch")
    if not isinstance(record["shared"], bool):
        raise _payload_error("shared must be boolean")

    confirmation = record["confirmation"]
    if confirmation not in (CONFIRMED, HYPOTHESIS):
        # Unrecognized confirmation states can never be applied; drop fail-closed.
        return None
    user_confirmed = record["user_confirmed"]
    if not isinstance(user_confirmed, bool) or user_confirmed != (confirmation == CONFIRMED):
        raise _payload_error("confirmation/user_confirmed mismatch")
    confirmed_at = record["confirmed_at"]
    if not isinstance(confirmed_at, str):
        raise _payload_error("confirmed_at must be a string")
    if confirmation == CONFIRMED:
        if not confirmed_at:
            raise _payload_error("confirmed_at required")
        _parse_iso_payload(confirmed_at, "confirmed_at")
    elif confirmed_at != "":
        raise _payload_error("confirmed_at must be empty for HYPOTHESIS")

    created_at = record["created_at"]
    updated_at = record["updated_at"]
    if not isinstance(created_at, str) or not isinstance(updated_at, str):
        raise _payload_error("timestamps must be strings")
    created_dt = _parse_iso_payload(created_at, "created_at")
    updated_dt = _parse_iso_payload(updated_at, "updated_at")
    if updated_dt < created_dt:
        raise _payload_error("updated_at precedes created_at")

    version = record["version"]
    if not _is_int(version) or version < 1:
        raise _payload_error("version must be a positive integer")
    active = record["active"]
    withdrawn = record["withdrawn"]
    if not isinstance(active, bool) or not isinstance(withdrawn, bool):
        raise _payload_error("active/withdrawn must be boolean")
    if withdrawn == active:
        raise _payload_error("active/withdrawn inconsistent")
    withdrawn_at = record["withdrawn_at"]
    if not isinstance(withdrawn_at, str):
        raise _payload_error("withdrawn_at must be a string")
    if withdrawn:
        if not withdrawn_at:
            raise _payload_error("withdrawn_at required")
        _parse_iso_payload(withdrawn_at, "withdrawn_at")
    elif withdrawn_at != "":
        raise _payload_error("withdrawn_at must be empty when active")

    history = record["history"]
    if not isinstance(history, list) or not history:
        raise _payload_error("history must be a non-empty list")
    if len(history) != version:
        raise _payload_error("history length must equal version")

    prev_at_dt: datetime | None = None
    prev_snapshot: Mapping[str, Any] | None = None
    expected_confirmed_at = ""
    for index, entry in enumerate(history, 1):
        if not isinstance(entry, Mapping):
            raise _payload_error("history entry must be an object")
        missing_entry = [key for key in _HISTORY_REQUIRED_KEYS if key not in entry]
        if missing_entry:
            raise _payload_error("history entry missing field(s): " + ",".join(missing_entry))
        entry_version = entry["version"]
        if not _is_int(entry_version) or entry_version != index:
            raise _payload_error("history version sequence invalid")
        action = entry["action"]
        if action not in _HISTORY_ACTIONS:
            raise _payload_error("history action invalid")
        if index == 1 and action != "create":
            raise _payload_error("first history action must be create")
        if index > 1 and action == "create":
            raise _payload_error("create action only allowed once")
        entry_at = entry["at"]
        if not isinstance(entry_at, str):
            raise _payload_error("history at must be a string")
        entry_dt = _parse_iso_payload(entry_at, "history.at")
        if prev_at_dt is not None and entry_dt < prev_at_dt:
            raise _payload_error("history timestamps must not go backwards")
        prev_at_dt = entry_dt
        if index == 1 and entry_at != created_at:
            raise _payload_error("create history time mismatch")
        if index == len(history) and entry_at != updated_at:
            raise _payload_error("last history time mismatch")

        snapshot = _validate_snapshot_payload(entry["snapshot"], record["domain"], record["shared"])
        snap_active = snapshot["active"]
        snap_withdrawn = snapshot["withdrawn"]
        snap_conf = snapshot["confirmation"]

        if index == 1:
            if snap_active is not True or snap_withdrawn is not False or snapshot["withdrawn_at"] != "":
                raise _payload_error("create snapshot must be active")
        else:
            if prev_snapshot is None:
                raise _payload_error("history missing previous snapshot")
            if prev_snapshot["withdrawn"]:
                raise _payload_error("history entries after withdraw")
            if snapshot["domain"] != prev_snapshot["domain"] or snapshot["shared"] != prev_snapshot["shared"]:
                raise _payload_error("immutable snapshot field changed")
            if action == "confirm":
                if prev_snapshot["confirmation"] != HYPOTHESIS or snap_conf != CONFIRMED:
                    raise _payload_error("confirm must promote HYPOTHESIS to CONFIRMED")
                if snap_active is not True or snap_withdrawn is not False or snapshot["withdrawn_at"] != "":
                    raise _payload_error("cannot confirm inactive record")
                for key in _SNAPSHOT_KEYS:
                    if key != "confirmation" and snapshot[key] != prev_snapshot[key]:
                        raise _payload_error("confirm changed non-confirmation field")
            elif action == "revise":
                if snap_active is not True or snap_withdrawn is not False or snapshot["withdrawn_at"] != "":
                    raise _payload_error("cannot revise inactive record")
                expected_changed = sorted(
                    key for key in _REVISABLE_FIELDS if snapshot[key] != prev_snapshot[key]
                )
                if entry.get("changed_fields") != expected_changed or not expected_changed:
                    raise _payload_error("revise changed_fields mismatch")
                for key in _SNAPSHOT_KEYS:
                    if key in _REVISABLE_FIELDS or key == "confirmation":
                        continue
                    if snapshot[key] != prev_snapshot[key]:
                        raise _payload_error("revise changed non-revisable field")
            elif action == "withdraw":
                if snap_active is not False or snap_withdrawn is not True:
                    raise _payload_error("withdraw must deactivate record")
                if snapshot["withdrawn_at"] != entry_at:
                    raise _payload_error("withdraw snapshot time mismatch")
                for key in _SNAPSHOT_KEYS:
                    if key in ("active", "withdrawn", "withdrawn_at"):
                        continue
                    if snapshot[key] != prev_snapshot[key]:
                        raise _payload_error("withdraw changed non-state field")
                if index != len(history):
                    raise _payload_error("history entries after withdraw")
                optional_reason = entry.get("reason_code")
                if optional_reason not in (None, ""):
                    schema.validate_reason_code(optional_reason)
        prev_snapshot = snapshot
        if action in ("create", "confirm", "revise"):
            expected_confirmed_at = entry_at if snap_conf == CONFIRMED else ""

    if prev_snapshot is None:
        raise _payload_error("history empty")
    if withdrawn and history[-1]["action"] != "withdraw":
        raise _payload_error("withdrawn record must end with withdraw")
    if not withdrawn and history[-1]["action"] == "withdraw":
        raise _payload_error("withdraw state mismatch")
    if prev_snapshot["confirmation"] != confirmation:
        raise _payload_error("final snapshot confirmation mismatch")
    final_snapshot = {key: prev_snapshot[key] for key in _SNAPSHOT_KEYS}
    if final_snapshot != _snapshot(record):
        raise _payload_error("final snapshot mismatch")
    if confirmed_at != expected_confirmed_at:
        raise _payload_error("confirmed_at mismatch")
    return copy.deepcopy(dict(record))


def _validate_approval_payload(key: Any, item: Any) -> dict[str, Any]:
    if not isinstance(key, str):
        raise _payload_error("approval key must be a string")
    schema.validate_project_id(key)
    if not isinstance(item, Mapping):
        raise _payload_error("approval must be an object")
    if any(required not in item for required in _APPROVAL_REQUIRED_KEYS):
        raise _payload_error("approval missing field")
    if item["project_id"] != key:
        raise _payload_error("approval project_id mismatch")
    approved = item["approved"]
    if not isinstance(approved, bool):
        raise _payload_error("approval approved must be boolean")
    approved_at = item["approved_at"]
    decided_at = item["decided_at"]
    note = item["note"]
    if not isinstance(approved_at, str) or not isinstance(decided_at, str) or not isinstance(note, str):
        raise _payload_error("approval fields must be strings")
    if not decided_at:
        raise _payload_error("approval decided_at required")
    _parse_iso_payload(decided_at, "decided_at")
    if approved:
        if not approved_at:
            raise _payload_error("approved_at required")
        _parse_iso_payload(approved_at, "approved_at")
        if approved_at != decided_at:
            raise _payload_error("approved_at must equal decided_at")
    elif approved_at != "":
        raise _payload_error("approved_at must be empty when not approved")
    if schema.validate_reason_text(note) != note:
        raise _payload_error("approval note is not normalized")
    history = item["history"]
    if not isinstance(history, list) or not history:
        raise _payload_error("approval history must be a non-empty list")
    prev_decision_dt: datetime | None = None
    last_decision: Mapping[str, Any] | None = None
    for index, entry in enumerate(history, 1):
        if not isinstance(entry, Mapping):
            raise _payload_error("approval history entry must be an object")
        if any(required not in entry for required in _DECISION_REQUIRED_KEYS):
            raise _payload_error("approval history entry missing field")
        if not _is_int(entry["seq"]) or entry["seq"] != index:
            raise _payload_error("approval history seq invalid")
        if not isinstance(entry["approved"], bool):
            raise _payload_error("approval history approved must be boolean")
        entry_decided_at = entry["decided_at"]
        if not isinstance(entry_decided_at, str):
            raise _payload_error("approval history decided_at must be a string")
        entry_dt = _parse_iso_payload(entry_decided_at, "approval_history.decided_at")
        if prev_decision_dt is not None and entry_dt < prev_decision_dt:
            raise _payload_error("approval history timestamps must not go backwards")
        prev_decision_dt = entry_dt
        entry_note = entry["note"]
        if not isinstance(entry_note, str) or schema.validate_reason_text(entry_note) != entry_note:
            raise _payload_error("approval history note is not normalized")
        last_decision = entry
    if last_decision is None:
        raise _payload_error("approval history empty")
    if approved != last_decision["approved"]:
        raise _payload_error("approval history approved mismatch")
    if decided_at != last_decision["decided_at"]:
        raise _payload_error("approval history decided_at mismatch")
    if note != last_decision["note"]:
        raise _payload_error("approval history note mismatch")
    return copy.deepcopy(dict(item))


def _validate_tombstone_payload(key: Any, item: Any) -> dict[str, Any]:
    if not isinstance(key, str) or not _RECORD_ID_RE.fullmatch(key):
        raise _payload_error("bad tombstone key")
    if not isinstance(item, Mapping):
        raise _payload_error("malformed tombstone")
    if any(required not in item for required in _TOMBSTONE_REQUIRED_KEYS):
        raise _payload_error("tombstone missing field")
    if item["record_id"] != key:
        raise _payload_error("tombstone record_id mismatch")
    schema.validate_project_id(item["project_id"])
    _parse_iso_payload(item["deleted_at"], "deleted_at")
    if not _is_int(item["last_version"]) or item["last_version"] < 1:
        raise _payload_error("tombstone last_version invalid")
    if not _is_int(item["history_entries"]) or item["history_entries"] < 1:
        raise _payload_error("tombstone history_entries invalid")
    return copy.deepcopy(dict(item))


# Immutable provenance keys added to history snapshots in schema /2.
_LEGACY_SNAPSHOT_META_KEYS = ("record_id", "project_id", "data_origin", "synthetic")


def _migrate_legacy_payload(data: Mapping[str, Any]) -> dict[str, Any]:
    """Upgrade a /1 payload (6a105e6 format) to the current /2 shape (O-04).

    A /1 payload has history snapshots without the provenance meta keys
    (record_id·project_id·data_origin·synthetic) and project approvals without
    a decision history.  Those facts are immutable per record, so the meta keys
    are copied from the record itself and a single decision entry is derived
    from the current approval fields.  The upgraded payload then goes through
    the same strict /2 validation, so tampered /1 payloads still fail closed.
    """
    migrated = copy.deepcopy(dict(data))
    migrated["schema"] = SCHEMA_VERSION
    records = migrated.get("records")
    if isinstance(records, list):
        for record in records:
            if not isinstance(record, dict):
                continue
            if record.get("schema") in LEGACY_RECORD_SCHEMAS:
                record["schema"] = RECORD_SCHEMA
            history = record.get("history")
            if not isinstance(history, list):
                continue
            for entry in history:
                if not isinstance(entry, dict):
                    continue
                snapshot = entry.get("snapshot")
                if not isinstance(snapshot, dict):
                    continue
                for key in _LEGACY_SNAPSHOT_META_KEYS:
                    if key not in snapshot and key in record:
                        snapshot[key] = record[key]
    approvals = migrated.get("project_approvals")
    if isinstance(approvals, dict):
        for item in approvals.values():
            if not isinstance(item, dict) or "history" in item:
                continue
            decided_at = item.get("decided_at")
            if isinstance(decided_at, str) and decided_at:
                item["history"] = [
                    {
                        "seq": 1,
                        "approved": item.get("approved"),
                        "decided_at": decided_at,
                        "note": item.get("note", ""),
                    }
                ]
    return migrated


class PreferenceStore:
    """In-memory (JSON-serializable) explicit preference store."""

    def __init__(self, *, clock: Callable[[], str] | None = None) -> None:
        self._records: dict[str, dict[str, Any]] = {}
        self._tombstones: dict[str, dict[str, Any]] = {}
        self._project_approvals: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._clock = clock
        # Ephemeral receipt ledger binding issued evaluation digests to the
        # caller-supplied include_shared opt-in (P3 B3-19).  Deliberately not
        # part of to_dict/to_json: the store payload stays unchanged after an
        # evaluation, and cross-instance validation must pass include_shared
        # explicitly.
        self._issued_results: dict[str, dict[str, Any]] = {}

    def _register_issued_result(
        self,
        digest: str,
        *,
        include_shared: bool,
        project_id: str,
        task_id: str,
        evaluated_at: str,
        mode: str,
        status: str,
    ) -> None:
        """Bind a freshly evaluated result digest to its external opt-in flag."""
        if len(self._issued_results) >= schema.MAX_RECORDS_PER_STORE:
            self._issued_results.pop(next(iter(self._issued_results)), None)
        self._issued_results[digest] = {
            "include_shared": include_shared,
            "project_id": project_id,
            "task_id": task_id,
            "evaluated_at": evaluated_at,
            "mode": mode,
            "status": status,
        }

    # -- helpers ---------------------------------------------------------
    def _at(self, at: str | None) -> str:
        value = at if at else _now(self._clock)
        _parse_iso(value, "at")
        return value

    def _require(self, record_id: Any, project_id: Any) -> dict[str, Any]:
        project = schema.validate_project_id(project_id)
        if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id):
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
        # Only a literal boolean True approves; any non-boolean value is fail-closed (not approved).
        approved_flag = approved is True
        previous = self._project_approvals.get(project)
        history = copy.deepcopy(previous["history"]) if previous else []
        history.append(
            {
                "seq": len(history) + 1,
                "approved": approved_flag,
                "decided_at": when,
                "note": clean_note,
            }
        )
        record = {
            "project_id": project,
            "approved": approved_flag,
            "approved_at": when if approved_flag else "",
            "decided_at": when,
            "note": clean_note,
            "history": history,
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
                "history": [],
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
            if not isinstance(record_id, str) or not _RECORD_ID_RE.fullmatch(record_id):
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
        if not isinstance(data, dict):
            raise ValidationError("STORE_PAYLOAD_INVALID: schema mismatch")
        if data.get("schema") in LEGACY_SCHEMA_VERSIONS:
            data = _migrate_legacy_payload(data)
        if data.get("schema") != SCHEMA_VERSION:
            raise ValidationError("STORE_PAYLOAD_INVALID: schema mismatch")
        for key in ("records", "tombstones", "project_approvals", "sequence"):
            if key not in data:
                raise ValidationError(f"STORE_PAYLOAD_INVALID: missing section {key}")
        records = data["records"]
        tombstones = data["tombstones"]
        approvals = data["project_approvals"]
        sequence = data["sequence"]
        if (
            not isinstance(records, list)
            or not isinstance(tombstones, dict)
            or not isinstance(approvals, dict)
            or isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence < 0
        ):
            raise ValidationError("STORE_PAYLOAD_INVALID: malformed sections")
        store = cls(clock=clock)
        for record in records:
            validated = _validate_record_payload(record)
            if validated is None:
                continue
            record_id = validated["record_id"]
            if record_id in store._records:
                raise ValidationError("STORE_PAYLOAD_INVALID: duplicate record_id")
            store._records[record_id] = validated
        for key, item in tombstones.items():
            store._tombstones[key] = _validate_tombstone_payload(key, item)
        for key, item in approvals.items():
            store._project_approvals[key] = _validate_approval_payload(key, item)
        for record_id in store._records:
            if record_id in store._tombstones:
                raise ValidationError("STORE_PAYLOAD_INVALID: record and tombstone overlap")
        store._seq = sequence
        return store
