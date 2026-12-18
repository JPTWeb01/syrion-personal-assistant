"""Start Syrion at sign-in, and a "Syrion" entry in the Start menu (ADR-0060).

Three shortcuts in the owner's own Windows profile, so no administrator rights are needed and the
owner can see and remove them like any other:

* ``Startup\\Syrion.lnk`` starts the runtime with no console window (``syrion-background``);
* ``Startup\\Syrion tray.lnk`` starts the tray icon and the emergency-stop hotkey (``syrion-tray``);
* ``Programs\\Syrion.lnk`` opens Chat in its own window, in Chrome or Edge, or ``Syrion.url`` opens
  the dashboard in the default browser when neither is installed.

Turning it off removes only these files, by name. Both programs run as the signed-in owner, as
``uv run syrion-runtime`` does; the separate runtime account (ADR-0017, F-01) stays a Task
Scheduler task the owner sets up with ``Set-SyrionAccess.ps1``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RUNTIME = "Syrion.lnk"
TRAY = "Syrion tray.lnk"
MENU = "Syrion.lnk"
MENU_URL = "Syrion.url"
APP_WINDOW_BROWSERS = ("chrome", "edge")


def supported() -> bool:
    return sys.platform == "win32"


class StartupError(RuntimeError):
    """A shortcut could not be written."""


@dataclass(frozen=True, slots=True)
class Places:
    """Where the shortcuts go, and where the programs they start are."""

    startup: Path
    programs: Path
    scripts: Path

    @classmethod
    def for_this_user(cls) -> Places:
        """The signed-in owner's Startup and Start menu folders, and this environment's Scripts."""
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise StartupError("APPDATA is not set, so the Start menu folder is unknown")
        programs = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        return cls(startup=programs / "Startup", programs=programs, scripts=scripts_dir())


def scripts_dir() -> Path:
    """The folder with ``syrion.exe``, ``syrion-background.exe`` and ``syrion-tray.exe``."""
    return Path(sys.executable).resolve().parent


@dataclass(frozen=True, slots=True)
class Shortcut:
    target: Path
    arguments: str
    description: str
    working_dir: Path


WriteShortcut = Callable[[Path, Shortcut], None]


def program(places: Places, name: str) -> Path:
    return places.scripts / f"{name}.exe"


def chat_url(port: int) -> str:
    return f"http://localhost:{port}/chat/"


def plan(
    places: Places, *, port: int, browsers: dict[str, str], preferred: str
) -> dict[Path, Shortcut]:
    """The ``.lnk`` shortcuts ``turn_on`` writes; Chat's falls back to a ``.url`` file."""
    home = places.scripts
    shortcuts = {
        places.startup / RUNTIME: Shortcut(
            program(places, "syrion-background"),
            "",
            "Starts Syrion's runtime at sign-in, with no window",
            home,
        ),
        places.startup / TRAY: Shortcut(
            program(places, "syrion-tray"),
            "",
            "Syrion's tray icon and emergency-stop hotkey",
            home,
        ),
    }
    for name in (preferred, *APP_WINDOW_BROWSERS):
        browser = browsers.get(name)
        if name in APP_WINDOW_BROWSERS and browser is not None:
            shortcuts[places.programs / MENU] = Shortcut(
                Path(browser),
                f"--app={chat_url(port)}",
                "Opens Syrion's Chat in its own window",
                Path(browser).parent,
            )
            break
    return shortcuts


def missing_programs(places: Places) -> list[Path]:
    """The programs the shortcuts start that this environment lacks (``uv sync`` makes them)."""
    wanted = (program(places, "syrion-background"), program(places, "syrion-tray"))
    return [path for path in wanted if not path.is_file()]


def turn_on(
    places: Places,
    *,
    port: int,
    browsers: dict[str, str],
    preferred: str,
    write: WriteShortcut,
) -> list[Path]:
    """Write the shortcuts, replacing earlier ones of the same names. Returns what was written."""
    places.startup.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    shortcuts = plan(places, port=port, browsers=browsers, preferred=preferred)
    for path, shortcut in shortcuts.items():
        write(path, shortcut)
        written.append(path)
    url_file = places.programs / MENU_URL
    if places.programs / MENU in shortcuts:
        url_file.unlink(missing_ok=True)
    else:
        (places.programs / MENU).unlink(missing_ok=True)
        url_file.write_bytes(f"[InternetShortcut]\r\nURL=http://localhost:{port}/\r\n".encode())
        written.append(url_file)
    return written


def entries(places: Places) -> list[Path]:
    """Every file ``turn_on`` can write, whether or not it is there."""
    return [
        places.startup / RUNTIME,
        places.startup / TRAY,
        places.programs / MENU,
        places.programs / MENU_URL,
    ]


def present(places: Places) -> list[Path]:
    return [path for path in entries(places) if path.is_file()]


def turn_off(places: Places) -> list[Path]:
    """Remove the shortcuts, by name only. Returns what was removed."""
    removed = present(places)
    for path in removed:
        path.unlink(missing_ok=True)
    return removed


def starts_at_sign_in(places: Places) -> bool:
    return (places.startup / RUNTIME).is_file()


_POWERSHELL_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:SYRION_LNK_PATH); "
    "$s.TargetPath = $env:SYRION_LNK_TARGET; "
    "$s.Arguments = $env:SYRION_LNK_ARGS; "
    "$s.WorkingDirectory = $env:SYRION_LNK_DIR; "
    "$s.Description = $env:SYRION_LNK_DESC; "
    "$s.Save()"
)


def write_lnk(path: Path, shortcut: Shortcut) -> None:
    """Write a Windows shortcut with the Windows Script Host, through PowerShell.

    The values travel in environment variables, never in the script text, so no path or argument
    is ever parsed as PowerShell.
    """
    if sys.platform != "win32":
        raise StartupError("shortcuts are Windows only")
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    powershell = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = {
        **os.environ,
        "SYRION_LNK_PATH": str(path),
        "SYRION_LNK_TARGET": str(shortcut.target),
        "SYRION_LNK_ARGS": shortcut.arguments,
        "SYRION_LNK_DIR": str(shortcut.working_dir),
        "SYRION_LNK_DESC": shortcut.description,
    }
    try:
        subprocess.run(  # noqa: S603 - Windows' own PowerShell and a fixed script
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _POWERSHELL_SCRIPT],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip().splitlines()
        raise StartupError(detail[0] if detail else "PowerShell failed") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise StartupError(f"PowerShell did not run ({type(error).__name__})") from error
