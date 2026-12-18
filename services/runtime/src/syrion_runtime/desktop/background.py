"""Run the runtime with no window, and close it cleanly (ADR-0060).

``syrion-background`` runs the same server as ``syrion-runtime``, logging to ``runtime.log`` in the
data folder because it has no console. ``syrion runtime quit`` asks it to close by writing
``runtime.quit`` in the data folder; the runtime looks for that file every second and shuts down
the way Ctrl+C does, so a running request or job ends normally. The data folder is limited to the
owner (and the runtime's account, ADR-0017), and anything that can write there could end the
process anyway, so the file needs no secret.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

QUIT_FILE = "runtime.quit"
LOG_FILE = "runtime.log"
CHECK_EVERY_S = 1.0


def request_quit(data_dir: Path) -> None:
    (data_dir / QUIT_FILE).write_text("quit\n", encoding="utf-8")


def watch_for_quit(
    data_dir: Path, on_quit: Callable[[], None], *, every: float = CHECK_EVERY_S
) -> Callable[[], None]:
    """Call ``on_quit`` once ``runtime.quit`` appears. Returns a function that stops watching.

    A file left from before this start is removed first, so an old request never closes a new run.
    """
    flag = data_dir / QUIT_FILE
    flag.unlink(missing_ok=True)
    done = threading.Event()

    def watch() -> None:
        while not done.wait(every):
            try:
                if not flag.is_file():
                    continue
                flag.unlink(missing_ok=True)
            except OSError as error:  # a locked or unreadable folder: keep running
                log.warning("Could not check for a quit request: %s", type(error).__name__)
                continue
            log.info("Closing: syrion runtime quit asked the runtime to close")
            on_quit()
            return

    thread = threading.Thread(target=watch, name="syrion-quit-watch", daemon=True)
    thread.start()

    def stop() -> None:
        done.set()
        thread.join(timeout=every * 2)

    return stop


def wait_until(
    condition: Callable[[], bool],
    timeout: float,
    *,
    every: float = 0.5,
    sleep: Callable[[float], None] | None = None,
) -> bool:
    pause = sleep or time.sleep
    waited = 0.0
    while not condition():
        if waited >= timeout:
            return False
        pause(every)
        waited += every
    return True


def launch(program: Path) -> None:
    """Start ``syrion-background`` on its own, so it keeps running after this command ends."""
    flags = 0
    if sys.platform == "win32":
        flags = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
        )
    subprocess.Popen(  # noqa: S603 - this environment's own syrion-background program
        [str(program)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        cwd=str(program.parent),
    )


def quiet_streams() -> None:
    """A program started with no console has no stdout or stderr: send writes to nowhere."""
    import os

    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
