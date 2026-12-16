"""Google Sheets adapters for the AI R&D Lab.

The spreadsheet id is supplied only through configuration / environment
variables. This module contains no real spreadsheet ids, credentials or
account identifiers.
"""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .errors import LabError


class SheetsError(LabError):
    """Generic Sheets backend failure."""


class RateLimitError(SheetsError):
    """Google Sheets API returned 429 / rateLimitExceeded."""

    def __init__(self, message: str = "Google Sheets rate limit exceeded", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class SheetsAuthError(SheetsError):
    """The Google connection needs (re-)authentication."""


class SheetsPermissionDenied(SheetsError):
    """The connected account cannot access this spreadsheet."""


class SheetsNotFound(SheetsError):
    """The spreadsheet or tab was not found."""


@dataclass
class AppendResult:
    updated_range: str | None = None
    updated_rows: int = 1


class SheetsBackend(Protocol):
    def get_values(self, range_: str) -> list[list[str]]:
        ...

    def append_row(self, range_: str, values: list[str]) -> AppendResult:
        ...

    def update_values(self, range_: str, values: list[list[str]]) -> None:
        ...

    def clear_range(self, range_: str) -> None:
        ...


# --------------------------------------------------------------------------
# Range helpers (shared by the in-memory double and the gog adapter)
# --------------------------------------------------------------------------

_CELL_RE = re.compile(r"^\$?([A-Za-z]+)\$?(\d+)?$")


def _col_to_index(letters: str) -> int:
    value = 0
    for ch in letters.upper():
        value = value * 26 + (ord(ch) - ord("A") + 1)
    return value - 1


def _index_to_col(index: int) -> str:
    index += 1
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def _split_range(range_: str) -> tuple[str, str | None, str | None]:
    """Return ``(tab, start_cell, end_cell)`` for ``'TAB!A1:J40'`` style ranges."""
    if "!" in range_:
        tab, cell = range_.split("!", 1)
    else:
        tab, cell = range_, ""
    tab = tab.strip().strip("'")
    cell = cell.strip()
    if not cell:
        return tab, None, None
    if ":" in cell:
        start, end = cell.split(":", 1)
    else:
        start = end = cell
    return tab, start.strip() or None, end.strip() or None


def _parse_cell(cell: str | None) -> tuple[int | None, int | None]:
    if not cell:
        return None, None
    match = _CELL_RE.match(cell.replace(" ", ""))
    if not match:
        return None, None
    col = _col_to_index(match.group(1))
    row = int(match.group(2)) if match.group(2) else None
    return col, row


# --------------------------------------------------------------------------
# In-memory backend (tests, --demo)
# --------------------------------------------------------------------------

class MemorySheetsBackend:
    """In-memory stand-in for the Sheets API.

    Supports the subset of A1 notation used by the lab: whole tabs, row/column
    slices and single cells. It also records every call and can simulate
    failures so atomic-write rollback and 429 backoff can be tested.
    """

    def __init__(
        self,
        tabs: dict[str, list[list[str]]] | None = None,
        *,
        fail_append_tabs: set[str] | None = None,
        fail_append_after: int | None = None,
        fail_read_tabs: set[str] | None = None,
        rate_limit_reads_after: int | None = None,
        retry_after: float = 30.0,
    ) -> None:
        self.tabs: dict[str, list[list[str]]] = {
            name: [[("" if cell is None else str(cell)) for cell in row] for row in rows]
            for name, rows in (tabs or {}).items()
        }
        self.calls: list[tuple[str, str]] = []
        self.cleared_ranges: list[str] = []
        self.fail_append_tabs = set(fail_append_tabs or ())
        self.fail_append_after = fail_append_after
        self.fail_read_tabs = set(fail_read_tabs or ())
        self.rate_limit_reads_after = rate_limit_reads_after
        self.retry_after = retry_after
        self.read_count = 0
        self.append_count = 0

    # -- reads ----------------------------------------------------------
    def get_values(self, range_: str) -> list[list[str]]:
        self.calls.append(("get_values", range_))
        self.read_count += 1
        if self.rate_limit_reads_after is not None and self.read_count > self.rate_limit_reads_after:
            raise RateLimitError("simulated 429 rateLimitExceeded", retry_after=self.retry_after)
        tab, start_cell, end_cell = _split_range(range_)
        if tab in self.fail_read_tabs:
            raise SheetsError(f"simulated read failure for tab {tab}")
        rows = self.tabs.get(tab, [])
        start_col, start_row = _parse_cell(start_cell)
        end_col, end_row = _parse_cell(end_cell)
        first_row = (start_row or 1) - 1
        last_row = end_row if end_row is not None else len(rows)
        sliced: list[list[str]] = []
        for row in rows[first_row:last_row]:
            if start_col is None and end_col is None:
                sliced.append(list(row))
            else:
                left = start_col or 0
                right = (end_col + 1) if end_col is not None else None
                sliced.append(list(row[left:right]))
        return sliced

    # -- writes ---------------------------------------------------------
    def _logical_last_row(self, rows: list[list[str]]) -> int:
        last = 0
        for idx, row in enumerate(rows, start=1):
            if any(str(cell).strip() for cell in row):
                last = idx
        return last

    def append_row(self, range_: str, values: list[str]) -> AppendResult:
        self.calls.append(("append_row", range_))
        self.append_count += 1
        if self.fail_append_after is not None and self.append_count > self.fail_append_after:
            raise SheetsError("simulated append failure")
        tab, _, _ = _split_range(range_)
        if tab in self.fail_append_tabs:
            raise SheetsError(f"simulated append failure for tab {tab}")
        rows = self.tabs.setdefault(tab, [])
        row_values = [("" if v is None else str(v)) for v in values]
        insert_at = self._logical_last_row(rows) + 1
        while len(rows) < insert_at - 1:
            rows.append([])
        if len(rows) == insert_at - 1:
            rows.append(row_values)
        else:
            rows[insert_at - 1] = row_values
        width = max(len(row_values), 1)
        updated = f"{tab}!A{insert_at}:{_index_to_col(width - 1)}{insert_at}"
        return AppendResult(updated_range=updated, updated_rows=1)

    def update_values(self, range_: str, values: list[list[str]]) -> None:
        self.calls.append(("update_values", range_))
        tab, start_cell, _ = _split_range(range_)
        start_col, start_row = _parse_cell(start_cell)
        col0 = start_col or 0
        row0 = (start_row or 1) - 1
        rows = self.tabs.setdefault(tab, [])
        for r_offset, row in enumerate(values):
            target_idx = row0 + r_offset
            while len(rows) <= target_idx:
                rows.append([])
            target_row = rows[target_idx]
            for c_offset, cell in enumerate(row):
                col_idx = col0 + c_offset
                while len(target_row) <= col_idx:
                    target_row.append("")
                target_row[col_idx] = "" if cell is None else str(cell)

    def clear_range(self, range_: str) -> None:
        self.calls.append(("clear_range", range_))
        self.cleared_ranges.append(range_)
        tab, start_cell, end_cell = _split_range(range_)
        rows = self.tabs.get(tab)
        if rows is None:
            return
        start_col, start_row = _parse_cell(start_cell)
        end_col, end_row = _parse_cell(end_cell)
        first = (start_row or 1) - 1
        last = (end_row if end_row is not None else len(rows)) - 1
        if start_col is None and end_col is None:
            for r_idx in range(first, min(last + 1, len(rows))):
                rows[r_idx] = ["" for _ in rows[r_idx]]
        else:
            left = start_col or 0
            right = end_col if end_col is not None else 10 ** 6
            for r_idx in range(first, min(last + 1, len(rows))):
                row = rows[r_idx]
                for c_idx in range(left, min(right + 1, len(row))):
                    row[c_idx] = ""
        # Drop trailing blank rows so the double behaves like a clean sheet table.
        while rows and not any(str(cell).strip() for cell in rows[-1]):
            rows.pop()

    # -- helpers for assertions -----------------------------------------
    def logical_rows(self, tab: str) -> list[list[str]]:
        rows = self.tabs.get(tab, [])
        return [list(row) for row in rows if any(str(cell).strip() for cell in row)]


# --------------------------------------------------------------------------
# Production backend: `gog` CLI (Google Workspace connection)
# --------------------------------------------------------------------------

def _find_first(data: Any, keys: tuple[str, ...]) -> Any:
    if isinstance(data, dict):
        for key in keys:
            if key in data and not isinstance(data[key], (dict, list)):
                return data[key]
        for value in data.values():
            found = _find_first(value, keys)
            if found is not None:
                return found
    elif isinstance(data, list):
        for item in data:
            found = _find_first(item, keys)
            if found is not None:
                return found
    return None


_RETRY_AFTER_RE = re.compile(
    r"(?:retry[\s\-_]?after|try again|retry in)[^\d]{0,20}(\d+(?:\.\d+)?)\s*(s\b|sec|seconds?)?",
    re.IGNORECASE,
)


def parse_retry_after(text: str) -> float | None:
    match = _RETRY_AFTER_RE.search(text or "")
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


class GogSheetsBackend:
    """Calls the ``gog`` CLI, which is signed in to the user's Google connection."""

    def __init__(
        self,
        sheet_id: str,
        *,
        gog_binary: str = "gog",
        timeout: float = 60.0,
        runner: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
    ) -> None:
        if not sheet_id or not str(sheet_id).strip():
            raise SheetsError("sheet_id is required (set AI_LAB_SHEET_ID)")
        self.sheet_id = str(sheet_id).strip()
        self.gog_binary = gog_binary or "gog"
        self.timeout = timeout
        self._runner = runner or self._subprocess_runner

    def _subprocess_runner(self, args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.gog_binary, *args],
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )

    @staticmethod
    def _extract_json(stdout: str) -> dict:
        text = unicodedata.normalize("NFKC", stdout or "")
        # Strip runtime untrusted-content wrapper markers if they are present.
        text = re.sub(r"<<<[^>\n]*>>>", "", text)
        text = re.sub(r"^Source:\s*\S+\s*$", "", text, flags=re.MULTILINE)
        text = text.lstrip("-\n \t")
        start = text.find("{")
        if start < 0:
            raise SheetsError(f"gog returned no JSON output: {(stdout or '')[:200]!r}")
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise SheetsError(f"gog returned invalid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise SheetsError("gog JSON output was not an object")
        return obj

    def _run(self, args: list[str], *, readonly: bool = False) -> dict:
        full_args = (["--readonly"] if readonly else []) + list(args)
        proc = self._runner(full_args)
        stdout = getattr(proc, "stdout", "") or ""
        stderr = getattr(proc, "stderr", "") or ""
        code = int(getattr(proc, "returncode", 0) or 0)
        combined = f"{stdout}\n{stderr}"
        try:
            envelope = self._extract_json(stdout)
        except SheetsError:
            envelope = None

        ok_flag = envelope.get("ok") if envelope is not None else None
        status = str(envelope.get("code") or "") if envelope is not None else ""
        message = str(envelope.get("message") or "") if envelope is not None else ""
        diagnostics = ""
        if envelope is not None:
            warnings = envelope.get("warnings") or []
            diagnostics = " ".join(
                str(item.get("message") or "") for item in warnings if isinstance(item, dict)
            )
        haystack = f"{combined}\n{message}\n{diagnostics}"
        lowered = haystack.lower()

        if code == 7 or status == "rate_limited" or "ratelimitexceeded" in lowered or (
            "429" in haystack and "rate" in lowered
        ):
            raise RateLimitError(
                message or "Google Sheets rate limit exceeded",
                retry_after=parse_retry_after(haystack),
            )
        if code == 4 or status == "auth_required":
            raise SheetsAuthError(message or "gog authentication required")
        if code == 6 or status == "permission_denied":
            raise SheetsPermissionDenied(message or "gog permission denied")
        if code == 5 or status == "not_found":
            raise SheetsNotFound(message or "Google Sheets resource not found")
        if code != 0 or ok_flag is False:
            raise SheetsError(message or diagnostics or f"gog failed (exit {code}): {combined[:300]}")
        return envelope if envelope is not None else {}

    def get_values(self, range_: str) -> list[list[str]]:
        envelope = self._run(["sheets", "get", self.sheet_id, range_, "--json"], readonly=True)
        data = envelope.get("data") or {}
        values = data.get("values") or []
        return [["" if cell is None else str(cell) for cell in row] for row in values]

    def append_row(self, range_: str, values: list[str]) -> AppendResult:
        payload = json.dumps([[("" if v is None else str(v)) for v in values]], ensure_ascii=False)
        envelope = self._run([
            "sheets", "append", self.sheet_id, range_,
            "--values-json", payload, "--input", "RAW", "--insert", "INSERT_ROWS", "--json",
        ])
        data = envelope.get("data") or {}
        updated_range = _find_first(data, ("updatedRange", "updated_range"))
        updated_rows = _find_first(data, ("updatedRows", "updated_rows"))
        try:
            rows = int(updated_rows) if updated_rows is not None else 1
        except (TypeError, ValueError):
            rows = 1
        return AppendResult(updated_range=str(updated_range) if updated_range else None, updated_rows=rows)

    def update_values(self, range_: str, values: list[list[str]]) -> None:
        payload = json.dumps(
            [[("" if cell is None else str(cell)) for cell in row] for row in values],
            ensure_ascii=False,
        )
        self._run([
            "sheets", "update", self.sheet_id, range_,
            "--values-json", payload, "--input", "RAW", "--json",
        ])

    def clear_range(self, range_: str) -> None:
        self._run(["sheets", "clear", self.sheet_id, range_, "--json"])
