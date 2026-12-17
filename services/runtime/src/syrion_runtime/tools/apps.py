"""Open an app the owner listed, straight from Chat or Hands-free (ADR-0056).

The owner lists the apps at the PC with ``syrion apps add NAME PATH``; no dashboard page, chat or
agent can change the list. Listing an app is the approval: "open VS Code" then opens it at once,
with no card. To keep that standing permission narrow:

- Only the owner's own message opens an app, and only in a fixed form ("open X", "launch X",
  "Syrion, start X") matched here, before any model sees it. A model never decides to open
  anything, so text in a note, a search passage or an attachment can't.
- Only an app on the list, by its name; never a path, command, file or link from a message, and
  never with arguments. The program is started without a shell (``os.startfile``), and its path
  is checked again just before.
- Only at the PC: a message from a paired phone through the relay is refused.
- Never during an emergency stop. Every open and every refusal is audited.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, delete, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.storage.models import RuntimeMeta

KEY = "apps"
MAX_APPS = 50
EXTENSIONS = (".exe", ".lnk")
OWNER = "owner"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .+&'_-]{0,39}$")
# "open VS Code", "Syrion, launch Spotify please", "can you open up my Chrome app?"
_OPEN = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay)[\s,]+)?(?:syrion[\s,.!:]+)?"
    r"(?:(?:please|can you|could you|would you)\s+)?"
    r"(?P<verb>open|launch|start|run)\s+(?:up\s+)?(?:the\s+|my\s+)?"
    r"(?P<name>.+?)(?:\s+app(?:lication)?)?(?:\s+for me)?(?:[\s,]+please)?\s*[.!?]*\s*$",
    re.IGNORECASE,
)
MAX_SPOKEN_WORDS = 4


class AppRefused(ValueError):  # noqa: N818 - a refusal, like ProjectRefused
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True, slots=True)
class App:
    name: str
    path: str


@dataclass(frozen=True, slots=True)
class OpenRequest:
    """What an "open X" message asks for."""

    verb: str
    name: str


def key(name: str) -> str:
    """How names are compared: "VS Code", "vscode" and "V.S. Code" are the same app."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def parse_open(text: str) -> OpenRequest | None:
    """The app a message asks to open, or None when it isn't such a request."""
    if "\n" in text.strip() or len(text) > 120:
        return None
    match = _OPEN.fullmatch(text)
    if match is None:
        return None
    name = match.group("name").strip(" \"'")
    if not name or len(name.split()) > MAX_SPOKEN_WORDS or not key(name):
        return None
    return OpenRequest(match.group("verb").lower(), name)


def _launch(path: str) -> None:
    if sys.platform != "win32":
        raise AppRefused("unsupported", "opening apps works on Windows only")
    os.startfile(path)  # noqa: S606 - a listed program, no shell, no arguments


def _now() -> datetime:
    return datetime.now(UTC)


def _check_path(path: str) -> str:
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        raise AppRefused("not_absolute", "give the full path to the program or its shortcut")
    if raw.suffix.lower() not in EXTENSIONS:
        raise AppRefused("not_a_program", "give a program (.exe) or a shortcut (.lnk)")
    real = os.path.realpath(raw)
    if not os.path.isfile(real):
        raise AppRefused("not_found", f"{raw} does not exist")
    return real


