"""QUALITY-04 — explicit-only user preference profile (isolated pre-development).

The module stores **only** preferences the user explicitly selected, keeps a
version history for edits/withdrawals, isolates preferences per project/task,
and evaluates only synthetic fixtures (never real user taste data).

Safety boundary (unchanged from the lab rules): 0 KRW, ``STOP=TRUE``, no
network calls, no file/process execution, no personal data collection.
"""
from __future__ import annotations

from . import evaluation, profile, schema, synthetic

__all__ = [
    "SAFETY",
    "SCHEMA_VERSION",
    "schema",
    "profile",
    "evaluation",
    "synthetic",
]

SCHEMA_VERSION = "quality-04-preference-profile/1"

SAFETY = {
    "stop_locked": True,
    "cost_krw": 0,
    "network_enabled": False,
    "real_pc_control": False,
    "personal_data_collection": False,
    "inference_allowed": False,
}
