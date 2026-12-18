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
CODE_RE = re.compile(r"^[A-Z0-9_-]{2,40}$")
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

# --- content hygiene (no secrets / personal data in an alert) ---------------
# PKL3-RP-043 ALT-04/06/07/08: broaden masking beyond the first five patterns.
# Text is normalised first by dropping Unicode format/control characters
# (zero-width space/joiner, soft hyphen, bidi controls...) so a secret cannot
# hide behind them; validate_alert_event runs the same normalisation.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Korean phone numbers: domestic mobile/landline (010-####-####, 02-###-####)
# and +82 international (+82 10-####-####, +82-010-...).  No \b: Hangul glyphs
# are word chars in Python re, so "연락처010-..." has no word boundary.
_KR_PHONE_RE = re.compile(
    r"(?<![0-9])(?:"
    r"(?:\+?82[-.\s]?0?|0)(?:1[016789]|[2-9]\d?)|"
    r"1[016789]"
    r")[-.\s]?\d{3,4}[-.\s]?\d{4}(?![0-9])"
)
# Korean resident registration number (주민등록번호): 6 birth digits + optional
# hyphen + 7 serial digits.  The 7th digit is 1-4 for citizens and 5-8 for
# registered foreigners (외국인등록번호), so allow 1-8.
_RRN_RE = re.compile(r"(?<![0-9])\d{6}[- ]?[1-8]\d{6}(?![0-9])")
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
REDACTED = "[REDACTED]"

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


def _normalize_alert_text(value: Any) -> str:
    """Drop invisible format/control characters and fold whitespace to spaces."""
    text = "" if value is None else str(value)
    out: list[str] = []
    for ch in text:
        if ch.isspace():
            out.append(" ")
            continue
        if ch in _ZERO_WIDTH_EXTRA:
            continue
        category = unicodedata.category(ch)
        if category in ("Cf", "Cc", "Cs", "Co", "Cn"):
            continue
        out.append(ch)
    return "".join(out)


def sanitize_alert_text(value: Any, *, limit: int = 200) -> str:
    """Mask secret-shaped text, collapse newlines, and truncate to ``limit``.

    Alerts carry one-line summaries and counts only.  Anything that looks like
    an e-mail address, phone number (domestic or +82), resident registration
    number, local file path, bearer/API token (AWS/Slack/Google/JWT), or
    ``key=value`` / Korean ``비밀번호=`` secret is replaced before the text
    reaches the event.
    """
    text = _normalize_alert_text(value).strip()
    for pattern in _MASK_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = re.sub(r"\s{2,}", " ", text)
    max_len = max(1, int(limit))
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

    key = sanitize_alert_text(dedupe_key, limit=80) if dedupe_key else make_dedupe_key(code_norm, occurred)
    if not event_id:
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
            sanitize_alert_text(k, limit=40): (v if isinstance(v, (int, float, bool)) or v is None else sanitize_alert_text(v, limit=80))
            for k, v in evidence.items()
        }
    return event


def serialize_alert_event(event: dict[str, Any], *, indent: int | None = None) -> str:
    """Serialize a validated event as canonical JSON (no ASCII escaping)."""
    problems = validate_alert_event(event)
    if problems:
        raise ValueError("invalid alert event: " + "; ".join(problems))
    return json.dumps(event, ensure_ascii=False, sort_keys=True, indent=indent)


