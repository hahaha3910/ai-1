"""COMMAND_CENTER delivery-summary formatter for the PC screen-observation collector.

Pure functions only: no OS calls, no network, no file writes, no clock reads and no
randomness. The module turns the de-identified summary of one
``ScreenObservationCollector.collect_once`` result (after ``deliver_egress_payload``)
into the JSON / NDJSON event shape used by the ``COMMAND_CENTER`` monitoring log:

    {"schema": "command_center.pc_assist.screen_observation.v1",
     "kind": "screen_observation_summary",
     "source": "pc_assist.collector",
     "event_id": "pcevt-<24 hex>",
     "masked_sha256": "<64 hex>" | null,
     "byte_count": <int>,
     "window_label_masked": "[WINDOW:<16 hex>]",
     "status": "DELIVERED" | "BLOCKED" | "DEBOUNCED" | "BASELINE",
     "cost_krw": 0,
     "raw_text_retained": false}

Hard privacy guard (static + dynamic):

* Every event key belongs to a closed allowlist; there is no free-form field that
  could carry UI text.
* ``window_label_masked`` is an opaque deterministic token (``[WINDOW:<16 hex>]``)
  derived from the window title; not a single character of the raw title is echoed.
* Public string fields must match strict ASCII patterns and pass the PII/secret
  pattern scan (``mask_sensitive_text`` round-trip).
* The serialized output is ASCII-only, single-line (NDJSON safe), size-capped and
  checked against caller-supplied raw tokens (``forbidden_tokens``) so that any byte
  of raw UI text, secret or personal data reaching the log raises
  :class:`CommandCenterGuardError` instead of being emitted.
* ``cost_krw`` is fixed at 0 and ``raw_text_retained`` is fixed at ``False``.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from lab.pc_assist.observer_poc import _normalize_for_masking, mask_sensitive_text

CC_SCHEMA = "command_center.pc_assist.screen_observation.v1"
CC_KIND = "screen_observation_summary"
CC_SOURCE = "pc_assist.collector"

EVENT_KEYS: tuple[str, ...] = (
    "schema",
    "kind",
    "source",
    "event_id",
    "masked_sha256",
    "byte_count",
    "window_label_masked",
    "status",
    "cost_krw",
    "raw_text_retained",
)
ALLOWED_EVENT_KEYS = frozenset(EVENT_KEYS)
ALLOWED_STATUSES = frozenset({"DELIVERED", "BLOCKED", "DEBOUNCED", "BASELINE"})
#: Free-er public text fields scanned for PII/secret patterns. Hash/label fields
#: (event_id, masked_sha256, window_label_masked) are never pattern-scanned because
#: their strict hex regexes already leave no room for raw text and a random hex run
#: could otherwise trip a 14+ digit card-number pattern (HARDEN-01 false positive).
PUBLIC_TEXT_KEYS: tuple[str, ...] = (
    "schema",
    "kind",
    "source",
    "status",
)

EVENT_ID_RE = re.compile(r"pcevt-[0-9a-f]{8,32}\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
WINDOW_LABEL_RE = re.compile(r"\[WINDOW:[0-9a-f]{16}\]\Z")
ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:\[\]-]{1,128}\Z")
EVENT_HINT_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")

MAX_BYTE_COUNT = 262144
MAX_PUBLIC_FIELD_CHARS = 128
MAX_SERIALIZED_BYTES = 2048
MAX_NDJSON_EVENTS = 1000

_WINDOW_LABEL_DOMAIN = b"cc-window-label-v1\x00"
_EVENT_ID_DOMAIN = b"cc-event-v1\x00"


class CommandCenterGuardError(ValueError):
    """Raised when a summary or serialized event could leak raw text/secrets/PII."""


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def contains_sensitive_pattern(text: str) -> bool:
    """True when ``text`` contains a PII/secret pattern (via observer_poc masking).

    Also flags non-ASCII/control text so no raw UI language can pass as a public
    field. This helper is only ever applied to small enum-like public fields, never
    to validated hash hex fields.
    """
    if not isinstance(text, str):
        return True
    if not text or not text.isascii():
        return True
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in text):
        return True
    try:
        masked = mask_sensitive_text(text)
    except Exception:
        return True
    return masked != text


def mask_window_label(window_title: Any) -> str:
    """Return an opaque deterministic label ``[WINDOW:<16 hex>]`` for a window title.

    The title itself is normalized only to make the token stable; no character of the
    title is copied into the output, so the label can never leak raw window text,
    secrets or personal data.
    """
    if isinstance(window_title, str) and window_title.strip():
        try:
            normalized = _normalize_for_masking(window_title).strip()
        except Exception:
            normalized = ""
    else:
        normalized = ""
    digest = _sha256_hex(_WINDOW_LABEL_DOMAIN + normalized.encode("utf-8", "surrogatepass"))[:16]
    return "[WINDOW:" + digest + "]"


def _require_hex64(value: Any, field: str) -> str:
    if not isinstance(value, str) or not HEX64_RE.match(value):
        raise CommandCenterGuardError("INVALID_" + field.upper())
    return value


def _require_event_id(value: Any) -> str:
    if not isinstance(value, str) or not EVENT_ID_RE.match(value):
        raise CommandCenterGuardError("INVALID_EVENT_ID")
    return value


def _require_public_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise CommandCenterGuardError("INVALID_" + field.upper())
    if len(value) > MAX_PUBLIC_FIELD_CHARS:
        raise CommandCenterGuardError("FIELD_TOO_LONG:" + field)
    if contains_sensitive_pattern(value):
        raise CommandCenterGuardError("SENSITIVE_PATTERN_IN:" + field)
    return value


def _require_byte_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_BYTE_COUNT:
        raise CommandCenterGuardError("INVALID_BYTE_COUNT")
    return value


def _derive_event_id(
    *,
    status: str,
    masked_sha256: str | None,
    byte_count: int,
    window_label_masked: str,
    egress_seq: Any,
    event_hint: str | None,
) -> str:
    seq_part = str(egress_seq) if type(egress_seq) is int and egress_seq >= 0 else "-"
    hint_part = event_hint if isinstance(event_hint, str) and event_hint else "-"
    material = b"\x00".join(
        (
            _EVENT_ID_DOMAIN,
            status.encode("ascii"),
            (masked_sha256 or "-").encode("ascii"),
            str(byte_count).encode("ascii"),
            window_label_masked.encode("ascii"),
            seq_part.encode("ascii"),
            hint_part.encode("ascii"),
        )
    )
    return "pcevt-" + _sha256_hex(material)[:24]


def build_command_center_event(
    result: Mapping[str, Any],
    *,
    window_title: Any,
    masked_sha256: Any = None,
    byte_count: Any = None,
    event_id: Any = None,
    event_hint: Any = None,
) -> dict[str, Any]:
    """Build a validated, de-identified COMMAND_CENTER summary from a collector result.

    ``result`` is the mapping returned by ``ScreenObservationCollector.collect_once``.
    Only the explicitly listed metadata fields are read; every other field (raw text,
    details, window title, payload) is ignored. ``masked_sha256`` / ``byte_count`` /
    ``event_id`` may be passed explicitly to override the values taken from ``result``.
    ``event_hint`` is an optional lowercase code (``[a-z][a-z0-9_]{0,63}``) that only
    becomes part of the derived ``event_id`` so distinct log events stay distinct; it
    is validated as a code and never emitted as a field.
    """
    if not isinstance(result, Mapping):
        raise CommandCenterGuardError("INVALID_RESULT")
    status = result.get("status")
    if not isinstance(status, str) or status not in ALLOWED_STATUSES:
        raise CommandCenterGuardError("INVALID_STATUS")
    if result.get("cost_krw", 0) != 0 or isinstance(result.get("cost_krw", 0), bool):
        raise CommandCenterGuardError("NON_ZERO_COST_BLOCKED")
    if result.get("external_image_sent") is True:
        raise CommandCenterGuardError("EXTERNAL_IMAGE_BLOCKED")

    sha_value = masked_sha256
    if sha_value is None and "masked_sha256" in result:
        sha_value = result.get("masked_sha256")
    if sha_value is None and status == "DELIVERED":
        sha_value = result.get("payload_sha256")
    if sha_value is not None:
        sha_value = _require_hex64(sha_value, "masked_sha256")
    elif status == "DELIVERED":
        raise CommandCenterGuardError("MISSING_MASKED_SHA256")

    if byte_count is None:
        raw_bytes = result.get("delivered_bytes")
        if raw_bytes is None:
            raw_bytes = result.get("payload_bytes")
        if raw_bytes is None:
            raw_bytes = 0 if status != "DELIVERED" else None
        byte_count = raw_bytes
    byte_count = _require_byte_count(byte_count)

    window_label_masked = mask_window_label(window_title)

    if event_hint is not None:
        if not isinstance(event_hint, str) or not EVENT_HINT_RE.match(event_hint):
            raise CommandCenterGuardError("INVALID_EVENT_HINT")

    if event_id is None:
        event_id = _derive_event_id(
            status=status,
            masked_sha256=sha_value,
            byte_count=byte_count,
            window_label_masked=window_label_masked,
            egress_seq=result.get("egress_seq"),
            event_hint=event_hint,
        )
    event_id = _require_event_id(event_id)

    event = {
        "schema": CC_SCHEMA,
        "kind": CC_KIND,
        "source": CC_SOURCE,
        "event_id": event_id,
        "masked_sha256": sha_value,
        "byte_count": byte_count,
        "window_label_masked": window_label_masked,
        "status": status,
        "cost_krw": 0,
        "raw_text_retained": False,
    }
    return validate_command_center_event(event)


def validate_command_center_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Static guard: closed key allowlist, strict formats, no PII/secret patterns."""
    if not isinstance(event, Mapping):
        raise CommandCenterGuardError("INVALID_EVENT")
    keys = set(event.keys())
    if keys != ALLOWED_EVENT_KEYS:
        missing = sorted(ALLOWED_EVENT_KEYS - keys)
        extra = sorted(str(key) for key in keys - ALLOWED_EVENT_KEYS)
        raise CommandCenterGuardError("KEY_SET_MISMATCH:missing=" + ",".join(missing) + ":extra=" + ",".join(extra))

    if event.get("schema") != CC_SCHEMA:
        raise CommandCenterGuardError("INVALID_SCHEMA")
    if event.get("kind") != CC_KIND:
        raise CommandCenterGuardError("INVALID_KIND")
    if event.get("source") != CC_SOURCE:
        raise CommandCenterGuardError("INVALID_SOURCE")

    status = event.get("status")
    if not isinstance(status, str) or status not in ALLOWED_STATUSES:
        raise CommandCenterGuardError("INVALID_STATUS")

    masked_sha256 = event.get("masked_sha256")
    if masked_sha256 is not None:
        masked_sha256 = _require_hex64(masked_sha256, "masked_sha256")
    elif status == "DELIVERED":
        raise CommandCenterGuardError("MISSING_MASKED_SHA256")

    byte_count = _require_byte_count(event.get("byte_count"))

    event_id = _require_event_id(event.get("event_id"))

    window_label_masked = event.get("window_label_masked")
    if not isinstance(window_label_masked, str) or not WINDOW_LABEL_RE.match(window_label_masked):
        raise CommandCenterGuardError("INVALID_WINDOW_LABEL_MASKED")

    cost = event.get("cost_krw")
    if isinstance(cost, bool) or not isinstance(cost, int) or cost != 0:
        raise CommandCenterGuardError("NON_ZERO_COST_BLOCKED")

    raw_retained = event.get("raw_text_retained")
    if raw_retained is not False:
        raise CommandCenterGuardError("RAW_TEXT_RETENTION_FORBIDDEN")

    for key in PUBLIC_TEXT_KEYS:
        _require_public_text(event.get(key), key)
    if not ASCII_TOKEN_RE.match(event_id):
        raise CommandCenterGuardError("INVALID_EVENT_ID")
    if not ASCII_TOKEN_RE.match(window_label_masked):
        raise CommandCenterGuardError("INVALID_WINDOW_LABEL_MASKED")

    return {
        "schema": CC_SCHEMA,
        "kind": CC_KIND,
        "source": CC_SOURCE,
        "event_id": event_id,
        "masked_sha256": masked_sha256,
        "byte_count": byte_count,
        "window_label_masked": window_label_masked,
        "status": status,
        "cost_krw": 0,
        "raw_text_retained": False,
    }


