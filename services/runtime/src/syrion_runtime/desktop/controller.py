"""What the tray icon and the hotkey do, kept apart from Win32 so it is tested on every platform.

The tray engages the stop straight in the database, like ``syrion stop``, so it works when the
runtime's web server is hung or not running. It can only stop: resuming needs a passkey in the
dashboard (SECURITY §9, ADR-0015).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from syrion_runtime.gateway.stop import EmergencyStops, StopState

log = logging.getLogger(__name__)

HOTKEY_LABEL = "Ctrl+Alt+Shift+S"

_SOURCES = {
    "cli": "the command line",
    "dashboard": "the dashboard",
    "tray": "the tray icon",
    "hotkey": "the hotkey",
}


@dataclass(frozen=True, slots=True)
class Notice:
    """A notification for the owner. ``error`` shows it with the error icon."""

    title: str
    text: str
    error: bool = False


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


class TrayController:
    def __init__(self, stops: EmergencyStops, *, dashboard_url: str) -> None:
        self._stops = stops
        self.dashboard_url = dashboard_url
        self._state: StopState | None = None
        self._readable = True

    @property
    def stopped(self) -> bool:
        return self._state is not None

    @property
    def readable(self) -> bool:
        """False while the database can't be read; the last known state is kept."""
        return self._readable

    def _read(self) -> bool:
        try:
            self._state = self._stops.status()
        except Exception:
            if self._readable:
                log.exception("tray: could not read the emergency stop state")
            self._readable = False
            return False
        self._readable = True
        return True

    def start(self) -> None:
        """Reads the state once without a notice, so starting the tray announces nothing."""
        self._read()

    def refresh(self) -> Notice | None:
        """Re-reads the state; returns a notice when a stop began or ended elsewhere."""
        was = self._state
        if not self._read():
            return None
        now = self._state
        if was is None and now is not None:
            where = _SOURCES.get(now.source, now.source)
            return Notice("Syrion stopped", f"Emergency stop from {where}.")
        if was is not None and now is None:
            return Notice("Syrion resumed", "The emergency stop was lifted with a passkey.")
        if was is not None and now is not None and was.stop_id != now.stop_id:
            # resumed and stopped again between two checks
            where = _SOURCES.get(now.source, now.source)
            return Notice("Syrion stopped", f"Emergency stop from {where}.")
        return None

    def engage(self, source: Literal["tray", "hotkey"]) -> Notice:
        try:
            result = self._stops.engage(source)
        except Exception:
            log.exception("tray: the emergency stop could not be engaged (source=%s)", source)
            return Notice(
                "STOP FAILED",
                "Syrion could not record the stop. Run `syrion stop` in a terminal now.",
                error=True,
            )
        self._read()
        if result.already_stopped:
            return Notice("Syrion is already stopped", "Resume in the dashboard with your passkey.")
        text = f"Cancelled {_plural(result.cancelled, 'request')}."
        if result.in_flight:
            text += f" {_plural(len(result.in_flight), 'operation')} already running."
        return Notice("Syrion stopped", f"{text} Resume in the dashboard with your passkey.")

    def status_line(self) -> str:
        if not self._readable:
            return "Can't read Syrion's database"
        if self._state is None:
            return "Running"
        since = datetime.fromtimestamp(self._state.engaged_at).strftime("%H:%M")
        return f"STOPPED since {since}"

    def tooltip(self) -> str:
        """The hover text, at most 127 characters (the Win32 limit)."""
        return f"Syrion: {self.status_line()}"[:127]
