"""Windows autostart task XML + safe supervisor for 24h operation (GPT-DEV-038).

Two jobs, both non-admin and outbound-only:

1. ``build_task_xml()`` / ``validate_task_xml()`` produce and verify the
   Task Scheduler XML used by ``scripts/register_autostart.ps1``.  One per-user
   task (``LogonType=InteractiveToken``, ``RunLevel=LeastPrivilege``) runs at
   logon after a short delay and then repeats every N minutes (default 5) as a
   watchdog.  ``MultipleInstancesPolicy=IgnoreNew`` makes a repeat while the
   previous run is still active a no-op.  The task only invokes
   ``python -m worker.autostart --run``; it never elevates and opens no port.

2. ``Supervisor`` is the safe restart wrapper.  One run of the task:

   * honours the worker ``STOP`` file immediately (no start, no restart);
   * takes a single-instance lock (``autostart.lock``) so a watchdog repeat
     cannot start a second worker (stale locks are reclaimed);
   * starts one worker subprocess and waits for it;
   * on an abnormal exit restarts at most ``max_restarts`` times within
     ``window_seconds`` with capped backoff, and after that **stops** —
     writes the ``STOP`` file (circuit open) instead of looping forever;
   * exits 0 on a normal exit or STOP.

Nothing here was run against the real Windows PC: tests inject the spawn
callable and clock.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from lab import stop_state as _stop_state

TASK_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
DEFAULT_TASK_NAME = "AiLabWorker"
DEFAULT_INTERVAL_MINUTES = 5
DEFAULT_LOGON_DELAY_SECONDS = 30
DEFAULT_MAX_RESTARTS = 5
DEFAULT_WINDOW_SECONDS = 3600
DEFAULT_BACKOFF_SECONDS = (5, 15, 45)
LOCK_FILENAME = "autostart.lock"
HISTORY_FILENAME = "autostart_restarts.json"
STOP_FILENAME = "STOP"
LOG_FILENAME = os.path.join("logs", "autostart.jsonl")
# A 24h worker legitimately runs for hours: the task definition must NOT carry a
# finite execution limit, or Task Scheduler hard-kills the supervisor (and its
# child) mid-run.  Runaway protection is the Supervisor's own bounded restarts.
EXECUTION_TIME_LIMIT = "PT0S"


class AutostartError(RuntimeError):
    """Invalid planning input or unsafe task definition."""


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def build_task_xml(
    *,
    task_name: str = DEFAULT_TASK_NAME,
    python_exe: str = "pythonw.exe",
    config_path: str,
    work_dir: str,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    logon_delay_seconds: int = DEFAULT_LOGON_DELAY_SECONDS,
) -> str:
    """Return per-user (non-admin) Task Scheduler XML for the autostart watchdog."""
    if not task_name or not all(ch.isalnum() or ch in "._-" for ch in task_name):
        raise AutostartError("task_name must be letters/digits/._-")
    if not str(config_path).strip() or not str(work_dir).strip():
        raise AutostartError("config_path and work_dir are required")
    if not (1 <= int(interval_minutes) <= 1440):
        raise AutostartError("interval_minutes must be between 1 and 1440")
    if not (0 <= int(logon_delay_seconds) <= 3600):
        raise AutostartError("logon_delay_seconds must be between 0 and 3600")
    interval = f"PT{int(interval_minutes)}M"
    delay = f"PT{int(logon_delay_seconds)}S"

    def xml_escape(value: str) -> str:
        return (
            str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        )

    arguments = f'-m worker.autostart --run --work-dir "{work_dir}" --config "{config_path}"'
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        f'<Task version="1.2" xmlns="{TASK_NS}">\n'
        "  <RegistrationInfo>\n"
        "    <Description>AiLabWorker autostart watchdog (per-user, non-admin, outbound only, STOP aware)</Description>\n"
        f"    <URI>\\{xml_escape(task_name)}</URI>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        "    <LogonTrigger>\n"
        "      <Enabled>true</Enabled>\n"
        f"      <Delay>{delay}</Delay>\n"
        "      <Repetition>\n"
        f"        <Interval>{interval}</Interval>\n"
        "        <StopAtDurationEnd>false</StopAtDurationEnd>\n"
        "      </Repetition>\n"
        "    </LogonTrigger>\n"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <IdleSettings>\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\n"
        "      <RestartOnIdle>false</RestartOnIdle>\n"
        "    </IdleSettings>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
        "    <WakeToRun>false</WakeToRun>\n"
        f"    <ExecutionTimeLimit>{EXECUTION_TIME_LIMIT}</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{xml_escape(python_exe)}</Command>\n"
        f"      <Arguments>{xml_escape(arguments)}</Arguments>\n"
        f"      <WorkingDirectory>{xml_escape(work_dir)}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def validate_task_xml(xml_text: str) -> dict[str, Any]:
    """Verify the generated XML is a safe, non-admin per-user task definition."""
    problems: list[str] = []
    try:
        root = ET.fromstring(xml_text.strip())
    except ET.ParseError as exc:
        raise AutostartError("invalid task XML: " + str(exc)) from exc
    ns = {"t": TASK_NS}

    def text_of(path: str) -> str:
        node = root.find(path, ns)
        return (node.text or "").strip() if node is not None else ""

    if root.tag != "{" + TASK_NS + "}Task":
        problems.append("root element is not Task")
    run_level = text_of(".//t:Principals/t:Principal/t:RunLevel")
    if run_level != "LeastPrivilege":
        problems.append("RunLevel must be LeastPrivilege (non-admin)")
    if "HighestAvailable" in xml_text:
        problems.append("HighestAvailable is forbidden (admin elevation)")
    logon_type = text_of(".//t:Principals/t:Principal/t:LogonType")
    if logon_type != "InteractiveToken":
        problems.append("LogonType must be InteractiveToken (current user, no stored password)")
    interval = text_of(".//t:LogonTrigger/t:Repetition/t:Interval")
    if not interval.startswith("PT") or not interval.endswith("M"):
        problems.append("LogonTrigger repetition interval missing or not PT<n>M")
    if text_of(".//t:MultipleInstancesPolicy") != "IgnoreNew":
        problems.append("MultipleInstancesPolicy must be IgnoreNew")
    execution_limit = text_of(".//t:Settings/t:ExecutionTimeLimit")
    if execution_limit != EXECUTION_TIME_LIMIT:
        problems.append("ExecutionTimeLimit must be PT0S (unlimited) for 24h operation; a finite limit kills the worker mid-run")
    command = text_of(".//t:Actions/t:Exec/t:Command")
    arguments = text_of(".//t:Actions/t:Exec/t:Arguments")
    if not command:
        problems.append("Exec Command missing")
    if "worker.autostart" not in arguments or "--run" not in arguments:
        problems.append("Arguments must run worker.autostart --run")
    if "--dry-run" in arguments or "--task-xml" in arguments:
        problems.append("Arguments must not contain planning flags")
    if problems:
        raise AutostartError("unsafe task XML: " + "; ".join(problems))
    return {
        "ok": True,
        "run_level": run_level,
        "logon_type": logon_type,
        "interval": interval,
        "multiple_instances": "IgnoreNew",
        "execution_time_limit": execution_limit,
        "command": command,
        "arguments_present": True,
    }


# ---------------------------------------------------------------------------
# Supervisor: single-instance lock + bounded restarts
# ---------------------------------------------------------------------------
def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def stop_present(work_dir: str | os.PathLike) -> bool:
    """Fail-closed STOP check: ``<work_dir>/STOP`` or its temp-dir fallback.

    PKL1-RP-OPS-001: the fallback marker written when the state dir was
    read-only is honoured after a restart, a damaged/odd STOP entry still
    counts, and a stat error other than “not found” is treated as STOP.
    """
    return _stop_state.stop_present(work_dir)


def acquire_lock(
    work_dir: str | os.PathLike,
    *,
    now: float | None = None,
    stale_seconds: float = 900.0,
    pid_alive: Callable[[int], bool] = _pid_alive,
) -> dict[str, Any]:
    """Take the single-instance lock.

    Returns ``{acquired, reason, stale_reclaimed}``.

    Rule (GPT-DEV-039): a lock whose owner process is **still alive** always wins,
    no matter how old it is — a 24h worker run easily exceeds ``stale_seconds``,
    and reclaiming a live lock would start a second worker.  Only a dead PID is
    reclaimed at once; an unreadable lock is reclaimed only after ``stale_seconds``.
    """
    folder = Path(work_dir)
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = folder / LOCK_FILENAME
    epoch = float(now if now is not None else time.time())
    reclaimed = False
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing: dict[str, Any] = {}
        try:
            existing = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        try:
            started = float(existing.get("at") or 0)
        except (TypeError, ValueError):
            started = 0.0
        raw_pid = existing.get("pid")
        try:
            pid = int(raw_pid) if raw_pid is not None and str(raw_pid).strip().isdigit() else 0
        except (TypeError, ValueError):
            pid = 0
        if started <= 0:
            # no usable timestamp: fall back to the lock file's own mtime
            try:
                started = lock_path.stat().st_mtime
            except OSError:
                started = epoch
        age = epoch - started
        alive = bool(pid) and pid_alive(pid)
        if alive:
            # live owner wins regardless of age: never start a second worker
            return {
                "acquired": False,
                "reason": "already_running",
                "pid": pid,
                "age_seconds": round(age, 1),
                "stale_reclaimed": False,
            }
        if not pid and 0 <= age <= stale_seconds:
            # unreadable (or just-created) lock: do not steal it inside one window
            return {
                "acquired": False,
                "reason": "lock_unreadable",
                "pid": 0,
                "age_seconds": round(age, 1),
                "stale_reclaimed": False,
            }
        # dead PID or an old unreadable lock -> reclaim
        try:
            lock_path.unlink()
        except OSError:
            pass
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError:
            return {"acquired": False, "reason": "lock_race", "stale_reclaimed": False}
        reclaimed = True
    payload = json.dumps({"pid": os.getpid(), "at": epoch, "created_at": _iso(epoch)}, ensure_ascii=False)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    return {"acquired": True, "reason": "ok", "pid": os.getpid(), "stale_reclaimed": reclaimed}


def release_lock(work_dir: str | os.PathLike) -> bool:
    lock_path = Path(work_dir) / LOCK_FILENAME
    try:
        lock_path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Structured log: append-only JSONL with secret masking (0 tokens in logs)
# ---------------------------------------------------------------------------
REDACTED = "[REDACTED]"
_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|bearer|cookie|credential)", re.I
)
_SECRET_VALUE_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]{8,}|(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-]))"
)


def mask_text(value: Any) -> str:
    """Redact token-shaped substrings from free text before it reaches a log."""
    return _SECRET_VALUE_RE.sub(REDACTED, str(value))


def mask_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Redact secret-named keys and token-shaped values (worker tokens never logged)."""
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        if _SECRET_KEY_RE.search(str(key)):
            clean[str(key)] = REDACTED
        elif isinstance(value, str):
            clean[str(key)] = mask_text(value)
        elif isinstance(value, (int, float, bool)) or value is None:
            clean[str(key)] = value
        else:
            clean[str(key)] = mask_text(json.dumps(value, ensure_ascii=False, default=str))
    return clean


