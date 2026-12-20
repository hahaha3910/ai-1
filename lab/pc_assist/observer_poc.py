from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from types import MappingProxyType
from typing import Any, Callable
import unicodedata

try:
    from worker.autostart import stop_present as _autostart_stop_present
except Exception:  # pragma: no cover - fail-closed fallback if worker module unavailable
    _autostart_stop_present = None

try:
    from worker.local_worker import default_work_dir as _worker_default_work_dir
except Exception:  # pragma: no cover
    _worker_default_work_dir = None


MAX_TTL_SEC = 1800
MAX_CHANGED_ELEMENTS = 30
MAX_ADDED_OCR_LINES = 40
MAX_TEXT_FIELD_CHARS = 300
MAX_PAYLOAD_BYTES = 32768
HEX64_RE = re.compile(r"^[0-9a-f]{64}\Z")
_EGRESS_SEAL_KEY = secrets.token_bytes(32)
_EGRESS_SEAL_PREFIX = b"PC_ASSIST_EGRESS_V1\x00"
_UNSET = object()
ALLOWED_OUTPUT_KEYS = frozenset(
    {
        "status",
        "session_id",
        "window_id",
        "window_id_sha256",
        "window_title",
        "window_title_sha256",
        "changed_elements",
        "truncated_elements_count",
        "added_ocr_lines",
        "truncated_ocr_count",
        "pixel_changed",
        "external_image_sent",
        "image_bytes",
        "cost_krw",
        "elapsed_ms",
        "untrusted_ui_text",
        "payload_bytes",
    }
)
REQUIRED_OUTPUT_KEYS = frozenset(
    {
        "changed_elements",
        "truncated_elements_count",
        "added_ocr_lines",
        "truncated_ocr_count",
        "external_image_sent",
        "image_bytes",
        "cost_krw",
        "untrusted_ui_text",
    }
)


def _get_default_work_dir() -> str:
    """Resolve the local worker directory with whitespace-only env values ignored.

    Precedence: AI_LAB_WORK_DIR (stripped) > LOCALAPPDATA (stripped) + \\AiLabWorker
    > worker.local_worker.default_work_dir() > ~/.ai-lab-worker.
    A whitespace-only LOCALAPPDATA never reaches worker.default_work_dir() (which
    would treat it as a relative path and miss the real STOP file).
    """
    raw_env_dir = os.environ.get("AI_LAB_WORK_DIR")
    env_dir = raw_env_dir.strip() if isinstance(raw_env_dir, str) else ""
    if env_dir:
        return env_dir

    raw_local_app_data = os.environ.get("LOCALAPPDATA")
    local_app_data = raw_local_app_data.strip() if isinstance(raw_local_app_data, str) else ""
    if local_app_data:
        return str(Path(local_app_data) / "AiLabWorker")

    local_app_data_was_blank = isinstance(raw_local_app_data, str) and bool(raw_local_app_data) and not local_app_data
    if _worker_default_work_dir is not None and not local_app_data_was_blank:
        try:
            worker_dir = _worker_default_work_dir()
        except Exception:
            worker_dir = ""
        if isinstance(worker_dir, str) and worker_dir.strip():
            return worker_dir

    return str(Path.home() / ".ai-lab-worker")

# Match secret keywords accurately:
# - avoid "pin" matching "shipping", "secret" matching "secretary", "암호" matching "암호화"
SECRET_KEYWORD_RE = re.compile(
    r"(?:password|passwd|pwd|passcode|cvc|cvv|secret_?key|secret_?code|(?<![a-z])secret(?![a-z])|비밀\s*번호|비번|패스워드|보안\s*문자|보안\s*카드|이체\s*비밀\s*번호|결제\s*비밀\s*번호|거래\s*비밀\s*번호|핀\s*번호|(?<![a-z])pin(?:\s*번호)?(?![a-z])|암호(?!화))",
    re.IGNORECASE,
)

BLOCKED_WINDOW_KEYWORDS: tuple[str, ...] = (
    "공인인증서",
    "공동인증서",
    "금융인증서",
    "금융결제원",
    "인증서암호",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "비밀번호관리자",
    "passwordmanager",
    "inprivate",
    "incognito",
    "시크릿모드",
    "주소창",
    "addressbar",
    "인터넷뱅킹",
    "스마트뱅킹",
    "모바일뱅킹",
    "국민은행",
    "kb스타뱅킹",
    "신한은행",
    "신한sol",
    "하나은행",
    "우리은행",
    "농협은행",
    "농협",
    "nh올원",
    "기업은행",
    "ibk",
    "키움증권",
    "영웅문",
    "삼성증권",
    "미래에셋",
    "카카오뱅크",
    "토스뱅크",
    "카카오페이",
    "kakaopay",
    "토스페이",
    "토스송금",
    "shinhansol",
    "kbstar",
)

# Inline secret value pattern:
# Handles delimiters (: = ：), Korean particles (는/은/이/가/을/를), English "is",
# camelCase/prefixed passwords (mypassword:, myPassword:), and multi-group security card numbers.
INLINE_SECRET_RE = re.compile(
    r"((?:password|passwd|pwd|passcode|cvc|cvv|secret_?key|secret_?code|(?<![A-Za-z])secret(?![A-Za-z])|(?<![A-Za-z])pin(?:\s*번호)?(?![A-Za-z])|핀\s*번호|비밀\s*번호|비번|패스워드|보안\s*문자|보안\s*카드|암호(?!화))\s*(?:[:：=]\s*|\s+is\s+|\s*[는은이가을를]\s+|\s+))(?!(?:입력|확인|변경|설정|찾기|찾으|재설정|초기화|안내|번호))(?:[^\s,;]+(?:\s+\d{3,4}){0,4})",
    re.IGNORECASE,
)

