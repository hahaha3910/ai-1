"""Durable, fail-closed STOP marker state shared by every loop (PKL1-RP-OPS-001).

The 24h operation layers each had their own STOP check:

* ``lab/queue_server.QueueStore.stop_requested`` -> ``<state_dir>/STOP`` exists,
* ``worker/autostart.stop_present`` -> ``<work_dir>/STOP`` exists,
* ``worker/local_worker.Worker.is_stopped`` -> ``<work_dir>/<stop_file>`` exists,
* ``lab/orchestrator.Orchestrator.is_stopped`` -> the checks above plus an
  in-memory flag.

Two holes survived that:

1. **The temp-dir fallback STOP was write-only.**  When the state dir is
   read-only/full, ``worker.backup.write_stop_files`` writes
   ``<temp>/ai-lab-STOP-<sha256(state_dir)[:16]>.json`` instead.  A restarted
   process only looked at ``<state_dir>/STOP``, so the halt was forgotten on
   the very next start (fail-open).  ``PKL3-RP-008`` N8 recommended treating the
   fallback as a STOP marker (``stop_marker_present(state_dir)``) and clearing
   both files together on resume (R5/R6).
2. **``Path.exists()`` swallows permission errors.**  ``Path.exists()`` returns
   ``False`` for ``PermissionError``/``OSError``, so an unreadable state dir or
   an ACL fault looked exactly like "no STOP file" and the loop kept running.
   Anything other than "the entry truly does not exist" is now STOP.

Rules enforced here (standard library only, no network, no writes outside the
state dir / OS temp dir):

* a STOP marker counts when **any** directory entry named ``STOP`` exists —
  regular file, directory, dangling symlink, or a file whose JSON content is
  damaged (a damaged STOP is still a STOP, never "no STOP");
* a ``stat`` failure other than ``FileNotFoundError`` is fail-closed STOP;
* the OS-temp fallback marker derived from ``state_dir`` counts as STOP too;
* resume must clear both markers (``clear_stop_markers``), and a failure to
  clear is reported, never silently treated as resumed.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

STOP_FILENAME = "STOP"
STOP_FALLBACK_PREFIX = "ai-lab-STOP-"

__all__ = [
    "STOP_FILENAME",
    "STOP_FALLBACK_PREFIX",
    "stop_fallback_path",
    "stop_status",
    "stop_present",
    "clear_stop_markers",
    "write_stop_files",
    "write_marker",
    "marker_path_present",
    "marker_reason",
]


def stop_fallback_path(state_dir: str | os.PathLike) -> Path:
    """Temp-dir STOP marker used when the state dir itself is unwritable.

    The name is derived from the resolved state dir path so the trace can be
    traced back to it, and it stays inside the OS temp dir (no personal data).
    """
    resolved = str(Path(state_dir).resolve())
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / (STOP_FALLBACK_PREFIX + digest + ".json")


def _lstat(path: Path) -> tuple[str, str]:
    """Return ``(status, detail)`` with status ``present|missing|unreadable``.

    ``missing`` is returned only for a genuine ``FileNotFoundError`` (or
    ``NotADirectoryError`` from a missing parent chain is *not* missing: an
    ancestor being a file is an abnormal state and stays fail-closed).
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "missing", ""
    except NotADirectoryError:
        return "unreadable", "NotADirectoryError"
    except OSError as exc:  # PermissionError, EACCES, ELOOP, EIO ...
        return "unreadable", type(exc).__name__
    return "present", ""


