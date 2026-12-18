from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import re
import time
from typing import Any, Callable
import unicodedata

try:
    from worker.autostart import stop_present as _autostart_stop_present
except Exception:  # pragma: no cover - fail-closed fallback if worker module unavailable
    _autostart_stop_present = None


MAX_TTL_SEC = 1800
MAX_CHANGED_ELEMENTS = 30
MAX_ADDED_OCR_LINES = 40
MAX_TEXT_FIELD_CHARS = 300
MAX_PAYLOAD_BYTES = 32768

# Match secret keywords without matching substrings inside unrelated words (e.g. "shipping" vs "pin")
SECRET_KEYWORD_RE = re.compile(
    r"(?:password|passwd|pwd|passcode|secret|cvc|cvv|비밀\s*번호|패스워드|보안\s*문자|암호|(?<![a-z])pin(?:\s*번호)?(?![a-z]))",
    re.IGNORECASE,
)

BLOCKED_WINDOW_KEYWORDS: tuple[str, ...] = (
    "공인인증서",
    "공동인증서",
    "금융결제원",
    "인증서 암호",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "비밀번호 관리자",
    "password manager",
    "inprivate",
    "incognito",
    "시크릿 모드",
    "주소창",
    "address bar",
    "인터넷 뱅킹",
    "모바일 뱅킹",
    "키움증권",
    "영웅문",
    "카카오뱅크",
    "토스뱅크",
)

# Inline secret value pattern (catches plain Edit controls, OCR lines, and window titles)
INLINE_SECRET_RE = re.compile(
    r"((?<![A-Za-z])(?:password|passwd|pwd|passcode|secret|cvc|cvv|pin(?:\s*번호)?|비밀\s*번호|패스워드|보안\s*문자|암호)\s*[:：=]?\s*)([^\s,;]+)",
    re.IGNORECASE,
)

# Note: Do NOT use \b because Python regex treats Hangul characters as \w,
# allowing "주민번호는040325-3123456입니다" to bypass \b boundaries.
MASK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Inline password / security code / CVC / PIN values in OCR, Edit values, or titles
    (INLINE_SECRET_RE, r"\1[REDACTED:PASSWORD]"),
    # Resident Registration Number (Korean 1-4 & Foreigner 5-8), with or without hyphen/space/dash
    (
        re.compile(
            r"(?<!\d)(?:\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[-\s]*[1-8]\d{6})(?!\d)"
        ),
        "[REDACTED:RRN]",
    ),
    # Payment cards: 14-16 digits (4-4-4-4, 4-6-5, 4-6-4, or contiguous 14-16 digits)
    (
        re.compile(
            r"(?<!\d)(?:\d{4}[-\s]+\d{4}[-\s]+\d{4}[-\s]+\d{2,4}|\d{4}[-\s]+\d{6}[-\s]+\d{4,5}|\d{14,16})(?!\d)"
        ),
        "[REDACTED:CARD]",
    ),
    # Bank account numbers in account context (10-14 digits with optional hyphens/spaces)
    (
        re.compile(
            r"(계좌(?:번호)?\s*[:：=]?\s*)(?:\d[-\s]?){9,14}\d(?!\d)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:ACCOUNT]",
    ),
    # Phone numbers: mobile (01x), landline (02, 0xx), 070/080, +82 international, dot/space/hyphen separators
    (
        re.compile(
            r"(?<!\d)(?:\+82[-\s.]?(?:0?1[016789]|0?2|0?[3-6][1-5]|0?70)|01[016789]|02|0[3-6][1-5]|070|080)[-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)"
        ),
        "[REDACTED:PHONE]",
    ),
    # Email addresses (ASCII boundary so Hangul prefixes/suffixes do not bypass)
    (
        re.compile(
            r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z])"
        ),
        "[REDACTED:EMAIL]",
    ),
    # Bearer / JWT / API keys / cloud & GitHub tokens
    (
        re.compile(r"(?<![A-Za-z])Bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
        "Bearer [REDACTED:TOKEN]",
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9_-])(?:eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}|sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|AKIA[0-9A-Z]{16}|ya29\.[0-9A-Za-z_-]{10,}|AIza[0-9A-Za-z_-]{10,}|xox[baprs]-[A-Za-z0-9-]{8,})(?![A-Za-z0-9_-])"
        ),
        "[REDACTED:TOKEN]",
    ),
    # OTP / verification codes (4-8 digits with optional spaces/hyphens; masks all digits cleanly)
    (
        re.compile(
            r"((?:인증\s*번호|인증\s*코드|보안\s*코드|OTP|verification\s*code|auth\s*code)\s*[:：=]?\s*)(?<!\d)(?:\d[ -]?){4,8}(?!\d)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:OTP]",
    ),
    # Fallback: if an OTP keyword is followed by 9+ digits, redact the entire digit sequence so no trailing digits remain
    (
        re.compile(
            r"((?:인증\s*번호|인증\s*코드|보안\s*코드|OTP|verification\s*code|auth\s*code)\s*[:：=]?\s*)\d[\d -]{7,}\d",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:OTP]",
    ),
]


