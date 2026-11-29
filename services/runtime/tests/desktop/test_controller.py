"""What the tray and hotkey do, on every platform: stop, never resume, and tell the owner."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine

from syrion_runtime.audit import iter_events
from syrion_runtime.desktop.controller import TrayController
from syrion_runtime.gateway import EmergencyStops, PermissionGateway, resume_challenge
from tests.gateway.support import make_proposal, propose_and_approve


def _resume(stops: EmergencyStops) -> None:
    stop_id, challenge = stops.resume_challenge()
    assert challenge == resume_challenge(stop_id)
    stops.resume(stop_id, {"signed": challenge})


@pytest.mark.parametrize("source", ["tray", "hotkey"])
def test_engage_records_the_stop_with_its_source(
    controller: TrayController,
    stops: EmergencyStops,
    gateway: PermissionGateway,
    engine: Engine,
    source: str,
) -> None:
    gateway.propose(make_proposal())
    assert controller.status_line() == "Running"
    assert not controller.stopped

    notice = controller.engage(source)  # type: ignore[arg-type]
    assert notice.title == "Syrion stopped"
    assert "Cancelled 1 request." in notice.text
    assert "passkey" in notice.text
    assert not notice.error

    state = stops.status()
    assert state is not None
    assert state.source == source
    assert controller.stopped
    assert controller.status_line().startswith("STOPPED since ")
    assert controller.tooltip().startswith("Syrion: STOPPED")
    with engine.connect() as connection:
        engaged = [e for e in iter_events(connection) if e.type == "stop.engaged"]
    assert engaged[0].data["source"] == source


def test_engage_again_changes_nothing(controller: TrayController) -> None:
    controller.engage("tray")
    notice = controller.engage("hotkey")
    assert notice.title == "Syrion is already stopped"


def test_running_operations_are_counted(
    controller: TrayController, gateway: PermissionGateway
) -> None:
    running = propose_and_approve(gateway, target="C:\\Vault\\a.md")
    gateway.consume(running.approval_id, running.operation_hash, "research")
    notice = controller.engage("hotkey")
    assert "Cancelled 0 requests. 1 operation already running." in notice.text


def test_starting_announces_nothing(stops: EmergencyStops) -> None:
    stops.engage("cli")
    controller = TrayController(stops, dashboard_url="http://localhost:8765/")
    controller.start()
    assert controller.stopped
    assert controller.refresh() is None


def test_refresh_reports_stops_and_resumes_made_elsewhere(
    controller: TrayController, stops: EmergencyStops
) -> None:
    assert controller.refresh() is None
    stops.engage("cli")
    notice = controller.refresh()
    assert notice is not None
    assert notice.text == "Emergency stop from the command line."
    assert controller.refresh() is None  # announced once

    _resume(stops)
    notice = controller.refresh()
    assert notice is not None
    assert notice.title == "Syrion resumed"
    assert not controller.stopped


def test_refresh_sees_a_resume_and_a_new_stop_between_checks(
    controller: TrayController, stops: EmergencyStops
) -> None:
    stops.engage("cli")
    controller.refresh()
    _resume(stops)
    stops.engage("dashboard")
    notice = controller.refresh()
    assert notice is not None
    assert notice.text == "Emergency stop from the dashboard."


class _BrokenStops(EmergencyStops):
    def engage(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
        raise RuntimeError("database is locked")

    def status(self) -> object:  # type: ignore[override]
        raise RuntimeError("database is locked")


def test_a_failed_stop_says_so_loudly(engine: Engine, caplog: pytest.LogCaptureFixture) -> None:
    controller = TrayController(_BrokenStops(engine), dashboard_url="http://localhost:8765/")
    notice = controller.engage("hotkey")
    assert notice.error
    assert notice.title == "STOP FAILED"
    assert "syrion stop" in notice.text
    assert "could not be engaged" in caplog.text


def test_an_unreadable_database_keeps_the_last_state(
    controller: TrayController, stops: EmergencyStops, engine: Engine
) -> None:
    stops.engage("cli")
    controller.refresh()
    controller._stops = _BrokenStops(engine)  # type: ignore[misc]  # the file became unreadable
    assert controller.refresh() is None
    assert not controller.readable
    assert controller.stopped  # still shown as stopped
    assert controller.status_line() == "Can't read Syrion's database"


def test_the_tooltip_fits_windows(controller: TrayController) -> None:
    assert len(controller.tooltip()) <= 127