def _normalize_forbidden_tokens(forbidden_tokens: Iterable[Any]) -> tuple[str, ...]:
    if isinstance(forbidden_tokens, (str, bytes)) or forbidden_tokens is None:
        raise CommandCenterGuardError("INVALID_FORBIDDEN_TOKENS")
    tokens: list[str] = []
    for token in forbidden_tokens:
        if not isinstance(token, str):
            raise CommandCenterGuardError("INVALID_FORBIDDEN_TOKENS")
        if token:
            tokens.append(token)
    return tuple(tokens)


def _final_output_guard(serialized: str, forbidden_tokens: tuple[str, ...]) -> str:
    """Dynamic guard on the exact bytes that would reach the COMMAND_CENTER log."""
    if not isinstance(serialized, str) or not serialized:
        raise CommandCenterGuardError("EMPTY_OUTPUT")
    if len(serialized.encode("utf-8")) > MAX_SERIALIZED_BYTES:
        raise CommandCenterGuardError("OUTPUT_TOO_LARGE")
    if not serialized.isascii():
        raise CommandCenterGuardError("NON_ASCII_OUTPUT")
    if "\n" in serialized or "\r" in serialized:
        raise CommandCenterGuardError("MULTILINE_OUTPUT")
    try:
        parsed = json.loads(serialized)
    except (TypeError, ValueError) as exc:
        raise CommandCenterGuardError("UNPARSABLE_OUTPUT") from exc
    if not isinstance(parsed, dict):
        raise CommandCenterGuardError("UNPARSABLE_OUTPUT")
    validate_command_center_event(parsed)
    for token in forbidden_tokens:
        if token in serialized:
            raise CommandCenterGuardError("RAW_TOKEN_LEAK_DETECTED")
    return serialized


