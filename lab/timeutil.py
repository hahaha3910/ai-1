"""Timestamp helpers shared by the store, approvals and tests."""
from __future__ import annotations

from datetime import datetime


def now_str() -> str:
    """Local timestamp in the ``YYYY-MM-DD HH:MM`` format used by the sheet."""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")