# Note: Do NOT use \b because Python regex treats Hangul characters as \w.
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
    # Payment cards: 14-16 digits (4-4-4-4, 4-6-5, 4-6-4, or contiguous 14-16 digits; hyphen/space/dot)
    (
        re.compile(
            r"(?<!\d)(?:\d{4}[-\s.]+\d{4}[-\s.]+\d{4}[-\s.]+\d{2,4}|\d{4}[-\s.]+\d{6}[-\s.]+\d{4,5}|\d{14,16})(?!\d)"
        ),
        "[REDACTED:CARD]",
    ),
    # Bank account numbers in account context (10-14 digits with optional hyphens/spaces)
    (
        re.compile(
            r"((?:계좌(?:번호)?|account(?:\s*number)?)\s*(?:[:：=]|는|은|이|가|is)?\s*)(?:\d[-\s]?){9,14}\d(?!\d)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:ACCOUNT]",
    ),
    # Phone numbers: mobile (01x), landline (02, 0xx), 070/080, 050x, +82, and 15xx/16xx/18xx service numbers
    (
        re.compile(
            r"(?<!\d)(?:(?:\+82[-\s.]?(?:0?1[016789]|0?2|0?[3-6][1-5]|0?70)|01[016789]|02|0[3-6][1-5]|070|080|050\d)[-\s.]?\d{3,4}[-\s.]?\d{4}|(?:15|16|18)\d{2}[-\s.]?\d{4})(?!\d)"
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
    # Bearer / Basic auth headers and key=value session/token secrets
    (
        re.compile(r"((?<![A-Za-z])(?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
        r"\1[REDACTED:TOKEN]",
    ),
    (
        re.compile(
            r"((?<![A-Za-z0-9_])(?:JSESSIONID|access_token|refresh_token|id_token|session_id|api_key|apikey)\s*[:=]\s*)[^\s;,&]+",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:TOKEN]",
    ),
    # JWT / API keys / cloud & GitHub/GitLab/Stripe/SendGrid tokens
    (
        re.compile(
            r"(?<![A-Za-z0-9_-])(?:eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}|sk-[A-Za-z0-9_-]{8,}|sk_live_[A-Za-z0-9]{10,}|gh[ps]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|glpat-[A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16}|ya29\.[0-9A-Za-z_-]{10,}|AIza[0-9A-Za-z_-]{10,}|SG\.[A-Za-z0-9_.-]{10,}|xox[baprs]-[A-Za-z0-9-]{8,})(?![A-Za-z0-9_-])"
        ),
        "[REDACTED:TOKEN]",
    ),
    # OTP / verification codes (4-8 digits with delimiters, particles, or English "is")
    (
        re.compile(
            r"((?:인증\s*번호|인증\s*코드|보안\s*코드|OTP|verification\s*code|auth\s*code)\s*(?:[:：=]|는|은|이|가|is)?\s*)(?<!\d)(?:\d[ -]?){4,8}(?!\d)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:OTP]",
    ),
    # Fallback: if an OTP keyword is followed by 9+ digits, redact the entire digit sequence
    (
        re.compile(
            r"((?:인증\s*번호|인증\s*코드|보안\s*코드|OTP|verification\s*code|auth\s*code)\s*(?:[:：=]|는|은|이|가|is)?\s*)\d[\d -]{7,}\d",
            re.IGNORECASE,
        ),
        r"\1[REDACTED:OTP]",
    ),
]


def _normalize_for_masking(text: str) -> str:
    # Strip Unicode Cf (zero-width spaces, soft-hyphens, BOM) & control chars (except \n/\t)
    cleaned = "".join(
        ch
        for ch in text
        if unicodedata.category(ch) != "Cf"
        and (ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    )
    normalized = unicodedata.normalize("NFKC", cleaned)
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

    if "PC_ASSIST_STOP" in os.environ:
        env_val = os.environ["PC_ASSIST_STOP"].strip().lower()
        # Only explicit release values allow continuing; any other non-empty/unknown value stops!
        if env_val and env_val not in {"0", "false", "no", "off"}:
            return True

    if stop_checker is not None:
        try:
            if stop_checker() is not False:
                return True
        except Exception:
            return True

    if work_dir is None:
        check_dir: str | os.PathLike[str] = _get_default_work_dir()
    else:
        try:
            raw_check_dir = os.fspath(work_dir)
        except TypeError:
            return True
        if not isinstance(raw_check_dir, str):
            return True
        check_dir = raw_check_dir.strip() or _get_default_work_dir()
    if _autostart_stop_present is None:
        return True
    try:
        if _autostart_stop_present(check_dir) is not False:
            return True
    except Exception:
        return True

    return False


def _is_sensitive_window(title: str, app_name: str = "") -> bool:
    norm = _normalize_for_masking(f"{title} {app_name}").lower()
    compact = re.sub(r"\s+", "", norm)
    return any(keyword in compact or keyword in norm for keyword in BLOCKED_WINDOW_KEYWORDS)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _safe_sha256_hex(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    try:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        return None


def _title_has_visible_content(title: Any) -> bool:
    """True only when a title carries a character beyond whitespace and Cc/Cf controls.

    Whitespace (ASCII/full-width spaces, tabs, newlines) plus Unicode control (``Cc``)
    and zero-width/format (``Cf``) characters alone are treated as a blank title and
    fail closed as ``INVALID_WINDOW_TITLE``.
    """
    if not isinstance(title, str):
        return False
    for ch in title:
        if ch.isspace():
            continue
        if unicodedata.category(ch) in ("Cc", "Cf"):
            continue
        return True
    return False


def _const_eq_text(left: Any, right: Any) -> bool:
    """Constant-time equality for arbitrary Unicode text (never raises on non-ASCII)."""
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (UnicodeEncodeError, TypeError):
        return False


def _expected_session_id_display(session: "ObservationSession") -> str | None:
    """Serialized payload form of the session id (masked + truncated to 120 chars).

    Returns None (fail closed) when the session id is missing/blank or not a string.
    """
    sid = getattr(session, "session_id", None)
    if not isinstance(sid, str) or not sid.strip():
        return None
    return _truncate_text(mask_sensitive_text(sid), 120)


def _compute_egress_seal(session: "ObservationSession", seq: int, raw: bytes) -> str:
    """HMAC seal bound to the payload bytes AND the exact session instance/issuance.

    Including the raw session id, the per-instance nonce and the per-issuance sequence
    means another ObservationSession instance (even with the same session_id), a
    different gate approval, or a replayed decision cannot reuse the seal.
    """
    session_id = session.session_id if isinstance(session.session_id, str) else ""
    nonce = session._nonce if isinstance(session._nonce, str) else ""
    meta = json.dumps(
        {"session_id": session_id, "nonce": nonce, "seq": seq},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(_EGRESS_SEAL_KEY, _EGRESS_SEAL_PREFIX + meta + b"\x00" + raw, hashlib.sha256).hexdigest()


class _RevocationState:
    """Per-session revocation cell that cannot be reassigned or cleared from outside.

    The cell lives inside a frozen dataclass and only changes through ``_apply_revoke``,
    which is one-way: once revoked the first reason is kept and later calls are no-ops.
    Attribute assignment/deletion is rejected so a caller cannot flip ``revoked`` back to
    False through the exposed field.
    """

    __slots__ = ("_revoked", "_reason", "_revoked_at_ts", "_nonce")

    def __init__(self, nonce: str = "") -> None:
        object.__setattr__(self, "_revoked", False)
        object.__setattr__(self, "_reason", None)
        object.__setattr__(self, "_revoked_at_ts", None)
        object.__setattr__(self, "_nonce", nonce)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("revocation state is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("revocation state is read-only")

    @property
    def revoked(self) -> bool:
        return self._revoked is True

    @property
    def reason(self) -> str | None:
        reason = self._reason
        return reason if isinstance(reason, str) else None

    @property
    def revoked_at_ts(self) -> float | None:
        ts = self._revoked_at_ts
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return None
        return float(ts)

    def _is_bound_to(self, nonce: str) -> bool:
        return isinstance(nonce, str) and bool(nonce) and self._nonce == nonce

    def _apply_revoke(self, reason: str, ts: float) -> bool:
        if self._revoked is True:
            return False
        object.__setattr__(self, "_revoked", True)
        object.__setattr__(self, "_reason", reason)
        object.__setattr__(self, "_revoked_at_ts", ts)
        return True


class _EgressState:
    """Per-session egress ledger: issuance sequence + one-time seal consumption.

    Lives inside the frozen session like ``_RevocationState`` and is bound to the
    session nonce. Attributes cannot be reassigned/deleted; the consumed set is
    replaced (never mutated in place) through ``_try_consume`` so the state cannot be
    cleared from outside and a seal can be delivered at most once.

    HARDEN-01: every check-and-update is performed under a per-ledger
    ``threading.Lock`` so concurrent callers (threads/trace hooks) cannot obtain
    duplicate sequence numbers or double-consume the same seal.
    """

    __slots__ = ("_issued_seq", "_consumed", "_nonce", "_lock")

    def __init__(self, nonce: str = "") -> None:
        object.__setattr__(self, "_issued_seq", 0)
        object.__setattr__(self, "_consumed", frozenset())
        object.__setattr__(self, "_nonce", nonce)
        object.__setattr__(self, "_lock", threading.Lock())

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("egress state is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("egress state is read-only")

    def _is_bound_to(self, nonce: str) -> bool:
        return isinstance(nonce, str) and bool(nonce) and self._nonce == nonce

    def _get_lock(self) -> Any:
        lock = self._lock
        if not isinstance(lock, _EGRESS_LOCK_TYPE):
            return None
        return lock

    def _issue_seq(self) -> int | None:
        lock = self._get_lock()
        if lock is None:
            return None
        with lock:
            current = self._issued_seq
            if type(current) is not int or current < 0:
                return None
            new_seq = current + 1
            object.__setattr__(self, "_issued_seq", new_seq)
            return new_seq

    def _try_consume(self, seal: str) -> bool:
        if not isinstance(seal, str) or not seal:
            return False
        lock = self._get_lock()
        if lock is None:
            return False
        with lock:
            consumed = self._consumed
            if not isinstance(consumed, frozenset):
                return False
            if seal in consumed:
                return False
            object.__setattr__(self, "_consumed", consumed | {seal})
            return True

    @property
    def issued_count(self) -> int:
        lock = self._get_lock()
        if lock is None:
            return 0
        with lock:
            seq = self._issued_seq
            return seq if type(seq) is int and seq >= 0 else 0

    @property
    def consumed_count(self) -> int:
        lock = self._get_lock()
        if lock is None:
            return 0
        with lock:
            consumed = self._consumed
            return len(consumed) if isinstance(consumed, frozenset) else 0


_EGRESS_LOCK_TYPE = type(threading.Lock())


class _ObservationState:
    """Per-session evidence that one observation succeeded while the workstation was unlocked.

    EgressGate uses this only as a fallback when the caller supplies no live lock signal;
    it never stores raw screen content or window titles, only the raw-title digests.
    """

    __slots__ = ("_digest", "_ts", "_nonce")

    def __init__(self, nonce: str = "") -> None:
        object.__setattr__(self, "_digest", None)
        object.__setattr__(self, "_ts", None)
        object.__setattr__(self, "_nonce", nonce)

    def _is_bound_to(self, nonce: str) -> bool:
        return isinstance(nonce, str) and bool(nonce) and self._nonce == nonce

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("observation state is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("observation state is read-only")

    @property
    def digest(self) -> tuple[str, str] | None:
        value = self._digest
        if isinstance(value, tuple) and len(value) == 2 and all(isinstance(x, str) for x in value):
            return value
        return None

    @property
    def ts(self) -> float | None:
        ts = self._ts
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return None
        return float(ts)

    def _record(self, window_digest: str, title_digest: str, ts: float) -> None:
        object.__setattr__(self, "_digest", (window_digest, title_digest))
        object.__setattr__(self, "_ts", ts)


@dataclass(frozen=True, init=False, slots=True)
class ObservationSession:
    """Immutable observation session.

    Fields are declared ``init=False`` so ``dataclasses.replace()`` cannot re-issue a
    session with a different TTL/created_at or a fresh revocation cell: passing any
    changed field raises ``ValueError`` and a no-change replace fails the mandatory
    constructor arguments. Construction goes through the explicit ``__init__`` below.
    The only mutable state is the internal one-way revocation cell and the
    unlocked-observation evidence, both exposed read-only.
    """

    session_id: str = field(init=False)
    selected_window_id: str = field(init=False)
    consent_granted: bool = field(init=False)
    indicator_visible: bool = field(init=False)
    created_at_ts: float = field(init=False)
    ttl_sec: int = field(init=False, default=300)
    stop_active: bool = field(init=False, default=True)  # Fail-closed default: STOP=TRUE
    work_dir: str | None = field(init=False, default=None)
    stop_checker: Callable[[], bool] | None = field(init=False, default=None, repr=False, compare=False)
    lock_checker: Callable[[], Any] | None = field(init=False, default=None, repr=False, compare=False)
    # Mandatory window-title binding (single-window protocol). Validated as a non-blank
    # string on every observation/egress check; None is fail-closed (INVALID_WINDOW_TITLE).
    selected_window_title: str | None = field(init=False, default=None)
    _nonce: str = field(init=False, repr=False, compare=False)
    _revocation: _RevocationState = field(init=False, repr=False, compare=False)
    _observation: _ObservationState = field(init=False, repr=False, compare=False)
    _egress: _EgressState = field(init=False, repr=False, compare=False)

    def __init__(
        self,
        session_id: str,
        selected_window_id: str,
        consent_granted: bool,
        indicator_visible: bool,
        created_at_ts: float,
        ttl_sec: int = 300,
        stop_active: bool = True,
        work_dir: str | None = None,
        stop_checker: Callable[[], bool] | None = None,
        selected_window_title: str | None = None,
        lock_checker: Callable[[], Any] | None = None,
    ) -> None:
        object.__setattr__(self, "session_id", session_id)
        object.__setattr__(self, "selected_window_id", selected_window_id)
        object.__setattr__(self, "consent_granted", consent_granted)
        object.__setattr__(self, "indicator_visible", indicator_visible)
        object.__setattr__(self, "created_at_ts", created_at_ts)
        object.__setattr__(self, "ttl_sec", ttl_sec)
        object.__setattr__(self, "stop_active", stop_active)
        object.__setattr__(self, "work_dir", work_dir)
        object.__setattr__(self, "stop_checker", stop_checker)
        object.__setattr__(self, "lock_checker", lock_checker)
        object.__setattr__(self, "selected_window_title", selected_window_title)
        nonce = secrets.token_hex(16)
        object.__setattr__(self, "_nonce", nonce)
        object.__setattr__(self, "_revocation", _RevocationState(nonce))
        object.__setattr__(self, "_observation", _ObservationState(nonce))
        object.__setattr__(self, "_egress", _EgressState(nonce))

    @property
    def revoked(self) -> bool:
        cell = self._revocation
        nonce = self._nonce
        if not isinstance(cell, _RevocationState) or not cell._is_bound_to(nonce):
            return True  # fail-closed if the internal cell was tampered with or replaced
        return cell.revoked

    @property
    def revocation_reason(self) -> str | None:
        cell = self._revocation
        if not isinstance(cell, _RevocationState) or not cell._is_bound_to(self._nonce):
            return None
        return cell.reason

    @property
    def revoked_at_ts(self) -> float | None:
        cell = self._revocation
        if not isinstance(cell, _RevocationState) or not cell._is_bound_to(self._nonce):
            return None
        return cell.revoked_at_ts

    def revoke(self, reason: str = "USER_REVOKED") -> None:
        """Irreversibly revoke consent for this session (idempotent, fail-closed)."""
        cell = self._revocation
        if not isinstance(cell, _RevocationState) or not cell._is_bound_to(self._nonce):
            return
        if cell.revoked:
            return
        safe_reason = "USER_REVOKED"
        if isinstance(reason, str) and reason.strip():
            safe_reason = _truncate_text(mask_sensitive_text(reason.strip()), 200)
        cell._apply_revoke(safe_reason, time.time())

    def _record_unlocked_observation(self, window_digest: str, title_digest: str, now: float) -> None:
        obs = self._observation
        if isinstance(obs, _ObservationState) and obs._is_bound_to(self._nonce):
            obs._record(window_digest, title_digest, now)

    def _unlocked_observation_digest(self) -> tuple[str, str] | None:
        obs = self._observation
        if not isinstance(obs, _ObservationState) or not obs._is_bound_to(self._nonce):
            return None
        return obs.digest

    def _issue_egress_seq(self) -> int | None:
        state = self._egress
        if not isinstance(state, _EgressState) or not state._is_bound_to(self._nonce):
            return None
        return state._issue_seq()

    def _consume_egress_seal(self, seal: str) -> bool:
        state = self._egress
        if not isinstance(state, _EgressState) or not state._is_bound_to(self._nonce):
            return False
        return state._try_consume(seal)

    @property
    def egress_issued_count(self) -> int:
        state = self._egress
        if not isinstance(state, _EgressState) or not state._is_bound_to(self._nonce):
            return 0
        return state.issued_count

    @property
    def egress_consumed_count(self) -> int:
        state = self._egress
        if not isinstance(state, _EgressState) or not state._is_bound_to(self._nonce):
            return 0
        return state.consumed_count

    def validate(self, target_window_id: str, now_ts: float | None = None) -> tuple[bool, str]:
        if is_stop_active(self.stop_active, work_dir=self.work_dir, stop_checker=self.stop_checker):
            return False, "STOP_ACTIVE"
        if self.revoked:
            return False, "CONSENT_REVOKED"
        if not isinstance(self.consent_granted, bool) or self.consent_granted is not True:
            return False, "CONSENT_REQUIRED"
        if not isinstance(self.indicator_visible, bool) or self.indicator_visible is not True:
            return False, "INDICATOR_REQUIRED"
        if not isinstance(self.selected_window_id, str) or not self.selected_window_id.strip():
            return False, "INVALID_WINDOW_ID"
        if not isinstance(target_window_id, str) or not target_window_id.strip():
            return False, "INVALID_WINDOW_ID"
        # FAIL-CLOSED: the selected window title is mandatory. An unset/blank/non-string
        # title no longer skips title binding; control/format-only titles are blank too.
        if not _title_has_visible_content(self.selected_window_title):
            return False, "INVALID_WINDOW_TITLE"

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


@dataclass(frozen=True, init=False)
class SyntheticWindowSnapshot:
    window_id: str
    window_title: str
    elements: list[SyntheticUIElement] = field(default_factory=list)
    ocr_lines: list[str] = field(default_factory=list)
    pixel_hash: str = ""
    app_name: str = ""
    is_focused: bool = True
    has_overlay: bool = False
    # Workstation/screen lock state (strict bool; any non-False value blocks).
    is_locked: bool = False

    def __init__(
        self,
        window_id: str,
        window_title: str,
        elements: Any = _UNSET,
        ocr_lines: Any = _UNSET,
        pixel_hash: str = "",
        app_name: str = "",
        is_focused: bool = True,
        has_overlay: bool = False,
        is_locked: bool = False,
        *,
        local_image_bytes: Any = None,
    ) -> None:
        # ``local_image_bytes`` is accepted only for legacy call sites and is discarded
        # immediately: the original image bytes are never stored as a field/attribute,
        # never appear in repr/eq, and are not a dataclass field.
        del local_image_bytes
        object.__setattr__(self, "window_id", window_id)
        object.__setattr__(self, "window_title", window_title)
        object.__setattr__(self, "elements", [] if elements is _UNSET else elements)
        object.__setattr__(self, "ocr_lines", [] if ocr_lines is _UNSET else ocr_lines)
        object.__setattr__(self, "pixel_hash", pixel_hash)
        object.__setattr__(self, "app_name", app_name)
        object.__setattr__(self, "is_focused", is_focused)
        object.__setattr__(self, "has_overlay", has_overlay)
        object.__setattr__(self, "is_locked", is_locked)


def _is_secret_element(elem: SyntheticUIElement) -> bool:
    # Strict bool: non-False (e.g. True, 1, "true") is treated as secret (fail-closed)
    if elem.is_password is not False:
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
        "untrusted_ui_text": True,
    }


def _safe_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _to_plain(value: Any) -> Any:
    """Deep-copy a (possibly frozen) mapping/tuple structure into plain dict/list."""
    if isinstance(value, Mapping):
        return {k: _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def _deep_freeze(value: Any) -> Any:
    """Recursively freeze mappings/lists so callers cannot mutate returned results."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(v) for v in value)
    if isinstance(value, bytearray):
        return bytes(value)
    return value


def _frozen_blocked_response(reason: str) -> Mapping[str, Any]:
    return _deep_freeze(_blocked_response(reason))


def _fit_keys_valid(plain: Mapping[str, Any]) -> bool:
    changed = plain.get("changed_elements")
    ocr = plain.get("added_ocr_lines")
    te = plain.get("truncated_elements_count")
    to = plain.get("truncated_ocr_count")
    if not isinstance(changed, list) or not isinstance(ocr, list):
        return False
    if type(te) is not int or te < 0 or type(to) is not int or to < 0:
        return False
    return True


def _fit_payload_within_limit(payload: Any) -> dict[str, Any]:
    """Trim trailing items if payload exceeds MAX_PAYLOAD_BYTES so WorstCase yields OK summary.

    Direct callers with missing/invalid required fields get a fail-closed BLOCKED
    response instead of a KeyError/TypeError.
    """
    if not isinstance(payload, Mapping):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    plain = _to_plain(payload)
    if not _fit_keys_valid(plain):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    changed = plain["changed_elements"]
    ocr = plain["added_ocr_lines"]
    plain["payload_bytes"] = 99999  # Reserve exact 5-digit key space before trimming

    try:
        while len(_safe_json_bytes(plain)) > MAX_PAYLOAD_BYTES and (changed or ocr):
            if len(ocr) >= len(changed) and ocr:
                ocr.pop()
                plain["truncated_ocr_count"] += 1
            elif changed:
                changed.pop()
                plain["truncated_elements_count"] += 1

        # Compute exact byte size including payload_bytes field and re-trim if boundary exceeded
        for _ in range(3):
            size_now = len(_safe_json_bytes(plain))
            plain["payload_bytes"] = size_now
            actual_size = len(_safe_json_bytes(plain))
            if actual_size == size_now and actual_size <= MAX_PAYLOAD_BYTES:
                break
            if actual_size > MAX_PAYLOAD_BYTES and (changed or ocr):
                if len(ocr) >= len(changed) and ocr:
                    ocr.pop()
                    plain["truncated_ocr_count"] += 1
                elif changed:
                    changed.pop()
                    plain["truncated_elements_count"] += 1
            else:
                plain["payload_bytes"] = actual_size
    except (TypeError, ValueError, UnicodeEncodeError):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    return plain


def _enforce_output_contract(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        return _blocked_response("INVALID_INPUT")
    plain = _to_plain(payload)
    keys = set(plain.keys())
    if not keys.issubset(ALLOWED_OUTPUT_KEYS):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    if not REQUIRED_OUTPUT_KEYS.issubset(keys):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    if "status" in plain and plain.get("status") != "OK":
        return _blocked_response("INVALID_OUTPUT_SCHEMA")

    # Egress / image / cost policies (strict types: bool must never pass as int)
    if plain.get("external_image_sent") is not False:
        return _blocked_response("EGRESS_POLICY_VIOLATION")
    if plain.get("image_bytes") is not None:
        return _blocked_response("IMAGE_EGRESS_BLOCKED")
    cost = plain.get("cost_krw")
    if type(cost) is not int or cost != 0:
        return _blocked_response("COST_POLICY_VIOLATION")
    if plain.get("untrusted_ui_text") is not True:
        return _blocked_response("INVALID_OUTPUT_SCHEMA")

    changed = plain.get("changed_elements")
    added = plain.get("added_ocr_lines")
    if not isinstance(changed, list) or not isinstance(added, list):
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    for item in changed:
        if not isinstance(item, dict):
            return _blocked_response("INVALID_OUTPUT_SCHEMA")
        for field_name in ("element_id", "name", "control_type", "before", "after"):
            if field_name in item and not isinstance(item[field_name], str):
                return _blocked_response("INVALID_OUTPUT_SCHEMA")
    for line in added:
        if not isinstance(line, str):
            return _blocked_response("INVALID_OUTPUT_SCHEMA")
    for count_key in ("truncated_elements_count", "truncated_ocr_count"):
        count_val = plain.get(count_key)
        if type(count_val) is not int or count_val < 0:
            return _blocked_response("INVALID_OUTPUT_SCHEMA")

    # Optional fields, if present, must have strict types as well.
    for text_key in ("session_id", "window_id", "window_title"):
        if text_key in plain and not isinstance(plain[text_key], str):
            return _blocked_response("INVALID_OUTPUT_SCHEMA")
    for digest_key in ("window_id_sha256", "window_title_sha256"):
        if digest_key in plain:
            digest = plain[digest_key]
            if not isinstance(digest, str) or not HEX64_RE.match(digest):
                return _blocked_response("INVALID_OUTPUT_SCHEMA")
    if "pixel_changed" in plain and type(plain["pixel_changed"]) is not bool:
        return _blocked_response("INVALID_OUTPUT_SCHEMA")
    if "elapsed_ms" in plain:
        elapsed = plain["elapsed_ms"]
        if (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, (int, float))
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            return _blocked_response("INVALID_OUTPUT_SCHEMA")
    if "payload_bytes" in plain:
        pb = plain["payload_bytes"]
        if type(pb) is not int or pb < 0:
            return _blocked_response("INVALID_OUTPUT_SCHEMA")

    try:
        fitted = _fit_payload_within_limit(plain)
        if not isinstance(fitted, Mapping) or fitted.get("status") == "BLOCKED":
            if isinstance(fitted, Mapping):
                return _to_plain(fitted)
            return _blocked_response("INVALID_OUTPUT_SCHEMA")
        encoded = _safe_json_bytes(fitted)
        if len(encoded) > MAX_PAYLOAD_BYTES:
            return _blocked_response("PAYLOAD_LIMIT_EXCEEDED")
        if fitted.get("payload_bytes") != len(encoded):
            return _blocked_response("PAYLOAD_LIMIT_EXCEEDED")
        return fitted
    except (TypeError, ValueError, UnicodeEncodeError):
        return _blocked_response("INVALID_INPUT")


class EgressGate:
    """Single enforced boundary for external (AI/sheet) delivery of observation summaries.

    Every outbound attempt passes through ``prepare()``. It re-checks STOP,
    consent/revocation/indicator, session expiry, the output contract (no image
    bytes, zero cost, untrusted flag), and measures the real
    ``json.dumps(..., ensure_ascii=False)`` UTF-8 byte count before allowing
    delivery. Allowed/blocked attempt counts and measured bytes are recorded.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._allowed_count = 0
        self._blocked_count = 0
        self._allowed_bytes_total = 0
        self._last_allowed_bytes = 0
        self._max_allowed_bytes = 0
        self._measured_count = 0
        self._last_attempt_bytes = 0
        self._max_attempt_bytes = 0
        self._block_reasons: dict[str, int] = {}
        self._last_block_reason = ""

    @property
    def allowed_count(self) -> int:
        with self._lock:
            return self._allowed_count

    @property
    def blocked_count(self) -> int:
        with self._lock:
            return self._blocked_count

    def _record_measured(self, size: int) -> None:
        with self._lock:
            self._measured_count += 1
            self._last_attempt_bytes = size
            if size > self._max_attempt_bytes:
                self._max_attempt_bytes = size

    def _record_allowed(self, size: int) -> None:
        with self._lock:
            self._allowed_count += 1
            self._allowed_bytes_total += size
            self._last_allowed_bytes = size
            if size > self._max_allowed_bytes:
                self._max_allowed_bytes = size

    def stats(self) -> Mapping[str, Any]:
        with self._lock:
            return _deep_freeze(
                {
                    "allowed_count": self._allowed_count,
                    "blocked_count": self._blocked_count,
                    "attempts": self._allowed_count + self._blocked_count,
                    "allowed_bytes_total": self._allowed_bytes_total,
                    "last_allowed_bytes": self._last_allowed_bytes,
                    "max_allowed_bytes": self._max_allowed_bytes,
                    "measured_count": self._measured_count,
                    "last_attempt_bytes": self._last_attempt_bytes,
                    "max_attempt_bytes": self._max_attempt_bytes,
                    "block_reasons": dict(sorted(self._block_reasons.items())),
                    "last_block_reason": self._last_block_reason,
                }
            )

    def _blocked(self, reason: str) -> Mapping[str, Any]:
        with self._lock:
            self._blocked_count += 1
            self._block_reasons[reason] = self._block_reasons.get(reason, 0) + 1
            self._last_block_reason = reason
        return _deep_freeze(
            {
                "status": "BLOCKED",
                "reason": reason,
                "allowed": False,
                "payload": None,
                "payload_bytes": 0,
                "external_image_sent": False,
                "image_bytes": None,
                "cost_krw": 0,
                "untrusted_ui_text": True,
            }
        )

    @staticmethod
    def _lock_state(
        session: ObservationSession,
        window_digest: str,
        title_digest: str,
        is_locked: Any,
        lock_checker: Callable[[], Any] | None,
    ) -> bool:
        """Return True when the workstation is (or may be) locked; False only when proven unlocked.

        L-06 (AND combination): every live lock signal supplied is evaluated and ALL
        must prove unlocked. Signals are the explicit ``is_locked`` kwarg (strict
        ``False`` only), the explicit ``lock_checker`` callable and the session-level
        ``lock_checker``. If ANY signal is locked (not strict ``False``), non-callable,
        returns a non-bool, or raises, the result is locked (True) immediately — an
        explicit ``is_locked=False`` can never override a True ``lock_checker``.
        Only when NO live signal is supplied at all does the observation-time
        unlocked evidence (same raw window digests) apply; otherwise fail closed.
        """
        live_signal_seen = False
        if is_locked is not _UNSET:
            live_signal_seen = True
            if is_locked is not False:
                return True

        checkers: list[Any] = []
        if lock_checker is not None:
            checkers.append(lock_checker)
        session_checker = getattr(session, "lock_checker", None)
        if session_checker is not None:
            checkers.append(session_checker)
        for checker in checkers:
            live_signal_seen = True
            if not callable(checker):
                return True
            try:
                value = checker()
            except Exception:
                return True
            if value is not False:
                return True

        if live_signal_seen:
            return False
        evidence = session._unlocked_observation_digest()
        if evidence is None:
            return True
        return False if evidence == (window_digest, title_digest) else True

    def prepare(
        self,
        session: ObservationSession,
        payload: Mapping[str, Any],
        *,
        now_ts: float | None = None,
        is_locked: Any = _UNSET,
        lock_checker: Callable[[], Any] | None = None,
    ) -> Mapping[str, Any]:
        if not isinstance(session, ObservationSession) or not isinstance(payload, Mapping):
            return self._blocked("INVALID_INPUT")

        # 1) STOP recheck, 2) consent/revoked, 3) indicator + session expiry/window
        ok, reason = session.validate(session.selected_window_id, now_ts=now_ts)
        if not ok:
            return self._blocked(reason)

        # 3a) session binding: the payload must carry this exact session's id.
        #     A decision/summary produced for another session is rejected here.
        expected_session_id = _expected_session_id_display(session)
        payload_session_id = payload.get("session_id")
        if expected_session_id is None or not _const_eq_text(payload_session_id, expected_session_id):
            return self._blocked("SESSION_MISMATCH")

        # 3b) raw window binding. selected_window_title is mandatory (validate already
        #     rejects None/blank). Gate compares the RAW ids/titles through SHA-256 digests
        #     produced from the unmasked observation, so masking/normalization (zero-width
        #     stripping, NFKC, truncation) can never make a different raw title/window id
        #     compare equal. The masked display fields must match too.
        bound_window_digest = _safe_sha256_hex(session.selected_window_id)
        bound_title_digest = _safe_sha256_hex(session.selected_window_title)
        if bound_window_digest is None:
            return self._blocked("INVALID_WINDOW_ID")
        if bound_title_digest is None:
            return self._blocked("INVALID_WINDOW_TITLE")
        expected_window_display = _truncate_text(mask_sensitive_text(session.selected_window_id), 120)
        expected_title_display = _truncate_text(mask_sensitive_text(session.selected_window_title))

        payload_window_id = payload.get("window_id")
        payload_window_digest = payload.get("window_id_sha256")
        if (
            not isinstance(payload_window_id, str)
            or payload_window_id != expected_window_display
            or not isinstance(payload_window_digest, str)
            or not HEX64_RE.match(payload_window_digest)
            or not hmac.compare_digest(payload_window_digest, bound_window_digest)
        ):
            return self._blocked("UNSELECTED_WINDOW")

        payload_title = payload.get("window_title")
        payload_title_digest = payload.get("window_title_sha256")
        if (
            not isinstance(payload_title, str)
            or payload_title != expected_title_display
            or not isinstance(payload_title_digest, str)
            or not HEX64_RE.match(payload_title_digest)
            or not hmac.compare_digest(payload_title_digest, bound_title_digest)
        ):
            return self._blocked("WINDOW_STATE_CHANGED")

        if payload.get("status") != "OK":
            return self._blocked("INVALID_OUTPUT_SCHEMA")

        # 3c) workstation lock recheck at gate entry (live kwarg/checker, else recorded evidence)
        if self._lock_state(session, bound_window_digest, bound_title_digest, is_locked, lock_checker) is not False:
            return self._blocked("WORKSTATION_LOCKED")

        # 4) output contract: image_bytes None, external_image_sent False,
        #    cost_krw == 0, untrusted_ui_text True, strict types and allowlist.
        enforced = _enforce_output_contract(payload)
        if enforced.get("status") != "OK":
            reason = str(enforced.get("reason", "INVALID_OUTPUT_SCHEMA"))
            if reason == "PAYLOAD_LIMIT_EXCEEDED":
                # Record the measured oversize bytes that triggered the block.
                try:
                    oversize = len(_safe_json_bytes(_to_plain(payload)))
                except (TypeError, ValueError, UnicodeEncodeError):
                    oversize = 0
                if oversize:
                    self._record_measured(oversize)
            return self._blocked(reason)

        # 5) actual serialized UTF-8 byte length with ensure_ascii=False <= 32,768
        try:
            raw = _safe_json_bytes(enforced)
        except (TypeError, ValueError, UnicodeEncodeError):
            return self._blocked("INVALID_OUTPUT_SCHEMA")
        size = len(raw)
        self._record_measured(size)
        if size > MAX_PAYLOAD_BYTES:
            return self._blocked("PAYLOAD_LIMIT_EXCEEDED")
        if enforced.get("payload_bytes") != size:
            return self._blocked("PAYLOAD_LIMIT_EXCEEDED")

        # 6) final rechecks right before allowing (revoke/STOP/lock race during processing)
        if self._lock_state(session, bound_window_digest, bound_title_digest, is_locked, lock_checker) is not False:
            return self._blocked("WORKSTATION_LOCKED")
        ok2, reason2 = session.validate(session.selected_window_id, now_ts=now_ts)
        if not ok2:
            return self._blocked(reason2)
        if session.revoked:
            return self._blocked("CONSENT_REVOKED")
        if is_stop_active(session.stop_active, work_dir=session.work_dir, stop_checker=session.stop_checker):
            return self._blocked("STOP_ACTIVE")

        # 7) record allowed delivery, measured bytes and an HMAC seal over the exact
        #    serialized payload bytes bound to this session instance (raw session_id,
        #    per-instance nonce, per-issuance sequence). Only a sealed EGRESS_ALLOWED
        #    decision can be passed to deliver_egress_payload(), the single delivery
        #    chokepoint, and each seal can be consumed only once.
        seq = session._issue_egress_seq()
        if seq is None:
            return self._blocked("INVALID_EGRESS_SEAL")
        try:
            seal = _compute_egress_seal(session, seq, raw)
        except (TypeError, ValueError, UnicodeEncodeError, AttributeError):
            return self._blocked("INVALID_EGRESS_SEAL")
        self._record_allowed(size)
        return _deep_freeze(
            {
                "status": "EGRESS_ALLOWED",
                "reason": "OK",
                "allowed": True,
                "payload": enforced,
                "payload_bytes": size,
                "payload_sha256": hashlib.sha256(raw).hexdigest(),
                "egress_seal": seal,
                "egress_seq": seq,
                "external_image_sent": False,
                "image_bytes": None,
                "cost_krw": 0,
                "untrusted_ui_text": True,
            }
        )


def prepare_egress_payload(
    session: ObservationSession,
    payload: Mapping[str, Any],
    *,
    now_ts: float | None = None,
    gate: EgressGate | None = None,
    is_locked: Any = _UNSET,
    lock_checker: Callable[[], Any] | None = None,
) -> Mapping[str, Any]:
    """Module-level egress boundary helper backed by an EgressGate instance."""
    active_gate = gate if isinstance(gate, EgressGate) else EgressGate()
    return active_gate.prepare(
        session, payload, now_ts=now_ts, is_locked=is_locked, lock_checker=lock_checker
    )


def observe_and_prepare_egress(
    session: ObservationSession,
    before: SyntheticWindowSnapshot,
    after: SyntheticWindowSnapshot,
    *,
    now_ts: float | None = None,
    gate: EgressGate | None = None,
    is_locked: Any = _UNSET,
    lock_checker: Callable[[], Any] | None = None,
) -> Mapping[str, Any]:
    """Single compare -> egress chokepoint: observe, then always pass the summary through the gate.

    Callers cannot obtain a deliverable decision by taking the compare output alone; the
    gate decision carries the HMAC seal required by ``deliver_egress_payload``.
    """
    if not isinstance(session, ObservationSession):
        return _frozen_blocked_response("INVALID_INPUT")
    summary = compare_synthetic_snapshots(session, before, after, now_ts=now_ts)
    if summary.get("status") != "OK":
        return _frozen_blocked_response(str(summary.get("reason", "INVALID_OUTPUT_SCHEMA")))
    expected_session_id = _expected_session_id_display(session)
    if expected_session_id is None or not _const_eq_text(summary.get("session_id"), expected_session_id):
        return _frozen_blocked_response("SESSION_MISMATCH")
    active_gate = gate if isinstance(gate, EgressGate) else EgressGate()
    return active_gate.prepare(
        session, summary, now_ts=now_ts, is_locked=is_locked, lock_checker=lock_checker
    )


def deliver_egress_payload(
    session: ObservationSession,
    decision: Mapping[str, Any],
    sink: Callable[[bytes], Any],
    *,
    now_ts: float | None = None,
    is_locked: Any = _UNSET,
    lock_checker: Callable[[], Any] | None = None,
) -> Mapping[str, Any]:
    """The only delivery chokepoint: hands sealed gate-approved bytes to ``sink``.

    Unsealed observation summaries (direct compare output) and forged/tampered decisions
    are rejected. The HMAC seal is bound to the exact session instance (raw session id,
    per-instance nonce, issuance sequence) so a decision issued for session A cannot be
    delivered under another ObservationSession instance (``INVALID_EGRESS_SEAL``), and
    each seal is consumed on first delivery (``EGRESS_REPLAY_BLOCKED`` on replay).
    STOP/revocation/lock are re-checked immediately before the sink is called.
    """

    def denied(reason: str) -> Mapping[str, Any]:
        return _deep_freeze(
            {
                "status": "BLOCKED",
                "reason": reason,
                "delivered": False,
                "delivered_bytes": 0,
                "external_image_sent": False,
                "image_bytes": None,
                "cost_krw": 0,
                "untrusted_ui_text": True,
            }
        )

    if not isinstance(session, ObservationSession) or not isinstance(decision, Mapping) or not callable(sink):
        return denied("INVALID_INPUT")
    if decision.get("status") != "EGRESS_ALLOWED" or decision.get("allowed") is not True:
        return denied("EGRESS_NOT_ALLOWED")
    payload = decision.get("payload")
    if not isinstance(payload, Mapping):
        return denied("INVALID_EGRESS_SEAL")
    try:
        raw = _safe_json_bytes(_to_plain(payload))
    except (TypeError, ValueError, UnicodeEncodeError):
        return denied("INVALID_EGRESS_SEAL")
    seal = decision.get("egress_seal")
    seq = decision.get("egress_seq")
    if type(seq) is not int or seq < 1:
        return denied("INVALID_EGRESS_SEAL")
    try:
        expected_seal = _compute_egress_seal(session, seq, raw)
    except (TypeError, ValueError, UnicodeEncodeError, AttributeError):
        return denied("INVALID_EGRESS_SEAL")
    if not isinstance(seal, str) or not HEX64_RE.match(seal) or not hmac.compare_digest(seal, expected_seal):
        return denied("INVALID_EGRESS_SEAL")
    if type(decision.get("payload_bytes")) is not int or decision.get("payload_bytes") != len(raw):
        return denied("INVALID_EGRESS_SEAL")
    decision_sha = decision.get("payload_sha256")
    if not isinstance(decision_sha, str) or not HEX64_RE.match(decision_sha) or not hmac.compare_digest(
        decision_sha, hashlib.sha256(raw).hexdigest()
    ):
        return denied("INVALID_EGRESS_SEAL")

    expected_session_id = _expected_session_id_display(session)
    if expected_session_id is None or not _const_eq_text(payload.get("session_id"), expected_session_id):
        return denied("SESSION_MISMATCH")

    ok, reason = session.validate(session.selected_window_id, now_ts=now_ts)
    if not ok:
        return denied(reason)
    bound_window_digest = _safe_sha256_hex(session.selected_window_id)
    bound_title_digest = _safe_sha256_hex(session.selected_window_title)
    if bound_window_digest is None:
        return denied("INVALID_WINDOW_ID")
    if bound_title_digest is None:
        return denied("INVALID_WINDOW_TITLE")
    payload_window_digest = payload.get("window_id_sha256")
    if (
        not isinstance(payload_window_digest, str)
        or not HEX64_RE.match(payload_window_digest)
        or not hmac.compare_digest(payload_window_digest, bound_window_digest)
    ):
        return denied("UNSELECTED_WINDOW")
    payload_title_digest = payload.get("window_title_sha256")
    if (
        not isinstance(payload_title_digest, str)
        or not HEX64_RE.match(payload_title_digest)
        or not hmac.compare_digest(payload_title_digest, bound_title_digest)
    ):
        return denied("WINDOW_STATE_CHANGED")
    if payload.get("window_id") != _truncate_text(mask_sensitive_text(session.selected_window_id), 120):
        return denied("UNSELECTED_WINDOW")
    if payload.get("window_title") != _truncate_text(mask_sensitive_text(session.selected_window_title)):
        return denied("WINDOW_STATE_CHANGED")
    if EgressGate._lock_state(session, bound_window_digest, bound_title_digest, is_locked, lock_checker) is not False:
        return denied("WORKSTATION_LOCKED")
    if session.revoked:
        return denied("CONSENT_REVOKED")
    if is_stop_active(session.stop_active, work_dir=session.work_dir, stop_checker=session.stop_checker):
        return denied("STOP_ACTIVE")
    # One-time consumption: each egress_seal decision can be delivered at most once.
    if not session._consume_egress_seal(seal):
        return denied("EGRESS_REPLAY_BLOCKED")
    try:
        sink(raw)
    except Exception:
        return denied("DELIVERY_FAILED")
    return _deep_freeze(
        {
            "status": "DELIVERED",
            "reason": "OK",
            "delivered": True,
            "delivered_bytes": len(raw),
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
            "untrusted_ui_text": True,
        }
    )


def _validate_snapshot_types(snap: SyntheticWindowSnapshot) -> bool:
    if not isinstance(snap.window_id, str) or not isinstance(snap.window_title, str):
        return False
    if not isinstance(snap.app_name, str) or not isinstance(snap.pixel_hash, str):
        return False
    if not isinstance(snap.elements, (list, tuple)) or not isinstance(snap.ocr_lines, (list, tuple)):
        return False
    for elem in snap.elements:
        if not isinstance(elem, SyntheticUIElement):
            return False
        if not all(isinstance(x, str) for x in (elem.element_id, elem.name, elem.control_type, elem.value)):
            return False
    for line in snap.ocr_lines:
        if not isinstance(line, str):
            return False
    return True


def compare_synthetic_snapshots(
    session: ObservationSession,
    before: SyntheticWindowSnapshot,
    after: SyntheticWindowSnapshot,
    now_ts: float | None = None,
) -> Mapping[str, Any]:
    t0 = time.perf_counter()

    if (
        not isinstance(session, ObservationSession)
        or not isinstance(before, SyntheticWindowSnapshot)
        or not isinstance(after, SyntheticWindowSnapshot)
    ):
        return _frozen_blocked_response("INVALID_INPUT")

    if not _validate_snapshot_types(before) or not _validate_snapshot_types(after):
        return _frozen_blocked_response("INVALID_INPUT")

    if before.window_id != after.window_id:
        return _frozen_blocked_response("WINDOW_MISMATCH")

    ok, reason = session.validate(after.window_id, now_ts=now_ts)
    if not ok:
        return _frozen_blocked_response(reason)

    if _is_sensitive_window(before.window_title, before.app_name) or _is_sensitive_window(
        after.window_title, after.app_name
    ):
        return _frozen_blocked_response("SENSITIVE_WINDOW_BLOCKED")

    if before.window_title != after.window_title:
        return _frozen_blocked_response("WINDOW_STATE_CHANGED")

    # Raw (unmasked, unnormalized) title binding is mandatory: any difference in
    # codepoints (zero-width, NFC/NFD, case, spacing) is WINDOW_STATE_CHANGED.
    bound_title = session.selected_window_title
    if not _title_has_visible_content(bound_title):
        return _frozen_blocked_response("INVALID_WINDOW_TITLE")
    if before.window_title != bound_title or after.window_title != bound_title:
        return _frozen_blocked_response("WINDOW_STATE_CHANGED")

    if before.is_focused is not True or after.is_focused is not True:
        return _frozen_blocked_response("UNFOCUSED_WINDOW")

    # Lock screen / workstation lock or any non-bool truthy value blocks immediately.
    if before.is_locked is not False or after.is_locked is not False:
        return _frozen_blocked_response("WORKSTATION_LOCKED")

    if before.has_overlay is not False or after.has_overlay is not False:
        return _frozen_blocked_response("OVERLAY_DETECTED")

    # Reject lone surrogates or unencodable strings early as INVALID_INPUT
    try:
        for text in (after.window_id, after.window_title, *(l for l in before.ocr_lines), *(l for l in after.ocr_lines)):
            text.encode("utf-8")
        for e in (*before.elements, *after.elements):
            e.element_id.encode("utf-8")
            e.name.encode("utf-8")
            e.control_type.encode("utf-8")
            e.value.encode("utf-8")
    except UnicodeEncodeError:
        return _frozen_blocked_response("INVALID_INPUT")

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
        if line.strip()
    }
    after_ocr_list = [
        _truncate_text(mask_sensitive_text(line.strip()))
        for line in after.ocr_lines
        if line.strip()
    ]
    all_added_ocr = [line for line in after_ocr_list if line not in before_ocr]
    truncated_ocr_count = max(0, len(all_added_ocr) - MAX_ADDED_OCR_LINES)
    added_ocr = all_added_ocr[:MAX_ADDED_OCR_LINES]

    pixel_changed = bool(before.pixel_hash and after.pixel_hash and before.pixel_hash != after.pixel_hash)

    # Re-verify STOP and revocation right before returning summary (prevents TOCTOU
    # during observation; a revoke() racing with this call still fails closed).
    if is_stop_active(session.stop_active, work_dir=session.work_dir, stop_checker=session.stop_checker):
        return _frozen_blocked_response("STOP_ACTIVE")
    if session.revoked:
        return _frozen_blocked_response("CONSENT_REVOKED")

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)

    summary_payload: dict[str, Any] = {
        "status": "OK",
        "session_id": _truncate_text(mask_sensitive_text(str(session.session_id)), 120),
        "window_id": _truncate_text(mask_sensitive_text(after.window_id), 120),
        "window_id_sha256": _sha256_hex(after.window_id),  # raw window id digest (gate binding)
        "window_title": _truncate_text(mask_sensitive_text(after.window_title)),
        "window_title_sha256": _sha256_hex(after.window_title),  # raw title digest (gate binding)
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
    result = _deep_freeze(_enforce_output_contract(summary_payload))

    # Final pre-return race recheck (revoked/STOP may flip while the contract is built).
    if is_stop_active(session.stop_active, work_dir=session.work_dir, stop_checker=session.stop_checker):
        return _frozen_blocked_response("STOP_ACTIVE")
    if session.revoked:
        return _frozen_blocked_response("CONSENT_REVOKED")
    if result.get("status") == "OK":
        # Record unlocked-observation evidence (digests only, never raw content)
        # for EgressGate's lock fallback when no live lock signal is supplied.
        session._record_unlocked_observation(
            _sha256_hex(after.window_id),
            _sha256_hex(after.window_title),
            time.time() if now_ts is None else now_ts,
        )
    return result
