"""Approval gate rules (v0.5, GPT-DEV-012).

Anything that installs software, spends money, publishes externally, deletes
data or pushes code must wait for the user's explicit approval. The gate is
deterministic and local: no AI call is spent to classify a task.
"""
from __future__ import annotations

import re
from typing import Any

from .models import clean, parse_bool

# Task types that always require approval before they are written to TASK.
GATED_TASK_TYPES = {
    "INSTALL": "소프트웨어 설치",
    "DEPLOY": "배포",
    "PUBLISH": "외부 게시",
    "DELETE": "삭제",
    "PAYMENT": "결제",
    "PURCHASE": "구매",
    "EXTERNAL_POST": "외부 게시",
    "TRADE": "거래/주문",
}

# Keywords in the instruction text that indicate an action landing outside the lab.
GATED_KEYWORDS = (
    "결제",
    "구매",
    "송금",
    "이체",
    "설치",
    "삭제",
    "게시",
    "배포",
)

_ENGLISH_PATTERN = re.compile(
    r"\b(install|uninstall|delete|publish|deploy|purchase|payment|pay|merge|"
    r"push|drop\s+table|rm\s+-rf|format\s+c:)\b",
    re.IGNORECASE,
)


def evaluate_task_gate(payload: dict[str, Any]) -> list[str]:
    """Return the list of reasons this task must pass the approval gate first."""
    reasons: list[str] = []

    if parse_bool(payload.get("requires_approval")):
        reasons.append("명시적 승인 요청(requires_approval)")

    task_type = clean(payload.get("task_type")).upper()
    if task_type in GATED_TASK_TYPES:
        reasons.append(f"승인 필요 작업 유형: {task_type} ({GATED_TASK_TYPES[task_type]})")

    instruction = clean(payload.get("instruction"))
    matched_korean = [word for word in GATED_KEYWORDS if word in instruction]
    if matched_korean:
        reasons.append("지시문에 승인 필요 키워드 포함: " + ", ".join(matched_korean))
    match = _ENGLISH_PATTERN.search(instruction)
    if match:
        reasons.append(f"지시문에 승인 필요 영문 키워드 포함: {match.group(0)}")

    raw_cost = payload.get("estimated_cost_krw")
    if raw_cost not in (None, ""):
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            reasons.append("estimated_cost_krw 값이 숫자가 아님")
        else:
            if cost > 0:
                reasons.append(f"비용 발생 예정: {cost:g}원")

    # Keep the reason order stable and unique.
    seen: list[str] = []
    for reason in reasons:
        if reason not in seen:
            seen.append(reason)
    return seen
