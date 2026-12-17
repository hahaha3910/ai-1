#!/usr/bin/env python3
"""Periodic local state backup & corruption recovery CLI (GPT-DEV-038).

Uses ``worker/backup.py``.  Meant to be run by the 24h schedule (or by hand):

    python scripts/backup_state.py --state-dir <dir> [--worker-dir <dir>] \
        [--backup-dir <dir>] [--keep 10] [--snapshot | --check | --recover] [--fail-closed]

Without an explicit action it does a safe combined pass:
  1) detect corrupt protected JSON files -> restore the latest verified snapshot
     (or, with ``--fail-closed``, write STOP file(s) and leave the state untouched)
  2) create a new snapshot of the (now healthy) state

Exit codes: 0 healthy/backed up, 2 operator/IO error, 3 corruption found and
not restored (fail-closed or no valid backup).

The backup contains only local state files (queue_state.json, handoff.json,
checkpoints/, logs/).  No network, no secrets, no personal files.

PKL1-RP-P0-04 (N1): a whole-snapshot recovery repairs the ledger/queue files but
never rolls ``orchestrator_budget.json`` back on its own.  The live counter is
kept when it is valid, and the snapshot's copy is used only when the counter is
missing/damaged *and* it passes the same schema + high-water witness rules the
``BudgetGuard`` applies (``lab/budget_state.restore_candidate_reason``).  A held
back counter is reported under ``protected_skipped``; the orchestrator's
``BudgetGuard`` then either restores it with those rules or fails closed with
``STOP``.  There is deliberately no CLI flag that turns this protection off.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

try:
    from worker import backup
except ImportError:  # pragma: no cover - direct script execution from repo root
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from worker import backup


def default_state_dir() -> Path:
    override = os.environ.get("AI_LAB_QUEUE_STATE_DIR")
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    return Path.home() / ".ai-lab-queue"


def default_worker_dir() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "AiLabWorker"
    candidate = Path.home() / ".ai-lab-worker"
    return candidate if candidate.is_dir() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI R&D Lab local state backup & recovery (GPT-DEV-038)")
    parser.add_argument("--state-dir", default=str(default_state_dir()), help="queue/handoff state folder")
    parser.add_argument("--worker-dir", default="", help="worker work folder (logs/); omit to skip")
    parser.add_argument("--backup-dir", default="", help="snapshot folder (default: <state-dir>/backups)")
    parser.add_argument("--keep", type=int, default=backup.DEFAULT_KEEP, help="number of snapshots to keep")
    parser.add_argument("--snapshot", action="store_true", help="create a snapshot only")
    parser.add_argument("--check", action="store_true", help="detect corrupt JSON only (no restore, no snapshot)")
    parser.add_argument("--recover", action="store_true", help="detect corruption and restore the latest good snapshot")
    parser.add_argument("--fail-closed", action="store_true", help="on corruption: write STOP file(s) instead of restoring")
    parser.add_argument("--json", action="store_true", help="print the JSON result (default)")
    args = parser.parse_args(argv)

    state_dir = Path(os.path.expandvars(os.path.expanduser(args.state_dir)))
    worker_dir: Path | None = None
    if args.worker_dir:
        worker_dir = Path(os.path.expandvars(os.path.expanduser(args.worker_dir)))
    elif not args.snapshot and not args.check:
        worker_dir = default_worker_dir()
        if worker_dir is not None and not worker_dir.is_dir():
            worker_dir = None
    backup_dir = Path(os.path.expandvars(os.path.expanduser(args.backup_dir))) if args.backup_dir else None

    try:
        if args.check:
            corrupt = backup.detect_corrupt(state_dir, worker_dir)
            result = {
                "ok": not corrupt,
                "action": "check",
                "state_dir": str(state_dir),
                "corrupted": corrupt,
                "status": "healthy" if not corrupt else "corrupt",
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if not corrupt else 3

        if args.recover:
            recovered = backup.recover(
                state_dir, worker_dir=worker_dir, backup_dir=backup_dir,
                fail_closed=args.fail_closed, keep=args.keep,
            )
            print(json.dumps({"action": "recover", "state_dir": str(state_dir), **recovered}, ensure_ascii=False, indent=2))
            if not recovered.get("ok"):
                return 3
            if not args.snapshot:
                return 0
            snap = backup.snapshot(state_dir, worker_dir=worker_dir, backup_dir=backup_dir, keep=args.keep)
            print(json.dumps({"action": "snapshot", **snap}, ensure_ascii=False, indent=2))
            return 0

        if args.snapshot:
            snap = backup.snapshot(state_dir, worker_dir=worker_dir, backup_dir=backup_dir, keep=args.keep)
            print(json.dumps({"action": "snapshot", "state_dir": str(state_dir), **snap}, ensure_ascii=False, indent=2))
            return 0

        # default combined pass: recover (if corrupt) then snapshot
        recovered = backup.recover(
            state_dir, worker_dir=worker_dir, backup_dir=backup_dir,
            fail_closed=args.fail_closed, keep=args.keep,
        )
        out: dict = {"action": "pass", "state_dir": str(state_dir), "recover": recovered}
        if not recovered.get("ok"):
            out["ok"] = False
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 3
        snap = backup.snapshot(state_dir, worker_dir=worker_dir, backup_dir=backup_dir, keep=args.keep)
        out["snapshot"] = snap
        out["ok"] = True
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except (OSError, backup.BackupError) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__ + ": " + str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
