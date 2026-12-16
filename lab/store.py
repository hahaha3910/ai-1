"""Stateful store that turns the shared Sheets tabs into v0.4 features."""
from __future__ import annotations

import hashlib
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .agents import agent_aliases, classify_dispatch, normalize_alias, resolve_agent, validate_new_agent
from .approvals import ApprovalItem, ApprovalQueue
from .checkpoints import CheckpointManager
from .config import LabConfig, VERSION
from .dedup import DedupLedger, normalize_dedup_key
from .errors import AtomicWriteError, ConflictError, LabError, NotFoundError, ValidationError
from .gates import evaluate_task_gate
from .models import (
    Agent,
    DISPATCH_LABELS,
    DispatchMode,
    Event,
    Message,
    Snapshot,
    Task,
    clean,
)
from .refresh import Poller, SystemClock, detect_changes
from .sheets_bridge import AppendResult, MemorySheetsBackend
from .timeutil import iso_now, now_str

# Message types that count as a debate round for the max-3-rounds rule.
DEBATE_MSG_TYPES = {
    "DEBATE",
    "QUESTION_AND_COUNTER",
    "QUESTION",
    "COUNTER",
    "REBUTTAL",
    "CHALLENGE",
    "ARGUMENT",
}
TASK_STATUSES = {"OPEN", "IN_PROGRESS", "BLOCKED", "DONE", "CANCELLED", "PENDING_APPROVAL"}
PRIORITIES = {"HIGH", "MEDIUM", "LOW"}
SPECIAL_TARGETS = {"all", "user"}

TASK_RANGE = "TASK!A1:J1"
MESSAGES_RANGE = "MESSAGES!A1:I1"
AGENTS_RANGE = "AGENTS!A1:H1"


