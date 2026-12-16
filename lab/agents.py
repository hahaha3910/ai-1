"""Agent identity, alias resolution and dispatch-mode classification."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

from .errors import ConflictError, ValidationError
from .models import Agent, DispatchMode, clean, parse_bool
from .timeutil import now_str

AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
RESERVED_AGENT_IDS = {"all", "user", "system", "everyone"}

# Korean nicknames used in the shared sheet that should resolve to the same
# canonical agent id (e.g. "피클 2" / "Pickle-2" -> "pickle-2").
TRANSLITERATIONS = (
    ("챗지피티", "chatgpt"),
    ("챗gpt", "chatgpt"),
    ("피클", "pickle"),
    ("부이", "vooy"),
)

# Connection descriptions that mean an automated poller actually wakes the
# agent up. Anything else connected is "queue only": the row is recorded, but
# a human must open that AI's session to deliver it.
AUTO_PATTERNS = re.compile(
    r"(30\s*분\s*자동|자동\s*(점검|루틴|폴링|수신|주기)|폴링\s*방식|자동\s*폴링|\bpoll(?:ing|er)?\b|auto[\s\-_]?poll)",
    re.IGNORECASE,
)


def normalize_alias(value: Any) -> str:
    """Normalize an agent id / display name / alias for comparison.

    ``"피클 2"``, ``"Pickle-2"`` and ``"pickle-2"`` all normalize to ``"pickle2"``.
    Display names like ``"Pickle-2 (설명)"`` are reduced to the part before the
    parenthesis.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    if "(" in text:
        head = text.split("(", 1)[0].strip()
        if head and any(ch.isalnum() for ch in head):
            text = head
    for source, target in TRANSLITERATIONS:
        text = text.replace(source, target)
    text = re.sub(r"[\s\-_./·]+", "", text)
    text = re.sub(r"[^0-9a-z가-힣]", "", text)
    return text


def display_name_aliases(display_name: str) -> set[str]:
    """Aliases derived from a display name and any parenthesised nickname."""
    parts = [display_name or ""]
    parts.extend(re.findall(r"\(([^()]*)\)", display_name or ""))
    aliases: set[str] = set()
    for part in parts:
        norm = normalize_alias(part)
        if norm:
            aliases.add(norm)
    return aliases


def agent_aliases(agent: Agent) -> set[str]:
    aliases = {normalize_alias(agent.agent_id)}
    aliases |= display_name_aliases(agent.display_name)
    aliases.discard("")
    return aliases


def resolve_agent(identifier: Any, agents: Iterable[Agent]) -> Agent | None:
    """Find an agent by exact id, normalized id, or normalized alias."""
    raw = clean(identifier)
    if not raw:
        return None
    candidates = list(agents)
    lowered = raw.lower()
    for agent in candidates:
        if agent.agent_id.lower() == lowered:
            return agent
    key = normalize_alias(raw)
    if not key:
        return None
    for agent in candidates:
        if key in agent_aliases(agent):
            return agent
    return None


def classify_dispatch(agent: Agent, auto_agent_ids: Iterable[str] | None = None) -> DispatchMode:
    """Tell apart auto-invocable agents from queue-only / unconnected ones."""
    if not agent.is_connected:
        return DispatchMode.UNCONNECTED
    if auto_agent_ids is not None:
        wanted = {str(item).strip().lower() for item in auto_agent_ids if str(item).strip()}
        return DispatchMode.AUTO if agent.agent_id.lower() in wanted else DispatchMode.QUEUE_ONLY
    haystack = " | ".join([agent.connection_type, agent.capabilities, agent.notes])
    if AUTO_PATTERNS.search(haystack):
        return DispatchMode.AUTO
    return DispatchMode.QUEUE_ONLY


def _bounded_text(payload: dict, key: str, limit: int, required: bool = False) -> str:
    value = clean(payload.get(key))
    if required and not value:
        raise ValidationError(f"{key} is required")
    if len(value) > limit:
        raise ValidationError(f"{key} is too long (max {limit} characters)")
    return value


def validate_new_agent(
    payload: Any,
    existing_agents: Iterable[Agent],
    *,
    auto_agent_ids: Iterable[str] | None = None,
) -> Agent:
    """Validate a new AGENTS row: unique id *and* unique alias."""
    if not isinstance(payload, dict):
        raise ValidationError("JSON object required for agent registration")

    agent_id = clean(payload.get("agent_id")).lower()
    if not agent_id:
        raise ValidationError("agent_id is required")
    if not (2 <= len(agent_id) <= 32):
        raise ValidationError("agent_id must be 2-32 characters")
    if not AGENT_ID_RE.match(agent_id):
        raise ValidationError("agent_id must be lowercase letters/digits separated by single hyphens")
    if agent_id in RESERVED_AGENT_IDS:
        raise ValidationError(f"agent_id is reserved: {agent_id}")

    display_name = _bounded_text(payload, "display_name", 80, required=True)
    role = _bounded_text(payload, "role", 200)
    connection_type = _bounded_text(payload, "connection_type", 200)
    capabilities = _bounded_text(payload, "capabilities", 500)
    notes = _bounded_text(payload, "notes", 500)
    last_verified_at = _bounded_text(payload, "last_verified_at", 40) or now_str()

    raw_connected = payload.get("is_connected", False)
    is_connected = parse_bool(raw_connected)

    agent = Agent(
        agent_id=agent_id,
        display_name=display_name,
        role=role,
        connection_type=connection_type,
        is_connected=is_connected,
        last_verified_at=last_verified_at,
        capabilities=capabilities,
        notes=notes,
    )

    new_aliases = agent_aliases(agent)
    for existing in existing_agents:
        if existing.agent_id.lower() == agent_id:
            raise ConflictError(f"agent_id already exists: {existing.agent_id}")
        overlap = sorted(new_aliases & agent_aliases(existing))
        if overlap:
            raise ConflictError(
                f"alias/id collides with existing agent {existing.agent_id}: {', '.join(overlap)}"
            )
    return agent