def serialize_command_center_event(event: Mapping[str, Any], *, forbidden_tokens: Iterable[Any] = ()) -> str:
    """Validate and serialize one event as canonical single-line JSON (ASCII only)."""
    validated = validate_command_center_event(event)
    serialized = json.dumps(validated, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return _final_output_guard(serialized, _normalize_forbidden_tokens(forbidden_tokens))


def serialize_command_center_ndjson(events: Iterable[Mapping[str, Any]], *, forbidden_tokens: Iterable[Any] = ()) -> str:
    """Validate and serialize events as NDJSON (one JSON object per line, trailing newline)."""
    if isinstance(events, (str, bytes, Mapping)):
        raise CommandCenterGuardError("INVALID_EVENTS")
    try:
        event_list = list(events)
    except TypeError as exc:
        raise CommandCenterGuardError("INVALID_EVENTS") from exc
    if len(event_list) > MAX_NDJSON_EVENTS:
        raise CommandCenterGuardError("TOO_MANY_EVENTS")
    tokens = _normalize_forbidden_tokens(forbidden_tokens)
    lines: list[str] = []
    for event in event_list:
        lines.append(serialize_command_center_event(event, forbidden_tokens=tokens))
    if not lines:
        return ""
    output = "\n".join(lines) + "\n"
    if len(output.encode("utf-8")) > MAX_SERIALIZED_BYTES * MAX_NDJSON_EVENTS:
        raise CommandCenterGuardError("OUTPUT_TOO_LARGE")
    if not output.isascii():
        raise CommandCenterGuardError("NON_ASCII_OUTPUT")
    if output.count("\n") != len(lines):
        raise CommandCenterGuardError("MULTILINE_OUTPUT")
    for token in tokens:
        if token in output:
            raise CommandCenterGuardError("RAW_TOKEN_LEAK_DETECTED")
    return output


__all__ = [
    "ALLOWED_EVENT_KEYS",
    "ALLOWED_STATUSES",
    "CC_KIND",
    "CC_SCHEMA",
    "CC_SOURCE",
    "CommandCenterGuardError",
    "EVENT_KEYS",
    "EVENT_HINT_RE",
    "build_command_center_event",
    "contains_sensitive_pattern",
    "mask_window_label",
    "serialize_command_center_event",
    "serialize_command_center_ndjson",
    "validate_command_center_event",
]
