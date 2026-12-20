"""Standard alert event schema + in-memory outbox for the lab (PKL1-RP-OPS-001).

This is the producer-side contract that sits between the lab's operational
layers (``lab/orchestrator.py``, ``lab/budget_state.py``, ``lab/queue_server.py``)
and Vooy-1's delivery/monitoring design.  It does **not** send anything: every
event is built as a synthetic record with ``delivery.sent = false`` and
``delivery.live_verified = false`` (실발송 금지, 즉시 알림 미검증), and the
outbox is an in-memory gate only.

Aligned with the field tables already recorded in the shared lab sheet:

* ``VOOY1-RP-005-FIELDS`` (REPORT row 78) — P0 alert title
  ``[P0] {code} {한 줄 요약}`` and the fixed six-line body order
  (발생 시각 KST · 심각도 · 영향 범위 · 지금 필요한 조치 1개 · 자동 조치 결과 ·
  다음 확인 시각); forbidden: raw sheet rows, e-mail addresses, tokens, keys,
  personal data.
* ``VOOY1-RP-PKLVOOY002`` (REPORT row 58) — suppression rules: same code at
  most once per hour, at most 5 per KST day with the last slot reserved for P0,
  night 22:00–08:00 KST P0 only, suppressed events do not refresh the timer.
* ``VOOY1-MSG-GPT-LAB-21-04-SYN`` (MESSAGES row 426) — Vooy-1 design: dedup 1h
  (3600s), at most 5 non-CRITICAL alerts per KST hour, CRITICAL (P0) exempt
  from the hourly cap, and overflow is bundled into one hourly summary.
  Unified policy (no conflict): hourly cap = inner flood limiter (non-P0 only,
  overflow → ``ALERT_DIGEST`` bundled summary, reset at the KST hour boundary);
  daily cap = outer total bound (default 20/day, last slot reserved for P0);
  night 22:00–08:00 KST P0-only and 3600s dedup are shared by both.
* ``PKL3-RP-008`` (REPORT row 69) — ``code`` field ``[A-Z0-9_-]{2,40}`` and
  ``dedupe_key = alert:<CODE>:<YYYYMMDDTHH>`` (KST hour bucket), severity
  mapping P0→critical/P1→warn/P2→info, STOP as ``run_mode=stop`` + state.
* ``MUSE1-RP-025`` (REPORT row 155) — user-facing state codes and wording
  (STOP, CONSENT_REQUIRED, CONSENT_REVOKED, TTL_EXPIRED, WINDOW_CHANGED,
  SENSITIVE_WINDOW, EGRESS_BLOCKED, LEDGER_DAMAGED, RATE_LIMITED, TOKEN_EXPIRED).

The Vooy-1 ``GPT-LAB-1218-21-04`` design draft was not present in the shared
sheet at build time, so field names that only existed in that unpublished draft
are marked as an adapter concern in ``docs/OPS_HARDENING_2106.md``; everything
here is derived from the sheet records above.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

ALERT_SCHEMA = "lab-alert-event/1"
OUTBOX_SCHEMA = "lab-alert-outbox/1"
KST = timezone(timedelta(hours=9))
CODE_RE = re.compile(r"[A-Z0-9_-]{2,40}\Z")
SEVERITY_LEVELS = {"P0": "critical", "P1": "warn", "P2": "info"}
CONSENT_STATUSES = ("not_applicable", "not_required", "required", "granted", "revoked", "expired")
BODY_LABELS = (
    "발생 시각",
    "심각도",
    "영향 범위",
    "지금 필요한 조치",
    "자동 조치 결과",
    "다음 확인 시각",
)
BODY_MAX_CHARS = 400
TITLE_MAX_CHARS = 120
DEFAULT_DEDUP_WINDOW_SECONDS = 3600
DEFAULT_MAX_PER_HOUR = 5
DEFAULT_MAX_PER_DAY = 20

# --- content hygiene (no secrets / personal data in an alert) ---------------
# PKL3-RP-043 ALT-04/06/07/08 + PKL3-RP-044 P2 5 items (AMN-03/06/08/15/22):
# text is NFKC→NFC normalised first (full-width → ASCII, NFD Hangul recomposed);
# invisible format chars (Cf, zero-width, variation selectors) are dropped and
# control chars (Cc, including \n \t \r) become single spaces with runs of
# whitespace collapsed to one space.  Phone/RRN patterns accept mixed separator
# runs (space/hyphen/dot/slash/unicode dash), and percent-encoded tokens are
# decoded and re-masked.  validate_alert_event reuses the same pipeline.
_SEP_CHARS = "\\s\\-./\\u2010-\\u2015\\u2212"
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Korean phone numbers: domestic mobile/landline (010-####-####, 02-###-####)
# and +82 international (+82 10-####-####, +82-010-...).  No word boundary:
# Hangul glyphs are word chars in Python re, so "연락처010-..." has no \b.
# Separator runs allow spaces around hyphen/dot ("010 - 1234 - 5678") and
# collapsed control chars ("010-\n1234-5678" -> "010- 1234-5678").
_KR_PHONE_RE = re.compile(
    r"(?<![0-9])(?:"
    r"(?:\+?82[" + _SEP_CHARS + r"]{0,3}0?|0)(?:1[016789]|[2-9]\d?)"
    r"[" + _SEP_CHARS + r"]{0,3}\d{3,4}[" + _SEP_CHARS + r"]{0,3}\d{4}"
    # mobile without the leading 0 (e.g. "10-1234-5678") needs a separator so
    # a plain 10-digit run like a hex event id ("alr-1051442186...") is not over-masked
    r"|1[016789][" + _SEP_CHARS + r"]{1,3}\d{3,4}[" + _SEP_CHARS + r"]{0,3}\d{4}"
    r")(?![0-9])"
)
# Korean resident registration number (주민등록번호): 6 birth digits + optional
# separator run (hyphen, dot, slash, unicode dash, spaces around hyphen —
# AMN-15) + 7 serial digits.  The 7th digit is 1-4 for citizens and 5-8 for
# registered foreigners (외국인등록번호), so allow 1-8.
_RRN_RE = re.compile(
    r"(?<![0-9])\d{6}[" + _SEP_CHARS + r"]{0,4}[1-8]\d{6}(?![0-9])"
)
# Local filesystem paths: Windows drive/UNC, POSIX user/system dirs, env-home.
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|?*]+")
_UNC_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:])[\\/]{2}[^\s\\/\"'<>|?*]+[\\/][^\s\"'<>|?*]+")
_ENV_PATH_RE = re.compile(r"(?:%[A-Za-z_][A-Za-z0-9_]*%|\$[A-Za-z_][A-Za-z0-9_]*|~)[\\/][^\s\"'<>|?*]+")
_POSIX_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-/])/(?:Users|home|var|etc|tmp|root|opt|mnt|srv|private|Volumes|Library|Applications|workspace|run|proc|sys|dev|data)(?:/[^\s\"'<>|?*]+)*"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")
_AWS_KEY_RE = re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[0-9A-Z]{16}(?![A-Za-z0-9])")
_SLACK_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9_-]{4,}")
_GOOGLE_OAUTH_RE = re.compile(r"(?<![A-Za-z0-9])ya29\.[A-Za-z0-9_\-=]{4,}")
_JWT_RE = re.compile(r"(?<![A-Za-z0-9_\-=])eyJ[A-Za-z0-9_\-=]*\.[A-Za-z0-9_\-=]+\.[A-Za-z0-9_\-=]*")
_KEYLIKE_RE = re.compile(
    r"(AIza[0-9A-Za-z_\-]{20,}|"
    r"(?:ghp_|gho_|ghs_|github_pat_)[0-9A-Za-z_]{10,}|"
    r"sk-[A-Za-z0-9_\-]{10,}|"
    r"eyJ[A-Za-z0-9_\-]{12,})"
)
_KR_SECRET_RE = re.compile(r"(?:비밀\s*번호|비번|패스워드|암호)\s*(?:[:=：]|은|는|이|가)\s*\S+")
_SECRET_WORD_RE = re.compile(r"(?i)(password|passwd|token|secret|api[_-]?key|authorization)\s*[:=]\s*\S+")
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")
# Invisible characters not always classified as Cf across Python versions.
_ZERO_WIDTH_EXTRA = {"\u200b", "\u200c", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u180e"}
_VARIATION_SELECTOR_RANGES = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
_PERCENT_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_JSON_ESCAPE_RE = re.compile(r"\\(u[0-9A-Fa-f]{4}|[\\\"/bfnrt])")
_JSON_SIMPLE_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
REDACTED = "[REDACTED]"
# PKL2-RP-039 / PKL3-RP-045 follow-up (B9, AMN-22, AMN-02) and HARDEN-01:
# repeated decoding rounds, strict structural-identifier anchors and bounded
# fail-closed scanning.
_MAX_PERCENT_DECODE_ROUNDS = 8
_MAX_ESCAPE_ROUNDS = 8
_MAX_ESCAPE_VARIANTS = 64
_MAX_SCAN_DEPTH = 4
_MAX_SCAN_NODES = 5000
_MAX_SCAN_CHARS = 100000
_MAX_SANITIZE_INPUT_CHARS = 100000
_HEX_DIGITS = "0123456789abcdefABCDEF"
_HEX_LETTERS = "abcdefABCDEF"
_HEX_RUN_MIN = 16
EVENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}\Z")
_DEDUPE_SUFFIX_RE = re.compile(r"\d{8}T\d{2}\Z")
# HARDEN-01: the hex-digest exception applies ONLY to verified hash-only fields.
# A field name must be on this allowlist AND the whole value must be a strict
# hex hash of the matching length; anything else (free text, generic ids,
# non-hex values) is scanned with no hex exception at all.
_EVENT_ID_HASH_RE = re.compile(r"alr-[0-9a-f]{16}\Z")
_HASH_HEX_PATTERNS = {
    "sha256": re.compile(r"[0-9a-fA-F]{64}\Z"),
    "sha1": re.compile(r"[0-9a-fA-F]{40}\Z"),
    "sha512": re.compile(r"[0-9a-fA-F]{128}\Z"),
    "md5": re.compile(r"[0-9a-fA-F]{32}\Z"),
    "digest": re.compile(r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{96}|[0-9a-fA-F]{128})\Z"),
    "etag": re.compile(r"(?:W/)?\"?(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\"?\Z"),
    "commit": re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z"),
}
_HASH_LABEL_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?P<label>sha256sum|sha512|sha256|sha1|md5|digest|etag|git_commit|commit_sha|commit_id|commit)(?![A-Za-z0-9_])[\"']?\s*[:=]\s*(?P<value>\S+)",
    re.IGNORECASE,
)
_HASH_SHAPED_TOKEN_RE = re.compile(
    r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{96}|[0-9a-fA-F]{128})\Z"
)
_HASH_FIELD_EXACT = {
    "sha256": "sha256",
    "sha256sum": "sha256",
    "sha1": "sha1",
    "sha512": "sha512",
    "md5": "md5",
    "digest": "digest",
    "etag": "etag",
    "commit": "commit",
    "commit_sha": "commit",
    "commit_id": "commit",
    "git_commit": "commit",
    "head_commit": "commit",
    "base_commit": "commit",
    "blob_sha": "commit",
    "tree_sha": "commit",
}
_HASH_FIELD_SUFFIXES = (
    ("_sha256", "sha256"),
    ("_sha1", "sha1"),
    ("_sha512", "sha512"),
    ("_md5", "md5"),
    ("_digest", "digest"),
    ("_etag", "etag"),
)
_DIGIT_GAP_RE = re.compile(r"(?<=\d) (?=\d)")
# ASCII fast path for _normalize_alert_text (same rules as the per-char loop).
_ASCII_WS_CODES = (0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F)
_ASCII_DROP_CODES = tuple(range(0x00, 0x09)) + tuple(range(0x0E, 0x1C)) + (0x7F,)
_ASCII_TRANSLATE = {code: None for code in _ASCII_DROP_CODES}
_ASCII_TRANSLATE.update({code: " " for code in _ASCII_WS_CODES})
_ASCII_SPACE_RUN_RE = re.compile(r" {2,}")

# Masking order matters: paths first so long path segments are not half-masked.
_MASK_PATTERNS = (
    _WIN_PATH_RE,
    _UNC_PATH_RE,
    _ENV_PATH_RE,
    _POSIX_PATH_RE,
    _EMAIL_RE,
    _KR_PHONE_RE,
    _RRN_RE,
    _BEARER_RE,
    _JWT_RE,
    _AWS_KEY_RE,
    _SLACK_TOKEN_RE,
    _GOOGLE_OAUTH_RE,
    _KEYLIKE_RE,
    _KR_SECRET_RE,
    _SECRET_WORD_RE,
    _LONG_TOKEN_RE,
)

_VALIDATE_PATTERNS = (
    ("email", _EMAIL_RE),
    ("phone", _KR_PHONE_RE),
    ("resident_number", _RRN_RE),
    ("win_path", _WIN_PATH_RE),
    ("unc_path", _UNC_PATH_RE),
    ("env_path", _ENV_PATH_RE),
    ("posix_path", _POSIX_PATH_RE),
    ("bearer", _BEARER_RE),
    ("jwt", _JWT_RE),
    ("aws_key", _AWS_KEY_RE),
    ("slack_token", _SLACK_TOKEN_RE),
    ("google_oauth", _GOOGLE_OAUTH_RE),
    ("keylike", _KEYLIKE_RE),
    ("kr_secret_kv", _KR_SECRET_RE),
    ("secret_kv", _SECRET_WORD_RE),
    ("long_token", _LONG_TOKEN_RE),
)


def _is_variation_selector(ch: str) -> bool:
    code = ord(ch)
    return 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF


def _decode_percent_rounds(text: str, *, max_rounds: int = _MAX_PERCENT_DECODE_ROUNDS) -> str:
    """Repeat NFKC → percent decoding until it converges (AMN-22).

    ``%252F`` (double) and ``%25252F`` (triple) lose one layer per round, and
    NFKC inside the loop turns full-width ``％２Ｆ`` into ``%2F`` before the next
    decode.  Stops as soon as nothing changes.
    """
    for _ in range(max(1, int(max_rounds))):
        decoded = _percent_decode(text)
        if decoded == text:
            break
        text = unicodedata.normalize("NFKC", decoded)
    return text


def _normalize_alert_text(value: Any, *, decode_percent: bool = False) -> str:
    """NFKC → (percent decode) → NFC/control cleanup.

    * NFKC turns full-width digits/letters/punctuation into ASCII (AMN-06).
    * With ``decode_percent=True`` percent escapes are decoded repeatedly
      (:data:`_MAX_PERCENT_DECODE_ROUNDS`) before cleanup so ``%252F`` and
      ``％２Ｆ`` reach the mask patterns as ``/`` (AMN-22).
    * NFC recomposes decomposed Hangul so NFD keywords match (AMN-08).
    * Whitespace control characters (Cc — newline/tab/CR/VT) become a single
      space and runs of whitespace collapse to one space (AMN-03).
    * Non-whitespace Cc (e.g. chr(7), chr(1)) are dropped instead of becoming a
      space so a control char inside a digit group does not split it
      (AMN-02 regression fix).
    * Format characters (Cf), zero-width extras, surrogates/private/unassigned
      and variation selectors are dropped so a secret cannot hide behind them.
    """
    text = "" if value is None else str(value)
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    if decode_percent:
        text = _decode_percent_rounds(text)
    text = unicodedata.normalize("NFC", text)
    if text.isascii():
        cleaned = _ASCII_SPACE_RUN_RE.sub(" ", text.translate(_ASCII_TRANSLATE))
        return cleaned[1:] if cleaned.startswith(" ") else cleaned
    out: list[str] = []
    for ch in text:
        if ch in _ZERO_WIDTH_EXTRA or _is_variation_selector(ch):
            continue
        category = unicodedata.category(ch)
        if category == "Cc":
            if ch.isspace() and out and out[-1] != " ":
                out.append(" ")
            # non-whitespace Cc is removed without inserting a separator
            continue
        if ch.isspace():
            if out and out[-1] != " ":
                out.append(" ")
            continue
        if category in ("Cf", "Cs", "Co", "Cn"):
            continue
        out.append(ch)
    return "".join(out)


def _percent_decode(text: str) -> str:
    """Decode %XX escapes (stdlib only, network-free: no URL library import)."""
    if "%" not in text or not _PERCENT_ESCAPE_RE.search(text):
        return text
    raw = bytearray()
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch == "%" and index + 2 < length:
            hex_pair = text[index + 1:index + 3]
            if all(c in "0123456789abcdefABCDEF" for c in hex_pair):
                raw.append(int(hex_pair, 16))
                index += 3
                continue
        raw.extend(ch.encode("utf-8", errors="ignore"))
        index += 1
    return raw.decode("utf-8", errors="replace")


def _json_unescape_text(text: str) -> str:
    """Undo JSON escapes (\\uXXXX, \\n, \\t, \\\\) for validation scanning."""
    if "\\" not in text:
        return text

    def _replace(match: "re.Match[str]") -> str:
        seq = match.group(1)
        if seq[0] == "u":
            return chr(int(seq[1:], 16))
        return _JSON_SIMPLE_ESCAPES.get(seq, seq)

    return _JSON_ESCAPE_RE.sub(_replace, text)


def _is_hex_guarded(pattern: "re.Pattern[str]") -> bool:
    return pattern is _KR_PHONE_RE or pattern is _RRN_RE


def _verified_hash_kind(field_name: Any) -> str | None:
    """Return the hash kind for a verified hash-only field name (HARDEN-01)."""
    if not isinstance(field_name, str):
        return None
    name = field_name.strip().lower()
    kind = _HASH_FIELD_EXACT.get(name)
    if kind is not None:
        return kind
    for suffix, kind in _HASH_FIELD_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return kind
    return None


def _is_verified_hash_value(field_name: Any, value: Any) -> bool:
    """True only for a hash-only field name with a strict hex hash value."""
    if not isinstance(value, str):
        return False
    kind = _verified_hash_kind(field_name)
    if kind is None:
        return False
    pattern = _HASH_HEX_PATTERNS.get(kind)
    return bool(pattern is not None and pattern.match(value))


def _is_verified_hash_entry(path: tuple[Any, ...], value: Any) -> bool:
    """Verified hash-only entry: generated hash event id or hash-named field."""
    if not isinstance(value, str):
        return False
    if path == ("event_id",):
        return bool(_EVENT_ID_HASH_RE.match(value))
    if path and isinstance(path[-1], str):
        return _is_verified_hash_value(path[-1], value)
    return False


def _is_hash_shaped_token(token: str) -> bool:
    return bool(_HASH_SHAPED_TOKEN_RE.match(token))


def _verified_hash_spans(text: str) -> list[tuple[int, int]]:
    """Labeled hash value spans in free text (``sha256:<hex>``, ``commit=<sha>``).

    Only a known hash label followed by a strict full-length hex hash is
    protected; anything else stays under the strict no-hex-exception scan.
    """
    spans: list[tuple[int, int]] = []
    if not text:
        return spans
    for match in _HASH_LABEL_CONTEXT_RE.finditer(text):
        label = match.group("label")
        value = match.group("value")
        core = value
        if len(core) >= 2 and core[0] == core[-1] and core[0] in "\"'":
            core = core[1:-1]
        elif core.startswith('W/"') and core.endswith('"') and len(core) >= 6:
            core = core[3:-1]
        if _is_verified_hash_value(label, core) or _is_verified_hash_value(label, value):
            start = match.start("value")
            spans.append((start, start + len(value)))
    return spans


def _span_in_spans(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(p_start <= start and end <= p_end for p_start, p_end in spans)


def _compact_digit_gaps(text: str) -> str:
    """Remove whitespace sitting between two digits (control-char/space bypass)."""
    if not text:
        return text
    current = text
    for _ in range(8):
        compacted = _DIGIT_GAP_RE.sub("", current)
        if compacted == current:
            break
        current = compacted
    return current


def _hex_digest_false_positive(text: str, match: "re.Match[str]") -> bool:
    """True when a pure-digit phone/RRN hit is only a window inside a hex hash.

    ``alr-<16 hex>`` event ids and 40/64-char SHAs are contiguous hex runs that
    can contain a 10–13 digit window matching the phone/RRN patterns (about
    0.5% of random ids → validator self-rejection → lost alert, B9).  A hit is
    ignored only when it is pure digits inside a >=16 char hex run that has at
    least one a-f letter.  Any phone/RRN with a separator, and any plain digit
    run (a mobile/landline or RRN written without separators), is still caught.
    """
    matched = match.group(0)
    if not matched or any(ch not in _HEX_DIGITS for ch in matched):
        return False
    start, end = match.span()
    left = start
    while left > 0 and text[left - 1] in _HEX_DIGITS:
        left -= 1
    right = end
    while right < len(text) and text[right] in _HEX_DIGITS:
        right += 1
    run = text[left:right]
    return len(run) >= _HEX_RUN_MIN and any(ch in _HEX_LETTERS for ch in run)


def _pattern_hits(pattern: "re.Pattern[str]", text: str) -> bool:
    """``pattern.search`` with HARDEN-01 strictness (no free-text hex pass).

    * phone/RRN also scan the digit-gap-compacted text so whitespace control
      characters or spaces inserted inside a digit group cannot hide a number;
    * ``_LONG_TOKEN_RE`` does not flag hash-shaped hex tokens (git commit SHA,
      sha256/md5/sha512) so normal hashes are not over-blocked;
    * the hex-digest false-positive exception is no longer applied here.  Only
      verified hash-only fields (handled by the caller) skip the PII scan.
    """
    if pattern is _LONG_TOKEN_RE:
        for match in pattern.finditer(text):
            if not _is_hash_shaped_token(match.group(0)):
                return True
        return False
    if _is_hex_guarded(pattern):
        for candidate in (text, _compact_digit_gaps(text)):
            spans = _verified_hash_spans(candidate)
            for match in pattern.finditer(candidate):
                if spans and _span_in_spans(match.span(), spans):
                    continue
                return True
        return False
    return pattern.search(text) is not None


def _mask_pii_pattern(text: str, pattern: "re.Pattern[str]") -> str:
    """Mask phone/RRN matches, also on the digit-gap-compacted variant."""
    def _sub_with_spans(source: str) -> str:
        spans = _verified_hash_spans(source)

        def _replace(match: "re.Match[str]") -> str:
            if spans and _span_in_spans(match.span(), spans):
                return match.group(0)
            return REDACTED

        return pattern.sub(_replace, source)

    masked = _sub_with_spans(text)
    if masked != text:
        return masked
    compacted = _compact_digit_gaps(text)
    if compacted != text:
        masked_compacted = _sub_with_spans(compacted)
        if masked_compacted != compacted:
            return masked_compacted
    return text


def _mask_long_tokens(text: str) -> str:
    def _replace(match: "re.Match[str]") -> str:
        token = match.group(0)
        return token if _is_hash_shaped_token(token) else REDACTED

    return _LONG_TOKEN_RE.sub(_replace, text)


def _mask_text(text: str) -> str:
    for pattern in _MASK_PATTERNS:
        if pattern is _LONG_TOKEN_RE:
            text = _mask_long_tokens(text)
        elif _is_hex_guarded(pattern):
            text = _mask_pii_pattern(text, pattern)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def _mask_percent_tokens(text: str) -> str:
    """Decode percent-encoded tokens and re-mask them (AMN-22, HARDEN-01).

    Up to ``_MAX_PERCENT_DECODE_ROUNDS`` (8) layers are decoded.  If encoding
    still remains after the round limit (deep nested encoding), the token is
    replaced with ``[REDACTED]`` (fail-closed) instead of being passed through.
    """
    if "%" not in text:
        return text
    parts = re.split(r"(\s+)", text)
    out: list[str] = []
    for part in parts:
        if part and not part.isspace() and _PERCENT_ESCAPE_RE.search(part):
            decoded = part
            for _ in range(_MAX_PERCENT_DECODE_ROUNDS):
                forwarded = unicodedata.normalize("NFKC", _percent_decode(decoded))
                if forwarded == decoded:
                    break
                decoded = forwarded
            if _PERCENT_ESCAPE_RE.search(decoded):
                out.append(REDACTED)
                continue
            normalized = _normalize_alert_text(decoded)
            masked = _mask_text(normalized)
            if masked != normalized:
                out.append(masked)
                continue
        out.append(part)
    return "".join(out)


def sanitize_alert_text(value: Any, *, limit: int = 200, field: str | None = None) -> str:
    """Mask secret-shaped text, collapse newlines, and truncate to ``limit``.

    Alerts carry one-line summaries and counts only.  Anything that looks like
    an e-mail address, phone number (domestic or +82), resident registration
    number, local file path, bearer/API token (AWS/Slack/Google/JWT), or
    ``key=value`` / Korean ``비밀번호=`` secret is replaced before the text
    reaches the event.

    ``field`` names the originating field.  Only verified hash-only fields
    (``sha256``/``commit``/``digest``/``etag`` ... with a strict hex value)
    are returned unmasked; every other field, including free text and generic
    ids, is scanned with no hex exception (HARDEN-01).  Inputs above
    ``_MAX_SANITIZE_INPUT_CHARS`` are redacted fail-closed.
    """
    raw = "" if value is None else str(value)
    max_len = max(1, int(limit))
    if len(raw) > _MAX_SANITIZE_INPUT_CHARS:
        return REDACTED
    if field is not None and _is_verified_hash_value(field, raw.strip()):
        return unicodedata.normalize("NFKC", raw).strip()
    text = _normalize_alert_text(raw).strip()
    text = _mask_text(text)
    text = _mask_percent_tokens(text)
    text = re.sub(r"\s{2,}", " ", text)
    if len(text) > max_len:
        text = text[: max(0, max_len - 1)].rstrip() + "…"
    return text


def _kst(epoch: float) -> datetime:
    return datetime.fromtimestamp(float(epoch), KST)


def day_kst(epoch: float) -> str:
    return _kst(epoch).strftime("%Y-%m-%d")


def hour_bucket_kst(epoch: float) -> str:
    return _kst(epoch).strftime("%Y%m%dT%H")


def kst_label(epoch: float) -> str:
    return _kst(epoch).strftime("%Y-%m-%d %H:%M KST")


def iso_kst(epoch: float) -> str:
    return _kst(epoch).isoformat(timespec="seconds")


def make_dedupe_key(code: str, epoch: float) -> str:
    """``alert:<CODE>:<YYYYMMDDTHH>`` — one KST hour bucket per code (PKL3-RP-008)."""
    return "alert:" + str(code).upper() + ":" + hour_bucket_kst(epoch)


def _dedupe_key_valid(key: Any, code: Any) -> bool:
    """Strict ``alert:<CODE>:<YYYYMMDDTHH>`` format (B9): no room for free text."""
    if not isinstance(key, str) or not isinstance(code, str):
        return False
    prefix = "alert:" + code + ":"
    if not key.startswith(prefix):
        return False
    return bool(_DEDUPE_SUFFIX_RE.match(key[len(prefix):]))


# Code catalogue: severity, state code (MUSE1-RP-025 wording), label, default
# single action, whether the user has to act, and the automatic result text.
ALERT_CATALOG: dict[str, dict[str, Any]] = {
    "STOP_ACTIVE": {
        "severity": "P0", "state": "STOP", "label": "긴급 정지 중입니다. 수집·전송이 차단됐습니다.",
        "required_action": "재개는 별도 승인 후 진행", "user_action_required": True,
        "auto_action_result": "작업 중단·STOP 유지", "run_mode": "stop",
    },
    "CIRCUIT_OPEN": {
        "severity": "P0", "state": "STOP", "label": "긴급 정지 중입니다. 수집·전송이 차단됐습니다.",
        "required_action": "원인 확인 후 별도 승인", "user_action_required": True,
        "auto_action_result": "회로 차단·STOP 기록", "run_mode": "stop",
    },
    "STATE_CORRUPT": {
        "severity": "P0", "state": "STATE_CORRUPT", "label": "상태 파일 손상이 감지돼 안전 모드로 멈췄습니다.",
        "required_action": "운영자 복구 전 재개 금지", "user_action_required": True,
        "auto_action_result": "STOP 기록·재시작 차단", "run_mode": "stop",
    },
    "STATE_UNWRITABLE": {
        "severity": "P0", "state": "STATE_UNWRITABLE", "label": "상태 폴더에 기록할 수 없어 안전 모드로 멈췄습니다.",
        "required_action": "디스크·권한 확인 후 별도 승인", "user_action_required": True,
        "auto_action_result": "STOP 기록(대체 경로 포함)·틱 중단", "run_mode": "stop",
    },
    "BUDGET_STATE_CORRUPT": {
        "severity": "P0", "state": "LEDGER_DAMAGED", "label": "사용량 기록 손상이 감지돼 안전 모드로 멈췄습니다.",
        "required_action": "운영자 복구 전 재개 금지", "user_action_required": True,
        "auto_action_result": "호출 차단(fail-closed)·STOP 기록", "run_mode": "stop",
    },
    "BUDGET_STATE_UNWRITABLE": {
        "severity": "P0", "state": "LEDGER_DAMAGED", "label": "사용량 기록을 저장할 수 없어 안전 모드로 멈췄습니다.",
        "required_action": "디스크·권한 확인 후 별도 승인", "user_action_required": True,
        "auto_action_result": "호출 차단(fail-closed)·STOP 기록", "run_mode": "stop",
    },
    "BUDGET_STATE_LOCKED": {
        "severity": "P0", "state": "LEDGER_DAMAGED", "label": "사용량 기록 잠금을 얻지 못해 안전 모드로 멈췄습니다.",
        "required_action": "다른 실행 종료 확인 후 별도 승인", "user_action_required": True,
        "auto_action_result": "호출 차단(fail-closed)·STOP 기록", "run_mode": "stop",
    },
    "LEDGER_REGRESSION": {
        "severity": "P0", "state": "LEDGER_DAMAGED", "label": "사용량 기록이 과거보다 줄어든 것이 감지돼 안전 모드로 멈췄습니다.",
        "required_action": "운영자 복구 전 재개 금지", "user_action_required": True,
        "auto_action_result": "고수위 값으로 복원·기록", "run_mode": "stop",
    },
    "DAILY_CALL_LIMIT": {
        "severity": "P1", "state": "BUDGET_LIMIT", "label": "일일 호출 상한에 도달했습니다.",
        "required_action": "다음 날까지 대기", "user_action_required": False,
        "auto_action_result": "추가 호출 차단", "run_mode": "running",
    },
    "PAID_API_BLOCKED": {
        "severity": "P1", "state": "BUDGET_PAID_BLOCKED", "label": "0원 원칙으로 유료 API 호출을 차단했습니다.",
        "required_action": "없음(자동 차단)", "user_action_required": False,
        "auto_action_result": "유료 호출 차단·건수 기록", "run_mode": "running",
    },
    "RATE_LIMITED": {
        "severity": "P1", "state": "RATE_LIMITED", "label": "호출 제한(429)으로 대기 중입니다. 재시도는 백오프 후 1회씩.",
        "required_action": "대기(자동 백오프)", "user_action_required": False,
        "auto_action_result": "Retry-After/지수 백오프 적용", "run_mode": "running",
    },
    "TOKEN_EXPIRED": {
        "severity": "P1", "state": "TOKEN_EXPIRED", "label": "인증이 만료됐습니다. 비밀을 화면/시트에 적지 마세요.",
        "required_action": "공식 절차로 재인증", "user_action_required": True,
        "auto_action_result": "요청 중단", "run_mode": "stop",
    },
    "CONSENT_REQUIRED": {
        "severity": "P1", "state": "CONSENT_REQUIRED", "label": "동의가 필요합니다. 대상 창을 직접 골라 주세요.",
        "required_action": "동의 또는 취소", "user_action_required": True,
        "auto_action_result": "시작 보류", "run_mode": "stop",
    },
    "CONSENT_REVOKED": {
        "severity": "P1", "state": "CONSENT_REVOKED", "label": "동의가 철회돼 세션을 종료했습니다.",
        "required_action": "없음", "user_action_required": False,
        "auto_action_result": "세션 종료·전송 차단", "run_mode": "stop",
    },
    "CONSENT_GRANTED": {
        "severity": "P2", "state": "CONSENT_GRANTED", "label": "동의가 확인됐습니다.",
        "required_action": "없음", "user_action_required": False,
        "auto_action_result": "동의 상태 기록", "run_mode": "running",
    },
    "TTL_EXPIRED": {
        "severity": "P1", "state": "TTL_EXPIRED", "label": "실험 시간이 끝나 세션을 만료했습니다.",
        "required_action": "새 동의 시 재시작", "user_action_required": True,
        "auto_action_result": "세션 만료·임시 데이터 삭제", "run_mode": "stop",
    },
    "WINDOW_CHANGED": {
        "severity": "P1", "state": "WINDOW_CHANGED", "label": "창이 바뀌어 자동 중단했습니다.",
        "required_action": "창 재선택·재동의", "user_action_required": True,
        "auto_action_result": "자동 중단·세션 만료", "run_mode": "stop",
    },
    "SENSITIVE_WINDOW": {
        "severity": "P1", "state": "SENSITIVE_WINDOW", "label": "민감 창으로 보여 중단했습니다.",
        "required_action": "다른 창 선택", "user_action_required": True,
        "auto_action_result": "자동 중단", "run_mode": "stop",
    },
    "EGRESS_BLOCKED": {
        "severity": "P1", "state": "EGRESS_BLOCKED", "label": "외부 전송이 경계 검사에서 차단됐습니다.",
        "required_action": "운영자 확인", "user_action_required": True,
        "auto_action_result": "전송 차단·차단 건수만 기록", "run_mode": "running",
    },
    "TASK_ERROR": {
        "severity": "P1", "state": "ERROR", "label": "작업 처리 중 오류가 발생했습니다.",
        "required_action": "없음(재시도 정책 적용)", "user_action_required": False,
        "auto_action_result": "오류 기록·재시도/중단", "run_mode": "running",
    },
    "ALERT_DIGEST": {
        "severity": "P2", "state": "DIGEST", "label": "시간당 알림 상한을 넘은 항목을 묶음 요약으로 정리했습니다.",
        "required_action": "없음(묶음 요약)", "user_action_required": False,
        "auto_action_result": "시간당 상한 초과 알림 억제·묶음 요약 1건 생성", "run_mode": "running",
    },
}


def _severity_for(code: str, severity: str | None) -> str:
    if severity is not None:
        resolved = str(severity).upper()
        if resolved not in SEVERITY_LEVELS:
            raise ValueError("severity must be one of P0/P1/P2")
        return resolved
    entry = ALERT_CATALOG.get(code)
    return str(entry["severity"]) if entry else "P2"


def build_alert_event(
    code: str,
    *,
    now: float | None = None,
    occurred_at: float | None = None,
    summary: str = "",
    scope: str = "",
    required_action: str | None = None,
    auto_action_result: str | None = None,
    next_check_at: float | str | None = None,
    state: str | None = None,
    state_label: str | None = None,
    run_mode: str | None = None,
    consent_status: str | None = None,
    consent_revoked_at: str | None = None,
    consent_scope: str = "",
    severity: str | None = None,
    user_action_required: bool | None = None,
    source: str = "lab",
    event_id: str | None = None,
    dedupe_key: str | None = None,
    channel: str = "vooy-1",
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one standard alert event (synthetic; never sent).

    ``now`` is the epoch seconds the event is raised at (KST is used for the
    hour bucket / day / displayed time).  Text fields are sanitized (secret
    patterns masked) and length-limited before they enter the record.
    """
    code_norm = str(code or "").strip().upper()
    if not CODE_RE.match(code_norm):
        raise ValueError("alert code must match [A-Z0-9_-]{2,40}")
    epoch = float(now if now is not None else time.time())
    occurred = float(occurred_at if occurred_at is not None else epoch)
    entry = ALERT_CATALOG.get(code_norm, {})
    sev = _severity_for(code_norm, severity)

    consent = consent_status
    if consent is None:
        if code_norm == "CONSENT_REVOKED":
            consent = "revoked"
        elif code_norm == "CONSENT_REQUIRED":
            consent = "required"
        elif code_norm == "CONSENT_GRANTED":
            consent = "granted"
        elif code_norm == "TTL_EXPIRED":
            consent = "expired"
        else:
            consent = "not_applicable"
    consent = str(consent).strip().lower()
    if consent not in CONSENT_STATUSES:
        raise ValueError("consent_status must be one of " + ", ".join(CONSENT_STATUSES))

    resolved_state = str(state or entry.get("state") or "ERROR").upper()
    resolved_label = sanitize_alert_text(state_label or entry.get("label") or "", limit=120)
    resolved_summary = sanitize_alert_text(summary or entry.get("label") or code_norm, limit=80)
    action_required = (
        bool(user_action_required) if user_action_required is not None
        else bool(entry.get("user_action_required", False))
    )
    if run_mode is None:
        run_mode = entry.get("run_mode") or ("stop" if resolved_state in {"STOP", "STATE_CORRUPT", "STATE_UNWRITABLE", "LEDGER_DAMAGED"} else "running")
    run_mode = str(run_mode).lower()
    if run_mode not in ("stop", "running"):
        raise ValueError("run_mode must be 'stop' or 'running'")

    if next_check_at is None:
        next_check_text = kst_label(epoch + 3600.0)
    elif isinstance(next_check_at, (int, float)):
        next_check_text = kst_label(float(next_check_at))
    else:
        next_check_text = sanitize_alert_text(next_check_at, limit=40)

    occurred_text = kst_label(occurred)
    severity_text = sev + " (" + SEVERITY_LEVELS[sev] + ")"
    # The six fixed lines must always fit in 400 chars: give the three free-text
    # fields whatever room is left after the fixed labels/times (PKL3-RP-008).
    overhead = sum(len(label) + 2 for label in BODY_LABELS) + (len(BODY_LABELS) - 1)
    fixed_chars = overhead + len(occurred_text) + len(severity_text) + len(next_check_text)
    per_text = max(4, (BODY_MAX_CHARS - fixed_chars) // 3)
    resolved_scope = sanitize_alert_text(scope or "공동 AI 연구소 로컬 상태", limit=min(120, per_text))
    resolved_action = sanitize_alert_text(
        required_action if required_action is not None else entry.get("required_action", "없음"),
        limit=min(120, per_text),
    )
    resolved_auto = sanitize_alert_text(
        auto_action_result if auto_action_result is not None else entry.get("auto_action_result", "없음"),
        limit=min(120, per_text),
    )
    lines = [
        BODY_LABELS[0] + ": " + occurred_text,
        BODY_LABELS[1] + ": " + severity_text,
        BODY_LABELS[2] + ": " + resolved_scope,
        BODY_LABELS[3] + ": " + resolved_action,
        BODY_LABELS[4] + ": " + resolved_auto,
        BODY_LABELS[5] + ": " + next_check_text,
    ]
    body = "\n".join(lines)
    if len(body) > BODY_MAX_CHARS:
        # defensive only: never drop one of the six fixed lines
        body = body[: BODY_MAX_CHARS - 1].rstrip() + "…"

    title = "[" + sev + "] " + code_norm + " " + resolved_summary
    if len(title) > TITLE_MAX_CHARS:
        title = title[: TITLE_MAX_CHARS - 1].rstrip() + "…"

    if dedupe_key:
        if not _dedupe_key_valid(dedupe_key, code_norm):
            raise ValueError("dedupe_key must be alert:<CODE>:<YYYYMMDDTHH>")
        key = dedupe_key
    else:
        key = make_dedupe_key(code_norm, occurred)
    if event_id:
        # structural id: strict format only (B9); no free text can hide here
        if not isinstance(event_id, str) or not EVENT_ID_RE.match(event_id):
            raise ValueError("event_id must match [A-Za-z0-9][A-Za-z0-9_-]{2,63}")
    else:
        canonical = json.dumps(
            [key, code_norm, occurred, resolved_summary, resolved_scope], ensure_ascii=False, separators=(",", ":")
        )
        event_id = "alr-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    event: dict[str, Any] = {
        "schema": ALERT_SCHEMA,
        "event_id": event_id,
        "code": code_norm,
        "severity": sev,
        "severity_level": SEVERITY_LEVELS[sev],
        "title": title,
        "body": body,
        "occurred_at": iso_kst(occurred),
        "occurred_at_kst": occurred_text,
        "day_kst": day_kst(occurred),
        "hour_bucket_kst": hour_bucket_kst(occurred),
        "dedupe_key": key,
        "dedup": {"key": key, "window_seconds": DEFAULT_DEDUP_WINDOW_SECONDS},
        "ack": {
            "required": action_required,
            "status": "UNACKED" if action_required else "NOT_REQUIRED",
            "acked_at": None,
            "acked_by": None,
        },
        "user_action_required": action_required,
        "state": resolved_state,
        "state_label": resolved_label,
        "run_mode": run_mode,
        "consent": {
            "status": consent,
            "revoked_at": consent_revoked_at if consent == "revoked" else None,
            "scope": sanitize_alert_text(consent_scope, limit=80),
        },
        "fields": {
            "occurred_at": occurred_text,
            "severity": severity_text,
            "impact_scope": resolved_scope,
            "required_action": resolved_action,
            "auto_action_result": resolved_auto,
            "next_check_at": next_check_text,
        },
        "retry": {"attempt": 0, "max_attempts": 3, "next_retry_at": None},
        # 실발송 금지: every event is synthetic until a separate delivery approval.
        "delivery": {
            "channel": sanitize_alert_text(channel, limit=40),
            "status": "NOT_SENT",
            "sent": False,
            "live_verified": False,
            "reason": "실발송 미승인·합성 이벤트(즉시 알림 미검증)",
        },
        "source": sanitize_alert_text(source, limit=60),
    }
    if evidence:
        event["evidence"] = {
            sanitize_alert_text(k, limit=40): (
                v if isinstance(v, (int, float, bool)) or v is None
                else sanitize_alert_text(v, limit=80, field=k if isinstance(k, str) else None)
            )
            for k, v in evidence.items()
        }
    return event