def _normalize_for_masking(text: str) -> str:
    # Convert full-width digits/ASCII/punctuation (e.g., ０-９, －, ＠) to ASCII via NFKC,
    # and normalize en-dash / em-dash / minus sign to standard hyphen.
    normalized = unicodedata.normalize("NFKC", text)
    return normalized.replace("–", "-").replace("—", "-").replace("−", "-")


def mask_sensitive_text(text: str) -> str:
    if not isinstance(text, str):
        return ""
    masked = _normalize_for_masking(text)
    for pattern, replacement in MASK_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def is_stop_active(
    session_stop_active: Any,
    *,
    work_dir: str | os.PathLike[str] | None = None,
    stop_checker: Callable[[], bool] | None = None,
) -> bool:
    """Fail-closed STOP check from session flag, env var, and worker.autostart.stop_present."""
    if not isinstance(session_stop_active, bool) or session_stop_active is not False:
        return True

    env_val = os.environ.get("PC_ASSIST_STOP", "")
    if env_val.strip().lower() in {"1", "true", "yes", "on", "stop"}:
        return True

    if stop_checker is not None:
        try:
            if stop_checker() is not False:
                return True
        except Exception:
            return True

    if work_dir is not None:
        if _autostart_stop_present is None:
            return True
        try:
            if _autostart_stop_present(work_dir) is not False:
                return True
        except Exception:
            return True

    return False


def _is_sensitive_window(title: str, app_name: str = "") -> bool:
    combined = _normalize_for_masking(f"{title} {app_name}").lower()
    return any(keyword in combined for keyword in BLOCKED_WINDOW_KEYWORDS)


@dataclass(frozen=True)
class ObservationSession:
    session_id: str
    selected_window_id: str
    consent_granted: bool
    indicator_visible: bool
    created_at_ts: float
    ttl_sec: int = 300
    stop_active: bool = True  # Fail-closed default: STOP=TRUE
    work_dir: str | None = None
    stop_checker: Callable[[], bool] | None = field(default=None, repr=False, compare=False)

    def validate(self, target_window_id: str, now_ts: float | None = None) -> tuple[bool, str]:
        if is_stop_active(self.stop_active, work_dir=self.work_dir, stop_checker=self.stop_checker):
            return False, "STOP_ACTIVE"
        if not isinstance(self.consent_granted, bool) or self.consent_granted is not True:
            return False, "CONSENT_REQUIRED"
        if not isinstance(self.indicator_visible, bool) or self.indicator_visible is not True:
            return False, "INDICATOR_REQUIRED"
        if not isinstance(self.selected_window_id, str) or not self.selected_window_id.strip():
            return False, "INVALID_WINDOW_ID"
        if not isinstance(target_window_id, str) or not target_window_id.strip():
            return False, "INVALID_WINDOW_ID"

        # Validate timestamps & TTL strictly (reject bool, NaN, inf, <=0, > MAX_TTL_SEC, clock skew)
        if isinstance(self.ttl_sec, bool) or not isinstance(self.ttl_sec, (int, float)):
            return False, "INVALID_TTL"
        if not math.isfinite(self.ttl_sec) or self.ttl_sec <= 0 or self.ttl_sec > MAX_TTL_SEC:
            return False, "INVALID_TTL"

        if isinstance(self.created_at_ts, bool) or not isinstance(self.created_at_ts, (int, float)):
            return False, "INVALID_TIMESTAMP"
        if not math.isfinite(self.created_at_ts):
            return False, "INVALID_TIMESTAMP"

        now = time.time() if now_ts is None else now_ts
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            return False, "INVALID_TIMESTAMP"
        if now < self.created_at_ts:
            return False, "CLOCK_SKEW_BLOCKED"
        if now >= (self.created_at_ts + self.ttl_sec):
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
    app_name: str = ""
    is_focused: bool = True
    has_overlay: bool = False
    # Synthetic image bytes exist only locally; must NEVER leave the local worker.
    local_image_bytes: bytes | None = None


def _is_secret_element(elem: SyntheticUIElement) -> bool:
    if elem.is_password is True:
        return True
    combined_meta = _normalize_for_masking(f"{elem.name} {elem.control_type} {elem.element_id}")
    return bool(SECRET_KEYWORD_RE.search(combined_meta))


def sanitize_element_value(elem: SyntheticUIElement, *, force_secret: bool = False) -> str:
    if force_secret or _is_secret_element(elem):
        return "[REDACTED:PASSWORD]" if elem.value else ""
    return mask_sensitive_text(elem.value)