def marker_reason(path: Path) -> str:
    """Best-effort STOP reason text; read errors never turn STOP into "no STOP"."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return type(exc).__name__
    except UnicodeDecodeError:
        return "undecodable"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()[:120] or "corrupt_stop_marker"
    if isinstance(data, dict):
        return str(data.get("reason") or "")[:120]
    return "non_object_stop_marker"


def marker_path_present(path: str | os.PathLike) -> bool:
    """Fail-closed presence check for one marker path (PKL3-RP-043 STOP-17).

    Only a genuine ``FileNotFoundError`` means "no marker"; an entry that is
    present (regular file, directory, dangling symlink, damaged content) or a
    stat failure (permission/ACL error) all count as a marker.
    """
    status, _detail = _lstat(Path(path))
    return status != "missing"


def stop_status(
    work_dir: str | os.PathLike,
    *,
    fallback_key: str | os.PathLike | None = None,
    extra_markers: Iterable[str | os.PathLike] = (),
) -> dict[str, Any]:
    """Return the fail-closed STOP status for ``work_dir``.

    ``fallback_key`` is the state dir the temp-dir fallback marker is derived
    from; it defaults to ``work_dir`` itself.  The fallback is always consulted
    so a process that restarted after a read-only-dir halt still sees STOP.
    ``extra_markers`` are additional marker paths (for example the worker's
    custom ``config.stop_file`` such as ``HALT``); they follow the same
    fail-closed rule as the canonical ``STOP``.
    """
    folder = Path(work_dir)
    stop_path = folder / STOP_FILENAME
    fallback = stop_fallback_path(fallback_key if fallback_key is not None else folder)
    extra_paths: list[Path] = []
    for item in extra_markers or ():
        candidate = Path(item)
        if candidate in (stop_path, fallback) or candidate in extra_paths:
            continue
        extra_paths.append(candidate)
    result: dict[str, Any] = {
        "stop": False,
        "present": False,
        "fallback_present": False,
        "extra_present": False,
        "extra_markers": [str(path) for path in extra_paths],
        "unreadable": False,
        "path": str(stop_path),
        "fallback_path": str(fallback),
        "reason": "",
        "detail": "",
    }
    status, detail = _lstat(stop_path)
    if status == "present":
        result["present"] = True
        result["stop"] = True
        result["reason"] = "stop_file_present"
    elif status == "unreadable":
        result["unreadable"] = True
        result["stop"] = True
        result["reason"] = "stop_stat_failed:" + detail

    for extra_path in extra_paths:
        ex_status, ex_detail = _lstat(extra_path)
        if ex_status == "present":
            result["extra_present"] = True
            result["stop"] = True
            if not result["reason"]:
                result["reason"] = "custom_stop_file_present"
        elif ex_status == "unreadable":
            result["unreadable"] = True
            result["stop"] = True
            if not result["reason"]:
                result["reason"] = "custom_stop_stat_failed:" + ex_detail

    fb_status, fb_detail = _lstat(fallback)
    if fb_status == "present":
        result["fallback_present"] = True
        result["stop"] = True
        if not result["reason"]:
            result["reason"] = "stop_fallback_present"
    elif fb_status == "unreadable":
        result["unreadable"] = True
        result["stop"] = True
        if not result["reason"]:
            result["reason"] = "stop_fallback_stat_failed:" + fb_detail

    if result["present"]:
        result["detail"] = marker_reason(stop_path)
    elif result["extra_present"]:
        for extra_path in extra_paths:
            if _lstat(extra_path)[0] == "present":
                result["detail"] = marker_reason(extra_path)
                break
    elif result["fallback_present"]:
        result["detail"] = marker_reason(fallback)
    return result


def stop_present(
    work_dir: str | os.PathLike,
    *,
    fallback_key: str | os.PathLike | None = None,
    extra_markers: Iterable[str | os.PathLike] = (),
) -> bool:
    """Fail-closed boolean form of :func:`stop_status`."""
    return bool(stop_status(work_dir, fallback_key=fallback_key, extra_markers=extra_markers)["stop"])


def clear_stop_markers(
    work_dir: str | os.PathLike,
    *,
    extra_dirs: Iterable[str | os.PathLike] = (),
    fallback_key: str | os.PathLike | None = None,
    extra_markers: Iterable[str | os.PathLike] = (),
) -> dict[str, Any]:
    """Remove STOP markers for a deliberate resume (both state and fallback).

    Resume is an operator action; it must clear the state-dir ``STOP``, any
    extra worker dir ``STOP``, custom marker paths (``extra_markers``) and the
    temp-dir fallback marker together, or a hidden temp STOP would keep the
    next started process halted.  Failures are reported in ``failed`` (``ok``
    is False) instead of pretending to resume.
    """
    targets: list[Path] = [Path(work_dir) / STOP_FILENAME]
    for extra in extra_dirs:
        candidate = Path(extra) / STOP_FILENAME
        if candidate not in targets:
            targets.append(candidate)
    for extra_marker in extra_markers:
        candidate = Path(extra_marker)
        if candidate not in targets:
            targets.append(candidate)
    fallback = stop_fallback_path(fallback_key if fallback_key is not None else work_dir)
    if fallback not in targets:
        targets.append(fallback)
    removed: list[str] = []
    failed: list[dict[str, str]] = []
    for target in targets:
        status, detail = _lstat(target)
        if status == "missing":
            continue
        if status == "unreadable":
            failed.append({"path": str(target), "error": detail})
            continue
        try:
            os.unlink(target)
        except OSError as exc:
            failed.append({"path": str(target), "error": type(exc).__name__})
            continue
        removed.append(str(target))
    return {"ok": not failed, "removed": removed, "failed": failed}


def _marker_payload(reason: str, source: str, *, now: float | None = None) -> dict[str, Any]:
    epoch = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    return {
        "at": datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds"),
        "reason": str(reason)[:200],
        "source": source,
    }


def write_marker(path: str | os.PathLike, reason: str, *, now: float | None = None) -> bool:
    """Atomically write one STOP marker unless an entry already exists there.

    An existing entry (regular file, directory, dangling symlink) already
    counts as STOP and is never overwritten or followed.  Returns True only
    when a new marker was written.
    """
    target = Path(path)
    status, _detail = _lstat(target)
    if status != "missing":
        return False
    try:
        _atomic_json(target, _marker_payload(reason, "stop_marker", now=now))
    except OSError:
        return False
    return True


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
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def write_stop_files(
    state_dir: str | os.PathLike,
    reason: str,
    worker_dir: str | os.PathLike | None = None,
    *,
    now: float | None = None,
) -> list[str]:
    """Write STOP marker file(s) so the queue server and the worker halt.

    The state dir ``STOP`` is written atomically; when that fails (read-only or
    full disk) a fallback marker is written under the OS temp dir instead and
    returned in the list, so the halt always leaves a trace somewhere
    (PKL1-RP-P0-04 N3).  The fallback is honoured by :func:`stop_status`, so a
    restarted process stays stopped.
    """
    written: list[str] = []
    payload = _marker_payload(reason, "backup_fail_closed", now=now)
    state_target = Path(state_dir) / STOP_FILENAME
    targets = [state_target]
    if worker_dir is not None:
        worker_target = Path(worker_dir) / STOP_FILENAME
        if worker_target != state_target:
            targets.append(worker_target)
    for target in targets:
        try:
            _atomic_json(target, payload)
            written.append(str(target))
        except OSError:
            continue
    if str(state_target) not in written:
        fallback = stop_fallback_path(state_dir)
        try:
            _atomic_json(
                fallback,
                {
                    **payload,
                    "source": "backup_fail_closed_fallback",
                    "intended_path": str(state_target),
                    "state_dir": str(Path(state_dir).resolve()),
                    "attempted": [str(item) for item in targets],
                },
            )
            written.append(str(fallback))
        except OSError:
            pass
    return written
