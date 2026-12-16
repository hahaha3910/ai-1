"""Data models and table parsing for the AI R&D Lab command center."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DispatchMode(str, Enum):
    """How a task can actually reach an AI agent."""

    AUTO = "AUTO"
    QUEUE_ONLY = "QUEUE_ONLY"
    UNCONNECTED = "UNCONNECTED"


DISPATCH_LABELS = {
    DispatchMode.AUTO: "자동 호출 가능",
    DispatchMode.QUEUE_ONLY: "큐 등록만 (수동 호출)",
    DispatchMode.UNCONNECTED: "미연결 (등록만)",
}


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().upper() in {"TRUE", "1", "YES", "Y", "CONNECTED"}


def clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _normalize_header(name: Any) -> str:
    text = clean(name).lower()
    text = re.sub(r"[\s\-]+", "_", text)
    return text


def table_dicts(values: list[list[str]]) -> list[dict[str, Any]]:
    """Turn a header+rows block into dicts.

    The first row is treated as the header. Each dict keeps the 1-based sheet
    row number in ``_row`` so callers can address that row with A1 notation.
    """
    if not values:
        return []
    header = [_normalize_header(h) for h in values[0]]
    out: list[dict[str, Any]] = []
    for index, row in enumerate(values[1:], start=2):
        if not any(clean(cell) for cell in row):
            continue
        item: dict[str, Any] = {"_row": index}
        for col, name in enumerate(header):
            if not name:
                continue
            item[name] = clean(row[col]) if col < len(row) else ""
        out.append(item)
    return out


@dataclass
class Agent:
    agent_id: str
    display_name: str
    role: str = ""
    connection_type: str = ""
    is_connected: bool = False
    last_verified_at: str = ""
    capabilities: str = ""
    notes: str = ""
    sheet_row: int = 0

    HEADER = [
        "agent_id", "display_name", "role", "connection_type",
        "is_connected", "last_verified_at", "capabilities", "notes",
    ]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Agent":
        return cls(
            agent_id=clean(data.get("agent_id")),
            display_name=clean(data.get("display_name")),
            role=clean(data.get("role")),
            connection_type=clean(data.get("connection_type")),
            is_connected=parse_bool(data.get("is_connected")),
            last_verified_at=clean(data.get("last_verified_at")),
            capabilities=clean(data.get("capabilities")),
            notes=clean(data.get("notes")),
            sheet_row=int(data.get("_row") or 0),
        )

    def to_row(self) -> list[str]:
        return [
            self.agent_id, self.display_name, self.role, self.connection_type,
            "TRUE" if self.is_connected else "FALSE", self.last_verified_at,
            self.capabilities, self.notes,
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "display_name": self.display_name,
            "role": self.role,
            "connection_type": self.connection_type,
            "is_connected": self.is_connected,
            "last_verified_at": self.last_verified_at,
            "capabilities": self.capabilities,
            "notes": self.notes,
        }


@dataclass
class Task:
    task_id: str
    created_at: str
    from_ai: str
    to_ai: str
    research_id: str
    task_type: str
    instruction: str
    priority: str = "MEDIUM"
    status: str = "OPEN"
    output_ref: str = ""
    sheet_row: int = 0

    HEADER = [
        "id", "created_at", "from_ai", "to_ai", "research_id", "task_type",
        "instruction", "priority", "status", "output_ref",
    ]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        return cls(
            task_id=clean(data.get("id")),
            created_at=clean(data.get("created_at")),
            from_ai=clean(data.get("from_ai")),
            to_ai=clean(data.get("to_ai")),
            research_id=clean(data.get("research_id")),
            task_type=clean(data.get("task_type")),
            instruction=clean(data.get("instruction")),
            priority=clean(data.get("priority")),
            status=clean(data.get("status")),
            output_ref=clean(data.get("output_ref")),
            sheet_row=int(data.get("_row") or 0),
        )

    def to_row(self) -> list[str]:
        return [
            self.task_id, self.created_at, self.from_ai, self.to_ai,
            self.research_id, self.task_type, self.instruction,
            self.priority, self.status, self.output_ref,
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "created_at": self.created_at,
            "from_ai": self.from_ai,
            "to_ai": self.to_ai,
            "research_id": self.research_id,
            "task_type": self.task_type,
            "instruction": self.instruction,
            "priority": self.priority,
            "status": self.status,
            "output_ref": self.output_ref,
        }


@dataclass
class Message:
    msg_id: str
    created_at: str
    sender_id: str
    target_id: str
    research_id: str
    msg_type: str
    content: str
    round_count: int = 0
    dedup_key: str = ""
    sheet_row: int = 0

    HEADER = [
        "msg_id", "created_at", "sender_id", "target_id", "research_id",
        "msg_type", "content", "round_count", "dedup_key",
    ]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Message":
        raw_round = clean(data.get("round_count"))
        try:
            round_count = int(raw_round) if raw_round else 0
        except ValueError:
            round_count = 0
        return cls(
            msg_id=clean(data.get("msg_id")),
            created_at=clean(data.get("created_at")),
            sender_id=clean(data.get("sender_id")),
            target_id=clean(data.get("target_id")),
            research_id=clean(data.get("research_id")),
            msg_type=clean(data.get("msg_type")),
            content=clean(data.get("content")),
            round_count=round_count,
            dedup_key=clean(data.get("dedup_key")),
            sheet_row=int(data.get("_row") or 0),
        )

    def to_row(self) -> list[str]:
        return [
            self.msg_id, self.created_at, self.sender_id, self.target_id,
            self.research_id, self.msg_type, self.content,
            str(self.round_count), self.dedup_key,
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "msg_id": self.msg_id,
            "created_at": self.created_at,
            "sender_id": self.sender_id,
            "target_id": self.target_id,
            "research_id": self.research_id,
            "msg_type": self.msg_type,
            "content": self.content,
            "round_count": self.round_count,
            "dedup_key": self.dedup_key,
        }


@dataclass
class Event:
    type: str
    at: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "at": self.at, "payload": self.payload}


@dataclass
class Snapshot:
    """A parsed view of the watched tabs at one point in time."""

    agents: list[Agent] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    fetched_at: float = 0.0
    etags: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_tabs(
        cls,
        values: dict[str, list[list[str]]],
        fetched_at: float = 0.0,
        etags: dict[str, str] | None = None,
    ) -> "Snapshot":
        agent_rows = table_dicts(values.get("AGENTS", []))
        task_rows = table_dicts(values.get("TASK", []))
        message_rows = table_dicts(values.get("MESSAGES", []))
        return cls(
            agents=[Agent.from_dict(row) for row in agent_rows if clean(row.get("agent_id"))],
            tasks=[Task.from_dict(row) for row in task_rows if clean(row.get("id"))],
            messages=[Message.from_dict(row) for row in message_rows if clean(row.get("msg_id"))],
            fetched_at=fetched_at,
            etags=dict(etags or {}),
        )