def validate_alert_event(event: Any) -> list[str]:
    """Return a list of contract problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(event, dict):
        return ["event is not a JSON object"]
    if event.get("schema") != ALERT_SCHEMA:
        problems.append("schema must be " + ALERT_SCHEMA)
    code = event.get("code")
    if not isinstance(code, str) or not CODE_RE.match(code):
        problems.append("code must match [A-Z0-9_-]{2,40}")
    severity = event.get("severity")
    if severity not in SEVERITY_LEVELS:
        problems.append("severity must be P0/P1/P2")
    elif event.get("severity_level") != SEVERITY_LEVELS[severity]:
        problems.append("severity_level does not match severity")
    key = event.get("dedupe_key")
    if not isinstance(key, str) or not key.startswith("alert:" + str(code) + ":"):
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
    serialized = json.dumps(event, ensure_ascii=False)
    scan_texts = [serialized]
    if "\\\\" in serialized:
        # JSON escapes Windows backslashes (C:\\Users -> C:\\\\Users); also scan the unescaped form
        scan_texts.append(serialized.replace("\\\\", "\\"))
    normalized_scan = [_normalize_alert_text(text) for text in scan_texts]
    for name, pattern in _VALIDATE_PATTERNS:
        if any(pattern.search(text) for text in normalized_scan):
            problems.append("forbidden content in event: " + name)
    return problems


class AlertOutbox:
    """In-memory alert gate: dedup + ACK + retry bookkeeping + flood caps.

    Nothing is sent.  ``submit()`` only decides EMIT / SUPPRESSED_DUPLICATE /
    HELD_NIGHT / SUPPRESSED_DAILY_CAP / SUPPRESSED_P0_RESERVED and keeps the
    record for later ACK/retry inspection.  The suppression rules follow
    ``VOOY1-RP-PKLVOOY002`` (same code once per hour, 5/day with the last slot
    reserved for P0, night 22:00–08:00 KST P0 only, suppressed events do not
    refresh the timer).
    """

    def __init__(
        self,
        *,
        max_per_day: int = 5,
        p0_reserve: int = 1,
        same_code_window_seconds: float = 3600.0,
        night_start_hour: int = 22,
        night_end_hour: int = 8,
        max_attempts: int = 3,
        retry_backoff_seconds: tuple[float, ...] = (60.0, 300.0, 900.0),
        clock: Callable[[], float] | None = None,
        max_records: int = 500,
    ) -> None:
        if int(max_per_day) < 1:
            raise ValueError("max_per_day must be >= 1")
        self.max_per_day = int(max_per_day)
        self.p0_reserve = max(0, min(int(p0_reserve), self.max_per_day))
        self.same_code_window_seconds = max(0.0, float(same_code_window_seconds))
        self.night_start_hour = int(night_start_hour)
        self.night_end_hour = int(night_end_hour)
        self.max_attempts = max(1, int(max_attempts))
        self.retry_backoff_seconds = tuple(float(v) for v in retry_backoff_seconds) or (60.0,)
        self.clock = clock or time.time
        self.max_records = max(1, int(max_records))
        self._records: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._emitted_today: dict[str, int] = {}
        self._last_emit_by_code: dict[str, float] = {}
        self._emitted_keys: set[str] = set()
        self.emitted = 0
        self.acked = 0
        self.retries_scheduled = 0
        self.dead_lettered = 0
        self.suppressed = {"duplicate": 0, "night": 0, "daily_cap": 0, "p0_reserved": 0}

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
        code = event["code"]
        severity = event["severity"]
        key = event["dedupe_key"]

        last = self._last_emit_by_code.get(code)
        if key in self._emitted_keys or (last is not None and epoch - last < self.same_code_window_seconds):
            self.suppressed["duplicate"] += 1
            # 억제된 건은 타이머를 갱신하지 않는다 (VOOY1-RP-PKLVOOY002).
            return {"decision": "SUPPRESSED_DUPLICATE", "reason": "same_code_within_window", "dedupe_key": key}

        if self.is_night(epoch) and severity != "P0":
            self.suppressed["night"] += 1
            return {"decision": "HELD_NIGHT", "reason": "night_is_p0_only", "dedupe_key": key}

        used = int(self._emitted_today.get(day, 0))
        if used >= self.max_per_day:
            self.suppressed["daily_cap"] += 1
            return {"decision": "SUPPRESSED_DAILY_CAP", "reason": "daily_cap_reached", "emitted_today": used}
        if severity != "P0" and used >= self.max_per_day - self.p0_reserve:
            self.suppressed["p0_reserved"] += 1
            return {"decision": "SUPPRESSED_P0_RESERVED", "reason": "last_slot_reserved_for_p0", "emitted_today": used}

        record = copy.deepcopy(event)
        record["ack"]["status"] = "UNACKED" if record["ack"]["required"] else "NOT_REQUIRED"
        self._records[record["event_id"]] = record
        self._order.append(record["event_id"])
        if len(self._order) > self.max_records:
            self._order.pop(0)
        self._emitted_today[day] = used + 1
        self._last_emit_by_code[code] = epoch
        self._emitted_keys.add(key)
        self.emitted += 1
        return {
            "decision": "EMIT",
            "event_id": record["event_id"],
            "dedupe_key": key,
            "emitted_today": used + 1,
            "sent": False,
        }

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
        }
