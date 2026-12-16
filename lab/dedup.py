"""Persistent dedup ledger (v0.5, GPT-DEV-012).

The sheet-based dedup in v0.4 compares against the last snapshot, which can be
stale while a refresh is pending or rate-limited. The ledger records every
accepted ``dedup_key`` locally on disk (atomic JSON) so a duplicate is still
recognised after a restart or when the snapshot has not caught up yet.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from .errors import ValidationError
from .timeutil import iso_now

MAX_DEDUP_KEY_LENGTH = 128


def normalize_dedup_key(value: Any) -> str:
    key = str(value or "").strip()
    if not key:
        return ""
    if len(key) > MAX_DEDUP_KEY_LENGTH:
        raise ValidationError(f"dedup_key is too long (max {MAX_DEDUP_KEY_LENGTH} characters)")
    if any(ord(ch) < 32 for ch in key):
        raise ValidationError("dedup_key must not contain control characters")
    return key


class DedupLedger:
    """JSON-file backed dedup index; pass ``path=None`` for an in-memory ledger."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path: Path | None = Path(path) if path else None
        self._entries: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        if self.path is not None:
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = data.get("entries", {}) if isinstance(data, dict) else {}
            if isinstance(entries, dict):
                self._entries = {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}
        except (OSError, json.JSONDecodeError, ValueError):
            try:
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                self.path.replace(backup)
            except OSError:
                pass
            self._entries = {}

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": 1, "entries": self._entries}, ensure_ascii=False, indent=2, sort_keys=True
        )
        fd, tmp_name = tempfile.mkstemp(prefix="dedup-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def get(self, dedup_key: str) -> dict[str, Any] | None:
        key = normalize_dedup_key(dedup_key)
        if not key:
            return None
        with self._lock:
            entry = self._entries.get(key)
            return dict(entry) if entry is not None else None

    def record(
        self,
        dedup_key: str,
        *,
        kind: str,
        ref_id: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = normalize_dedup_key(dedup_key)
        if not key:
            raise ValidationError("dedup_key is required to record a ledger entry")
        entry: dict[str, Any] = {
            "kind": str(kind or "GENERAL"),
            "ref_id": str(ref_id or ""),
            "recorded_at": iso_now(),
        }
        if extra:
            entry["extra"] = dict(extra)
        with self._lock:
            self._entries[key] = entry
            self._save()
            return dict(entry)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {key: dict(value) for key, value in self._entries.items()}

    def restore(self, entries: dict[str, dict[str, Any]] | None) -> None:
        with self._lock:
            self._entries = {str(k): dict(v) for k, v in (entries or {}).items() if isinstance(v, dict)}
            self._save()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