def serialize_alert_event(event: dict[str, Any], *, indent: int | None = None) -> str:
    """Serialize a validated event as canonical JSON (no ASCII escaping)."""
    problems = validate_alert_event(event)
    if problems:
        raise ValueError("invalid alert event: " + "; ".join(problems))
    return json.dumps(event, ensure_ascii=False, sort_keys=True, indent=indent)


class _ScanLimitExceeded(Exception):
    """Raised when an event structure exceeds the bounded fail-closed limits."""


def _iter_path_strings(
    value: Any,
    *,
    max_depth: int = _MAX_SCAN_DEPTH,
    max_nodes: int = _MAX_SCAN_NODES,
    max_chars: int = _MAX_SCAN_CHARS,
):
    """Iterative walk of a JSON-like structure yielding ``(path, string)``.

    Bounded by node count, total character count and container nesting depth so a
    hostile/oversized structure is rejected fail-closed instead of recursing
    without limit or being partially scanned.  Keys are yielded with a
    ``"<key>"`` path sentinel so they can never be mistaken for a verified
    hash-only value field.
    """
    nodes = 0
    chars = 0
    stack: list[tuple[Any, tuple[Any, ...], int]] = [(value, (), 1)]
    while stack:
        current, path, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            raise _ScanLimitExceeded("event exceeds node limit")
        if isinstance(current, str):
            chars += len(current)
            if chars > max_chars:
                raise _ScanLimitExceeded("event exceeds size limit")
            yield path, current
        elif isinstance(current, dict):
            if depth > max_depth:
                raise _ScanLimitExceeded("event nesting depth exceeds limit")
            for key, item in current.items():
                if isinstance(key, str):
                    chars += len(key)
                    if chars > max_chars:
                        raise _ScanLimitExceeded("event exceeds size limit")
                    yield path + ("<key>",), key
                stack.append((item, path + (key,), depth + 1))
        elif isinstance(current, (list, tuple)):
            if depth > max_depth:
                raise _ScanLimitExceeded("event nesting depth exceeds limit")
            for index, item in enumerate(current):
                stack.append((item, path + (index,), depth + 1))