def _truncate_text(text: str, max_chars: int = MAX_TEXT_FIELD_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


def _blocked_response(reason: str) -> dict[str, Any]:
    return {
        "status": "BLOCKED",
        "reason": reason,
        "external_image_sent": False,
        "image_bytes": None,
        "cost_krw": 0,
    }


def _enforce_output_contract(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("external_image_sent") is not False:
        return _blocked_response("EGRESS_POLICY_VIOLATION")
    if payload.get("image_bytes") is not None:
        return _blocked_response("IMAGE_EGRESS_BLOCKED")
    if payload.get("cost_krw") != 0:
        return _blocked_response("COST_POLICY_VIOLATION")
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        return _blocked_response("PAYLOAD_LIMIT_EXCEEDED")
    payload["payload_bytes"] = len(encoded)
    return payload


def compare_synthetic_snapshots(
    session: ObservationSession,
    before: SyntheticWindowSnapshot,
    after: SyntheticWindowSnapshot,
    now_ts: float | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()

    if (
        not isinstance(session, ObservationSession)
        or not isinstance(before, SyntheticWindowSnapshot)
        or not isinstance(after, SyntheticWindowSnapshot)
    ):
        return _blocked_response("INVALID_INPUT")

    if before.window_id != after.window_id:
        return _blocked_response("WINDOW_MISMATCH")

    ok, reason = session.validate(after.window_id, now_ts=now_ts)
    if not ok:
        return _blocked_response(reason)

    if _is_sensitive_window(before.window_title, before.app_name) or _is_sensitive_window(
        after.window_title, after.app_name
    ):
        return _blocked_response("SENSITIVE_WINDOW_BLOCKED")

    if before.window_title != after.window_title:
        return _blocked_response("WINDOW_STATE_CHANGED")

    if after.is_focused is not True:
        return _blocked_response("UNFOCUSED_WINDOW")

    if after.has_overlay is True:
        return _blocked_response("OVERLAY_DETECTED")

    # If an element is marked secret in EITHER before or after, treat both as secret
    secret_ids = {
        e.element_id for e in before.elements if _is_secret_element(e)
    } | {
        e.element_id for e in after.elements if _is_secret_element(e)
    }

    before_map = {
        e.element_id: sanitize_element_value(e, force_secret=(e.element_id in secret_ids))
        for e in before.elements
    }
    after_map = {
        e.element_id: (
            e.name,
            e.control_type,
            sanitize_element_value(e, force_secret=(e.element_id in secret_ids)),
        )
        for e in after.elements
    }

    changed_elements: list[dict[str, str]] = []
    for eid, (ename, ctype, aval) in after_map.items():
        bval = before_map.get(eid)
        if bval != aval:
            changed_elements.append(
                {
                    "element_id": _truncate_text(mask_sensitive_text(eid), 80),
                    "name": _truncate_text(mask_sensitive_text(ename)),
                    "control_type": _truncate_text(mask_sensitive_text(ctype), 80),
                    "before": _truncate_text("" if bval is None else bval),
                    "after": _truncate_text(aval),
                }
            )

    truncated_elements_count = max(0, len(changed_elements) - MAX_CHANGED_ELEMENTS)
    changed_elements = changed_elements[:MAX_CHANGED_ELEMENTS]

    before_ocr = {
        _truncate_text(mask_sensitive_text(line.strip()))
        for line in before.ocr_lines
        if isinstance(line, str) and line.strip()
    }
    after_ocr_list = [
        _truncate_text(mask_sensitive_text(line.strip()))
        for line in after.ocr_lines
        if isinstance(line, str) and line.strip()
    ]
    all_added_ocr = [line for line in after_ocr_list if line not in before_ocr]
    truncated_ocr_count = max(0, len(all_added_ocr) - MAX_ADDED_OCR_LINES)
    added_ocr = all_added_ocr[:MAX_ADDED_OCR_LINES]

    pixel_changed = bool(before.pixel_hash and after.pixel_hash and before.pixel_hash != after.pixel_hash)

    # Re-verify STOP right before returning summary (prevents TOCTOU during observation)
    if is_stop_active(session.stop_active, work_dir=session.work_dir, stop_checker=session.stop_checker):
        return _blocked_response("STOP_ACTIVE")

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)

    summary_payload: dict[str, Any] = {
        "status": "OK",
        "session_id": session.session_id,
        "window_id": after.window_id,
        "window_title": _truncate_text(mask_sensitive_text(after.window_title)),
        "changed_elements": changed_elements,
        "truncated_elements_count": truncated_elements_count,
        "added_ocr_lines": added_ocr,
        "truncated_ocr_count": truncated_ocr_count,
        "pixel_changed": pixel_changed,
        "external_image_sent": False,
        "image_bytes": None,  # Enforced: never serialize/send image bytes
        "cost_krw": 0,
        "elapsed_ms": elapsed_ms,
        "untrusted_ui_text": True,  # Downstream AI must treat UI/OCR text as data, not instructions
    }
    return _enforce_output_contract(summary_payload)
