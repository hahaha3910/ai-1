"""Local state snapshot backup and corruption recovery (GPT-DEV-038).

The 24-hour unattended operation goal needs the small local state files to
survive a crash or a truncated write:

* ``queue_state.json`` (``lab/queue_server.py`` state dir)
* ``handoff.json`` (``worker/handoff.py`` store)
* the orchestrator ledger / counter files written by ``lab/orchestrator.py``
  (``orchestrator_events.json``, ``orchestrator_budget.json``,
  ``orchestrator_assignments.json``, ``manual_handoff_queue.json``,
  ``knowledge_index.json``, ``orchestrator_schedule.json``)
* ``checkpoints/`` (``lab/checkpoints.py`` checkpoint JSON files)
* ``logs/`` (worker JSONL logs — ``<state_dir>/logs`` and ``<worker_dir>/logs``)

``snapshot()`` copies those files into ``<backup_dir>/snap-<UTC>/`` with a
``manifest.json`` holding the SHA-256 and size of each file.  Snapshots are
written atomically (temp folder then rename) and old snapshots are pruned
(only our own ``snap-*`` folders with a manifest are touched).

``detect_corrupt()`` parses every JSON file among the protected state files.
When corruption is found, ``recover()`` restores the newest snapshot whose
manifest and hashes verify, but first keeps a copy of the damaged files under
``<backup_dir>/pre-restore-<UTC>/`` (nothing is deleted).  With
``fail_closed=True`` — or when no valid snapshot exists — it writes the STOP
file(s) instead and leaves the state untouched, so unattended automation halts
until a human looks at it.

This module only touches its own state folder and the backup folder.  No
network, no personal files, no shell.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from lab.budget_state import (
    high_water_name,
    read_high_water,
    restore_candidate_reason,
    validate_budget_state,
)
from lab import stop_state as _stop_state

# ``validator(payload) -> reason | None``: a caller-supplied schema check used by
# ``restore_file()`` so a snapshot that only *parses* (for example ``{}`` or a
# dict missing every required key) is not accepted as a valid recovery copy.
# Returning a non-empty string rejects the candidate; raising also rejects it.
Validator = Callable[[Any], "str | None"]

SNAPSHOT_PREFIX = "snap-"
PRE_RESTORE_PREFIX = "pre-restore-"
MANIFEST_NAME = "manifest.json"
SCHEMA_VERSION = 1
DEFAULT_KEEP = 10
# Ledger / counter files of the integrated orchestrator (GPT-DEV-043).
# PKL2-RP-013 GAP-043-01: these used to sit outside the protected list, so a
# corrupted ledger was reported as "healthy" and the daily budget cap could be
# lost.  They are small JSON files in the state dir, exactly like the two below.
ORCHESTRATOR_LEDGER_JSON = (
    "orchestrator_events.json",
    "orchestrator_budget.json",
    "orchestrator_assignments.json",
    "manual_handoff_queue.json",
    "knowledge_index.json",
    "orchestrator_schedule.json",
)
PROTECTED_ROOT_JSON = ("queue_state.json", "handoff.json") + ORCHESTRATOR_LEDGER_JSON
CHECKPOINT_DIR = "checkpoints"
LOG_DIR = "logs"
# The 0 KRW budget counter is the one protected file whose *content* decides how
# much work may still run, so a whole-snapshot restore may not simply put an older
# copy back (PKL1-RP-P0-04, N1).  It is held back unless the candidate passes the
# same schema + high-water witness rules ``BudgetGuard`` applies to a single-file
# restore (``lab/budget_state.restore_candidate_reason``).
BUDGET_COUNTER_KEY = "orchestrator_budget.json"
STOP_FALLBACK_PREFIX = _stop_state.STOP_FALLBACK_PREFIX


class BackupError(RuntimeError):
    """Backup or restore failed."""


def _iso_utc(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def _snapshot_id(epoch: float) -> str:
    return SNAPSHOT_PREFIX + datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _copy_file_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as out_handle, source.open("rb") as in_handle:
            shutil.copyfileobj(in_handle, out_handle)
            out_handle.flush()
            os.fsync(out_handle.fileno())
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def collect_sources(state_dir: str | os.PathLike, worker_dir: str | os.PathLike | None = None) -> list[tuple[Path, str]]:
    """Return ``(source_path, relative_key)`` pairs for the protected files."""
    state = Path(state_dir)
    items: list[tuple[Path, str]] = []
    for name in PROTECTED_ROOT_JSON:
        path = state / name
        if path.is_file():
            items.append((path, name))
    checkpoint_dir = state / CHECKPOINT_DIR
    if checkpoint_dir.is_dir():
        for path in sorted(checkpoint_dir.rglob("*")):
            if path.is_file() and not path.is_symlink():
                items.append((path, CHECKPOINT_DIR + "/" + path.relative_to(checkpoint_dir).as_posix()))
    log_dirs: list[tuple[Path, str]] = []
    if (state / LOG_DIR).is_dir():
        log_dirs.append((state / LOG_DIR, LOG_DIR + "/"))
    if worker_dir is not None and (Path(worker_dir) / LOG_DIR).is_dir():
        log_dirs.append((Path(worker_dir) / LOG_DIR, "worker-" + LOG_DIR + "/"))
    for log_dir, prefix in log_dirs:
        for path in sorted(log_dir.rglob("*")):
            if path.is_file() and not path.is_symlink():
                items.append((path, prefix + path.relative_to(log_dir).as_posix()))
    return items


def snapshot(
    state_dir: str | os.PathLike,
    *,
    worker_dir: str | os.PathLike | None = None,
    backup_dir: str | os.PathLike | None = None,
    keep: int = DEFAULT_KEEP,
    now: float | None = None,
) -> dict[str, Any]:
    """Create one snapshot folder under ``backup_dir`` and prune old snapshots."""
    state = Path(state_dir)
    backups = Path(backup_dir) if backup_dir is not None else state / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    epoch = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    snap_id = _snapshot_id(epoch)
    final_dir = backups / snap_id
    suffix = 1
    while final_dir.exists():
        suffix += 1
        final_dir = backups / (snap_id + "-" + str(suffix))
    snap_id = final_dir.name

    sources = collect_sources(state, worker_dir)
    tmp_dir = Path(tempfile.mkdtemp(prefix=".tmp-" + snap_id + "-", dir=str(backups)))
    try:
        manifest_files: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        for source, key in sources:
            target = tmp_dir / key
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            size = target.stat().st_size
            manifest_files[key] = {"sha256": sha256_file(target), "size": size}
            total_bytes += size
        manifest = {
            "schema": SCHEMA_VERSION,
            "snapshot_id": snap_id,
            "created_at": _iso_utc(epoch),
            "files": manifest_files,
        }
        (tmp_dir / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
        )
        os.replace(tmp_dir, final_dir)
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)

    pruned = _prune_snapshots(backups, keep=int(keep))
    return {
        "ok": True,
        "snapshot_id": snap_id,
        "path": str(final_dir),
        "files": len(sources),
        "bytes": total_bytes,
        "pruned": pruned,
    }


def _snapshot_dirs(backup_dir: Path) -> list[Path]:
    if not backup_dir.is_dir():
        return []
    found = []
    for entry in backup_dir.iterdir():
        if not entry.is_dir():
            continue
        if not entry.name.startswith(SNAPSHOT_PREFIX):
            continue
        if not (entry / MANIFEST_NAME).is_file():
            continue
        found.append(entry)
    return sorted(found, key=lambda p: p.name)


def _prune_snapshots(backup_dir: Path, keep: int) -> list[str]:
    if keep < 1:
        keep = 1
    snaps = _snapshot_dirs(backup_dir)
    removed: list[str] = []
    for old in snaps[:-keep]:
        shutil.rmtree(old, ignore_errors=True)
        removed.append(old.name)
    return removed


def verify_snapshot(snapshot_dir: str | os.PathLike) -> dict[str, Any]:
    """Verify the manifest and every file hash in one snapshot folder."""
    snap = Path(snapshot_dir)
    manifest_path = snap / MANIFEST_NAME
    errors: list[str] = []
    if not manifest_path.is_file():
        return {"ok": False, "errors": ["manifest_missing"], "snapshot_id": snap.name}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "errors": ["manifest_unreadable: " + type(exc).__name__], "snapshot_id": snap.name}
    files = manifest.get("files")
    if not isinstance(files, dict):
        return {"ok": False, "errors": ["manifest_invalid"], "snapshot_id": snap.name}
    for key, meta in files.items():
        if not isinstance(meta, dict) or not isinstance(key, str):
            errors.append("bad_entry: " + str(key)[:80])
            continue
        if key.startswith("/") or "\\" in key or ".." in key.split("/"):
            errors.append("unsafe_path: " + key[:80])
            continue
        target = snap / key
        if not target.is_file():
            errors.append("missing: " + key)
            continue
        if sha256_file(target) != str(meta.get("sha256") or ""):
            errors.append("hash_mismatch: " + key)
    return {"ok": not errors, "errors": errors, "snapshot_id": manifest.get("snapshot_id", snap.name),
            "files": len(files), "created_at": manifest.get("created_at")}


def latest_good_snapshot(backup_dir: str | os.PathLike) -> Path | None:
    """Return the newest snapshot whose hashes verify, or ``None``."""
    backups = Path(backup_dir)
    for snap in reversed(_snapshot_dirs(backups)):
        if verify_snapshot(snap).get("ok"):
            return snap
    return None


def detect_corrupt(state_dir: str | os.PathLike, worker_dir: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    """Return ``[{path, key, error}]`` for protected JSON state files that fail to parse."""
    state = Path(state_dir)
    corrupt: list[dict[str, Any]] = []
    for source, key in collect_sources(state, worker_dir):
        if not key.endswith(".json") or key.startswith("worker-logs/") or key.startswith(LOG_DIR + "/"):
            continue
        try:
            json.loads(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            corrupt.append({"path": str(source), "key": key, "error": type(exc).__name__ + ": " + str(exc)[:120]})
    return corrupt


def _run_validator(validator: Validator | None, payload: Any) -> str | None:
    """Return a rejection reason for ``payload``, or ``None`` when it is acceptable."""
    if validator is None:
        return None
    try:
        reason = validator(payload)
    except Exception as exc:  # noqa: BLE001 - a validator may raise on bad input
        return type(exc).__name__ + ": " + str(exc)[:120]
    if reason is None or reason is True:
        return None
    return str(reason)[:200] or "rejected by validator"


def restore_file(
    backup_dir: str | os.PathLike,
    key: str,
    state_dir: str | os.PathLike,
    *,
    now: float | None = None,
    validator: Validator | None = None,
    skipped_sink: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Restore one protected root JSON file from the newest verified snapshot.

    ``recover()`` rolls the whole state directory back; this narrower helper is
    for the case where a single ledger/counter file is unreadable (for example
    ``orchestrator_budget.json`` in ``BudgetGuard``).  The damaged file is
    copied to ``<backup_dir>/pre-restore-<UTC>/`` first, and ``None`` is
    returned when no verified snapshot holds the file.

    ``validator`` (PKL1-RP-P0-02) adds a schema check on top of the JSON parse:
    a candidate snapshot must both parse *and* satisfy the caller's schema, so
    a snapshot holding ``{}`` or a wrong-shaped ledger can never be restored as
    if it were healthy.  A rejected candidate is skipped and older snapshots
    are tried; nothing is written when none qualifies.

    ``skipped_sink`` (PKL1-RP-P0-04, N6) receives every skipped candidate while
    the search runs, so a caller that gets ``None`` back still has the per
    snapshot reasons — each with the snapshot folder it came from.
    """
    if key not in PROTECTED_ROOT_JSON:
        raise BackupError("not a protected root state file: " + str(key)[:80])
    target = Path(state_dir) / key
    backups = Path(backup_dir)
    epoch = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    skipped: list[dict[str, Any]] = []

    def _skip(entry: dict[str, Any]) -> None:
        skipped.append(entry)
        if skipped_sink is not None:
            skipped_sink.append(dict(entry))

    for snap in reversed(_snapshot_dirs(backups)):
        check = verify_snapshot(snap)
        if not check.get("ok"):
            _skip({"snapshot_id": snap.name, "reason": "snapshot verification failed"})
            continue
        source = snap / key
        if not source.is_file():
            _skip({"snapshot_id": snap.name, "reason": "file not in snapshot"})
            continue
        # A snapshot taken *after* the damage holds the same broken bytes; skip it
        # and keep looking for an older snapshot that still parses.
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            _skip({"snapshot_id": snap.name, "reason": "unparseable: " + type(exc).__name__})
            continue
        # PKL1-RP-P0-02: parsing is not enough — the caller's schema must pass too.
        rejection = _run_validator(validator, payload)
        if rejection is not None:
            _skip({"snapshot_id": snap.name, "reason": "schema: " + rejection})
            continue
        kept: str | None = None
        if target.is_file():
            aside = backups / (PRE_RESTORE_PREFIX + datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")) / key
            aside.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, aside)
            kept = str(aside)
        _copy_file_atomic(source, target)
        return {
            "ok": True,
            "key": key,
            "snapshot_id": check.get("snapshot_id") or snap.name,
            "target": str(target),
            "kept_original": kept,
            "validated": validator is not None,
            "skipped": skipped,
        }
    return None