def append_log(
    work_dir: str | os.PathLike,
    event: str,
    *,
    now: float | None = None,
    **fields: Any,
) -> Path:
    """Append one masked JSON line to ``logs/autostart.jsonl`` (never raises)."""
    folder = Path(work_dir)
    path = folder / LOG_FILENAME
    epoch = float(now if now is not None else time.time())
    entry: dict[str, Any] = {
        "ts": epoch,
        "ts_iso": _iso(epoch),
        "event": str(event)[:80],
        "component": "worker.autostart",
    }
    entry.update(mask_fields(fields))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass
    return path


def tail_log(work_dir: str | os.PathLike, *, limit: int = 20) -> list[dict[str, Any]]:
    path = Path(work_dir) / LOG_FILENAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for line in lines[-max(0, int(limit)):]:
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            items.append(parsed)
    return items


def _load_history(work_dir: Path) -> list[dict[str, Any]]:
    path = work_dir / HISTORY_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _save_history(work_dir: Path, items: list[dict[str, Any]]) -> None:
    path = work_dir / HISTORY_FILENAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def recent_restarts(work_dir: str | os.PathLike, *, now: float, window_seconds: float) -> list[dict[str, Any]]:
    cutoff = float(now) - float(window_seconds)
    return [item for item in _load_history(Path(work_dir)) if float(item.get("at") or 0) >= cutoff]