def _escape_variants(
    text: str, *, max_rounds: int = _MAX_ESCAPE_ROUNDS
) -> tuple[list[str], bool]:
    """Variants after up to ``max_rounds`` of NFKC → percent decode → JSON unescape.

    Covers ``%252F``/``%25252F`` layers, ``%5Cn`` (percent-encoded backslash-n),
    full-width ``％２Ｆ`` and nested JSON escapes across rounds (AMN-22).
    Returns ``(variants, unresolved)``; ``unresolved`` is True when decoding is
    still possible after the round/variant limits were reached (fail-closed).
    """
    if "%" not in text and "\\" not in text:
        return [], False
    seen = {text}
    out: list[str] = []
    frontier = [text]
    for _ in range(max(1, int(max_rounds))):
        next_frontier: list[str] = []
        for current in frontier:
            base = unicodedata.normalize("NFKC", current)
            decoded = _percent_decode(base)
            unescaped = _json_unescape_text(base)
            candidates = (
                decoded,
                unescaped,
                _json_unescape_text(decoded),
                _percent_decode(unescaped),
            )
            for candidate in candidates:
                if candidate not in seen:
                    if len(seen) >= _MAX_ESCAPE_VARIANTS:
                        return out, True
                    seen.add(candidate)
                    out.append(candidate)
                    next_frontier.append(candidate)
        frontier = next_frontier
        if not frontier:
            return out, False
    unresolved = any(
        _PERCENT_ESCAPE_RE.search(variant) is not None or _JSON_ESCAPE_RE.search(variant) is not None
        for variant in frontier
    )
    return out, unresolved