def _iso_day(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%d")


def budget_counter_hold_back_reason(
    snapshot_dir: str | os.PathLike,
    state_dir: str | os.PathLike,
    *,
    now: float | None = None,
) -> str | None:
    """Return why a whole-snapshot restore must leave the live counter alone.

    ``recover()``/``restore_snapshot()`` used to copy every file of the snapshot
    back, including ``orchestrator_budget.json``, with no schema or witness check
    (PKL1-RP-P0-04, N1).  A snapshot from earlier the same day therefore restored
    calls already spent, and ``BudgetGuard``'s K2 rules (witness, date, schema)
    never ran.  One rule set now covers both paths through
    ``lab.budget_state.restore_candidate_reason``:

    * a *valid* live counter is authoritative — a whole-snapshot rollback of it
      could reset today's count, so it is never overwritten;
    * when the live counter is missing or damaged, the snapshot's copy may be
      restored only if it passes the schema (not future-dated) *and* the
      high-water witness proves it does not roll the day back;
    * a missing/corrupt witness leaves the rollback unprovable, so the counter is
      held back and the guard decides (it fails closed).
    """
    state = Path(state_dir)
    live_path = state / BUDGET_COUNTER_KEY
    today = _iso_day(float(now if now is not None else datetime.now(timezone.utc).timestamp()))
    try:
        live_payload: Any = json.loads(live_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        live_status = "missing"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        live_status = "corrupt"
    else:
        live_status = "ok" if validate_budget_state(live_payload, today=today) is None else "corrupt"
    if live_status == "ok":
        return (
            "live counter is valid and authoritative; a whole-snapshot rollback could "
            "reset today's calls (kept as is)"
        )
    candidate_path = Path(snapshot_dir) / BUDGET_COUNTER_KEY
    if not candidate_path.is_file():
        return "snapshot holds no budget counter to restore"
    try:
        candidate: Any = json.loads(candidate_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "snapshot counter is unparseable: " + type(exc).__name__
    witness_status, witness, witness_reason = read_high_water(
        state / high_water_name(live_path), today=today
    )
    # PKL1-RP-OPS-001: require_no_decrease=True (the default) also refuses a
    # same-day snapshot whose counters are lower than the witness — restoring it
    # would lower recorded usage on disk.  BudgetGuard then clamps/persists or
    # fails closed.
    return restore_candidate_reason(
        candidate,
        today=today,
        witness_status=witness_status,
        witness=witness,
        witness_reason=str(witness_reason or ""),
        require_no_decrease=True,
    )


def restore_snapshot(
    snapshot_dir: str | os.PathLike,
    state_dir: str | os.PathLike,
    *,
    worker_dir: str | os.PathLike | None = None,
    backup_dir: str | os.PathLike | None = None,
    now: float | None = None,
    protect_budget: bool = True,
) -> dict[str, Any]:
    """Restore every file of a verified snapshot.  Existing files are kept aside first.

    ``protect_budget`` (PKL1-RP-P0-04, N1) holds ``orchestrator_budget.json`` back
    unless ``budget_counter_hold_back_reason()`` allows it; the held back key and
    the reason are returned in ``held_back``.
    """
    snap = Path(snapshot_dir)
    check = verify_snapshot(snap)
    if not check.get("ok"):
        raise BackupError("snapshot verification failed: " + "; ".join(check.get("errors") or []))
    state = Path(state_dir)
    backups = Path(backup_dir) if backup_dir is not None else state / "backups"
    epoch = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    manifest = json.loads((snap / MANIFEST_NAME).read_text(encoding="utf-8"))
    files = manifest.get("files") or {}

    hold_reason = budget_counter_hold_back_reason(snap, state, now=epoch) if protect_budget else None
    held_back: list[dict[str, str]] = []

    keep_dir = backups / (PRE_RESTORE_PREFIX + datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    kept: list[str] = []
    restored: list[str] = []
    for key in files:
        if key == BUDGET_COUNTER_KEY and hold_reason is not None:
            held_back.append({"key": key, "reason": hold_reason})
            continue
        target = _target_for_key(key, state, worker_dir)
        if target is None:
            continue
        if target.is_file():
            aside = keep_dir / key
            aside.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, aside)
            kept.append(str(aside))
        _copy_file_atomic(snap / key, target)
        restored.append(key)
    return {
        "ok": True,
        "snapshot_id": check.get("snapshot_id"),
        "restored_files": restored,
        "kept_originals": kept,
        "held_back": held_back,
    }


def _target_for_key(key: str, state: Path, worker_dir: Path | None) -> Path | None:
    if key in PROTECTED_ROOT_JSON:
        return state / key
    if key.startswith(CHECKPOINT_DIR + "/"):
        return state / key
    if key.startswith(LOG_DIR + "/"):
        return state / key
    if key.startswith("worker-" + LOG_DIR + "/"):
        if worker_dir is None:
            return None
        return worker_dir / LOG_DIR / key[len("worker-" + LOG_DIR + "/"):]
    return None


def stop_fallback_path(state_dir: str | os.PathLike) -> Path:
    """Temp-dir STOP marker used when the state dir itself is unwritable.

    PKL1-RP-P0-04 N3: on a read-only state dir the ``STOP`` write failed and
    ``stop_files`` came back empty, so nothing at all recorded that the loop had
    been halted.  The derivation lives in ``lab.stop_state`` so the same marker
    is recognised on restart (PKL1-RP-OPS-001).
    """
    return _stop_state.stop_fallback_path(state_dir)


def stop_marker_present(state_dir: str | os.PathLike) -> bool:
    """True when ``<state_dir>/STOP`` or its temp-dir fallback exists (fail-closed).

    Any stat error other than “not found” also counts as STOP.  Restart-safe:
    a halt recorded only in the temp-dir fallback is still honoured.
    """
    return _stop_state.stop_present(state_dir)


def clear_stop_markers(
    state_dir: str | os.PathLike,
    *,
    worker_dir: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """Operator resume: remove the state-dir STOP, the worker-dir STOP and the temp
    fallback marker together (PKL3-RP-008 R5 convention)."""
    extras = [worker_dir] if worker_dir is not None else []
    return _stop_state.clear_stop_markers(state_dir, extra_dirs=extras, fallback_key=state_dir)


def write_stop_files(state_dir: str | os.PathLike, reason: str, worker_dir: str | os.PathLike | None = None) -> list[str]:
    """Write STOP marker file(s) so both the queue server and the worker halt.

    When the state dir's own ``STOP`` cannot be written (read-only or full disk),
    a fallback marker is written under the OS temp dir instead and returned in the
    list, so the halt always leaves a trace somewhere (PKL1-RP-P0-04 N3).
    ``lab.stop_state.stop_present`` recognises that fallback after a restart
    (PKL1-RP-OPS-001).
    """
    return _stop_state.write_stop_files(state_dir, reason, worker_dir=worker_dir)


def recover(
    state_dir: str | os.PathLike,
    *,
    worker_dir: str | os.PathLike | None = None,
    backup_dir: str | os.PathLike | None = None,
    fail_closed: bool = False,
    keep: int = DEFAULT_KEEP,
    now: float | None = None,
    protect_budget: bool = True,
) -> dict[str, Any]:
    """Detect corrupt JSON and either restore the latest good snapshot or STOP (fail-closed).

    A corrupt ``orchestrator_budget.json`` does **not** make the whole restore fail
    when it was deliberately held back (``protect_budget``): the other files are
    repaired, the counter is left for ``BudgetGuard`` (which applies the witness
    rules and fails closed), and the reason is returned in ``protected_skipped``
    (PKL1-RP-P0-04, N1).
    """
    state = Path(state_dir)
    backups = Path(backup_dir) if backup_dir is not None else state / "backups"
    epoch = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    corrupt = detect_corrupt(state, worker_dir)
    if not corrupt:
        return {"ok": True, "status": "healthy", "corrupted": [], "restored": False}
    if fail_closed:
        stops = write_stop_files(state, "state corruption detected (fail_closed)", worker_dir)
        return {"ok": False, "status": "stopped_fail_closed", "corrupted": corrupt, "restored": False, "stop_files": stops}
    snap = latest_good_snapshot(backups)
    if snap is None:
        stops = write_stop_files(state, "state corruption with no valid backup", worker_dir)
        return {"ok": False, "status": "stopped_no_backup", "corrupted": corrupt, "restored": False, "stop_files": stops}
    result = restore_snapshot(
        snap, state, worker_dir=worker_dir, backup_dir=backups, now=epoch, protect_budget=protect_budget
    )
    held_back = list(result.get("held_back") or [])
    held_keys = {str(item.get("key")) for item in held_back}
    remaining = detect_corrupt(state, worker_dir)
    unresolved = [item for item in remaining if str(item.get("key")) not in held_keys]
    if unresolved:
        stops = write_stop_files(state, "restore did not clear corruption", worker_dir)
        return {"ok": False, "status": "stopped_restore_failed", "corrupted": unresolved, "restored": False,
                "snapshot_id": result.get("snapshot_id"), "stop_files": stops, "protected_skipped": held_back}
    return {
        "ok": True,
        "status": "restored",
        "corrupted": corrupt,
        "restored": True,
        "snapshot_id": result.get("snapshot_id"),
        "restored_files": result.get("restored_files", []),
        "kept_originals": result.get("kept_originals", []),
        "protected_skipped": held_back,
        "unresolved_protected": remaining,
    }
