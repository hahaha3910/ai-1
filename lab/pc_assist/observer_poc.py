from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import time
from typing import Any


SECRET_FIELD_KEYWORDS = ("password", "passwd", "pwd", "비밀번호", "pin", "cvc", "cvv", "보안문자")

MASK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b\d{6}-[1-4]\d{6}\b"), "[REDACTED:RRN]"),
    (re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"), "[REDACTED:CARD]"),
    (re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b"), "[REDACTED:PHONE]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED:EMAIL]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{10,}|AIza[0-9A-Za-z_-]{10,}|xox[baprs]-[A-Za-z0-9-]{8,})\b"), "[REDACTED:TOKEN]"),
    (re.compile(r"(인증번호\s*[:：]?\s*)\d{4,8}"), r"\1[REDACTED:OTP]"),
]


@dataclass(frozen=True)
class ObservationSession:
    session_id: str
    selected_window_id: str
    consent_granted: bool
    indicator_visible: bool
    created_at_ts: float
    ttl_sec: int = 300
    stop_active: bool = True  # Fail-closed default: STOP=TRUE

    def validate(self, target_window_id: str, now_ts: float | None = None) -> tuple[bool, str]:
        now = time.time() if now_ts is None else now_ts
        if self.stop_active:
            return False, "STOP_ACTIVE"
        if not self.consent_granted:
            return False, "CONSENT_REQUIRED"
        if not self.indicator_visible:
            return False, "INDICATOR_REQUIRED"
        if now > (self.created_at_ts + self.ttl_sec):
            return False, "SESSION_EXPIRED"
        if target_window_id != self.selected_window_id:
            return False, "UNSELECTED_WINDOW"
        return True, "OK"


@dataclass(frozen=True)
class SyntheticUIElement:
    element_id: str
    name: str
    control_type: str
    value: str = ""
    is_password: bool = False


@dataclass(frozen=True)
class SyntheticWindowSnapshot:
    window_id: str
    window_title: str
    elements: list[SyntheticUIElement] = field(default_factory=list)
    ocr_lines: list[str] = field(default_factory=list)
    pixel_hash: str = ""
    # Synthetic image bytes exist only locally; must NEVER leave the local worker.
    local_image_bytes: bytes | None = None


def mask_sensitive_text(text: str) -> str:
    masked = text
    for pattern, replacement in MASK_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def sanitize_element_value(elem: SyntheticUIElement) -> str:
    lowered = elem.name.lower()
    if elem.is_password or any(k in lowered for k in SECRET_FIELD_KEYWORDS):
        return "[REDACTED:PASSWORD]" if elem.value else ""
    return mask_sensitive_text(elem.value)


def compare_synthetic_snapshots(
    session: ObservationSession,
    before: SyntheticWindowSnapshot,
    after: SyntheticWindowSnapshot,
    now_ts: float | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()

    if before.window_id != after.window_id:
        return {
            "status": "BLOCKED",
            "reason": "WINDOW_MISMATCH",
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
        }

    ok, reason = session.validate(after.window_id, now_ts=now_ts)
    if not ok:
        return {
            "status": "BLOCKED",
            "reason": reason,
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
        }

    before_map = {e.element_id: sanitize_element_value(e) for e in before.elements}
    after_map = {e.element_id: (e.name, e.control_type, sanitize_element_value(e)) for e in after.elements}

    changed_elements: list[dict[str, str]] = []
    for eid, (ename, ctype, aval) in after_map.items():
        bval = before_map.get(eid)
        if bval != aval:
            changed_elements.append(
                {
                    "element_id": eid,
                    "name": mask_sensitive_text(ename),
                    "control_type": ctype,
                    "before": "" if bval is None else bval,
                    "after": aval,
                }
            )

    before_ocr = {mask_sensitive_text(line.strip()) for line in before.ocr_lines if line.strip()}
    after_ocr_list = [mask_sensitive_text(line.strip()) for line in after.ocr_lines if line.strip()]
    added_ocr = [line for line in after_ocr_list if line not in before_ocr]

    pixel_changed = bool(before.pixel_hash and after.pixel_hash and before.pixel_hash != after.pixel_hash)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)

    summary_payload: dict[str, Any] = {
        "status": "OK",
        "session_id": session.session_id,
        "window_id": after.window_id,
        "window_title": mask_sensitive_text(after.window_title),
        "changed_elements": changed_elements,
        "added_ocr_lines": added_ocr,
        "pixel_changed": pixel_changed,
        "external_image_sent": False,
        "image_bytes": None,  # Enforced: never serialize/send image bytes
        "cost_krw": 0,
        "elapsed_ms": elapsed_ms,
    }
    summary_payload["payload_bytes"] = len(json.dumps(summary_payload, ensure_ascii=False).encode("utf-8"))
    return summary_payload