class AppsStore:
    """The apps the owner may open by name, in ``runtime_meta``. Changed only at the PC."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = _now,
        launch: Callable[[str], None] = _launch,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._launch = launch

    def apps(self) -> list[App]:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(RuntimeMeta.value).where(RuntimeMeta.key == KEY)
            ).scalar_one_or_none()
        if not value:
            return []
        raw = json.loads(value)
        return [App(a["name"], a["path"]) for a in raw if isinstance(a, dict)]

    def find(self, name: str) -> App | None:
        wanted = key(name)
        return next((a for a in self.apps() if key(a.name) == wanted), None)

    def _save(self, apps: list[App], event: str, name: str) -> None:
        value = json.dumps([{"name": a.name, "path": a.path} for a in apps])
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            exists = connection.execute(
                select(RuntimeMeta.key).where(RuntimeMeta.key == KEY)
            ).scalar_one_or_none()
            if not apps:
                connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == KEY))
            elif exists is None:
                connection.execute(insert(RuntimeMeta).values(key=KEY, value=value))
            else:
                connection.execute(
                    update(RuntimeMeta).where(RuntimeMeta.key == KEY).values(value=value)
                )
            append_event(connection, ts=now, type=event, actor=OWNER, data={"app": name})

    def add(self, name: str, path: str) -> App:
        """At the PC only. A name already listed is replaced."""
        name = " ".join(name.split())
        if not _NAME.fullmatch(name):
            raise AppRefused(
                "bad_name",
                "use 1 to 40 letters, digits, spaces or . + & ' _ -, for example VS Code",
            )
        app = App(name, _check_path(path))
        apps = [a for a in self.apps() if key(a.name) != key(name)]
        if len(apps) >= MAX_APPS:
            raise AppRefused("too_many", f"at most {MAX_APPS} apps; remove one first")
        self._save([*apps, app], "apps.added", name)
        return app

    def remove(self, name: str) -> App | None:
        found = self.find(name)
        if found is None:
            return None
        self._save([a for a in self.apps() if a != found], "apps.removed", found.name)
        return found

    def open(self, name: str, *, remote: bool, stopped: bool) -> App:
        """Open a listed app now; raises AppRefused, audited, when it may not."""
        app = self.find(name)
        try:
            if remote:
                raise AppRefused("remote", "apps open only from the dashboard on the PC")
            if stopped:
                raise AppRefused("stopped", "the emergency stop is on")
            if app is None:
                raise AppRefused("not_listed", "that app is not on your list")
            path = _check_path(app.path)
            self._launch(path)
        except AppRefused as error:
            self._audit("apps.refused", app.name if app else None, error.code)
            raise
        except OSError as error:
            self._audit("apps.refused", app.name if app else None, "failed")
            raise AppRefused("failed", type(error).__name__) from None
        self._audit("apps.opened", app.name, None)
        return app

    def _audit(self, event: str, name: str | None, code: str | None) -> None:
        data: dict[str, str] = {}
        if name is not None:
            data["app"] = name
        if code is not None:
            data["code"] = code
        with self._engine.begin() as connection:
            append_event(
                connection, ts=int(self._clock().timestamp()), type=event, actor=OWNER, data=data
            )


def reply(store: AppsStore, request: OpenRequest, *, remote: bool, stopped: bool) -> str | None:
    """What Syrion says to an "open X" message, having opened it or not; None when the message
    should go to the model instead ("start a plan" or "run the tests" name no listed app)."""
    listed = store.find(request.name)
    if listed is None and request.verb in ("start", "run"):
        return None
    try:
        app = store.open(request.name, remote=remote, stopped=stopped)
    except AppRefused as error:
        if error.code == "not_listed":
            return (
                f"{request.name} isn't on your apps list, so I can't open it. Add it at the PC "
                f'with: syrion apps add "{request.name}" PATH'
            )
        if error.code == "remote":
            return "I can open apps only from the dashboard on your PC, not from your phone."
        if error.code == "stopped":
            return "The emergency stop is on, so I won't open anything until you resume."
        if error.code == "not_found":
            name = listed.name if listed else request.name
            return (
                f"I couldn't find {name} where it used to be. Add it again at the PC with: "
                f'syrion apps add "{name}" PATH'
            )
        return f"I couldn't open {request.name} ({error.code})."
    return f"Opening {app.name}."


def start_menu_folders() -> list[Path]:
    """Where Windows keeps Start menu shortcuts: everyone's, then the owner's."""
    folders = []
    for variable in ("ProgramData", "APPDATA"):
        base = os.environ.get(variable)
        if base:
            folders.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [f for f in folders if f.is_dir()]


def find_shortcuts(text: str, folders: list[Path] | None = None, limit: int = 20) -> list[Path]:
    """Start menu shortcuts whose name contains ``text``, to copy into ``syrion apps add``."""
    wanted = key(text)
    found: list[Path] = []
    for folder in start_menu_folders() if folders is None else folders:
        for shortcut in sorted(folder.rglob("*.lnk")):
            if wanted and wanted in key(shortcut.stem):
                found.append(shortcut)
                if len(found) >= limit:
                    return found
    return found
