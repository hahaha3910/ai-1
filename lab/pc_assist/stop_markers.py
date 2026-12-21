"""Read-only custom STOP marker resolution for the D collector (PKL3-RP-059 F-04).

The canonical STOP sources of the collector are the session flag, the environment
variables (``PC_ASSIST_STOP`` / ``STOP``), the ``stop_checker`` callback and
``<work_dir>/STOP`` (+ OS-temp fallback), all handled by ``observer_poc.is_stop_active``.
The local worker additionally supports a custom ``config.stop_file`` (for example
``HALT``; ``worker.local_worker.resolve_stop_file``). This module closes that gap
without modifying ``observer_poc.py``:

* reads ``<work_dir>/config.json`` (read-only, size-bounded) for the ``stop_file``
  value and validates it with the same rule as the worker (absolute path used as-is,
  relative path anchored at ``work_dir``, ``..`` traversal rejected);
* always also honours the conventional secondary marker name ``HALT`` so a HALT
  marker stops the collector even when no ``config.json`` is reachable;
* any unreadable / corrupt / oversized / invalid config is fail-closed STOP.

The module is read-only: no file writes, no network, no OS capture calls, no raw text
retention (only marker names and safe reason codes are returned).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from lab import stop_state as _stop_state

CONFIG_FILENAME = "config.json"
DEFAULT_STOP_FILE = "STOP"
#: Conventional secondary STOP marker (worker config ``stop_file: "HALT"`` example).
SECONDARY_STOP_MARKERS: tuple[str, ...] = ("HALT",)
MAX_CONFIG_BYTES = 65536


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def normalize_work_dir(work_dir: Any) -> str | None:
    """Return the string form of a valid ``str``/``os.PathLike`` work directory.

    ``os.PathLike`` values (for example ``pathlib.Path``) are converted with
    ``os.fspath`` so a caller never falls back to the default work directory when a
    Path was supplied (PKL3-RP-063 P3-1 / F04-12). Returns ``None`` for unusable
    inputs (``fspath`` failure, non-``str`` result such as ``bytes``, blank text or
    control characters). Never touches the filesystem.
    """
    try:
        if isinstance(work_dir, os.PathLike):
            work_dir = os.fspath(work_dir)
    except Exception:
        return None
    if not isinstance(work_dir, str):
        return None
    stripped = work_dir.strip()
    if not stripped or _has_control_chars(stripped):
        return None
    return stripped


def resolve_stop_file_marker(work_dir: str, stop_file: Any) -> tuple[str | None, str | None]:
    """Resolve ``config.stop_file`` to a marker path (worker-compatible rule).

    Returns ``(resolved_path, error_code)``. An absolute path (POSIX or Windows drive)
    is used as-is; a relative path is anchored at ``work_dir``; ``..`` traversal and
    control characters are rejected. Never touches the filesystem.
    """
    if not isinstance(stop_file, str):
        return None, "INVALID_STOP_FILE"
    raw = stop_file.strip()
    if not raw or _has_control_chars(raw) or "\x00" in raw:
        return None, "INVALID_STOP_FILE"
    try:
        folder = os.path.abspath(os.path.expanduser(str(work_dir)))
    except Exception:
        return None, "INVALID_WORK_DIR"
    is_windows_abs = len(raw) > 2 and raw[1] == ":" and raw[2] in ("\\", "/")
    if os.path.isabs(raw) or is_windows_abs:
        return os.path.normpath(raw), None
    parts = raw.replace("\\", "/").split("/")
    if any(part == ".." for part in parts):
        return None, "STOP_FILE_OUTSIDE_WORK_DIR"
    return os.path.normpath(os.path.join(folder, raw)), None


def _read_config_stop_file(folder: str) -> dict[str, Any]:
    """Read ``<folder>/config.json`` for ``stop_file`` (read-only, fail-closed info)."""
    result: dict[str, Any] = {
        "config_present": False,
        "config_valid": True,
        "config_error": None,
        "stop_file": DEFAULT_STOP_FILE,
    }
    config_path = os.path.join(folder, CONFIG_FILENAME)
    try:
        os.lstat(config_path)
    except FileNotFoundError:
        return result
    except OSError:
        result.update(config_present=True, config_valid=False, config_error="CONFIG_STAT_FAILED")
        return result
    result["config_present"] = True
    try:
        if os.path.isdir(config_path):
            raise OSError("config path is a directory")
        with open(config_path, "rb") as handle:
            raw = handle.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        result.update(config_valid=False, config_error="CONFIG_UNREADABLE")
        return result
    if len(raw) > MAX_CONFIG_BYTES:
        result.update(config_valid=False, config_error="CONFIG_TOO_LARGE")
        return result
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        result.update(config_valid=False, config_error="CONFIG_CORRUPT")
        return result
    if not isinstance(data, dict):
        result.update(config_valid=False, config_error="CONFIG_NOT_OBJECT")
        return result
    if "stop_file" not in data:
        return result
    value = data.get("stop_file")
    if not isinstance(value, str) or not value.strip():
        result.update(config_valid=False, config_error="INVALID_STOP_FILE")
        return result
    result["stop_file"] = value.strip()
    return result


def custom_stop_status(work_dir: Any, *, extra_markers: Iterable[Any] = ()) -> dict[str, Any]:
    """Fail-closed status of custom STOP markers for ``work_dir`` (no canonical STOP).

    Checks (a) the configured ``config.stop_file`` when it is not the canonical
    ``STOP`` and (b) the conventional secondary marker ``HALT``, plus any explicit
    ``extra_markers``. Returns only safe codes, boolean flags and file names.
    """
    info: dict[str, Any] = {
        "active": False,
        "reason": "OK",
        "config_present": False,
        "config_valid": True,
        "config_error": None,
        "configured_stop_file": DEFAULT_STOP_FILE,
        "configured_stop_file_present": False,
        "present_markers": [],
        "markers_checked": [],
    }
    try:
        raw_dir = normalize_work_dir(work_dir)
        if raw_dir is None:
            info.update(active=True, reason="INVALID_WORK_DIR")
            return info
        folder = os.path.abspath(os.path.expanduser(raw_dir))
    except Exception:
        info.update(active=True, reason="INVALID_WORK_DIR")
        return info

    cfg = _read_config_stop_file(folder)
    info["config_present"] = bool(cfg["config_present"])
    info["config_valid"] = bool(cfg["config_valid"])
    info["config_error"] = cfg["config_error"]
    if not cfg["config_valid"]:
        info.update(active=True, reason=str(cfg["config_error"] or "CONFIG_INVALID"))
        return info

    resolved, error = resolve_stop_file_marker(folder, cfg["stop_file"])
    if error is not None or not resolved:
        info.update(active=True, reason=str(error or "INVALID_STOP_FILE"))
        return info
    info["configured_stop_file"] = os.path.basename(resolved) or str(cfg["stop_file"])

    canonical = os.path.normpath(os.path.join(folder, DEFAULT_STOP_FILE))
    markers: list[str] = []
    if os.path.normpath(resolved) != canonical:
        markers.append(os.path.normpath(resolved))
    for name in SECONDARY_STOP_MARKERS:
        candidate = os.path.normpath(os.path.join(folder, name))
        if candidate != canonical and candidate not in markers:
            markers.append(candidate)
    try:
        for extra in extra_markers or ():
            candidate = os.path.abspath(os.fspath(extra))
            if candidate != canonical and candidate not in markers:
                markers.append(candidate)
    except Exception:
        info.update(active=True, reason="INVALID_EXTRA_MARKER")
        return info

    info["markers_checked"] = [os.path.basename(path) for path in markers]
    present: list[str] = []
    configured_norm = os.path.normpath(resolved)
    for path in markers:
        try:
            is_present = bool(_stop_state.marker_path_present(Path(path)))
        except Exception:
            is_present = True  # fail-closed
        if is_present:
            present.append(os.path.basename(path))
            if os.path.normpath(path) == configured_norm:
                info["configured_stop_file_present"] = True
    info["present_markers"] = present
    if present:
        info["active"] = True
        info["reason"] = "CUSTOM_STOP_FILE_PRESENT"
    return info


def custom_stop_signal_active(work_dir: Any, *, extra_markers: Iterable[Any] = ()) -> bool:
    """Boolean fail-closed form of :func:`custom_stop_status`."""
    try:
        return bool(custom_stop_status(work_dir, extra_markers=extra_markers)["active"])
    except Exception:
        return True


__all__ = [
    "CONFIG_FILENAME",
    "DEFAULT_STOP_FILE",
    "MAX_CONFIG_BYTES",
    "SECONDARY_STOP_MARKERS",
    "custom_stop_signal_active",
    "custom_stop_status",
    "normalize_work_dir",
    "resolve_stop_file_marker",
]
