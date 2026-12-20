"""Desktop adapter boundary for the PC screen-observation collector (prep phase).

The real Windows-only call sites (``pywinauto`` / ``uiautomation`` / ``winocr``) are
isolated behind the explicit :class:`DesktopAdapter` protocol. In this isolated
preparation branch the Windows adapter is a fail-closed stub: it never imports or
invokes OS capture APIs and only answers ``STOP_ACTIVE`` or ``UNAVAILABLE_OFFLINE``.

This module performs no OS calls, no network access and no file writes.
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

from lab.pc_assist.observer_poc import (
    SyntheticWindowSnapshot,
    is_stop_active,
)

STATUS_OK = "OK"
STATUS_STOP_ACTIVE = "STOP_ACTIVE"
STATUS_UNAVAILABLE_OFFLINE = "UNAVAILABLE_OFFLINE"
STATUS_WINDOW_NOT_FOUND = "WINDOW_NOT_FOUND"
STATUS_INVALID_INPUT = "INVALID_INPUT"

#: Optional Windows-only packages a future live adapter would depend on.
WINDOWS_ADAPTER_DEPENDENCIES: tuple[str, ...] = ("pywinauto", "uiautomation", "winocr")


@dataclass(frozen=True)
class AdapterStatus:
    """Result of an adapter availability probe (fail-closed codes only)."""

    status: str
    reason: str = "OK"

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK


@dataclass(frozen=True)
class WindowDescriptor:
    """Lightweight description of one desktop window (no captured content)."""

    window_id: str
    window_title: str
    app_name: str = ""
    process_name: str = ""
    exists: Any = True
    is_focused: Any = True
    is_locked: Any = False
    has_overlay: Any = False
    is_minimized: Any = False


@dataclass(frozen=True)
class AdapterCapture:
    """Result of ``list_windows`` or ``capture_window``."""

    status: str
    reason: str = "OK"
    windows: tuple[WindowDescriptor, ...] = ()
    snapshot: SyntheticWindowSnapshot | None = None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK


@runtime_checkable
class DesktopAdapter(Protocol):
    """Explicit adapter protocol: everything that touches a real desktop lives here."""

    def adapter_name(self) -> str:
        ...

    def is_live(self) -> bool:
        ...

    def availability(self) -> AdapterStatus:
        ...

    def list_windows(self) -> AdapterCapture:
        ...

    def capture_window(self, window_id: str) -> AdapterCapture:
        ...


class WindowsUiaOcrAdapter:
    """Fail-closed stub for the future Windows UIA/OCR adapter.

    It performs **zero** OS calls: no ``pywinauto``/``uiautomation``/``winocr`` import,
    no window enumeration, no screen capture and no OCR. Every entry point is guarded by
    STOP first and then by an offline / not-implemented gate.
    """

    def __init__(
        self,
        *,
        stop_active: Any = True,
        work_dir: str | None = None,
        stop_checker: Callable[[], Any] | None = None,
        platform_name: str | None = None,
        dependency_finder: Callable[[str], Any] | None = None,
    ) -> None:
        # Fail-closed default: STOP=TRUE unless the caller explicitly passes False.
        self._stop_active = stop_active
        self._work_dir = work_dir
        self._stop_checker = stop_checker
        self._platform_name = platform_name
        self._dependency_finder = dependency_finder

    def adapter_name(self) -> str:
        return "windows-uia-ocr-stub"

    def is_live(self) -> bool:
        # The stub is never a live adapter in the preparation phase.
        return False

    def _probe(self) -> AdapterStatus:
        if is_stop_active(
            self._stop_active,
            work_dir=self._work_dir,
            stop_checker=self._stop_checker,
        ):
            return AdapterStatus(STATUS_STOP_ACTIVE, "STOP_ACTIVE")

        platform = sys.platform if self._platform_name is None else self._platform_name
        if not isinstance(platform, str) or not platform.lower().startswith("win"):
            return AdapterStatus(STATUS_UNAVAILABLE_OFFLINE, "NOT_WINDOWS")

        finder = self._dependency_finder
        if finder is None:
            finder = importlib.util.find_spec
        for dependency in WINDOWS_ADAPTER_DEPENDENCIES:
            try:
                spec = finder(dependency)
            except Exception:
                return AdapterStatus(STATUS_UNAVAILABLE_OFFLINE, "DEPENDENCY_PROBE_FAILED")
            if spec is None:
                return AdapterStatus(
                    STATUS_UNAVAILABLE_OFFLINE,
                    "MISSING_DEPENDENCY:" + dependency,
                )

        # Even on a Windows host with every dependency present, live capture stays
        # disabled in this preparation branch: no OS call is implemented here.
        return AdapterStatus(STATUS_UNAVAILABLE_OFFLINE, "LIVE_CAPTURE_NOT_IMPLEMENTED")

    def availability(self) -> AdapterStatus:
        try:
            return self._probe()
        except Exception:
            return AdapterStatus(STATUS_STOP_ACTIVE, "STOP_PROBE_FAILED")

    def list_windows(self) -> AdapterCapture:
        status = self.availability()
        if not status.ok:
            return AdapterCapture(status.status, status.reason)
        return AdapterCapture(STATUS_UNAVAILABLE_OFFLINE, "LIVE_CAPTURE_NOT_IMPLEMENTED")

    def capture_window(self, window_id: str) -> AdapterCapture:
        status = self.availability()
        if not status.ok:
            return AdapterCapture(status.status, status.reason)
        return AdapterCapture(STATUS_UNAVAILABLE_OFFLINE, "LIVE_CAPTURE_NOT_IMPLEMENTED")


def unavailable_capture(status: str, reason: str = "UNAVAILABLE_OFFLINE") -> AdapterCapture:
    """Helper for adapters that must fail closed without touching a desktop."""

    return AdapterCapture(status, reason)


__all__ = [
    "AdapterCapture",
    "AdapterStatus",
    "DesktopAdapter",
    "STATUS_INVALID_INPUT",
    "STATUS_OK",
    "STATUS_STOP_ACTIVE",
    "STATUS_UNAVAILABLE_OFFLINE",
    "STATUS_WINDOW_NOT_FOUND",
    "WINDOWS_ADAPTER_DEPENDENCIES",
    "WindowDescriptor",
    "WindowsUiaOcrAdapter",
    "unavailable_capture",
]
