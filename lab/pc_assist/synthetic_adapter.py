"""Deterministic synthetic desktop adapter and window event model (offline tests).

The synthetic adapter implements the :class:`lab.pc_assist.collector_adapters.DesktopAdapter`
protocol over scripted, in-memory window frames. It never touches a real desktop, never
sleeps and never writes files, so unit and integration scenarios stay fully offline.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from lab.pc_assist.collector_adapters import (
    AdapterCapture,
    AdapterStatus,
    STATUS_INVALID_INPUT,
    STATUS_OK,
    STATUS_WINDOW_NOT_FOUND,
    WindowDescriptor,
)
from lab.pc_assist.observer_poc import SyntheticUIElement, SyntheticWindowSnapshot


@dataclass(frozen=True)
class SyntheticWindowEvent:
    """One synthetic window state at a single point in time."""

    window_id: str
    window_title: str
    app_name: str = ""
    process_name: str = ""
    elements: tuple[SyntheticUIElement, ...] = ()
    ocr_lines: tuple[str, ...] = ()
    pixel_hash: str = ""
    is_focused: Any = True
    has_overlay: Any = False
    is_locked: Any = False
    exists: Any = True
    is_minimized: Any = False
    # Optional contract fields for the F-06/F-07/F-08 guards (never from a real OS).
    pid: int | None = None
    start_time: float | None = None
    module_path: str = ""
    hwnd: int | str | None = None
    z_order: int | None = None
    is_occluded: Any = None
    occluders: tuple[str, ...] = ()
    bounds: tuple[int, int, int, int] | None = None
    session_type: str = ""
    session_connected: Any = None
    active_console_session: Any = None
    remote_control_active: Any = None

    def to_descriptor(self) -> WindowDescriptor:
        return WindowDescriptor(
            window_id=self.window_id,
            window_title=self.window_title,
            app_name=self.app_name,
            process_name=self.process_name,
            exists=self.exists,
            is_focused=self.is_focused,
            is_locked=self.is_locked,
            has_overlay=self.has_overlay,
            is_minimized=self.is_minimized,
            pid=self.pid,
            start_time=self.start_time,
            module_path=self.module_path,
            hwnd=self.hwnd,
            z_order=self.z_order,
            is_occluded=self.is_occluded,
            occluders=self.occluders,
            bounds=self.bounds,
            session_type=self.session_type,
            session_connected=self.session_connected,
            active_console_session=self.active_console_session,
            remote_control_active=self.remote_control_active,
        )

    def to_snapshot(self) -> SyntheticWindowSnapshot:
        # Raw image bytes never exist in the synthetic event (zero-byte image policy).
        return SyntheticWindowSnapshot(
            window_id=self.window_id,
            window_title=self.window_title,
            elements=list(self.elements),
            ocr_lines=list(self.ocr_lines),
            pixel_hash=self.pixel_hash,
            app_name=self.app_name,
            is_focused=self.is_focused,
            has_overlay=self.has_overlay,
            is_locked=self.is_locked,
        )


class ScriptedDesktopAdapter:
    """Deterministic in-memory adapter over scripted desktop frames.

    Each frame is either a single :class:`SyntheticWindowEvent` or a tuple of events
    describing every window visible at that step. Frames advance only through explicit
    ``advance()`` / ``set_frame()`` calls; ``is_live()`` is always ``False``.
    """

    def __init__(self, frames: Iterable[Any]) -> None:
        normalized: list[tuple[SyntheticWindowEvent, ...]] = []
        for frame in frames:
            if isinstance(frame, SyntheticWindowEvent):
                normalized.append((frame,))
                continue
            try:
                events = tuple(frame)
            except TypeError as exc:
                raise ValueError("each frame must be a SyntheticWindowEvent or a tuple of them") from exc
            if not events or not all(isinstance(item, SyntheticWindowEvent) for item in events):
                raise ValueError("each frame must contain SyntheticWindowEvent items")
            normalized.append(events)
        if not normalized:
            raise ValueError("at least one frame is required")
        self._frames = tuple(normalized)
        self._cursor = 0
        self.list_calls = 0
        self.capture_calls = 0
        self.captured_window_ids: list[str] = []

    def adapter_name(self) -> str:
        return "scripted-synthetic"

    def is_live(self) -> bool:
        return False

    def availability(self) -> AdapterStatus:
        return AdapterStatus(STATUS_OK, "OK")

    @property
    def frame_count(self) -> int:
        return len(self._frames)

    @property
    def cursor(self) -> int:
        return self._cursor

    def at_end(self) -> bool:
        return self._cursor >= len(self._frames) - 1

    def reset(self) -> None:
        self._cursor = 0

    def set_frame(self, index: int) -> None:
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("frame index must be an int")
        if index < 0 or index >= len(self._frames):
            raise IndexError("frame index out of range")
        self._cursor = index

    def advance(self) -> int:
        if self._cursor + 1 < len(self._frames):
            self._cursor += 1
        return self._cursor

    def list_windows(self) -> AdapterCapture:
        self.list_calls += 1
        frame = self._frames[self._cursor]
        return AdapterCapture(STATUS_OK, "OK", windows=tuple(event.to_descriptor() for event in frame))

    def capture_window(self, window_id: str) -> AdapterCapture:
        self.capture_calls += 1
        if not isinstance(window_id, str) or not window_id.strip():
            return AdapterCapture(STATUS_INVALID_INPUT, "INVALID_INPUT")
        self.captured_window_ids.append(window_id)
        frame = self._frames[self._cursor]
        for event in frame:
            if event.window_id == window_id:
                if event.exists is not True:
                    return AdapterCapture(STATUS_WINDOW_NOT_FOUND, "WINDOW_CLOSED")
                return AdapterCapture(STATUS_OK, "OK", snapshot=event.to_snapshot())
        return AdapterCapture(STATUS_WINDOW_NOT_FOUND, "WINDOW_NOT_FOUND")


__all__ = [
    "ScriptedDesktopAdapter",
    "SyntheticWindowEvent",
]
