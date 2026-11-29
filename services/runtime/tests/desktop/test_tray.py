"""The real Win32 tray: a hidden window, its message loop, the hotkey message and the timer."""

from __future__ import annotations

import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from syrion_runtime.desktop.controller import TrayController
from syrion_runtime.gateway import EmergencyStops

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows tray")

WM_HOTKEY = 0x0312


def _wait(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.02)


@contextmanager
def _running(controller: TrayController, mutex: str, **kwargs: object) -> Iterator[object]:
    from syrion_runtime.desktop.tray import TrayApp

    app = TrayApp(controller, mutex_name=mutex, poll_ms=50, show_icon=False, **kwargs)  # type: ignore[arg-type]
    errors: list[BaseException] = []

    def run() -> None:
        try:
            app.run()
        except BaseException as error:  # noqa: BLE001 - reported to the test thread
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait(lambda: app.ready.is_set() or bool(errors))
    if errors:
        raise errors[0]
    try:
        yield app
    finally:
        app.close()
        thread.join(5)
        assert not thread.is_alive(), "the message loop did not end"
        assert not errors


def _mutex() -> str:
    return f"Local\\SyrionTrayTest{uuid.uuid4().hex}"


def test_the_hotkey_message_engages_the_stop(
    controller: TrayController, stops: EmergencyStops
) -> None:
    import ctypes

    from syrion_runtime.desktop.tray import HOTKEY_ID

    with _running(controller, _mutex()) as app:
        hwnd = app.hwnd  # type: ignore[attr-defined]
        assert ctypes.windll.user32.PostMessageW(hwnd, WM_HOTKEY, HOTKEY_ID, 0)
        _wait(lambda: stops.status() is not None)
    state = stops.status()
    assert state is not None
    assert state.source == "hotkey"


def test_another_hotkey_id_is_ignored(controller: TrayController, stops: EmergencyStops) -> None:
    import ctypes

    with _running(controller, _mutex()) as app:
        ctypes.windll.user32.PostMessageW(app.hwnd, WM_HOTKEY, 99, 0)  # type: ignore[attr-defined]
        time.sleep(0.2)
    assert stops.status() is None


def test_the_timer_picks_up_a_stop_made_elsewhere(
    controller: TrayController, stops: EmergencyStops
) -> None:
    with _running(controller, _mutex()):
        stops.engage("cli")
        _wait(lambda: controller.stopped)


def test_only_one_tray_runs(controller: TrayController) -> None:
    from syrion_runtime.desktop.tray import TrayAlreadyRunningError, TrayApp

    mutex = _mutex()
    with _running(controller, mutex):
        second = TrayApp(controller, mutex_name=mutex, show_icon=False)
        with pytest.raises(TrayAlreadyRunningError):
            second.run()
    # once the first has quit, a new one may start
    with _running(controller, mutex):
        pass


def test_open_dashboard_uses_the_runtime_url(controller: TrayController) -> None:
    opened: list[str] = []
    with _running(controller, _mutex(), open_url=opened.append) as app:
        app._command(app.hwnd, 2)  # type: ignore[attr-defined]  # the menu's Open dashboard
    assert opened == ["http://localhost:8765/"]