def record_restart(work_dir: str | os.PathLike, *, now: float, reason: str, window_seconds: float = DEFAULT_WINDOW_SECONDS) -> list[dict[str, Any]]:
    folder = Path(work_dir)
    folder.mkdir(parents=True, exist_ok=True)
    cutoff = float(now) - float(window_seconds)
    history = [item for item in _load_history(folder) if float(item.get("at") or 0) >= cutoff]
    history.append({"at": float(now), "at_iso": _iso(now), "reason": str(reason)[:200]})
    _save_history(folder, history)
    return history


class Supervisor:
    """Bounded safe-restart supervisor for one worker process."""

    def __init__(
        self,
        work_dir: str | os.PathLike,
        config_path: str | os.PathLike,
        *,
        spawn: Callable[[], int] | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
        max_restarts: int = DEFAULT_MAX_RESTARTS,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        backoff_seconds: tuple[float, ...] = DEFAULT_BACKOFF_SECONDS,
        stale_seconds: float = 900.0,
        python_exe: str | None = None,
    ) -> None:
        self.work_dir = Path(work_dir)
        self.config_path = Path(config_path)
        self.sleep = sleep or time.sleep
        self.clock = clock or time.time
        self.max_restarts = int(max_restarts)
        self.window_seconds = float(window_seconds)
        self.backoff_seconds = tuple(float(v) for v in backoff_seconds) or (5.0,)
        self.stale_seconds = float(stale_seconds)
        self.python_exe = python_exe or sys.executable
        self._spawn = spawn or self._default_spawn

    def _default_spawn(self) -> int:
        command = [self.python_exe, "-m", "worker.local_worker", "--config", str(self.config_path)]
        child = subprocess.Popen(command, cwd=str(self.work_dir))
        return int(child.wait())

    def _write_stop(self, reason: str) -> Path:
        path = self.work_dir / STOP_FILENAME
        self.work_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": _iso(self.clock()), "reason": reason}, ensure_ascii=False), encoding="utf-8")
        return path

    def _log(self, event: str, **fields: Any) -> None:
        append_log(self.work_dir, event, now=self.clock(), **fields)

    def run(self) -> dict[str, Any]:
        """Run the supervised loop once (returns a JSON-friendly summary)."""
        if stop_present(self.work_dir):
            self._log("supervisor_stopped", action="stopped", reason="STOP file present")
            return {"ok": True, "action": "stopped", "starts": 0, "restarts": 0, "reason": "STOP file present"}
        lock = acquire_lock(self.work_dir, now=self.clock(), stale_seconds=self.stale_seconds)
        if not lock.get("acquired"):
            self._log("supervisor_already_running", reason=lock.get("reason"), owner_pid=lock.get("pid"))
            return {"ok": True, "action": "already_running", "starts": 0, "restarts": 0, "reason": lock.get("reason")}
        starts = 0
        restarts = 0
        exit_code: int | None = None
        self._log("supervisor_started", action="started", stale_reclaimed=lock.get("stale_reclaimed", False))
        try:
            while True:
                if stop_present(self.work_dir):
                    break
                starts += 1
                self._log("worker_spawn", start=starts)
                exit_code = int(self._spawn())
                self._log("worker_exit", start=starts, exit_code=exit_code)
                if exit_code == 0 or stop_present(self.work_dir):
                    break
                now = self.clock()
                history = record_restart(self.work_dir, now=now, reason=f"exit_code={exit_code}", window_seconds=self.window_seconds)
                if len(history) > self.max_restarts:
                    self._write_stop("autostart circuit open: restart limit reached")
                    self._log(
                        "circuit_open",
                        exit_code=exit_code,
                        restarts_in_window=len(history),
                        restart_limit=self.max_restarts,
                        window_seconds=int(self.window_seconds),
                    )
                    return {
                        "ok": False,
                        "action": "circuit_open",
                        "starts": starts,
                        "restarts": restarts,
                        "exit_code": exit_code,
                        "reason": f"{len(history)} restarts within {int(self.window_seconds)}s",
                        "stop_file": str(self.work_dir / STOP_FILENAME),
                    }
                restarts += 1
                delay = self.backoff_seconds[min(restarts - 1, len(self.backoff_seconds) - 1)]
                self._log("restart_scheduled", restart=restarts, delay_seconds=delay, exit_code=exit_code)
                self.sleep(delay)
            self._log("supervisor_exited", starts=starts, restarts=restarts, exit_code=exit_code)
            return {"ok": True, "action": "exited", "starts": starts, "restarts": restarts, "exit_code": exit_code}
        finally:
            release_lock(self.work_dir)


