"""Approval queue for actions that must wait for the user's decision.

Items are stored in a local JSON file (``<state_dir>/approvals.json``) that is
git-ignored, never in the shared spreadsheet.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConflictError, NotFoundError, ValidationError
from .timeutil import iso_now, now_str

PENDING = "PENDING"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
VALID_DECISIONS = {APPROVED, REJECTED}


@dataclass
class ApprovalItem:
    id: str
    created_at: str
    kind: str
    summary: str
    research_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = PENDING
    decided_at: str = ""
    decision_note: str = ""
    consumed_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at,
            "kind": self.kind,
            "summary": self.summary,
            "research_id": self.research_id,
            "payload": self.payload,
            "status": self.status,
            "decided_at": self.decided_at,
            "decision_note": self.decision_note,
            "consumed_at": self.consumed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ApprovalItem":
        return cls(
            id=str(data.get("id") or ""),
            created_at=str(data.get("created_at") or ""),
            kind=str(data.get("kind") or ""),
            summary=str(data.get("summary") or ""),
            research_id=str(data.get("research_id") or ""),
            payload=dict(data.get("payload") or {}),
            status=str(data.get("status") or PENDING),
            decided_at=str(data.get("decided_at") or ""),
            decision_note=str(data.get("decision_note") or ""),
            consumed_at=str(data.get("consumed_at") or ""),
        )


class ApprovalQueue:
    """JSON-file backed queue; pass ``path=None`` for an in-memory queue."""

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path: Path | None = Path(path) if path else None
        self._items: list[ApprovalItem] = []
        if self.path is not None:
            self._load()

    # -- persistence ----------------------------------------------------
    def _load(self) -> None:
        assert self.path is not None
        if not self.path.exists():
            self._items = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = data.get("items", []) if isinstance(data, dict) else data
            self._items = [ApprovalItem.from_dict(item) for item in items if isinstance(item, dict)]
        except (json.JSONDecodeError, OSError, ValueError):
            # Never lose unreadable state silently: keep a copy next to it.
            try:
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                self.path.replace(backup)
            except OSError:
                pass
            self._items = []

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": 1, "items": [item.to_dict() for item in self._items]},
            ensure_ascii=False,
            indent=2,
        )
        fd, tmp_name = tempfile.mkstemp(prefix="approvals-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    # -- API ------------------------------------------------------------
    def add(
        self,
        *,
        kind: str,
        summary: str,
        research_id: str,
        payload: dict[str, Any] | None = None,
    ) -> ApprovalItem:
        item = ApprovalItem(
            id="APR-" + uuid.uuid4().hex[:10],
            created_at=now_str(),
            kind=str(kind or "GENERAL"),
            summary=str(summary or ""),
            research_id=str(research_id or ""),
            payload=dict(payload or {}),
        )
        self._items.append(item)
        self._save()
        return item

    def list(self, status: str | None = None) -> list[ApprovalItem]:
        if status is None:
            return list(self._items)
        wanted = status.upper()
        return [item for item in self._items if item.status.upper() == wanted]

    def get(self, item_id: str) -> ApprovalItem:
        for item in self._items:
            if item.id == item_id:
                return item
        raise NotFoundError(f"approval item not found: {item_id}")

    def find_pending_by_dedup(self, dedup_key: str) -> ApprovalItem | None:
        if not dedup_key:
            return None
        for item in self._items:
            if item.status == PENDING and item.payload.get("dedup_key") == dedup_key:
                return item
        return None

    def decide(self, item_id: str, decision: str, note: str = "") -> ApprovalItem:
        wanted = str(decision or "").strip().upper()
        if wanted not in VALID_DECISIONS:
            raise ValidationError("decision must be APPROVED or REJECTED")
        item = self.get(item_id)
        if item.status != PENDING:
            raise ConflictError(f"approval item is already {item.status}")
        item.status = wanted
        item.decided_at = iso_now()
        item.decision_note = str(note or "")
        self._save()
        return item

    def consume(self, item_id: str) -> ApprovalItem:
        """Mark an approved item as used (one-time override)."""
        item = self.get(item_id)
        if item.status != APPROVED:
            raise ConflictError("approval item must be APPROVED before it can be used")
        if item.consumed_at:
            raise ConflictError("approval item was already used")
        item.consumed_at = iso_now()
        self._save()
        return item
