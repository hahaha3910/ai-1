"""Safe state checkpoints and rollback helpers (v0.5, GPT-DEV-012).

A checkpoint is a JSON snapshot of logical lab state stored under
``<state_dir>/checkpoints/`` with a SHA-256 checksum. Writes are atomic
(temp file + ``os.replace``) and restores always keep a pre-restore checkpoint
of the current state so a rollback itself can be rolled back.

Only files created by this module (``CP-*.json``) are pruned by retention.
No personal files are ever touched or deleted.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import LabError, NotFoundError, ValidationError
from .timeutil import iso_now

CHECKPOINT_ID_RE = re.compile(r"^CP-[A-Za-z0-9][A-Za-z0-9\-]{0,63}$")
DEFAULT_MAX_CHECKPOINTS = 20
SCHEMA_VERSION = 1


class CheckpointCorruptError(LabError):
    """Raised when a stored checkpoint fails its checksum verification."""


def canonical_json(data: Any) -> str:
    """Deterministic JSON used for checksum computation."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_digest(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass
class Checkpoint:
    id: str
    label: str
    created_at: str
    sha256: str
    payload: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def verify(self) -> "Checkpoint":
        if payload_digest(self.payload) != self.sha256:
            raise CheckpointCorruptError(f"checkpoint checksum mismatch: {self.id}")
        return self

    def metadata(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "created_at": self.created_at,
            "sha256": self.sha256,
            "schema_version": self.schema_version,
            "size_bytes": len(canonical_json(self.payload).encode("utf-8")),
            "keys": sorted(self.payload.keys()),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "created_at": self.created_at,
            "sha256": self.sha256,
            "schema_version": self.schema_version,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Checkpoint":
        if not isinstance(data, dict):
            raise ValidationError("checkpoint record must be an object")
        return cls(
            id=str(data.get("id") or ""),
            label=str(data.get("label") or ""),
            created_at=str(data.get("created_at") or ""),
            sha256=str(data.get("sha256") or ""),
            payload=dict(data.get("payload") or {}),
            schema_version=int(data.get("schema_version") or SCHEMA_VERSION),
        )


class CheckpointManager:
    """JSON-file checkpoint store with checksum verification and retention."""

    def __init__(self, state_dir: str | os.PathLike, *, max_items: int = DEFAULT_MAX_CHECKPOINTS) -> None:
        self.state_dir = Path(state_dir)
        self.directory = self.state_dir / "checkpoints"
        self.max_items = max(1, int(max_items))

    def _path(self, checkpoint_id: str) -> Path:
        if not CHECKPOINT_ID_RE.match(checkpoint_id or ""):
            raise ValidationError("invalid checkpoint id")
        return self.directory / f"{checkpoint_id}.json"

    def _write_atomic(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix="checkpoint-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def create(self, label: str, payload: dict[str, Any], *, keep: bool = True) -> Checkpoint:
        if not isinstance(payload, dict):
            raise ValidationError("checkpoint payload must be an object")
        text = str(label or "").strip() or "checkpoint"
        if len(text) > 120:
            raise ValidationError("label is too long (max 120 characters)")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        checkpoint_id = f"CP-{stamp}-{uuid.uuid4().hex[:6]}"
        body = copy.deepcopy(payload)
        checkpoint = Checkpoint(
            id=checkpoint_id,
            label=text,
            created_at=datetime.now().isoformat(timespec="microseconds"),
            sha256=payload_digest(body),
            payload=body,
        )
        self._write_atomic(self._path(checkpoint_id), checkpoint.to_dict())
        if keep:
            self.prune()
        return checkpoint

    def get(self, checkpoint_id: str) -> Checkpoint:
        path = self._path(checkpoint_id)
        if not path.exists():
            raise NotFoundError(f"checkpoint not found: {checkpoint_id}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise CheckpointCorruptError(f"checkpoint is unreadable: {checkpoint_id}") from exc
        checkpoint = Checkpoint.from_dict(data)
        if checkpoint.id != checkpoint_id:
            raise CheckpointCorruptError(f"checkpoint id mismatch: {checkpoint_id}")
        return checkpoint.verify()

    def verify(self, checkpoint_id: str) -> bool:
        try:
            self.get(checkpoint_id)
            return True
        except (NotFoundError, CheckpointCorruptError):
            return False

    def list(self) -> list[dict[str, Any]]:
        if not self.directory.exists():
            return []
        items: list[Checkpoint] = []
        for path in sorted(self.directory.glob("CP-*.json")):
            try:
                checkpoint = Checkpoint.from_dict(json.loads(path.read_text(encoding="utf-8")))
                checkpoint.verify()
                items.append(checkpoint)
            except (OSError, json.JSONDecodeError, ValueError, CheckpointCorruptError):
                continue
        items.sort(key=lambda cp: (cp.created_at, cp.id), reverse=True)
        return [cp.metadata() for cp in items]

    def latest(self) -> Checkpoint | None:
        meta = self.list()
        if not meta:
            return None
        return self.get(meta[0]["id"])

    def restore(self, checkpoint_id: str, *, current: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return a copy of a verified payload, saving ``current`` as a pre-restore checkpoint."""
        checkpoint = self.get(checkpoint_id)
        if current is not None:
            self.create(f"pre-restore of {checkpoint_id}", current)
        result = {
            "checkpoint_id": checkpoint.id,
            "label": checkpoint.label,
            "created_at": checkpoint.created_at,
            "payload": copy.deepcopy(checkpoint.payload),
        }
        return result

    def prune(self) -> list[str]:
        """Keep only the newest ``max_items`` checkpoints created by this module."""
        if not self.directory.exists():
            return []
        files = sorted(self.directory.glob("CP-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        removed: list[str] = []
        for path in files[self.max_items:]:
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                continue
        return removed

    def delete(self, checkpoint_id: str) -> bool:
        """Explicitly delete one of this module's own checkpoints."""
        path = self._path(checkpoint_id)
        if not path.exists():
            return False
        path.unlink()
        return True