def plan_dry_run(
    *,
    work_dir: str,
    config_path: str,
    task_name: str = DEFAULT_TASK_NAME,
    python_exe: str = "pythonw.exe",
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
) -> dict[str, Any]:
    """Describe what registration would do without touching Task Scheduler or starting anything."""
    xml = build_task_xml(
        task_name=task_name, python_exe=python_exe, config_path=config_path,
        work_dir=work_dir, interval_minutes=interval_minutes,
    )
    validated = validate_task_xml(xml)
    return {
        "ok": True,
        "dry_run": True,
        "task_name": task_name,
        "interval_minutes": int(interval_minutes),
        "work_dir": work_dir,
        "config_path": config_path,
        "stop_file_present": stop_present(work_dir) if work_dir else False,
        "xml_valid": validated.get("ok", False),
        "validation": validated,
        "xml_chars": len(xml),
        "planned": [
            "generate per-user Task Scheduler XML (InteractiveToken, LeastPrivilege, IgnoreNew)",
            f"register with schtasks.exe /Create /TN {task_name} /XML <file> /F (no admin, no elevation)",
            "task runs: pythonw.exe -m worker.autostart --run --work-dir <work_dir> --config <config>",
            "watchdog repeats every %d minutes; an active supervisor is a no-op (single-instance lock)" % int(interval_minutes),
        ],
    }