def _validation_texts(event: Any) -> tuple[list[str], list[str]]:
    """Normalised scan variants + structural/fail-closed problems (HARDEN-01).

    Verified hash-only entries (generated ``alr-<16 hex>`` event ids and
    hash-named evidence fields with strict hex values) are the only strings
    exempt from scanning.  Every other string — free text, generic ids, keys —
    is scanned after repeated decode/unescape with NO hex exception.
    """
    normalized: list[str] = []
    structure_problems: list[str] = []
    unresolved_encoding = False
    try:
        entries = list(_iter_path_strings(event))
    except _ScanLimitExceeded as exc:
        structure_problems.append(str(exc))
        entries = []
    for path, text in entries:
        if _is_verified_hash_entry(path, text):
            continue
        variants, unresolved = _escape_variants(text)
        if unresolved:
            unresolved_encoding = True
        for variant in [text, *variants]:
            normalized.append(_normalize_alert_text(variant, decode_percent=True))
    if unresolved_encoding:
        structure_problems.append("forbidden content in event: unresolved_encoding")
    return normalized, structure_problems


def validate_alert_event(event: Any) -> list[str]:
    """Return a list of contract problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(event, dict):
        return ["event is not a JSON object"]
    if event.get("schema") != ALERT_SCHEMA:
        problems.append("schema must be " + ALERT_SCHEMA)
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not EVENT_ID_RE.match(event_id):
        problems.append("event_id must match [A-Za-z0-9][A-Za-z0-9_-]{2,63}")
    code = event.get("code")
    if not isinstance(code, str) or not CODE_RE.match(code):
        problems.append("code must match [A-Z0-9_-]{2,40}")
    severity = event.get("severity")
    if severity not in SEVERITY_LEVELS:
        problems.append("severity must be P0/P1/P2")
    elif event.get("severity_level") != SEVERITY_LEVELS[severity]:
        problems.append("severity_level does not match severity")
    key = event.get("dedupe_key")
    if not _dedupe_key_valid(key, code):
        problems.append("dedupe_key must be alert:<CODE>:<YYYYMMDDTHH>")
    title = event.get("title", "")
    if not isinstance(title, str) or not title.startswith("[" + str(severity) + "] ") or len(title) > TITLE_MAX_CHARS:
        problems.append("title must be '[<severity>] <code> <summary>' within 120 chars")
    body = event.get("body", "")
    if not isinstance(body, str):
        problems.append("body must be a string")
    else:
        if len(body) > BODY_MAX_CHARS:
            problems.append("body exceeds 400 chars")
        lines = body.split("\n")
        if len(lines) != 6:
            problems.append("body must have the fixed 6 lines")
        else:
            for line, label in zip(lines, BODY_LABELS):
                if not line.startswith(label):
                    problems.append("body line order violated at '" + label + "'")
                    break
    ack = event.get("ack")
    if not isinstance(ack, dict) or not isinstance(ack.get("required"), bool) or ack.get("status") not in ("UNACKED", "ACKED", "NOT_REQUIRED"):
        problems.append("ack must carry required(bool) and status")
    elif ack["required"] and ack["status"] == "NOT_REQUIRED":
        problems.append("ack required cannot be NOT_REQUIRED")
    if not isinstance(event.get("user_action_required"), bool):
        problems.append("user_action_required must be bool")
    if event.get("run_mode") not in ("stop", "running"):
        problems.append("run_mode must be stop|running")
    consent = event.get("consent")
    if not isinstance(consent, dict) or consent.get("status") not in CONSENT_STATUSES:
        problems.append("consent.status is missing or invalid")
    fields = event.get("fields")
    if not isinstance(fields, dict) or any(label_key not in fields for label_key in (
        "occurred_at", "severity", "impact_scope", "required_action", "auto_action_result", "next_check_at"
    )):
        problems.append("fields must carry the six standard field names")
    delivery = event.get("delivery")
    if not isinstance(delivery, dict):
        problems.append("delivery missing")
    else:
        if delivery.get("sent") is not False or delivery.get("live_verified") is not False:
            problems.append("delivery must stay sent=false, live_verified=false (실발송 금지)")
        if delivery.get("status") != "NOT_SENT":
            problems.append("delivery.status must be NOT_SENT")
    normalized_scan, structure_problems = _validation_texts(event)
    problems.extend(structure_problems)
    for name, pattern in _VALIDATE_PATTERNS:
        if any(_pattern_hits(pattern, text) for text in normalized_scan):
            problems.append("forbidden content in event: " + name)
    return problems


class AlertOutbox:
    """In-memory alert gate: dedup + ACK + retry bookkeeping + flood caps.

    Nothing is sent.  ``submit()`` only decides EMIT / SUPPRESSED_DUPLICATE /
    HELD_NIGHT / SUPPRESSED_HOURLY_CAP (overflow → ``ALERT_DIGEST`` bundled
    summary) / SUPPRESSED_DAILY_CAP / SUPPRESSED_P0_RESERVED and keeps the
    record for later ACK/retry inspection.

    Unified policy (Vooy-1 ``VOOY1-MSG-GPT-LAB-21-04-SYN`` ⇄
    ``VOOY1-RP-PKLVOOY002``), evaluated in this order:

    1. dedup — same code once per rolling hour (3600s), suppressed events do
       not refresh the timer (both policies agree);
    2. night — 22:00–08:00 KST P0 only;
    3. hourly flood cap — at most ``max_per_hour`` (default 5) non-P0 alerts
       per KST hour bucket; P0/critical is exempt (Vooy-1 T3).  Overflow is
       not dropped silently: it is accumulated into one bundled summary event
       (``ALERT_DIGEST``, one per KST hour, ``digest_created`` on the first
       overflow) and the decision is ``SUPPRESSED_HOURLY_CAP``.  The counter
       lives per KST hour bucket so it resets at the hour boundary (T4);
    4. daily outer bound — at most ``max_per_day`` (default 20) emitted alerts
       per KST day with the last ``p0_reserve`` (default 1) slot kept for P0;
    5. otherwise EMIT (counted against both hourly non-P0 and daily totals).
    """

    def __init__(
        self,
        *,
        max_per_hour: int = DEFAULT_MAX_PER_HOUR,
        max_per_day: int = DEFAULT_MAX_PER_DAY,
        p0_reserve: int = 1,
        hourly_exempt_severities: tuple[str, ...] = ("P0",),
        same_code_window_seconds: float = DEFAULT_DEDUP_WINDOW_SECONDS,
        night_start_hour: int = 22,
        night_end_hour: int = 8,
        max_attempts: int = 3,
        retry_backoff_seconds: tuple[float, ...] = (60.0, 300.0, 900.0),
        clock: Callable[[], float] | None = None,
        max_records: int = 500,
        max_dedupe_keys: int = 2048,
        max_code_entries: int = 512,
        max_day_buckets: int = 8,
        max_hour_buckets: int = 48,
        state_ttl_seconds: float | None = None,
    ) -> None:
        if int(max_per_day) < 1:
            raise ValueError("max_per_day must be >= 1")
        if int(max_per_hour) < 1:
            raise ValueError("max_per_hour must be >= 1")
        self.max_per_hour = int(max_per_hour)
        self.max_per_day = int(max_per_day)
        self.p0_reserve = max(0, min(int(p0_reserve), self.max_per_day))
        self.hourly_exempt_severities = tuple(str(v).upper() for v in hourly_exempt_severities)
        self.same_code_window_seconds = max(0.0, float(same_code_window_seconds))
        self.night_start_hour = int(night_start_hour)
        self.night_end_hour = int(night_end_hour)
        self.max_attempts = max(1, int(max_attempts))
        self.retry_backoff_seconds = tuple(float(v) for v in retry_backoff_seconds) or (60.0,)
        self.clock = clock or time.time
        self.max_records = max(1, int(max_records))
        # HARDEN-01 long-run bounds: every bookkeeping table is capped and/or
        # TTL-pruned so a fake-clock soak cannot grow memory linearly.
        self.max_dedupe_keys = max(1, int(max_dedupe_keys))
        self.max_code_entries = max(1, int(max_code_entries))
        self.max_day_buckets = max(1, int(max_day_buckets))
        self.max_hour_buckets = max(1, int(max_hour_buckets))
        if state_ttl_seconds is None:
            self.state_ttl_seconds = max(7200.0, self.same_code_window_seconds * 2.0)
        else:
            self.state_ttl_seconds = max(
                max(3600.0, self.same_code_window_seconds), float(state_ttl_seconds)
            )
        self._dedupe_key_ttl_seconds = max(3600.0, self.same_code_window_seconds)
        self._records: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._emitted_today: dict[str, int] = {}
        self._emitted_this_hour: dict[str, int] = {}
        self._last_emit_by_code: dict[str, float] = {}
        # dedupe_key -> expiry epoch (TTL bounded; membership still `key in ...`)
        self._emitted_keys: dict[str, float] = {}
        self._digests: dict[str, dict[str, Any]] = {}
        self.pruned = {
            "dedupe_keys": 0,
            "code_timers": 0,
            "day_buckets": 0,
            "hour_buckets": 0,
            "digests": 0,
        }
        self.emitted = 0
        self.acked = 0
        self.retries_scheduled = 0
        self.dead_lettered = 0
        self.digests_emitted = 0
        self.suppressed = {
            "duplicate": 0,
            "night": 0,
            "hourly_cap": 0,
            "daily_cap": 0,
            "p0_reserved": 0,
            "state_cap": 0,
        }

    def _prune_state(self, epoch: float, day: str) -> None:
        """TTL/cap cleanup for bookkeeping tables (HARDEN-01).

        Keeps dedup semantics intact: entries are only dropped once they can no
        longer suppress anything (past the rolling window / day / hour TTL).
        If a hard cap is still exceeded by active entries, new emissions are
        suppressed fail-closed (``SUPPRESSED_STATE_CAP``) rather than forgetting
        an active dedup entry.
        """
        if self._emitted_keys:
            for key in [k for k, expires in self._emitted_keys.items() if not (expires > epoch)]:
                del self._emitted_keys[key]
                self.pruned["dedupe_keys"] += 1
        if self._last_emit_by_code:
            window = self.same_code_window_seconds
            for code in [c for c, ts in self._last_emit_by_code.items() if epoch - ts >= window]:
                del self._last_emit_by_code[code]
                self.pruned["code_timers"] += 1
        if self._emitted_today:
            cutoff_day = day_kst(epoch - 2 * 86400.0)
            for old_day in [d for d in self._emitted_today if d < cutoff_day and d != day]:
                del self._emitted_today[old_day]
                self.pruned["day_buckets"] += 1
            if len(self._emitted_today) > self.max_day_buckets:
                overflow = len(self._emitted_today) - self.max_day_buckets
                for old_day in sorted(self._emitted_today):
                    if overflow <= 0:
                        break
                    if old_day == day:
                        continue
                    del self._emitted_today[old_day]
                    self.pruned["day_buckets"] += 1
                    overflow -= 1
        if self._emitted_this_hour:
            cutoff_hour = hour_bucket_kst(epoch - max(48.0 * 3600.0, self.state_ttl_seconds))
            for old_hour in [h for h in self._emitted_this_hour if h < cutoff_hour]:
                del self._emitted_this_hour[old_hour]
                self.pruned["hour_buckets"] += 1
            if len(self._emitted_this_hour) > self.max_hour_buckets:
                overflow = len(self._emitted_this_hour) - self.max_hour_buckets
                for old_hour in sorted(self._emitted_this_hour):
                    if overflow <= 0:
                        break
                    del self._emitted_this_hour[old_hour]
                    self.pruned["hour_buckets"] += 1
                    overflow -= 1
        if self._digests:
            cutoff_hour = hour_bucket_kst(epoch - max(48.0 * 3600.0, self.state_ttl_seconds))
            for old_hour in [h for h in self._digests if h < cutoff_hour]:
                del self._digests[old_hour]
                self.pruned["digests"] += 1
            while len(self._digests) > self.max_hour_buckets:
                oldest = next(iter(self._digests))
                del self._digests[oldest]
                self.pruned["digests"] += 1

    def is_night(self, epoch: float) -> bool:
        hour = _kst(epoch).hour
        if self.night_start_hour > self.night_end_hour:  # wraps midnight (22 -> 8)
            return hour >= self.night_start_hour or hour < self.night_end_hour
        return self.night_start_hour <= hour < self.night_end_hour

    def evaluate(self, event: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        problems = validate_alert_event(event)
        if problems:
            raise ValueError("invalid alert event: " + "; ".join(problems))
        epoch = float(now if now is not None else self.clock())
        day = day_kst(epoch)
        hour = hour_bucket_kst(epoch)
        code = event["code"]
        severity = event["severity"]
        key = event["dedupe_key"]
        self._prune_state(epoch, day)

        last = self._last_emit_by_code.get(code)
        if key in self._emitted_keys or (last is not None and epoch - last < self.same_code_window_seconds):
            self.suppressed["duplicate"] += 1
            # 억제된 건은 타이머를 갱신하지 않는다 (VOOY1-RP-PKLVOOY002).
            return {"decision": "SUPPRESSED_DUPLICATE", "reason": "same_code_within_window", "dedupe_key": key}

        if self.is_night(epoch) and severity != "P0":
            self.suppressed["night"] += 1
            return {"decision": "HELD_NIGHT", "reason": "night_is_p0_only", "dedupe_key": key}

        hourly_exempt = severity in self.hourly_exempt_severities
        used_hour = int(self._emitted_this_hour.get(hour, 0))
        if not hourly_exempt and used_hour >= self.max_per_hour:
            self.suppressed["hourly_cap"] += 1
            digest, created = self._record_hourly_cap(event, epoch, hour)
            return {
                "decision": "SUPPRESSED_HOURLY_CAP",
                "reason": "hourly_cap_reached",
                "dedupe_key": key,
                "hour_bucket_kst": hour,
                "emitted_this_hour": used_hour,
                "max_per_hour": self.max_per_hour,
                "digest_event_id": digest["event_id"],
                "digest_count": digest["count"],
                "digest_created": created,
                "digest": copy.deepcopy(digest["event"]),
                "sent": False,
            }

        used = int(self._emitted_today.get(day, 0))
        if used >= self.max_per_day:
            self.suppressed["daily_cap"] += 1
            return {"decision": "SUPPRESSED_DAILY_CAP", "reason": "daily_cap_reached", "emitted_today": used}
        if severity != "P0" and used >= self.max_per_day - self.p0_reserve:
            self.suppressed["p0_reserved"] += 1
            return {"decision": "SUPPRESSED_P0_RESERVED", "reason": "last_slot_reserved_for_p0", "emitted_today": used}
        # Hard capacity fail-closed: never evict an ACTIVE dedup entry or timer
        # (that would allow a duplicate bypass); suppress the new emission instead.
        if key not in self._emitted_keys and len(self._emitted_keys) >= self.max_dedupe_keys:
            self.suppressed["state_cap"] += 1
            return {"decision": "SUPPRESSED_STATE_CAP", "reason": "dedupe_key_capacity_reached", "dedupe_key": key}
        if code not in self._last_emit_by_code and len(self._last_emit_by_code) >= self.max_code_entries:
            self.suppressed["state_cap"] += 1
            return {"decision": "SUPPRESSED_STATE_CAP", "reason": "code_timer_capacity_reached", "dedupe_key": key}

        record = copy.deepcopy(event)
        record["ack"]["status"] = "UNACKED" if record["ack"]["required"] else "NOT_REQUIRED"
        self._records[record["event_id"]] = record
        self._order.append(record["event_id"])
        # bound BOTH the order list and the record table to max_records so
        # _records cannot grow linearly forever (PKL3-RP-045 P3).
        while len(self._order) > self.max_records:
            oldest = self._order.pop(0)
            if oldest not in self._order:
                self._records.pop(oldest, None)
        self._emitted_today[day] = used + 1
        if not hourly_exempt:
            self._emitted_this_hour[hour] = used_hour + 1
            while len(self._emitted_this_hour) > self.max_hour_buckets:
                oldest = next(iter(self._emitted_this_hour))
                if oldest == hour:
                    break
                del self._emitted_this_hour[oldest]
                self.pruned["hour_buckets"] += 1
        self._last_emit_by_code[code] = epoch
        self._emitted_keys[key] = epoch + self._dedupe_key_ttl_seconds
        self.emitted += 1
        return {
            "decision": "EMIT",
            "event_id": record["event_id"],
            "dedupe_key": key,
            "emitted_today": used + 1,
            "hour_bucket_kst": hour,
            "emitted_this_hour": self._emitted_this_hour.get(hour, 0),
            "sent": False,
        }

    def _record_hourly_cap(
        self, event: dict[str, Any], epoch: float, hour: str
    ) -> tuple[dict[str, Any], bool]:
        """Accumulate one hourly-capped event into the hour's bundled summary."""
        digest = self._digests.get(hour)
        code = str(event["code"])
        if digest is None:
            digest = {
                "hour_bucket": hour,
                "event_id": "alr-digest-" + hour,
                "created_at": iso_kst(epoch),
                "updated_at": iso_kst(epoch),
                "count": 0,
                "codes": {},
                "max_per_hour": self.max_per_hour,
                "sent": False,
            }
            self._digests[hour] = digest
            self.digests_emitted += 1
            created = True
            # keep the digest table bounded like the record ring buffer
            if len(self._digests) > self.max_records:
                oldest = next(iter(self._digests))
                if oldest != hour:
                    del self._digests[oldest]
            while len(self._digests) > self.max_hour_buckets:
                oldest = next(iter(self._digests))
                if oldest == hour:
                    break
                del self._digests[oldest]
                self.pruned["digests"] += 1
        else:
            created = False
        codes: dict[str, int] = digest["codes"]
        codes[code] = int(codes.get(code, 0)) + 1
        digest["count"] = int(digest["count"]) + 1
        digest["updated_at"] = iso_kst(epoch)
        code_summary = ", ".join(
            c + " x" + str(n) if n > 1 else c for c, n in sorted(codes.items())
        )
        summary = (
            "시간당 " + str(self.max_per_hour) + "건 초과로 억제된 알림 "
            + str(digest["count"]) + "건 묶음 요약 (" + code_summary + ")"
        )
        digest["event"] = build_alert_event(
            "ALERT_DIGEST",
            now=epoch,
            occurred_at=epoch,
            summary=summary,
            scope="알림 아웃박스 시간당 상한(비P0)",
            required_action="없음(묶음 요약)",
            auto_action_result="시간당 상한 초과 알림 억제·묶음 요약 1건",
            next_check_at=epoch + 3600.0,
            source="lab.alert_events.AlertOutbox",
            event_id=digest["event_id"],
        )
        return digest, created

    def digests(self) -> list[dict[str, Any]]:
        """Bundled hourly summaries created for cap overflow (synthetic, unsent)."""
        return [copy.deepcopy(item) for item in self._digests.values()]

    def get_digest(self, hour_bucket: str) -> dict[str, Any] | None:
        digest = self._digests.get(hour_bucket)
        return copy.deepcopy(digest) if digest is not None else None

    def submit(self, event: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        """Evaluate and store an event if allowed.  Never delivers anything."""
        return self.evaluate(event, now=now)

    def get(self, event_id: str) -> dict[str, Any] | None:
        record = self._records.get(event_id)
        return copy.deepcopy(record) if record is not None else None

    def ack(self, event_id: str, *, by: str = "user", now: float | None = None) -> dict[str, Any]:
        """Mark an emitted alert as acknowledged (closes retries for it)."""
        record = self._records.get(event_id)
        if record is None:
            return {"ok": False, "error": "unknown_event"}
        if record["ack"]["status"] == "ACKED":
            return {"ok": True, "status": "ALREADY_ACKED", "event_id": event_id, "acked_at": record["ack"]["acked_at"]}
        epoch = float(now if now is not None else self.clock())
        record["ack"]["status"] = "ACKED"
        record["ack"]["acked_at"] = iso_kst(epoch)
        record["ack"]["acked_by"] = sanitize_alert_text(by, limit=40)
        record["retry"]["next_retry_at"] = None
        self.acked += 1
        return {"ok": True, "status": "ACKED", "event_id": event_id, "acked_at": record["ack"]["acked_at"]}

    def schedule_retry(self, event_id: str, *, now: float | None = None) -> dict[str, Any]:
        """Record one delivery attempt failure and schedule the next one (no send)."""
        record = self._records.get(event_id)
        if record is None:
            return {"ok": False, "error": "unknown_event"}
        if record["ack"]["status"] == "ACKED":
            return {"ok": False, "error": "already_acked", "event_id": event_id}
        epoch = float(now if now is not None else self.clock())
        attempt = int(record["retry"]["attempt"]) + 1
        record["retry"]["attempt"] = attempt
        if attempt >= self.max_attempts:
            self.dead_lettered += 1
            record["delivery"]["status"] = "DEAD_LETTER"
            record["retry"]["next_retry_at"] = None
            return {"ok": True, "status": "DEAD_LETTER", "event_id": event_id, "attempt": attempt}
        delay = self.retry_backoff_seconds[min(attempt - 1, len(self.retry_backoff_seconds) - 1)]
        record["delivery"]["status"] = "RETRY_SCHEDULED"
        record["retry"]["next_retry_at"] = iso_kst(epoch + delay)
        self.retries_scheduled += 1
        return {
            "ok": True,
            "status": "RETRY_SCHEDULED",
            "event_id": event_id,
            "attempt": attempt,
            "delay_seconds": delay,
            "next_retry_at": record["retry"]["next_retry_at"],
        }

    def pending(self) -> list[dict[str, Any]]:
        """Emitted alerts still waiting (not ACKed, not dead-lettered)."""
        out: list[dict[str, Any]] = []
        for event_id in self._order:
            record = self._records.get(event_id)
            if record is None:
                continue
            if record["ack"]["status"] == "ACKED":
                continue
            if record["delivery"]["status"] == "DEAD_LETTER":
                continue
            out.append(copy.deepcopy(record))
        return out

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema": OUTBOX_SCHEMA,
            "emitted": self.emitted,
            "pending": len(self.pending()),
            "acked": self.acked,
            "suppressed": dict(self.suppressed),
            "retries_scheduled": self.retries_scheduled,
            "dead_lettered": self.dead_lettered,
            "sent": 0,
            "live_verified": False,
            "policy": {
                "dedup_window_seconds": self.same_code_window_seconds,
                "max_per_hour": self.max_per_hour,
                "hourly_exempt_severities": list(self.hourly_exempt_severities),
                "max_per_day": self.max_per_day,
                "p0_reserve": self.p0_reserve,
                "night_p0_only": [self.night_start_hour, self.night_end_hour],
            },
            "emitted_this_hour": dict(self._emitted_this_hour),
            "digests_emitted": self.digests_emitted,
            "state_sizes": {
                "records": len(self._records),
                "order": len(self._order),
                "emitted_keys": len(self._emitted_keys),
                "emitted_today": len(self._emitted_today),
                "emitted_this_hour": len(self._emitted_this_hour),
                "last_emit_by_code": len(self._last_emit_by_code),
                "digests": len(self._digests),
            },
            "state_caps": {
                "max_records": self.max_records,
                "max_dedupe_keys": self.max_dedupe_keys,
                "max_code_entries": self.max_code_entries,
                "max_day_buckets": self.max_day_buckets,
                "max_hour_buckets": self.max_hour_buckets,
                "state_ttl_seconds": self.state_ttl_seconds,
            },
            "pruned": dict(self.pruned),
            "hourly_digests": [
                {
                    "hour_bucket": item["hour_bucket"],
                    "event_id": item["event_id"],
                    "count": item["count"],
                    "codes": dict(item["codes"]),
                    "created_at": item["created_at"],
                    "updated_at": item["updated_at"],
                    "sent": False,
                    "live_verified": False,
                }
                for item in self._digests.values()
            ],
        }
