"""The PC's rules for paired devices beyond the gateway's checks (ADR-0027). Deny by default."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit import append_event
from syrion_runtime.relay_client import config
from syrion_runtime.relay_client.integrity import IntegrityMonitor


class RelayPolicy:
    def __init__(self, engine: Engine, clock: Callable[[], datetime]) -> None:
        self._engine = engine
        self._clock = clock
        self._monitor: IntegrityMonitor | None = None

    def attach(self, monitor: IntegrityMonitor) -> None:
        """The site counts as unverified until a monitor is attached and its check passes."""
        self._monitor = monitor

    def site_verified(self) -> bool:
        return self._monitor is not None and self._monitor.verified()

    def remote_r2(self) -> bool:
        return config.remote_r2(self._engine)

    def refused(self, device: str, code: str, approval_ids: list[str]) -> None:
        data: dict[str, Any] = {"code": code}
        if approval_ids:
            data["approval_ids"] = approval_ids[:50]
        self._append(f"relay:{device}", "relay.refused", data)

    def record(self, event: str, data: dict[str, Any]) -> None:
        """For the integrity monitor's state changes."""
        self._append("runtime", event, data)

    def _append(self, actor: str, event: str, data: dict[str, Any]) -> None:
        with self._engine.begin() as connection:
            append_event(
                connection,
                ts=int(self._clock().timestamp()),
                type=event,
                actor=actor,
                data=data,
            )
