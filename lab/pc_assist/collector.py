"""Fail-closed PC screen-observation collector (synthetic preparation phase).

Pure Python orchestration around ``lab.pc_assist.observer_poc``:

* single selected window only; sensitive app/title and process allowlist filtering
* text sanitization and PII/secret masking before anything leaves the process
* TTL expiry, STOP interlock and restart STOP=TRUE lock
* duplicate event debounce over a masked SHA-256 fingerprint
* egress only through ``observe_and_prepare_egress`` -> ``deliver_egress_payload``
* live lock checker required by default (D-PREP C-04 / C-10)
* session-wide delivery cap (default 1) so a runner cannot issue multiple seals
* no OS calls, no network, no file writes, no raw UI text in results or stats
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from types import MappingProxyType, ModuleType
from typing import Any, Callable, Iterable, Mapping

from lab.pc_assist.collector_adapters import (
    AdapterCapture,
    AdapterStatus,
    DesktopAdapter,
    STATUS_STOP_ACTIVE,
    STATUS_UNAVAILABLE_OFFLINE,
    STATUS_WINDOW_NOT_FOUND,
    WindowDescriptor,
)
from lab.pc_assist import observer_poc as _observer_poc
from lab.pc_assist.observer_poc import (
    BLOCKED_WINDOW_KEYWORDS,
    EgressGate,
    ObservationSession,
    SyntheticWindowSnapshot,
    _get_default_work_dir,
    _normalize_for_masking,
    _title_has_visible_content,
    _validate_snapshot_types,
    deliver_egress_payload,
    is_stop_active,
    observe_and_prepare_egress,
    sanitize_element_value,
)
from lab.pc_assist.stop_markers import custom_stop_signal_active, normalize_work_dir

DEFAULT_DEBOUNCE_SEC = 2.0
DEFAULT_MAX_ELEMENTS = 2000
DEFAULT_MAX_OCR_LINES = 200
DEFAULT_MAX_DELIVERIES_PER_SESSION = 1
#: Sliding-window collection caps (PKL3-RP-059 F-05 / R-P-04).
DEFAULT_MAX_PER_HOUR = 20
DEFAULT_MAX_PER_DAY = 60
HOUR_SECONDS = 3600.0
DAY_SECONDS = 86400.0


def _normalize_process_name(name: str) -> str:
    base = name.strip().replace("/", "\\").split("\\")[-1]
    return base.strip().lower()


STOP_ENV_VAR_NAMES: tuple[str, ...] = ("PC_ASSIST_STOP", "STOP")
_ENV_STOP_RELEASE_VALUES = frozenset({"0", "false", "no", "off"})


def env_stop_state(name: str) -> tuple[bool, bool]:
    """Return ``(variable_present, signal_active)`` for one STOP env variable (fail-closed).

    Matches ``observer_poc.is_stop_active``'s ``PC_ASSIST_STOP`` rule: any non-empty value
    except the explicit release values (``0``/``false``/``no``/``off``) is an active STOP
    signal. The generic ``STOP`` env variable (e.g. ``STOP=TRUE``) follows the same rule
    (PKL3-RP-058 F-03).
    """
    if not isinstance(name, str) or name not in os.environ:
        return False, False
    raw = os.environ.get(name, "")
    value = raw.strip().lower() if isinstance(raw, str) else ""
    return True, bool(value and value not in _ENV_STOP_RELEASE_VALUES)


def env_stop_signal_active() -> bool:
    """Fail-closed env STOP check across ``PC_ASSIST_STOP`` and generic ``STOP``."""
    for name in STOP_ENV_VAR_NAMES:
        try:
            if env_stop_state(name)[1]:
                return True
        except Exception:
            return True
    return False


_MAX_PERCENT_DECODE_LAYERS = 4
_PERCENT_ESCAPE_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


def _resolve_raw_mask_sensitive_text() -> Callable[[Any], str]:
    """Resolve the untouched observer_poc.mask_sensitive_text regardless of import order.

    The original handle is stored on the observer_poc module dict (survives reloads of
    either module) so a reload of collector never picks up the wrapper itself (recursion)
    and a collector import after bridge import still finds the raw function.
    """
    stored = _observer_poc.__dict__.get("_collector_raw_mask_sensitive_text")
    if callable(stored) and not getattr(stored, "_percent_safe_mask_wrapper", False):
        return stored
    candidate = _observer_poc.__dict__.get("mask_sensitive_text")
    if callable(candidate) and not getattr(candidate, "_percent_safe_mask_wrapper", False):
        _observer_poc.__dict__["_collector_raw_mask_sensitive_text"] = candidate
        return candidate
    raw_attr = getattr(candidate, "_percent_safe_raw_mask", None)
    if callable(raw_attr):
        _observer_poc.__dict__["_collector_raw_mask_sensitive_text"] = raw_attr
        return raw_attr
    raise RuntimeError("observer_poc.mask_sensitive_text original function unavailable")


_RAW_MASK_SENSITIVE_TEXT = _resolve_raw_mask_sensitive_text()


def _percent_decode_once(text: str) -> str:
    """Decode one UTF-8 percent-encoding layer (equivalent to urllib.parse.unquote).

    ``urllib`` import is forbidden in this module by the static no-URL/no-network guard
    (R-I-03 / test_module_source_has_no_os_network_or_file_apis), so the same UTF-8
    percent decoding is implemented with a byte buffer and ``errors="replace"``.
    Invalid or truncated escapes are left as-is and never raise.
    """
    if not isinstance(text, str) or "%" not in text:
        return text if isinstance(text, str) else ""
    out = bytearray()
    index = 0
    length = len(text)
    changed = False
    while index < length:
        ch = text[index]
        if ch == "%" and index + 2 < length:
            hi = text[index + 1]
            lo = text[index + 2]
            if hi in _HEX_CHARS and lo in _HEX_CHARS:
                out.append(int(hi + lo, 16))
                index += 3
                changed = True
                continue
        out.extend(ch.encode("utf-8", errors="replace"))
        index += 1
    if not changed:
        return text
    return out.decode("utf-8", errors="replace")


def _mask_sensitive_text_percent_safe(text: Any) -> str:
    """Apply observer_poc masking after bounded percent-decoding (PKL3-RP-057 F-01).

    * decodes at most 4 nested percent-encoding layers, stopping early once stable
    * masks every layer; when any layer reveals PII/secrets, the deepest layer's masked
      text is returned so original/intermediate encodings and decoded PII cannot remain
    * when no layer reveals PII/secrets, the original masked text is returned unchanged
      (benign percent text such as "진행률 100%25 완료" keeps its original spelling)
    * if the text is still percent-decodable after 4 rounds (>4 layers), residual escape
      sequences are redacted fail-closed so deeper nesting cannot smuggle PII
    """
    if not isinstance(text, str):
        return _RAW_MASK_SENSITIVE_TEXT(text)
    if not text:
        return _RAW_MASK_SENSITIVE_TEXT(text)

    # Normalize first so NFKC-folded percent signs (％６８ → %68) and embedded
    # zero-width/control characters cannot hide an escape sequence from decoding.
    normalized_base = _normalize_for_masking(text)
    if "%" not in normalized_base:
        return _RAW_MASK_SENSITIVE_TEXT(text)

    layers: list[str] = []
    current = normalized_base
    for _ in range(_MAX_PERCENT_DECODE_LAYERS):
        decoded = _percent_decode_once(current)
        if decoded == current:
            break
        decoded_normalized = _normalize_for_masking(decoded)
        if decoded_normalized == current:
            break
        layers.append(decoded_normalized)
        current = decoded_normalized

    masked_candidates: list[str] = []
    redaction_seen = False
    for candidate in (normalized_base, *layers):
        masked = _RAW_MASK_SENSITIVE_TEXT(candidate)
        if masked != candidate:
            redaction_seen = True
        masked_candidates.append(masked)

    result = masked_candidates[-1] if redaction_seen else masked_candidates[0]
    if _percent_decode_once(current) != current:
        result = _PERCENT_ESCAPE_RE.sub("[REDACTED:ENCODED]", result)
    return result


_mask_sensitive_text_percent_safe._percent_safe_mask_wrapper = True  # type: ignore[attr-defined]
_mask_sensitive_text_percent_safe._percent_safe_raw_mask = _RAW_MASK_SENSITIVE_TEXT  # type: ignore[attr-defined]


class _PercentSafeObserverPocModule(ModuleType):
    """Module class that keeps ``observer_poc.mask_sensitive_text`` percent-safe after reload.

    ``observer_poc.py`` bytes must stay untouched on main, so the percent-safe boundary is
    an in-memory contract. ``importlib.reload(observer_poc)`` re-executes the module and
    rebinds ``mask_sensitive_text`` back to the plain function; this hook re-installs the
    bound wrapper on attribute access so the boundary is not silently lost (PKL3-RP-058
    F-10). Internal collector paths also call the wrapper directly or rebind via
    :func:`ensure_percent_safe_mask_binding` and never depend on attribute access alone.
    """

    def __getattribute__(self, name: str) -> Any:
        if name == "mask_sensitive_text":
            module_dict = ModuleType.__getattribute__(self, "__dict__")
            wrapper = module_dict.get("_collector_percent_safe_mask")
            if callable(wrapper):
                if module_dict.get("mask_sensitive_text") is not wrapper:
                    module_dict["mask_sensitive_text"] = wrapper
                return wrapper
        return ModuleType.__getattribute__(self, name)


def _install_observer_module_hook() -> None:
    try:
        if type(_observer_poc) is not _PercentSafeObserverPocModule:
            _observer_poc.__class__ = _PercentSafeObserverPocModule
    except Exception:
        # Leaving the module class untouched is safe: the rebind utility and the direct
        # wrapper calls still hold the percent-safe boundary.
        pass


def _install_percent_safe_mask() -> bool:
    """Rebind observer_poc.mask_sensitive_text in memory; observer_poc.py bytes stay untouched.

    Every observer_poc masking path (compare_synthetic_snapshots, sanitize_element_value,
    gate display fields) resolves ``mask_sensitive_text`` from the module at call time, so
    one rebinding makes the whole delivery pipeline percent-decoding aware. Returns True
    when the module dict binding had to be (re)installed.
    """
    module_dict = _observer_poc.__dict__
    already_bound = (
        module_dict.get("mask_sensitive_text") is _mask_sensitive_text_percent_safe
        and module_dict.get("_collector_percent_safe_mask") is _mask_sensitive_text_percent_safe
    )
    if already_bound:
        return False
    module_dict["mask_sensitive_text"] = _mask_sensitive_text_percent_safe
    module_dict["_collector_percent_safe_mask"] = _mask_sensitive_text_percent_safe
    return True


def ensure_percent_safe_mask_binding() -> bool:
    """(Re)install the in-memory percent-safe mask on observer_poc (PKL3-RP-058 F-10).

    Call after ``importlib.reload(observer_poc)`` (or rely on the module hook / collector
    entry points which call this). ``observer_poc.py`` itself is never modified.
    """
    _install_observer_module_hook()
    return _install_percent_safe_mask()


def _stop_signal_active(session: ObservationSession) -> bool:
    """Fail-closed STOP check: env ``PC_ASSIST_STOP``/``STOP``, session, checker, files.

    Also honours the custom worker ``config.stop_file`` (e.g. ``HALT``) and the
    conventional secondary ``HALT`` marker in the work directory (PKL3-RP-059 F-04).
    """
    try:
        if env_stop_signal_active():
            return True
    except Exception:
        return True
    try:
        if bool(
            is_stop_active(
                session.stop_active,
                work_dir=session.work_dir,
                stop_checker=session.stop_checker,
            )
        ):
            return True
    except Exception:
        return True
    try:
        # ``normalize_work_dir`` converts ``os.PathLike`` (e.g. pathlib.Path) with
        # ``os.fspath`` so a Path work_dir never falls back to the default directory
        # and drops the custom config.stop_file / HALT marker (PKL3-RP-063 P3-1).
        work_dir = normalize_work_dir(session.work_dir)
        if work_dir is None:
            work_dir = _get_default_work_dir()
        if custom_stop_signal_active(work_dir):
            return True
    except Exception:
        return True
    return False


ensure_percent_safe_mask_binding()


def sanitize_observation_text(text: Any, *, max_chars: int = 300) -> str:
    """Mask PII/secrets, normalize control/format characters and truncate."""
    if not isinstance(text, str) or not text or not isinstance(max_chars, int) or max_chars <= 0:
        return ""
    masked = _mask_sensitive_text_percent_safe(text)
    if len(masked) <= max_chars:
        return masked
    if max_chars <= 3:
        return masked[:max_chars]
    return masked[: max_chars - 3] + "..."


def is_sensitive_descriptor(descriptor: WindowDescriptor) -> bool:
    """NFKC-normalized keyword check over title, app name and process name."""
    if not isinstance(descriptor, WindowDescriptor):
        return True
    pieces = (descriptor.window_title, descriptor.app_name, descriptor.process_name)
    for piece in pieces:
        if not isinstance(piece, str):
            return True  # fail closed on malformed metadata
    combined = _normalize_for_masking(" ".join(pieces)).lower()
    compact = re.sub(r"\s+", "", combined)
    return any(keyword.lower() in compact or keyword.lower() in combined for keyword in BLOCKED_WINDOW_KEYWORDS)


def masked_event_fingerprint(snapshot: SyntheticWindowSnapshot) -> str:
    """SHA-256 fingerprint of a snapshot after masking/sanitization (never raw text)."""
    if not isinstance(snapshot, SyntheticWindowSnapshot):
        raise TypeError("snapshot must be a SyntheticWindowSnapshot")
    # observer_poc helpers called below resolve mask_sensitive_text from the module dict;
    # re-install the percent-safe binding so a prior observer_poc reload cannot weaken it.
    ensure_percent_safe_mask_binding()
    parts: list[list[str]] = []
    for element in sorted(
        snapshot.elements,
        key=lambda item: (str(item.element_id), str(item.name), str(item.control_type)),
    ):
        try:
            value = sanitize_element_value(element)
        except Exception:
            value = "[REDACTED:ERROR]"
        parts.append(
            [
                sanitize_observation_text(element.element_id, max_chars=80),
                sanitize_observation_text(element.name, max_chars=300),
                sanitize_observation_text(element.control_type, max_chars=80),
                "secret" if element.is_password is not False else "plain",
                sanitize_observation_text(value, max_chars=300),
            ]
        )
    ocr_lines = sorted(
        {
            sanitize_observation_text(line.strip(), max_chars=300)
            for line in snapshot.ocr_lines
            if isinstance(line, str) and line.strip()
        }
    )
    material = {
        "window_id": sanitize_observation_text(snapshot.window_id, max_chars=120),
        "window_title": sanitize_observation_text(snapshot.window_title, max_chars=300),
        "elements": parts,
        "ocr_lines": ocr_lines,
        "pixel_hash": sanitize_observation_text(snapshot.pixel_hash, max_chars=128),
        "is_focused": snapshot.is_focused is True,
        "has_overlay": snapshot.has_overlay is not False,
        "is_locked": snapshot.is_locked is not False,
    }
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class CollectorPolicy:
    """Fail-closed policy for one collector instance."""

    allowed_processes: frozenset[str] = frozenset()
    debounce_sec: float = DEFAULT_DEBOUNCE_SEC
    max_elements: int = DEFAULT_MAX_ELEMENTS
    max_ocr_lines: int = DEFAULT_MAX_OCR_LINES
    require_live_lock_checker: bool = True
    max_deliveries_per_session: int = DEFAULT_MAX_DELIVERIES_PER_SESSION
    allow_live_adapter: bool = False
    # PKL3-RP-059 F-05: sliding-window collection rate caps (0 = deny all deliveries).
    max_per_hour: int = DEFAULT_MAX_PER_HOUR
    max_per_day: int = DEFAULT_MAX_PER_DAY
    # PKL3-RP-059 F-06/F-08: strict guards for a live adapter contract. Defaults are
    # off for the synthetic prep phase; a live adapter requires both to be True.
    require_window_binding: bool = False
    require_console_session: bool = False

    def __post_init__(self) -> None:
        allowed = self.allowed_processes
        if isinstance(allowed, str) or not isinstance(allowed, (frozenset, set, list, tuple)):
            raise TypeError("allowed_processes must be a set/list/tuple of process names")
        normalized: list[str] = []
        for item in allowed:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("allowed_processes entries must be non-blank strings")
            normalized.append(_normalize_process_name(item))
        object.__setattr__(self, "allowed_processes", frozenset(normalized))

        debounce = self.debounce_sec
        if isinstance(debounce, bool) or not isinstance(debounce, (int, float)) or not math.isfinite(debounce):
            raise ValueError("debounce_sec must be a finite number")
        if debounce < 0:
            raise ValueError("debounce_sec must be non-negative")

        for field_name in (
            "max_elements",
            "max_ocr_lines",
            "max_deliveries_per_session",
            "max_per_hour",
            "max_per_day",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(field_name + " must be a non-negative int")

        for field_name in (
            "require_live_lock_checker",
            "allow_live_adapter",
            "require_window_binding",
            "require_console_session",
        ):
            if not isinstance(getattr(self, field_name), bool):
                raise TypeError(field_name + " must be a bool")


class CollectionRateLimiter:
    """Sliding-window hourly/daily delivery cap tracker (PKL3-RP-059 F-05 / R-P-04).

    Pure in-memory timestamps; can be shared across sessions/collector instances so a
    runner cannot bypass the hourly/daily cap by opening a new session. No clock is
    read: the caller passes the same ``now_ts`` used for the collect cycle.
    """

    def __init__(
        self,
        *,
        max_per_hour: int = DEFAULT_MAX_PER_HOUR,
        max_per_day: int = DEFAULT_MAX_PER_DAY,
    ) -> None:
        for name, value in (("max_per_hour", max_per_hour), ("max_per_day", max_per_day)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(name + " must be a non-negative int")
        self._max_per_hour = max_per_hour
        self._max_per_day = max_per_day
        self._timestamps: list[float] = []
        # Pending delivery slots reserved atomically by ``reserve`` (PKL3-RP-063 P3-2).
        # A pending slot counts toward the caps until ``commit`` records it or
        # ``cancel`` releases it, so concurrent collectors sharing this limiter cannot
        # both pass ``check`` before either records a delivery.
        self._reservations: dict[int, float] = {}
        self._next_reservation_id = 0
        self._lock = threading.Lock()

    @property
    def max_per_hour(self) -> int:
        return self._max_per_hour

    @property
    def max_per_day(self) -> int:
        return self._max_per_day

    @staticmethod
    def _validated_ts(now_ts: Any) -> float:
        if isinstance(now_ts, bool) or not isinstance(now_ts, (int, float)) or not math.isfinite(now_ts):
            raise ValueError("now_ts must be a finite number")
        return float(now_ts)

    def _prune_locked(self, now_ts: float) -> None:
        cutoff = now_ts - DAY_SECONDS
        self._timestamps = [stamp for stamp in self._timestamps if stamp > cutoff]
        if self._reservations:
            self._reservations = {
                token: stamp for token, stamp in self._reservations.items() if stamp > cutoff
            }

    def _counts_locked(self, now_ts: float) -> tuple[int, int]:
        """Return ``(last_hour, last_day)`` counts including pending reservations."""
        hour_cutoff = now_ts - HOUR_SECONDS
        recorded_hour = sum(1 for stamp in self._timestamps if stamp > hour_cutoff)
        pending_hour = sum(1 for stamp in self._reservations.values() if stamp > hour_cutoff)
        day_count = len(self._timestamps) + len(self._reservations)
        return recorded_hour + pending_hour, day_count

    def _cap_reason_locked(self, now_ts: float) -> str | None:
        hour_count, day_count = self._counts_locked(now_ts)
        if day_count >= self._max_per_day:
            return "RATE_LIMIT_DAILY_EXCEEDED"
        if hour_count >= self._max_per_hour:
            return "RATE_LIMIT_HOURLY_EXCEEDED"
        return None

    def check(self, now_ts: Any) -> str | None:
        """Return a block reason when the next delivery would exceed a cap."""
        now = self._validated_ts(now_ts)
        with self._lock:
            self._prune_locked(now)
            return self._cap_reason_locked(now)

    def record(self, now_ts: Any) -> None:
        now = self._validated_ts(now_ts)
        with self._lock:
            self._prune_locked(now)
            self._timestamps.append(now)

    def reserve(self, now_ts: Any) -> tuple[str | None, int | None]:
        """Atomically check the caps and reserve one delivery slot (P3-2).

        Returns ``(reason, None)`` when a cap is reached, or ``(None, token)`` when a
        slot was reserved. The slot stays pending (and counts toward the caps) until
        :meth:`commit` records the delivery timestamp or :meth:`cancel` releases it.
        """
        now = self._validated_ts(now_ts)
        with self._lock:
            self._prune_locked(now)
            reason = self._cap_reason_locked(now)
            if reason is not None:
                return reason, None
            self._next_reservation_id += 1
            token = self._next_reservation_id
            self._reservations[token] = now
            return None, token

    def commit(self, token: Any) -> bool:
        """Convert a pending reservation into a recorded delivery timestamp."""
        with self._lock:
            if isinstance(token, bool) or not isinstance(token, int):
                return False
            stamp = self._reservations.pop(token, None)
            if stamp is None:
                return False
            self._timestamps.append(stamp)
            return True

    def cancel(self, token: Any) -> bool:
        """Release a pending reservation without recording a delivery."""
        with self._lock:
            if isinstance(token, bool) or not isinstance(token, int):
                return False
            return self._reservations.pop(token, None) is not None

    def snapshot(self, now_ts: Any = None) -> dict[str, int]:
        with self._lock:
            stamps = list(self._timestamps) + list(self._reservations.values())
            if now_ts is None:
                now = max(stamps) if stamps else 0.0
            else:
                now = self._validated_ts(now_ts)
                self._prune_locked(now)
                stamps = list(self._timestamps) + list(self._reservations.values())
            hour_count = sum(1 for stamp in stamps if stamp > now - HOUR_SECONDS)
            return {
                "last_hour": hour_count,
                "last_day": len(stamps),
                "max_per_hour": self._max_per_hour,
                "max_per_day": self._max_per_day,
            }


def _valid_bounds(bounds: Any) -> tuple[int, int, int, int] | None:
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 4:
        return None
    for value in bounds:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
    return (bounds[0], bounds[1], bounds[2], bounds[3])


def _rects_overlap(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> bool:
    return left[0] < right[2] and right[0] < left[2] and left[1] < right[3] and right[1] < left[3]


@dataclass(frozen=True)
class CollectorRunConfig:
    """Startup configuration for one explicit observation session.

    ``stop_active=True``, ``consent_granted=False`` and ``indicator_visible=False`` are
    the fail-closed defaults. :meth:`after_restart` always returns this locked state and
    never restores a prior STOP release, consent or indicator.
    """

    session_id: str
    selected_window_id: str
    selected_window_title: str
    created_at_ts: float
    ttl_sec: int = 300
    consent_granted: bool = False
    indicator_visible: bool = False
    stop_active: bool = True
    work_dir: str | None = None

    @classmethod
    def fresh_locked(
        cls,
        *,
        session_id: str,
        selected_window_id: str,
        selected_window_title: str,
        created_at_ts: float,
        ttl_sec: int = 300,
        work_dir: str | None = None,
    ) -> "CollectorRunConfig":
        return cls(
            session_id=session_id,
            selected_window_id=selected_window_id,
            selected_window_title=selected_window_title,
            created_at_ts=created_at_ts,
            ttl_sec=ttl_sec,
            consent_granted=False,
            indicator_visible=False,
            stop_active=True,
            work_dir=work_dir,
        )

    @classmethod
    def after_restart(
        cls,
        prior: "CollectorRunConfig",
        *,
        now_ts: float | None = None,
        new_session_id: str | None = None,
    ) -> "CollectorRunConfig":
        """Restart is always STOP=TRUE and consent-less (no automatic resume)."""
        if not isinstance(prior, CollectorRunConfig):
            raise TypeError("prior must be a CollectorRunConfig")
        if now_ts is not None:
            if isinstance(now_ts, bool) or not isinstance(now_ts, (int, float)) or not math.isfinite(now_ts):
                raise ValueError("now_ts must be a finite number")
        return cls(
            session_id=prior.session_id if new_session_id is None else new_session_id,
            selected_window_id=prior.selected_window_id,
            selected_window_title=prior.selected_window_title,
            created_at_ts=prior.created_at_ts if now_ts is None else now_ts,
            ttl_sec=prior.ttl_sec,
            consent_granted=False,
            indicator_visible=False,
            stop_active=True,
            work_dir=prior.work_dir,
        )

    def build_session(
        self,
        *,
        stop_checker: Callable[[], Any] | None = None,
        lock_checker: Callable[[], Any] | None = None,
    ) -> ObservationSession:
        return ObservationSession(
            session_id=self.session_id,
            selected_window_id=self.selected_window_id,
            selected_window_title=self.selected_window_title,
            consent_granted=self.consent_granted,
            indicator_visible=self.indicator_visible,
            created_at_ts=self.created_at_ts,
            ttl_sec=self.ttl_sec,
            stop_active=self.stop_active,
            work_dir=self.work_dir,
            stop_checker=stop_checker,
            lock_checker=lock_checker,
        )


class DiscardingLocalSink:
    """Zero-egress in-memory sink for the prep phase: counts bytes, keeps only a digest."""

    def __init__(self) -> None:
        self.delivered_count = 0
        self.delivered_bytes = 0
        self.last_sha256: str | None = None

    def __call__(self, raw: bytes) -> None:
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("sink expects bytes")
        payload = bytes(raw)
        self.delivered_count += 1
        self.delivered_bytes += len(payload)
        self.last_sha256 = hashlib.sha256(payload).hexdigest()


class ScreenObservationCollector:
    """Fail-closed collector; see the module docstring for the safety contract."""

    def __init__(
        self,
        session: ObservationSession,
        adapter: DesktopAdapter,
        *,
        policy: CollectorPolicy | None = None,
        sink: Callable[[bytes], Any] | None = None,
        gate: EgressGate | None = None,
        lock_checker: Callable[[], Any] | None = None,
        rate_limiter: CollectionRateLimiter | None = None,
    ) -> None:
        if not isinstance(session, ObservationSession):
            raise TypeError("session must be an ObservationSession")
        if not isinstance(adapter, DesktopAdapter):
            raise TypeError("adapter must implement the DesktopAdapter protocol")
        if policy is None:
            policy = CollectorPolicy()
        if not isinstance(policy, CollectorPolicy):
            raise TypeError("policy must be a CollectorPolicy")
        if sink is None:
            sink = DiscardingLocalSink()
        if not callable(sink):
            raise TypeError("sink must be callable")
        if gate is None:
            gate = EgressGate()
        if not isinstance(gate, EgressGate):
            raise TypeError("gate must be an EgressGate")
        chosen_lock_checker = lock_checker if lock_checker is not None else session.lock_checker
        if chosen_lock_checker is not None and not callable(chosen_lock_checker):
            raise TypeError("lock_checker must be callable or None")
        if rate_limiter is None:
            rate_limiter = CollectionRateLimiter(
                max_per_hour=policy.max_per_hour, max_per_day=policy.max_per_day
            )
        if not isinstance(rate_limiter, CollectionRateLimiter):
            raise TypeError("rate_limiter must be a CollectionRateLimiter or None")

        self._session = session
        self._adapter = adapter
        self._policy = policy
        self._sink = sink
        self._gate = gate
        self._lock_checker = chosen_lock_checker
        self._rate_limiter = rate_limiter
        self._run_lock = threading.RLock()

        self._baseline: SyntheticWindowSnapshot | None = None
        self._pinned_binding: tuple[Any, ...] | None = None
        # Sticky guard activation (PKL3-RP-063 P3-3 / F06-07, F08-09): once the adapter
        # supplies identity/session fields, later frames omitting them stay guarded.
        self._binding_guard_sticky = False
        self._session_guard_sticky = False
        self._halted_reason: str | None = None
        self._last_fingerprint: str | None = None
        self._last_event_ts: float | None = None
        self._last_now_ts: float | None = None
        self._observed_count = 0
        self._baseline_count = 0
        self._delivered_count = 0
        self._debounced_count = 0
        self._blocked_count = 0

    @property
    def session(self) -> ObservationSession:
        return self._session

    @property
    def halted_reason(self) -> str | None:
        return self._halted_reason

    @property
    def delivered_count(self) -> int:
        return self._delivered_count

    @property
    def debounced_count(self) -> int:
        return self._debounced_count

    @property
    def blocked_count(self) -> int:
        return self._blocked_count

    @property
    def baseline_count(self) -> int:
        return self._baseline_count

    def stats(self) -> Mapping[str, Any]:
        with self._run_lock:
            try:
                gate_stats = dict(self._gate.stats())
            except Exception:
                gate_stats = {}
            return MappingProxyType(
                {
                    "adapter": self._adapter.adapter_name(),
                    "is_live_adapter": self._adapter.is_live() is True,
                    "observed_count": self._observed_count,
                    "baseline_count": self._baseline_count,
                    "delivered_count": self._delivered_count,
                    "debounced_count": self._debounced_count,
                    "blocked_count": self._blocked_count,
                    "halted_reason": self._halted_reason,
                    "max_deliveries_per_session": self._policy.max_deliveries_per_session,
                    "max_per_hour": self._policy.max_per_hour,
                    "max_per_day": self._policy.max_per_day,
                    "rate_limiter": self._rate_limiter.snapshot(self._last_now_ts),
                    "gate_stats": gate_stats,
                }
            )

    @staticmethod
    def _result(status: str, reason: str, **extra: Any) -> Mapping[str, Any]:
        data: dict[str, Any] = {
            "status": status,
            "reason": reason,
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
        }
        data.update(extra)
        return MappingProxyType(data)

    def _block(self, reason: str, *, detail: Any = None, revoke_reason: str | None = None) -> Mapping[str, Any]:
        self._blocked_count += 1
        self._halted_reason = reason
        self._baseline = None
        # Any block ends the session's consent (fail-closed): a new collector reusing
        # the same session object cannot resume without a brand-new explicit session.
        try:
            self._session.revoke(revoke_reason or reason)
        except Exception:
            pass
        extra: dict[str, Any] = {"blocked_count": self._blocked_count}
        if detail is not None:
            extra["detail"] = sanitize_observation_text(str(detail), max_chars=80)
        return self._result("BLOCKED", reason, **extra)

    def _call_live_lock_checker(self) -> Any:
        checker = self._lock_checker
        if not callable(checker):
            return True  # fail closed: no live signal
        try:
            value = checker()
        except Exception:
            return True
        # Strict bool only: anything other than an actual False means locked.
        return value if isinstance(value, bool) else True

    def _check_adapter(self) -> tuple[str | None, str | None]:
        try:
            is_live = self._adapter.is_live()
        except Exception:
            return "ADAPTER_ERROR", "IS_LIVE_EXCEPTION"
        if is_live is not False:
            if self._policy.allow_live_adapter is not True:
                return "LIVE_ADAPTER_BLOCKED", None
            # A live adapter may only run with the F-06/F-08 hardening guards on.
            if not (self._policy.require_window_binding and self._policy.require_console_session):
                return "LIVE_ADAPTER_HARDENING_REQUIRED", None
        try:
            status = self._adapter.availability()
        except Exception:
            return "ADAPTER_ERROR", "AVAILABILITY_EXCEPTION"
        if not isinstance(status, AdapterStatus):
            return "ADAPTER_ERROR", "INVALID_ADAPTER_STATUS"
        if status.ok:
            return None, None
        code = status.status if isinstance(status.status, str) and status.status.strip() else "ADAPTER_ERROR"
        if code == STATUS_STOP_ACTIVE:
            return "STOP_ACTIVE", status.reason
        if code == STATUS_UNAVAILABLE_OFFLINE:
            return "UNAVAILABLE_OFFLINE", status.reason
        return code, status.reason

    def _descriptor_block_reason(
        self, descriptor: WindowDescriptor, session: ObservationSession
    ) -> str | None:
        if not isinstance(descriptor, WindowDescriptor):
            return "INVALID_INPUT"
        if not all(
            isinstance(value, str)
            for value in (
                descriptor.window_id,
                descriptor.window_title,
                descriptor.app_name,
                descriptor.process_name,
            )
        ):
            return "INVALID_INPUT"
        if descriptor.exists is not True:
            return "WINDOW_CLOSED"
        if descriptor.window_id != session.selected_window_id:
            return "UNSELECTED_WINDOW"
        if descriptor.window_title != session.selected_window_title:
            return "WINDOW_STATE_CHANGED"
        if is_sensitive_descriptor(descriptor):
            return "SENSITIVE_WINDOW_BLOCKED"
        # Fail closed (PKL3-RP-057 F-02): an empty allowlist denies every process.
        allowed_processes = self._policy.allowed_processes
        if not allowed_processes or _normalize_process_name(descriptor.process_name) not in allowed_processes:
            return "PROCESS_NOT_ALLOWED"
        if descriptor.is_minimized is not False:
            return "WINDOW_MINIMIZED"
        if descriptor.is_focused is not True:
            return "UNFOCUSED_WINDOW"
        if descriptor.is_locked is not False:
            return "WORKSTATION_LOCKED"
        if descriptor.has_overlay is not False:
            return "OVERLAY_DETECTED"
        return None

    def _binding_block_reason(self, descriptor: WindowDescriptor) -> str | None:
        """F-06 (C-05): PID+start_time+module_path+hwnd window binding guard.

        Enforced when ``policy.require_window_binding`` is True or when the adapter
        supplies any binding field. The first valid identity is pinned for the session;
        any later identity change (HWND reuse / different process) blocks fail-closed.
        """
        enforced = self._policy.require_window_binding is True
        module_path = descriptor.module_path
        supplied = (
            descriptor.pid is not None
            or descriptor.start_time is not None
            or (isinstance(module_path, str) and module_path != "")
            or descriptor.hwnd is not None
        )
        if supplied:
            self._binding_guard_sticky = True
        sticky = self._binding_guard_sticky or self._pinned_binding is not None
        if not enforced and not supplied and not sticky:
            return None
        pid = descriptor.pid
        start_time = descriptor.start_time
        hwnd = descriptor.hwnd
        valid = (
            not isinstance(pid, bool)
            and isinstance(pid, int)
            and pid > 0
            and not isinstance(start_time, bool)
            and isinstance(start_time, (int, float))
            and math.isfinite(start_time)
            and start_time > 0
            and isinstance(module_path, str)
            and bool(module_path.strip())
            and (
                (not isinstance(hwnd, bool) and isinstance(hwnd, int) and hwnd > 0)
                or (isinstance(hwnd, str) and bool(hwnd.strip()))
            )
        )
        if not valid:
            if (enforced or sticky) and not supplied:
                return "WINDOW_BINDING_REQUIRED"
            return "WINDOW_BINDING_INVALID"
        identity = (
            pid,
            float(start_time),
            module_path.strip().replace("/", "\\").lower(),
            hwnd if isinstance(hwnd, int) else hwnd.strip(),
        )
        if self._pinned_binding is None:
            self._pinned_binding = identity
            return None
        if identity != self._pinned_binding:
            return "WINDOW_IDENTITY_CHANGED"
        return None

    def _session_block_reason(self, descriptor: WindowDescriptor) -> str | None:
        """F-08 (C-04/C-09): RDP/WTS session switch and remote-control guard.

        ``session_type`` must be ``console``; ``session_connected`` and
        ``active_console_session`` must be strictly True and ``remote_control_active``
        strictly False. The live Windows adapter must fill these from WTS / SMART
        (WTSQuerySessionInformation, SM_REMOTESESSION); this prep collector only
        enforces the contract fail-closed on the values it receives.
        """
        enforced = self._policy.require_console_session is True
        session_type = descriptor.session_type
        supplied = (
            (isinstance(session_type, str) and session_type.strip() != "")
            or descriptor.session_connected is not None
            or descriptor.active_console_session is not None
            or descriptor.remote_control_active is not None
        )
        if supplied:
            self._session_guard_sticky = True
        sticky = self._session_guard_sticky
        if not enforced and not supplied and not sticky:
            return None
        if not isinstance(session_type, str) or not session_type.strip():
            return "REMOTE_SESSION_STATE_UNKNOWN"
        normalized = session_type.strip().lower()
        if normalized in ("rdp", "remote", "remote_session", "wts_remote", "remotedesktop"):
            return "REMOTE_SESSION_BLOCKED"
        if normalized != "console":
            return "REMOTE_SESSION_STATE_INVALID"
        if descriptor.session_connected is not True:
            return "SESSION_DISCONNECTED"
        if descriptor.active_console_session is not True:
            return "NON_CONSOLE_SESSION"
        if descriptor.remote_control_active is not False:
            return "REMOTE_CONTROL_DETECTED"
        return None

    def _occlusion_block_reason(
        self, descriptor: WindowDescriptor, windows: Iterable[Any]
    ) -> str | None:
        """F-07 (C-02): cross-window Z-order overlap / occlusion guard.

        Blocks when the selected window reports occlusion, names an occluder, or when
        another listed window sits above it in Z-order (lower ``z_order``) and overlaps
        its bounds (or its geometry is unknown). Real Windows Z-order enumeration and
        PrintWindow/occlusion checks belong to the live adapter.
        """
        is_occluded = descriptor.is_occluded
        if is_occluded is True:
            return "OCCLUDING_WINDOW_DETECTED"
        if is_occluded is not None and is_occluded is not False:
            return "OCCLUSION_STATE_INVALID"
        occluders = descriptor.occluders
        if occluders not in (None, (), []):
            if not isinstance(occluders, (tuple, list, set, frozenset)):
                return "OCCLUSION_STATE_INVALID"
            if any(not isinstance(item, str) or not item.strip() for item in occluders):
                return "OCCLUSION_STATE_INVALID"
            if any(item != descriptor.window_id for item in occluders):
                return "OCCLUDING_WINDOW_DETECTED"
        z_order = descriptor.z_order
        sel_bounds = _valid_bounds(descriptor.bounds)
        if descriptor.bounds is not None and sel_bounds is None:
            return "OCCLUSION_STATE_INVALID"
        if z_order is None:
            # PKL3-RP-063 P3-4 (F07-08): the selected window's Z-order is unknown but
            # another listed window has an explicit z_order. The comparison must not be
            # skipped: fail closed when the other window overlaps (or geometry is
            # unknown), and reject an invalid other z_order.
            for other in windows:
                if not isinstance(other, WindowDescriptor) or other.window_id == descriptor.window_id:
                    continue
                other_z = other.z_order
                if other_z is None:
                    continue
                if isinstance(other_z, bool) or not isinstance(other_z, int) or other_z < 0:
                    return "OCCLUSION_STATE_INVALID"
                if sel_bounds is None or other.bounds is None:
                    return "OCCLUDING_WINDOW_DETECTED"
                other_bounds = _valid_bounds(other.bounds)
                if other_bounds is None:
                    return "OCCLUDING_WINDOW_DETECTED"
                if _rects_overlap(sel_bounds, other_bounds):
                    return "OCCLUDING_WINDOW_DETECTED"
            return None
        if isinstance(z_order, bool) or not isinstance(z_order, int) or z_order < 0:
            return "OCCLUSION_STATE_INVALID"
        for other in windows:
            if not isinstance(other, WindowDescriptor) or other.window_id == descriptor.window_id:
                continue
            other_z = other.z_order
            if other_z is None:
                continue
            if isinstance(other_z, bool) or not isinstance(other_z, int) or other_z < 0:
                return "OCCLUSION_STATE_INVALID"
            if other_z >= z_order:
                continue
            if sel_bounds is None:
                return "OCCLUDING_WINDOW_DETECTED"
            other_bounds = _valid_bounds(other.bounds)
            if other_bounds is None:
                return "OCCLUDING_WINDOW_DETECTED"
            if _rects_overlap(sel_bounds, other_bounds):
                return "OCCLUDING_WINDOW_DETECTED"
        return None

    def _snapshot_block_reason(
        self, snapshot: SyntheticWindowSnapshot, session: ObservationSession
    ) -> str | None:
        if not isinstance(snapshot, SyntheticWindowSnapshot):
            return "INVALID_INPUT"
        if not _validate_snapshot_types(snapshot):
            return "INVALID_INPUT"
        if snapshot.window_id != session.selected_window_id:
            return "UNSELECTED_WINDOW"
        if snapshot.window_title != session.selected_window_title:
            return "WINDOW_STATE_CHANGED"
        if not _title_has_visible_content(snapshot.window_title):
            return "INVALID_WINDOW_TITLE"
        descriptor = WindowDescriptor(
            window_id=snapshot.window_id,
            window_title=snapshot.window_title,
            app_name=snapshot.app_name,
        )
        if is_sensitive_descriptor(descriptor):
            return "SENSITIVE_WINDOW_BLOCKED"
        if snapshot.is_focused is not True:
            return "UNFOCUSED_WINDOW"
        if snapshot.is_locked is not False:
            return "WORKSTATION_LOCKED"
        if snapshot.has_overlay is not False:
            return "OVERLAY_DETECTED"
        if len(snapshot.elements) > self._policy.max_elements:
            return "OBSERVATION_LIMIT_EXCEEDED"
        if len(snapshot.ocr_lines) > self._policy.max_ocr_lines:
            return "OBSERVATION_LIMIT_EXCEEDED"
        return None

    def collect_once(self, *, now_ts: float | None = None) -> Mapping[str, Any]:
        """Run one collect -> filter -> observe -> gate -> deliver cycle.

        Returns a read-only mapping whose ``status`` is one of ``BASELINE``,
        ``DELIVERED``, ``DEBOUNCED`` or ``BLOCKED``. Once blocked, the collector stays
        halted (no automatic resume); a new explicit session is required.
        """
        with self._run_lock:
            ensure_percent_safe_mask_binding()
            session = self._session

            if self._halted_reason is not None:
                self._blocked_count += 1
                return self._result(
                    "BLOCKED",
                    self._halted_reason,
                    halted=True,
                    blocked_count=self._blocked_count,
                )

            self._observed_count += 1

            # 1) Session gate: STOP > revoked > consent > indicator > title > TTL/clock/window.
            ok, reason = session.validate(session.selected_window_id, now_ts=now_ts)
            if not ok:
                return self._block(reason)
            if _stop_signal_active(session):
                return self._block("STOP_ACTIVE")

            now_value = time.time() if now_ts is None else now_ts
            if isinstance(now_value, bool) or not isinstance(now_value, (int, float)) or not math.isfinite(now_value):
                return self._block("INVALID_TIMESTAMP")
            self._last_now_ts = float(now_value)

            # 2) Adapter gate: prep branch rejects live adapters; stubs stay offline/STOP.
            adapter_reason, adapter_detail = self._check_adapter()
            if adapter_reason is not None:
                return self._block(adapter_reason, detail=adapter_detail)

            # 3) Live lock signal is mandatory by default (D-PREP C-04 / C-10).
            if callable(self._lock_checker):
                if self._call_live_lock_checker() is not False:
                    return self._block("WORKSTATION_LOCKED")
                gate_kwargs: dict[str, Any] = {
                    "now_ts": now_ts,
                    "is_locked": False,
                    "lock_checker": self._lock_checker,
                }
            else:
                if self._policy.require_live_lock_checker:
                    return self._block("LOCK_CHECKER_REQUIRED")
                gate_kwargs = {"now_ts": now_ts}

            # 3b) Sliding-window hourly/daily collection caps before any window call.
            try:
                rate_reason = self._rate_limiter.check(now_value)
            except Exception:
                return self._block("RATE_LIMITER_ERROR")
            if rate_reason is not None:
                return self._block(rate_reason)

            # 4) Window filter: enumerate, then accept only the bound single window.
            try:
                listing = self._adapter.list_windows()
            except Exception:
                return self._block("ADAPTER_ERROR", detail="LIST_WINDOWS_EXCEPTION")
            if not isinstance(listing, AdapterCapture) or not listing.ok:
                ad_status = getattr(listing, "status", "ADAPTER_ERROR")
                ad_reason = getattr(listing, "reason", None)
                return self._block(str(ad_status or "ADAPTER_ERROR"), detail=ad_reason)
            selected: WindowDescriptor | None = None
            for descriptor in listing.windows:
                if isinstance(descriptor, WindowDescriptor) and descriptor.window_id == session.selected_window_id:
                    selected = descriptor
                    break
            if selected is None:
                return self._block("WINDOW_CLOSED", revoke_reason="WINDOW_CLOSED")
            descriptor_reason = self._descriptor_block_reason(selected, session)
            if descriptor_reason is not None:
                return self._block(
                    descriptor_reason,
                    revoke_reason="WINDOW_CLOSED" if descriptor_reason == "WINDOW_CLOSED" else None,
                )
            # 4b) F-06/F-08/F-07 contract guards (identity binding, RDP/WTS session, Z-order).
            for guard_reason in (
                self._binding_block_reason(selected),
                self._session_block_reason(selected),
                self._occlusion_block_reason(selected, listing.windows),
            ):
                if guard_reason is not None:
                    return self._block(guard_reason)

            # 5) Capture only the selected window through the adapter boundary.
            try:
                capture = self._adapter.capture_window(session.selected_window_id)
            except Exception:
                return self._block("ADAPTER_ERROR", detail="CAPTURE_EXCEPTION")
            if not isinstance(capture, AdapterCapture) or not capture.ok:
                cap_status = str(getattr(capture, "status", "ADAPTER_ERROR") or "ADAPTER_ERROR")
                if cap_status == STATUS_WINDOW_NOT_FOUND:
                    return self._block("WINDOW_CLOSED", revoke_reason="WINDOW_CLOSED")
                return self._block(cap_status, detail=getattr(capture, "reason", None))
            snapshot = capture.snapshot
            snapshot_reason = self._snapshot_block_reason(snapshot, session)  # type: ignore[arg-type]
            if snapshot_reason is not None:
                return self._block(
                    snapshot_reason,
                    revoke_reason="WINDOW_CLOSED" if snapshot_reason == "WINDOW_CLOSED" else None,
                )
            assert isinstance(snapshot, SyntheticWindowSnapshot)

            # 6) Recheck STOP, revocation and live lock right after capture.
            if session.revoked:
                return self._block("CONSENT_REVOKED")
            if _stop_signal_active(session):
                return self._block("STOP_ACTIVE")
            if callable(self._lock_checker) and self._call_live_lock_checker() is not False:
                return self._block("WORKSTATION_LOCKED")

            # 7) First valid frame becomes the in-memory baseline (not an egress event).
            if self._baseline is None:
                self._baseline = snapshot
                self._baseline_count += 1
                return self._result("BASELINE", "OK", baseline=True, baseline_count=self._baseline_count)

            before = self._baseline
            fingerprint = masked_event_fingerprint(snapshot)

            # 8) Duplicate event debounce over the masked fingerprint.
            if (
                self._policy.debounce_sec > 0
                and self._last_fingerprint is not None
                and self._last_event_ts is not None
            ):
                elapsed = now_value - self._last_event_ts
                if elapsed < 0:
                    return self._block("CLOCK_SKEW_BLOCKED")
                if fingerprint == self._last_fingerprint and elapsed < self._policy.debounce_sec:
                    self._debounced_count += 1
                    self._baseline = snapshot
                    self._last_event_ts = now_value
                    return self._result(
                        "DEBOUNCED",
                        "DUPLICATE_EVENT",
                        debounced_count=self._debounced_count,
                        delivered_count=self._delivered_count,
                    )

            # 9) Session-wide delivery cap (D acceptance: one sealed delivery per session).
            if self._delivered_count >= self._policy.max_deliveries_per_session:
                return self._block("SESSION_DELIVERY_LIMIT_REACHED")

            # 9b) Atomic slot reservation on the (possibly shared) rate limiter
            # (PKL3-RP-063 P3-2). Step 3b is a fail-early check; concurrent collectors
            # must not both pass check() before either records a delivery, so reserve
            # one slot now and commit on delivery or release on any block.
            try:
                reserve_reason, reservation = self._rate_limiter.reserve(now_value)
            except Exception:
                return self._block("RATE_LIMITER_ERROR")
            if reserve_reason is not None or reservation is None:
                return self._block(str(reserve_reason or "RATE_LIMITER_ERROR"))

            # 10) Observation + egress gate in a single chokepoint.
            try:
                decision = observe_and_prepare_egress(session, before, snapshot, gate=self._gate, **gate_kwargs)
                if decision.get("status") != "EGRESS_ALLOWED" or decision.get("allowed") is not True:
                    self._rate_limiter.cancel(reservation)
                    return self._block(str(decision.get("reason", "EGRESS_BLOCKED")))

                # 11) Delivery only through the sealed single chokepoint.
                delivery = deliver_egress_payload(session, decision, self._sink, **gate_kwargs)
                if delivery.get("status") != "DELIVERED" or delivery.get("delivered") is not True:
                    self._rate_limiter.cancel(reservation)
                    return self._block(str(delivery.get("reason", "DELIVERY_BLOCKED")))
            except Exception:
                try:
                    self._rate_limiter.cancel(reservation)
                except Exception:
                    pass
                raise

            self._delivered_count += 1
            try:
                committed = self._rate_limiter.commit(reservation)
            except Exception:
                return self._block("RATE_LIMITER_ERROR")
            if not committed:
                return self._block("RATE_LIMITER_ERROR")
            self._last_fingerprint = fingerprint
            self._last_event_ts = now_value
            self._baseline = snapshot
            return self._result(
                "DELIVERED",
                "OK",
                delivered=True,
                delivered_count=self._delivered_count,
                payload_bytes=decision.get("payload_bytes"),
                payload_sha256=decision.get("payload_sha256"),
                egress_seq=decision.get("egress_seq"),
                delivered_bytes=delivery.get("delivered_bytes"),
                debounced_count=self._debounced_count,
            )


__all__ = [
    "CollectionRateLimiter",
    "CollectorPolicy",
    "CollectorRunConfig",
    "DAY_SECONDS",
    "DEFAULT_DEBOUNCE_SEC",
    "DEFAULT_MAX_DELIVERIES_PER_SESSION",
    "DEFAULT_MAX_ELEMENTS",
    "DEFAULT_MAX_OCR_LINES",
    "DEFAULT_MAX_PER_DAY",
    "DEFAULT_MAX_PER_HOUR",
    "DiscardingLocalSink",
    "HOUR_SECONDS",
    "STOP_ENV_VAR_NAMES",
    "ScreenObservationCollector",
    "ensure_percent_safe_mask_binding",
    "env_stop_signal_active",
    "env_stop_state",
    "is_sensitive_descriptor",
    "masked_event_fingerprint",
    "sanitize_observation_text",
]
