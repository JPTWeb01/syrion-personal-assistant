"""The runtime with no window, and closing it with ``syrion runtime quit`` (ADR-0060)."""

from __future__ import annotations

import socket
import threading
from pathlib import Path

import pytest

from syrion_runtime import __main__ as entry
from syrion_runtime.desktop import background
from syrion_runtime.settings import Settings
from syrion_runtime.storage.backup import runtime_running


def test_a_quit_request_is_seen_once(tmp_path: Path) -> None:
    background.request_quit(tmp_path)  # left from before this start: ignored
    quit_asked = threading.Event()
    stop = background.watch_for_quit(tmp_path, quit_asked.set, every=0.02)
    try:
        assert not (tmp_path / background.QUIT_FILE).exists()
        assert not quit_asked.wait(0.1)
        background.request_quit(tmp_path)
        assert quit_asked.wait(2)
        assert not (tmp_path / background.QUIT_FILE).exists()
    finally:
        stop()


def test_stopping_the_watch(tmp_path: Path) -> None:
    calls: list[int] = []
    stop = background.watch_for_quit(tmp_path, lambda: calls.append(1), every=0.02)
    stop()
    background.request_quit(tmp_path)
    threading.Event().wait(0.1)
    assert calls == []


def test_wait_until() -> None:
    slept: list[float] = []
    answers = iter([False, False, True])
    assert background.wait_until(lambda: next(answers), 5, every=1, sleep=slept.append)
    assert slept == [1, 1]
    slept.clear()
    assert not background.wait_until(lambda: False, 2, every=1, sleep=slept.append)
    assert slept == [1, 1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def test_the_runtime_closes_when_asked(settings: Settings) -> None:
    settings = settings.model_copy(update={"port": _free_port()})
    thread = threading.Thread(target=entry.serve, args=(settings,), daemon=True)
    thread.start()
    assert background.wait_until(
        lambda: runtime_running(settings.host, settings.port), 60, every=0.1
    )
    background.request_quit(settings.data_dir)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert not runtime_running(settings.host, settings.port)


def test_background_does_not_start_a_second_runtime(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[Settings] = []
    monkeypatch.setattr(entry, "get_settings", lambda: settings)
    monkeypatch.setattr(entry, "runtime_running", lambda _host, _port: True)
    monkeypatch.setattr(entry, "serve", served.append)
    monkeypatch.setattr(entry, "configure_logging", lambda *_args: None)
    assert entry.background_main() == 0
    assert served == []


def test_background_logs_a_crash_and_fails(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(_settings: Settings) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(entry, "get_settings", lambda: settings)
    monkeypatch.setattr(entry, "runtime_running", lambda _host, _port: False)
    monkeypatch.setattr(entry, "serve", crash)
    monkeypatch.setattr(entry, "configure_logging", lambda *_args: None)
    assert entry.background_main() == 1