def status_report(
    work_dir: str | os.PathLike,
    *,
    now: float | None = None,
    max_restarts: int = DEFAULT_MAX_RESTARTS,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    pid_alive: Callable[[int], bool] = _pid_alive,
) -> dict[str, Any]:
    """Read-only state of the autostart layer (no start, no change).

    Used by the operator pre-check and by the independent failure-injection
    contract (GPT-DEV-040) to observe STOP / lock / restart history without
    touching the worker.
    """
    folder = Path(work_dir)
    epoch = float(now if now is not None else time.time())
    lock_path = folder / LOCK_FILENAME
    lock: dict[str, Any] = {"present": lock_path.exists(), "pid": 0, "alive": False, "age_seconds": None}
    if lock["present"]:
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        if isinstance(data, dict):
            raw_pid = data.get("pid")
            try:
                pid = int(raw_pid) if raw_pid is not None and str(raw_pid).strip().isdigit() else 0
            except (TypeError, ValueError):
                pid = 0
            try:
                started = float(data.get("at") or 0)
            except (TypeError, ValueError):
                started = 0.0
            lock["pid"] = pid
            lock["alive"] = bool(pid) and pid_alive(pid)
            lock["age_seconds"] = round(epoch - started, 1) if started else None
    stop = stop_present(folder)
    stop_detail = _stop_state.stop_status(folder)
    stop_reason = ""
    if stop:
        stop_reason = str(stop_detail.get("detail") or "")
        if not stop_reason:
            try:
                raw = json.loads((folder / STOP_FILENAME).read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    stop_reason = str(raw.get("reason") or "")
            except (OSError, json.JSONDecodeError):
                stop_reason = ""
    recent = recent_restarts(folder, now=epoch, window_seconds=window_seconds)
    return {
        "ok": True,
        "work_dir": str(folder),
        "stop_present": stop,
        "stop_reason": mask_text(stop_reason),
        "stop_detail": {
            "present": bool(stop_detail.get("present")),
            "fallback_present": bool(stop_detail.get("fallback_present")),
            "unreadable": bool(stop_detail.get("unreadable")),
            "reason": str(stop_detail.get("reason") or ""),
        },
        "lock": lock,
        "restarts_in_window": len(recent),
        "restart_limit": int(max_restarts),
        "window_seconds": int(window_seconds),
        "circuit_open": len(recent) > int(max_restarts),
        "log_path": str(folder / LOG_FILENAME),
        "log_tail": tail_log(folder, limit=5),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AiLabWorker autostart task XML + safe supervisor (GPT-DEV-038)")
    parser.add_argument("--run", action="store_true", help="run the safe supervisor loop")
    parser.add_argument("--status", action="store_true", help="print autostart state (STOP/lock/restarts), no changes")
    parser.add_argument("--dry-run", action="store_true", help="print planned actions + validation (no changes)")
    parser.add_argument("--task-xml", action="store_true", help="write the Task Scheduler XML to --xml-out")
    parser.add_argument("--xml-out", default="", help="path to write the generated XML")
    parser.add_argument("--work-dir", default=os.path.join(os.environ.get("LOCALAPPDATA", ""), "AiLabWorker") if os.environ.get("LOCALAPPDATA") else str(Path.home() / ".ai-lab-worker"))
    parser.add_argument("--config", default="", help="path to worker config.json")
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--python-exe", default="pythonw.exe")
    parser.add_argument("--interval-minutes", type=int, default=DEFAULT_INTERVAL_MINUTES)
    parser.add_argument("--max-restarts", type=int, default=DEFAULT_MAX_RESTARTS)
    parser.add_argument("--window-seconds", type=float, default=DEFAULT_WINDOW_SECONDS)
    args = parser.parse_args(argv)

    work_dir = args.work_dir
    config_path = args.config or os.path.join(work_dir, "config.json")

    try:
        if args.task_xml:
            xml = build_task_xml(
                task_name=args.task_name, python_exe=args.python_exe, config_path=config_path,
                work_dir=work_dir, interval_minutes=args.interval_minutes,
            )
            validated = validate_task_xml(xml)
            out_path = Path(args.xml_out) if args.xml_out else Path(work_dir) / "autostart_task.xml"
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(xml, encoding="utf-8")
            print(json.dumps({"ok": True, "xml_out": str(out_path), "validation": validated}, ensure_ascii=False, indent=2))
            return 0
        if args.dry_run:
            print(json.dumps(plan_dry_run(
                work_dir=work_dir, config_path=config_path, task_name=args.task_name,
                python_exe=args.python_exe, interval_minutes=args.interval_minutes,
            ), ensure_ascii=False, indent=2))
            return 0
        if args.status:
            report = status_report(
                work_dir, max_restarts=args.max_restarts, window_seconds=args.window_seconds
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            # 0 = ready to run, 3 = STOP active (paused), 4 = another instance holds the lock
            if report["stop_present"]:
                return 3
            if report["lock"]["present"] and report["lock"]["alive"]:
                return 4
            return 0
        if args.run:
            supervisor = Supervisor(
                work_dir, config_path, max_restarts=args.max_restarts, window_seconds=args.window_seconds,
                python_exe=args.python_exe if args.python_exe != "pythonw.exe" else sys.executable,
            )
            result = supervisor.run()
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get("ok") else 1
        parser.print_help()
        return 2
    except AutostartError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