def _iso(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(float(epoch)).isoformat(timespec="seconds")


class LabStore:
    """In-memory view of the shared sheet plus the v0.4 write paths."""

    def __init__(
        self,
        backend,
        config: LabConfig,
        *,
        clock: SystemClock | None = None,
        approval_queue: ApprovalQueue | None = None,
    ) -> None:
        self.backend = backend
        self.config = config
        self.clock = clock or SystemClock()
        self.poller = Poller(
            backend,
            tabs=config.watch_tabs,
            interval=config.refresh_seconds,
            clock=self.clock,
        )
        self.approvals = approval_queue if approval_queue is not None else ApprovalQueue(
            Path(config.state_dir) / "approvals.json"
        )
        self.dedup = DedupLedger(Path(config.state_dir) / "dedup.json")
        self.checkpoints = CheckpointManager(config.state_dir)
        self.snapshot: Snapshot | None = None
        self._loaded = False
        self.events: list[Event] = []
        self.last_events: list[Event] = []
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Refresh / state
    # ------------------------------------------------------------------
    def ensure_loaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
            if self.snapshot is None:
                self.snapshot = Snapshot()
            force = self.poller.last_attempt_at == 0.0 and self.poller.attempt == 0
            result = self.poller.refresh(force=force)
            if result.ok and not result.skipped:
                self._apply_snapshot(result)

    def refresh(self, force: bool = False) -> dict:
        with self._lock:
            result = self.poller.refresh(force=force)
            events: list[Event] = []
            if result.ok and not result.skipped:
                events = self._apply_snapshot(result)
            return {
                "ok": result.ok,
                "skipped": result.skipped,
                "rate_limited": result.rate_limited,
                "error": result.error,
                "fetched_at": _iso(result.fetched_at),
                "retry_at": _iso(result.retry_at),
                "changed_tabs": list(result.changed_tabs),
                "events": [event.to_dict() for event in events],
                "poller": self._poller_status(),
            }

    def _apply_snapshot(self, result) -> list[Event]:
        previous = self.snapshot if self._loaded else None
        snapshot = Snapshot.from_tabs(
            result.values,
            fetched_at=result.fetched_at,
            etags=self.poller.cache.etags(),
        )
        events = detect_changes(previous, snapshot, at=now_str())
        self.snapshot = snapshot
        self._loaded = True
        self.last_events = events
        if events:
            self.events.extend(events)
            del self.events[:-500]
        return events

    def _poller_status(self) -> dict:
        status = self.poller.status()
        status["last_attempt_at"] = _iso(status.get("last_attempt_at"))
        status["last_success_at"] = _iso(status.get("last_success_at"))
        status["next_refresh_at"] = _iso(status.get("next_refresh_at"))
        return status

    def next_wait_seconds(self) -> float:
        wait = self.poller.seconds_until_due()
        if wait <= 0:
            return min(self.config.refresh_seconds, 60.0)
        return min(wait, 60.0)

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------
    def serialize_agent(self, agent: Agent) -> dict:
        mode = classify_dispatch(agent, self.config.auto_agent_ids)
        data = agent.to_dict()
        data.update({
            "dispatch_mode": mode.value,
            "dispatch_label": DISPATCH_LABELS[mode],
            "auto_invocable": mode is DispatchMode.AUTO,
            "aliases": sorted(agent_aliases(agent)),
        })
        return data

    def _serialize_task(self, task: Task) -> dict:
        data = task.to_dict()
        agent = resolve_agent(task.to_ai, self.snapshot.agents) if self.snapshot else None
        if agent is not None:
            mode = classify_dispatch(agent, self.config.auto_agent_ids)
            data["target_dispatch_mode"] = mode.value
            data["target_dispatch_label"] = DISPATCH_LABELS[mode]
            data["target_auto_invocable"] = mode is DispatchMode.AUTO
        else:
            data["target_dispatch_mode"] = None
            data["target_dispatch_label"] = "미등록 대상 (AGENTS에 없음)"
            data["target_auto_invocable"] = False
        target_key = normalize_alias(task.to_ai)
        mine_keys = {normalize_alias(self.config.agent_id)}
        if agent is not None:
            mine_keys.add(normalize_alias(agent.display_name))
        mine = target_key in mine_keys
        if not mine and target_key == "pickle" and self.config.agent_id.lower().startswith("pickle-"):
            mine = True
        data["mine"] = mine
        return data

    def list_agents(self) -> list[dict]:
        with self._lock:
            self.ensure_loaded()
            return [self.serialize_agent(agent) for agent in self.snapshot.agents]

    def timeline(self, research_id: str | None = None, agent_id: str | None = None) -> list[dict]:
        with self._lock:
            self.ensure_loaded()
            messages = sorted(self.snapshot.messages, key=lambda m: (m.created_at, m.msg_id))
            if research_id:
                rid = research_id.strip().lower()
                messages = [m for m in messages if m.research_id.strip().lower() == rid]
            if agent_id:
                agent_keys = {normalize_alias(agent_id)}
                resolved = resolve_agent(agent_id, self.snapshot.agents)
                if resolved is not None:
                    agent_keys |= agent_aliases(resolved)
                filtered = []
                for message in messages:
                    sender = normalize_alias(message.sender_id)
                    target = normalize_alias(message.target_id)
                    if sender in agent_keys or target in agent_keys or message.target_id.strip().upper() == "ALL":
                        filtered.append(message)
                messages = filtered
            return [message.to_dict() for message in messages]

    def state(self) -> dict:
        with self._lock:
            self.ensure_loaded()
            pending = self.approvals.list("PENDING")
            tasks = self.snapshot.tasks
            return {
                "version": VERSION,
                "agent_id": self.config.agent_id,
                "generated_at": iso_now(),
                "loaded": self._loaded,
                "poller": self._poller_status(),
                "summary": {
                    "agents": len(self.snapshot.agents),
                    "tasks": len(tasks),
                    "tasks_open": sum(1 for t in tasks if (t.status or "").upper() != "DONE"),
                    "tasks_done": sum(1 for t in tasks if (t.status or "").upper() == "DONE"),
                    "messages": len(self.snapshot.messages),
                    "pending_approvals": len(pending),
                },
                "agents": [self.serialize_agent(agent) for agent in self.snapshot.agents],
                "tasks": [self._serialize_task(task) for task in tasks],
                "messages": self.timeline(),
                "pending_approvals": [item.to_dict() for item in pending],
                "recent_events": [event.to_dict() for event in self.events[-30:]],
            }

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _is_debate(msg_type: str) -> bool:
        return str(msg_type or "").upper() in DEBATE_MSG_TYPES

    def _canonical_sender(self, value: Any) -> str:
        raw = clean(value) or self.config.agent_id
        if raw.lower() in {"user", "사용자"}:
            return "user"
        agent = resolve_agent(raw, self.snapshot.agents)
        if agent is None:
            raise ValidationError(f"unknown sender_id: {raw}")
        return agent.agent_id

    def _canonical_target(self, value: Any) -> str:
        raw = clean(value) or "ALL"
        if raw.lower() in SPECIAL_TARGETS:
            return "ALL" if raw.lower() == "all" else "user"
        agent = resolve_agent(raw, self.snapshot.agents)
        if agent is None:
            raise ValidationError(f"unknown target_id: {raw}")
        return agent.agent_id

    def _find_by_dedup(self, dedup_key: str) -> Message | None:
        if not dedup_key:
            return None
        for message in self.snapshot.messages:
            if message.dedup_key and message.dedup_key == dedup_key:
                return message
        return None

    def _ledger_duplicate(self, dedup_key: str) -> dict | None:
        """Fallback duplicate record from the persistent local ledger."""
        entry = self.dedup.get(dedup_key)
        if entry is None:
            return None
        extra = entry.get("extra") or {}
        record = {"msg_id": entry.get("ref_id", ""), "dedup_key": dedup_key, "ledger_only": True}
        if entry.get("kind") == "TASK":
            record["task_id"] = entry.get("ref_id", "")
            record["msg_id"] = extra.get("msg_id", "")
        return record

    def _max_round(self, research_id: str) -> int:
        rid = (research_id or "").strip().lower()
        highest = 0
        for message in self.snapshot.messages:
            if message.research_id.strip().lower() != rid:
                continue
            highest = max(highest, int(message.round_count or 0))
        return highest

    @staticmethod
    def _auto_dedup(sender: str, target: str, research_id: str, msg_type: str, content: str) -> str:
        raw = "|".join([sender, target, research_id, msg_type, content])
        return "auto-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def _next_task_id(self) -> str:
        existing = {task.task_id for task in self.snapshot.tasks}
        numbers = [int(m.group(1)) for t in existing if (m := re.match(r"^T-(\d+)$", t))]
        candidate_number = max(numbers, default=0) + 1
        candidate = f"T-{candidate_number:03d}"
        while candidate in existing:
            candidate_number += 1
            candidate = f"T-{candidate_number:03d}"
        return candidate

    def _next_msg_id(self, sender: str) -> str:
        tag = re.sub(r"[^A-Za-z0-9]", "", sender).upper()[:4] or "MSG"
        existing = {message.msg_id for message in self.snapshot.messages}
        for _ in range(16):
            candidate = f"MSG-{tag}-{uuid.uuid4().hex[:8]}"
            if candidate not in existing:
                return candidate
        raise LabError("could not allocate a unique msg_id")

    def _record_event(self, event_type: str, payload: dict[str, Any]) -> None:
        event = Event(type=event_type, at=now_str(), payload=payload)
        self.events.append(event)
        del self.events[:-500]

    # ------------------------------------------------------------------
    # Agent registration
    # ------------------------------------------------------------------
    def register_agent(self, payload: Any) -> dict:
        with self._lock:
            self.ensure_loaded()
            agent = validate_new_agent(
                payload,
                self.snapshot.agents,
                auto_agent_ids=self.config.auto_agent_ids,
            )
            self.backend.append_row(AGENTS_RANGE, agent.to_row())
            self.snapshot.agents.append(agent)
            self._record_event("NEW_AGENT", {"agent_id": agent.agent_id, "display_name": agent.display_name})
            return {"status": "CREATED", "agent": self.serialize_agent(agent)}

    # ------------------------------------------------------------------
    # Messages: dedup, debate round limit, approval queue
    # ------------------------------------------------------------------
    def send_message(self, payload: Any, approved_item_id: str | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ValidationError("JSON object required")
        with self._lock:
            self.ensure_loaded()
            sender = self._canonical_sender(payload.get("sender_id"))
            target = self._canonical_target(payload.get("target_id"))
            research_id = clean(payload.get("research_id")) or "GENERAL"
            msg_type = clean(payload.get("msg_type")).upper() or "CHAT"
            content = clean(payload.get("content"))
            if not content:
                raise ValidationError("content is required")
            if len(content) > 4000:
                raise ValidationError("content is too long (max 4000 characters)")

            dedup_key = normalize_dedup_key(clean(payload.get("dedup_key"))) or self._auto_dedup(
                sender, target, research_id, msg_type, content
            )
            existing = self._find_by_dedup(dedup_key)
            if existing is not None:
                return {"status": "DUPLICATE", "duplicate": True, "message": existing.to_dict()}
            ledger_hit = self._ledger_duplicate(dedup_key)
            if ledger_hit is not None:
                return {"status": "DUPLICATE", "duplicate": True, "message": ledger_hit}

            max_round = self._max_round(research_id)
            raw_round = payload.get("round_count")
            if raw_round in (None, ""):
                round_count = max_round + 1 if self._is_debate(msg_type) else 0
            else:
                try:
                    round_count = int(raw_round)
                except (TypeError, ValueError) as exc:
                    raise ValidationError("round_count must be an integer") from exc
                if round_count < 0:
                    raise ValidationError("round_count must be >= 0")

            limit = self.config.max_debate_rounds
            blocked = False
            if self._is_debate(msg_type):
                if round_count == 0:
                    round_count = max_round + 1
                if round_count > limit or max_round >= limit:
                    blocked = True
            elif round_count > limit:
                blocked = True

            if blocked:
                pending = self.approvals.find_pending_by_dedup(dedup_key)
                if pending is not None:
                    return {"status": "PENDING_APPROVAL", "approval": pending.to_dict()}
                if not approved_item_id:
                    item = self.approvals.add(
                        kind="DEBATE_ROUND_LIMIT",
                        summary=(
                            f"토론 최대 {limit}회 도달 — research_id={research_id} "
                            f"({msg_type}, round {round_count})"
                        ),
                        research_id=research_id,
                        payload={
                            "sender_id": sender,
                            "target_id": target,
                            "research_id": research_id,
                            "msg_type": msg_type,
                            "content": content,
                            "round_count": round_count,
                            "dedup_key": dedup_key,
                        },
                    )
                    return {"status": "PENDING_APPROVAL", "approval": item.to_dict()}
                item = self.approvals.get(approved_item_id)
                if item.kind != "DEBATE_ROUND_LIMIT":
                    raise ConflictError("approval item is not a debate-round approval")
                if (item.payload or {}).get("dedup_key") != dedup_key:
                    raise ConflictError("approval item does not match this message (dedup_key)")
                if item.status != "APPROVED":
                    raise ConflictError(f"approval item is {item.status}, not APPROVED")
                if item.consumed_at:
                    raise ConflictError("approval item was already used")

            now = now_str()
            msg_id = clean(payload.get("msg_id")) or self._next_msg_id(sender)
            message = Message(
                msg_id=msg_id,
                created_at=now,
                sender_id=sender,
                target_id=target,
                research_id=research_id,
                msg_type=msg_type,
                content=content,
                round_count=round_count,
                dedup_key=dedup_key,
            )
            self.backend.append_row(MESSAGES_RANGE, message.to_row())
            if blocked and approved_item_id:
                self.approvals.consume(approved_item_id)
            self.dedup.record(
                dedup_key,
                kind="MESSAGE",
                ref_id=message.msg_id,
                extra={"research_id": research_id, "msg_type": msg_type},
            )
            self.snapshot.messages.append(message)
            self._record_event("NEW_MESSAGE", {
                "msg_id": message.msg_id,
                "sender_id": message.sender_id,
                "target_id": message.target_id,
                "research_id": message.research_id,
                "msg_type": message.msg_type,
                "round_count": message.round_count,
            })
            return {
                "status": "APPENDED",
                "message": message.to_dict(),
                "round_count": round_count,
                "approved_override": bool(blocked and approved_item_id),
            }

    # ------------------------------------------------------------------
    # Task dispatch: atomic TASK + MESSAGES registration
    # ------------------------------------------------------------------
    def dispatch_task(self, payload: Any, approved_item_id: str | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ValidationError("JSON object required")
        with self._lock:
            self.ensure_loaded()
            from_ai = self._canonical_sender(payload.get("from_ai"))
            to_raw = clean(payload.get("to_ai"))
            if not to_raw:
                raise ValidationError("to_ai is required")
            target_agent = resolve_agent(to_raw, self.snapshot.agents)
            if target_agent is None:
                raise ValidationError(f"unknown to_ai: {to_raw} (register the agent in AGENTS first)")
            to_ai = target_agent.agent_id

            research_id = clean(payload.get("research_id")) or "GENERAL"
            task_type = clean(payload.get("task_type")).upper() or "GENERAL"
            instruction = clean(payload.get("instruction"))
            if not instruction:
                raise ValidationError("instruction is required")
            if len(instruction) > 4000:
                raise ValidationError("instruction is too long (max 4000 characters)")
            priority = clean(payload.get("priority")).upper() or "MEDIUM"
            if priority not in PRIORITIES:
                raise ValidationError("priority must be HIGH, MEDIUM or LOW")

            dedup_key = normalize_dedup_key(clean(payload.get("dedup_key"))) or "task-" + hashlib.sha256(
                "|".join([from_ai, to_ai, research_id, task_type, instruction]).encode("utf-8")
            ).hexdigest()[:16]
            existing = self._find_by_dedup(dedup_key)
            if existing is not None:
                return {"status": "DUPLICATE", "duplicate": True, "message": existing.to_dict()}
            ledger_hit = self._ledger_duplicate(dedup_key)
            if ledger_hit is not None:
                return {"status": "DUPLICATE", "duplicate": True, "message": ledger_hit}

            # Approval gate (v0.5): installs, payments, publishing, deletes, pushes.
            gate_reasons = evaluate_task_gate(payload)
            gate_override = False
            if gate_reasons:
                if not approved_item_id:
                    pending = self.approvals.find_pending_by_dedup(dedup_key)
                    if pending is None:
                        pending = self.approvals.add(
                            kind="TASK_APPROVAL_GATE",
                            summary=(
                                f"작업 승인 필요: {task_type} — {', '.join(gate_reasons)}"
                            ),
                            research_id=research_id,
                            payload={
                                "dedup_key": dedup_key,
                                "from_ai": from_ai,
                                "to_ai": to_ai,
                                "research_id": research_id,
                                "task_type": task_type,
                                "instruction": instruction,
                                "priority": priority,
                                "reasons": gate_reasons,
                            },
                        )
                    return {
                        "status": "PENDING_APPROVAL",
                        "approval": pending.to_dict(),
                        "gate_reasons": gate_reasons,
                    }
                item = self.approvals.get(approved_item_id)
                if item.kind != "TASK_APPROVAL_GATE":
                    raise ConflictError("approval item is not a task-gate approval")
                if (item.payload or {}).get("dedup_key") != dedup_key:
                    raise ConflictError("approval item does not match this task (dedup_key)")
                if item.status != "APPROVED":
                    raise ConflictError(f"approval item is {item.status}, not APPROVED")
                if item.consumed_at:
                    raise ConflictError("approval item was already used")
                gate_override = True

            now = now_str()
            task_id = self._next_task_id()
            task = Task(
                task_id=task_id,
                created_at=now,
                from_ai=from_ai,
                to_ai=to_ai,
                research_id=research_id,
                task_type=task_type,
                instruction=instruction,
                priority=priority,
                status="OPEN",
                output_ref="",
            )
            message = Message(
                msg_id=self._next_msg_id(from_ai),
                created_at=now,
                sender_id=from_ai,
                target_id=to_ai,
                research_id=research_id,
                msg_type="TASK_ASSIGN",
                content=f"[{task_id}] {instruction}",
                round_count=0,
                dedup_key=dedup_key,
            )

            appended: AppendResult = self.backend.append_row(TASK_RANGE, task.to_row())
            try:
                self.backend.append_row(MESSAGES_RANGE, message.to_row())
            except Exception as exc:  # noqa: BLE001 - any failure must trigger rollback
                rolled_back, rollback_error = self._rollback_task_append(appended)
                detail = (
                    "MESSAGES 기록 실패로 TASK 행을 롤백했습니다"
                    if rolled_back
                    else "MESSAGES 기록 실패 후 TASK 행 롤백도 실패했습니다 — 수동 확인 필요"
                )
                raise AtomicWriteError(
                    f"TASK {task_id} 원자적 등록 실패: {detail} ({exc})",
                    rolled_back=rolled_back,
                    rollback_error=rollback_error,
                    task_id=task_id,
                    updated_range=appended.updated_range,
                ) from exc

            if gate_override:
                self.approvals.consume(approved_item_id)
            self.dedup.record(
                dedup_key,
                kind="TASK",
                ref_id=task.task_id,
                extra={"msg_id": message.msg_id, "research_id": research_id},
            )
            self.snapshot.tasks.append(task)
            self.snapshot.messages.append(message)
            self._record_event("NEW_TASK", {
                "task_id": task.task_id,
                "from_ai": task.from_ai,
                "to_ai": task.to_ai,
                "status": task.status,
                "research_id": task.research_id,
            })
            self._record_event("NEW_MESSAGE", {
                "msg_id": message.msg_id,
                "sender_id": message.sender_id,
                "target_id": message.target_id,
                "research_id": message.research_id,
                "msg_type": message.msg_type,
                "round_count": message.round_count,
            })
            mode = classify_dispatch(target_agent, self.config.auto_agent_ids)
            return {
                "status": "CREATED",
                "task": self._serialize_task(task),
                "message": message.to_dict(),
                "target_dispatch_mode": mode.value,
                "target_dispatch_label": DISPATCH_LABELS[mode],
                "auto_invocable": mode is DispatchMode.AUTO,
                "approved_override": gate_override,
                "gate_reasons": gate_reasons if gate_override else [],
                "dedup_key": dedup_key,
            }

    def _rollback_task_append(self, appended: AppendResult) -> tuple[bool, str | None]:
        if not appended.updated_range:
            return False, "append did not report an updatedRange to roll back"
        try:
            self.backend.clear_range(appended.updated_range)
            return True, None
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    # ------------------------------------------------------------------
    # Task status updates (completion detection source data)
    # ------------------------------------------------------------------
    def update_task_status(self, task_id: str, status: Any, output_ref: Any = None) -> dict:
        with self._lock:
            self.ensure_loaded()
            task = next((t for t in self.snapshot.tasks if t.task_id == task_id), None)
            if task is None:
                raise NotFoundError(f"task not found: {task_id}")
            new_status = clean(status).upper()
            if new_status not in TASK_STATUSES:
                raise ValidationError(f"status must be one of: {', '.join(sorted(TASK_STATUSES))}")
            if task.sheet_row < 2:
                refreshed = self.refresh(force=True)
                if not refreshed.get("ok"):
                    raise ConflictError("task row unknown and refresh failed")
                task = next((t for t in self.snapshot.tasks if t.task_id == task_id), None)
                if task is None or task.sheet_row < 2:
                    raise ConflictError("task row is unknown; refresh first")
            old_status = task.status
            if output_ref is None:
                self.backend.update_values(f"TASK!I{task.sheet_row}", [[new_status]])
                task.output_ref = task.output_ref
            else:
                ref = clean(output_ref)
                self.backend.update_values(f"TASK!I{task.sheet_row}:J{task.sheet_row}", [[new_status, ref]])
                task.output_ref = ref
            task.status = new_status
            if old_status.upper() != new_status:
                self._record_event("TASK_STATUS_CHANGED", {
                    "task_id": task.task_id,
                    "old_status": old_status,
                    "new_status": new_status,
                })
                if new_status == "DONE":
                    self._record_event("TASK_COMPLETED", {
                        "task_id": task.task_id,
                        "to_ai": task.to_ai,
                        "output_ref": task.output_ref,
                    })
            return {"status": "UPDATED", "task": self._serialize_task(task)}

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------
    def decide_approval(self, item_id: str, decision: Any, note: Any = "") -> ApprovalItem:
        with self._lock:
            return self.approvals.decide(item_id, decision, clean(note))

    # ------------------------------------------------------------------
    # Safe checkpoints / rollback (v0.5, GPT-DEV-012)
    # ------------------------------------------------------------------
    def _checkpoint_payload(self) -> dict:
        return {
            "agents": [{**agent.to_dict(), "sheet_row": agent.sheet_row} for agent in self.snapshot.agents],
            "tasks": [{**task.to_dict(), "sheet_row": task.sheet_row} for task in self.snapshot.tasks],
            "messages": [{**message.to_dict(), "sheet_row": message.sheet_row} for message in self.snapshot.messages],
            "dedup": self.dedup.snapshot(),
        }

    def create_checkpoint(self, label: str = "manual") -> dict:
        with self._lock:
            self.ensure_loaded()
            checkpoint = self.checkpoints.create(label, self._checkpoint_payload())
            self._record_event("CHECKPOINT_CREATED", {"checkpoint_id": checkpoint.id, "label": checkpoint.label})
            return {"status": "CREATED", "checkpoint": checkpoint.metadata()}

    def list_checkpoints(self) -> list[dict]:
        return self.checkpoints.list()

    def restore_checkpoint(self, checkpoint_id: str) -> dict:
        """Restore the local in-memory snapshot + dedup ledger from a checkpoint.

        The shared spreadsheet is never modified by a restore; this only rolls
        back local state and keeps a pre-restore checkpoint for safety.
        """
        with self._lock:
            self.ensure_loaded()
            restored = self.checkpoints.restore(checkpoint_id, current=self._checkpoint_payload())
            payload = restored["payload"]
            self.snapshot.agents = [
                Agent.from_dict({**row, "_row": row.get("sheet_row", 0)})
                for row in payload.get("agents", []) if isinstance(row, dict)
            ]
            self.snapshot.tasks = [
                Task.from_dict({**row, "_row": row.get("sheet_row", 0)})
                for row in payload.get("tasks", []) if isinstance(row, dict)
            ]
            self.snapshot.messages = [
                Message.from_dict({**row, "_row": row.get("sheet_row", 0)})
                for row in payload.get("messages", []) if isinstance(row, dict)
            ]
            self.dedup.restore(payload.get("dedup", {}))
            self._record_event("CHECKPOINT_RESTORED", {"checkpoint_id": checkpoint_id})
            return {
                "status": "RESTORED",
                "checkpoint_id": checkpoint_id,
                "counts": {
                    "agents": len(self.snapshot.agents),
                    "tasks": len(self.snapshot.tasks),
                    "messages": len(self.snapshot.messages),
                },
                "note": "로컬 메모리 스냅샷과 중복 원장만 복원 — 공유 시트 원본은 변경하지 않음",
            }


# --------------------------------------------------------------------------
# Demo backend for `python app.py --demo`
# --------------------------------------------------------------------------

def demo_backend() -> MemorySheetsBackend:
    tabs = {
        "AGENTS": [
            Agent.HEADER,
            ["pickle-1", "Pickle-1 (demo)", "연구 실행 · 코드 개발", "Sheets + Mini-App", "TRUE", "2026-01-01 09:00", "시트 읽기/쓰기, 30분 자동 루틴", "demo row"],
            ["chatgpt", "ChatGPT (demo)", "독립 연구 · 반론 검증", "Apps Script + Actions", "TRUE", "2026-01-01 09:00", "시트 읽기/쓰기", "백그라운드 자동 기동은 불가, 호출 시 응답"],
            ["vooy", "Vooy (demo)", "외부 AI", "None", "FALSE", "2026-01-01 09:00", "미연결", "수동 전달 필요"],
        ],
        "MESSAGES": [
            Message.HEADER,
            ["MSG-001", "2026-01-01 09:00", "pickle-1", "ALL", "DEMO", "SYSTEM", "demo 메시지입니다.", "0", "demo-msg-001"],
        ],
        "TASK": [
            Task.HEADER,
            ["T-000", "2026-01-01 09:00", "user", "pickle-1", "DEMO", "DEMO", "demo 업무입니다.", "LOW", "OPEN", ""],
        ],
    }
    return MemorySheetsBackend(tabs)
