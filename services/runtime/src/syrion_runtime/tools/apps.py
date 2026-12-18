"""Open an app, website, file or folder the owner listed, from Chat or Hands-free (ADR-0056,
ADR-0057).

The owner lists apps (a program or its Start menu shortcut), websites, documents and folders in
Macro settings,
confirming each with a passkey on the PC, or with ``syrion apps`` at the PC. No chat, agent,
model or paired phone can change the list. Listing is the approval: "open VS Code" or "open
YouTube" then opens it at once, with no card. To keep that standing permission narrow:

- Only the owner's own message opens anything, and only in a fixed form ("open X", "launch X",
  "Syrion, start X") matched here, before any model sees it. A model never decides to open
  anything, so text in a note, a search passage or an attachment can't.
- Only an entry on the list, by its name; never a path, command, file or link from a message.
  A program is started without a shell (``os.startfile``) and without arguments; a website is
  opened in the default browser, or the browser chosen in Settings with the address as its only
  argument. A document opens in its usual program and a folder in File Explorer, again with
  ``os.startfile``; only document types are accepted (``DOCUMENTS``), never one Windows would
  run as code, and never a network path. Paths are checked again just before, and a shortcut
  that changed since it was added (another program could have pointed it elsewhere) is refused.
- Only at the PC: a message from a paired phone through the relay is refused.
- Never during an emergency stop. Every open and every refusal is audited.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

from sqlalchemy import Connection, Engine, delete, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.storage.models import RuntimeMeta

KEY = "apps"
BROWSER_KEY = "apps.browser"
MAX_APPS = 50
MAX_URL = 2048
EXTENSIONS = (".exe", ".lnk")
OWNER = "owner"
ADD_TYPE = "syrion.apps.add"
ADD_LASTS = 300  # seconds a passkey prompt for an add works
# Files that open as documents in their usual program. Anything Windows can run as code (.bat,
# .cmd, .ps1, .vbs, .js, .hta, .msi, .scr, .reg, .url, ...), macro-enabled Office files (.docm,
# .xlsm, .pptm) and files that can carry script in a browser (.html, .svg) are left out on purpose.
DOCUMENTS = frozenset(
    {
        ".pdf", ".txt", ".md", ".rtf", ".csv", ".log",
        ".doc", ".docx", ".odt", ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".odp",
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".heic", ".tif", ".tiff",
        ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma",
        ".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v",
    }
)  # fmt: skip
Kind = Literal["app", "site", "file", "folder"]
KINDS: tuple[str, ...] = ("app", "site", "file", "folder")
BrowserId = Literal["default", "chrome", "edge", "firefox"]
BROWSERS: dict[str, tuple[str, str]] = {
    # id: (label, the program's name under Windows' App Paths)
    "chrome": ("Google Chrome", "chrome.exe"),
    "edge": ("Microsoft Edge", "msedge.exe"),
    "firefox": ("Firefox", "firefox.exe"),
}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .+&'_-]{0,39}$")
# "open VS Code", "Syrion, launch Spotify please", "can you open up my Chrome app?"
_OPEN = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay)[\s,]+)?(?:syrion[\s,.!:]+)?"
    r"(?:(?:please|can you|could you|would you)\s+)?"
    r"(?P<verb>open|launch|start|run)\s+(?:up\s+)?(?P<article>(?:the|my)\s+)?"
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
    """One entry: a program or shortcut (``app``), a website (``site``), a document (``file``)
    or a folder (``folder``)."""

    name: str
    target: str  # the resolved path, or the http(s) address
    kind: Kind = "app"
    sha256: str | None = None  # a shortcut's fingerprint when it was added

    @property
    def path(self) -> str:
        return self.target


@dataclass(frozen=True, slots=True)
class OpenRequest:
    """What an "open X" message asks for."""

    verb: str
    name: str
    # The name with the "my" or "the" before it, tried first: "open my git projects" can mean
    # an entry called "My git projects" as well as "git projects".
    full: str | None = None

    def names(self) -> tuple[str, ...]:
        return (self.full, self.name) if self.full else (self.name,)


@dataclass(frozen=True, slots=True)
class Shortcut:
    name: str
    path: str


class AssertionVerifier(Protocol):
    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str: ...


Launch = Callable[[str | None, str], None]


def key(name: str) -> str:
    """How names are compared: "VS Code", "vscode" and "V.S. Code" are the same app."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def parse_open(text: str) -> OpenRequest | None:
    """The entry a message asks to open, or None when it isn't such a request."""
    if "\n" in text.strip() or len(text) > 120:
        return None
    match = _OPEN.fullmatch(text)
    if match is None:
        return None
    name = match.group("name").strip(" \"'")
    if not name or len(name.split()) > MAX_SPOKEN_WORDS or not key(name):
        return None
    article = match.group("article")
    full = f"{article.strip()} {name}" if article else None
    return OpenRequest(match.group("verb").lower(), name, full)


def _launch(program: str | None, target: str) -> None:
    """Open ``target`` (a listed path or address) in Windows' default way, or with ``program``."""
    if sys.platform != "win32":
        raise AppRefused("unsupported", "opening apps works on Windows only")
    if program is None:
        os.startfile(target)  # noqa: S606 - a listed program or address, no shell, no arguments
        return
    subprocess.Popen(  # noqa: S603 - a found browser and one checked https address, no shell
        [program, target],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def installed_browsers() -> dict[str, str]:
    """The browsers Windows' App Paths name, by id, with their program's path."""
    if sys.platform != "win32":
        return {}
    import winreg

    found: dict[str, str] = {}
    for browser, (_, exe) in BROWSERS.items():
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
                ) as handle:
                    value, _kind = winreg.QueryValueEx(handle, "")
            except OSError:
                continue
            path = str(value).strip('"')
            if os.path.isabs(path) and os.path.isfile(path):
                found[browser] = path
                break
    return found


def _now() -> datetime:
    return datetime.now(UTC)


def _fingerprint(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_name(name: str) -> str:
    name = " ".join(name.split())
    if not _NAME.fullmatch(name):
        raise AppRefused(
            "bad_name", "use 1 to 40 letters, digits, spaces or . + & ' _ -, for example VS Code"
        )
    return name


def check_path(path: str) -> str:
    raw = Path(path.strip().strip('"')).expanduser()
    if not raw.is_absolute():
        raise AppRefused("not_absolute", "give the full path to the program or its shortcut")
    if raw.suffix.lower() not in EXTENSIONS:
        raise AppRefused("not_a_program", "give a program (.exe) or a shortcut (.lnk)")
    real = os.path.realpath(raw)
    if not os.path.isfile(real):
        raise AppRefused("not_found", f"{raw} does not exist")
    return real


def _local(path: str) -> Path:
    """An absolute path on this PC's own drives: not a network share or a device path."""
    text = path.strip().strip('"')
    if text.startswith(("\\\\", "//")):
        raise AppRefused("network_path", "only files and folders on this PC can be added")
    raw = Path(text).expanduser()
    if not raw.is_absolute():
        raise AppRefused("not_absolute", "give the full path, starting with a drive like C:\\")
    if ":" in raw.as_posix()[2:]:  # an alternate data stream, like file.txt:hidden
        raise AppRefused("not_found", f"{raw} does not exist")
    return raw


def check_document(path: str) -> tuple[Kind, str]:
    """A document or a folder on this PC: its kind and resolved path."""
    raw = _local(path)
    real = os.path.realpath(raw)
    if real.startswith("\\\\") and not re.match(r"\\\\\?\\[A-Za-z]:\\", real):
        raise AppRefused("network_path", "only files and folders on this PC can be added")
    if os.path.isdir(real):
        return "folder", real
    # Both the name given and the file it leads to must be a document type.
    if raw.suffix.lower() not in DOCUMENTS or Path(real).suffix.lower() not in DOCUMENTS:
        raise AppRefused("not_a_document", "only documents, pictures, music and videos open")
    if not os.path.isfile(real):
        raise AppRefused("not_found", f"{raw} does not exist")
    return "file", real


def check_url(text: str) -> str:
    """An http(s) address with a host, no user name or password, no spaces: as it is stored."""
    text = text.strip()
    if "://" not in text:
        text = "https://" + text
    if len(text) > MAX_URL or any(c.isspace() or ord(c) < 32 or c == "\\" for c in text):
        raise AppRefused("bad_url", "give a web address such as youtube.com")
    parts = urlsplit(text)
    if parts.scheme.lower() not in ("http", "https"):
        raise AppRefused("not_web", "only http and https addresses open")
    if not parts.hostname or "@" in parts.netloc:
        raise AppRefused("bad_url", "give a web address such as youtube.com")
    try:
        _ = parts.port
    except ValueError:
        raise AppRefused("bad_url", "that port isn't a number") from None
    return parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower()).geturl()


def check_target(kind: Kind, target: str) -> tuple[Kind, str]:
    """The kind as stored (a "file" that is a folder becomes "folder") and the checked target."""
    if kind == "site":
        return "site", check_url(target)
    if kind == "app":
        return "app", check_path(target)
    found, real = check_document(target)
    if kind == "folder" and found != "folder":
        raise AppRefused("not_found", f"{target} is not a folder")
    return found, real


def add_challenge(name: str, kind: str, target: str, nonce: str) -> str:
    """The hash a passkey signs to add exactly this entry, once."""
    return sha256_hex(
        canonical_bytes(
            {
                "type": ADD_TYPE,
                "version": 1,
                "name": name,
                "kind": kind,
                "target": target,
                "nonce": nonce,
            }
        )
    )


def _entry(raw: object) -> App | None:
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    target = raw.get("target", raw.get("path"))
    kind = raw.get("kind", "app")
    sha = raw.get("sha256")
    if not isinstance(name, str) or not isinstance(target, str) or kind not in KINDS:
        return None
    return App(name, target, kind, sha if isinstance(sha, str) else None)


class AppsStore:
    """The apps and websites the owner may open by name, in ``runtime_meta``."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = _now,
        launch: Launch = _launch,
        browsers: Callable[[], dict[str, str]] = installed_browsers,
        stopped: Callable[[], bool] = lambda: False,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._launch = launch
        self._browsers = browsers
        self._stopped = stopped
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}

    # -- reading ---------------------------------------------------------------------------

    def _read(self, connection: Connection, name: str) -> str | None:
        value: str | None = connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == name)
        ).scalar_one_or_none()
        return value

    def apps(self) -> list[App]:
        with self._engine.connect() as connection:
            return self._list(connection)

    def _list(self, connection: Connection) -> list[App]:
        value = self._read(connection, KEY)
        if not value:
            return []
        raw = json.loads(value)
        entries = (_entry(item) for item in raw) if isinstance(raw, list) else iter(())
        return [entry for entry in entries if entry is not None]

    def find(self, name: str) -> App | None:
        wanted = key(name)
        return next((a for a in self.apps() if key(a.name) == wanted), None)

    def browser(self) -> str:
        with self._engine.connect() as connection:
            value = self._read(connection, BROWSER_KEY)
        return value if value in BROWSERS else "default"

    def browsers(self) -> dict[str, str]:
        """Installed browsers by id, with their program's path."""
        return {k: v for k, v in self._browsers().items() if k in BROWSERS}

    def is_present(self, app: App) -> bool:
        if app.kind == "site":
            return True
        if app.kind == "folder":
            return os.path.isdir(app.target)
        return os.path.isfile(app.target)

    # -- writing ---------------------------------------------------------------------------

    def _put(self, connection: Connection, name: str, value: str | None) -> None:
        exists = self._read(connection, name) is not None
        if value is None:
            connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == name))
        elif not exists:
            connection.execute(insert(RuntimeMeta).values(key=name, value=value))
        else:
            connection.execute(
                update(RuntimeMeta).where(RuntimeMeta.key == name).values(value=value)
            )

    def _save(
        self, connection: Connection, apps: list[App], event: str, name: str, actor: str
    ) -> None:
        value = json.dumps(
            [{"name": a.name, "kind": a.kind, "target": a.target, "sha256": a.sha256} for a in apps]
        )
        self._put(connection, KEY, value if apps else None)
        self._event(connection, event, actor, {"app": name})

    def _event(self, connection: Connection, event: str, actor: str, data: dict[str, str]) -> None:
        append_event(
            connection, ts=int(self._clock().timestamp()), type=event, actor=actor, data=data
        )

    def _entry_for(self, name: str, kind: Kind, target: str) -> App:
        name = check_name(name)
        kind, target = check_target(kind, target)
        sha = _fingerprint(target) if kind == "app" and target.lower().endswith(".lnk") else None
        return App(name, target, kind, sha)

    def _store(self, connection: Connection, app: App, actor: str) -> None:
        others = [a for a in self._list(connection) if key(a.name) != key(app.name)]
        if len(others) >= MAX_APPS:
            raise AppRefused("too_many", f"at most {MAX_APPS} apps; remove one first")
        self._save(connection, [*others, app], "apps.added", app.name, actor)

    def add(self, name: str, target: str, kind: Kind = "app") -> App:
        """``syrion apps add`` at the PC. A name already listed is replaced."""
        app = self._entry_for(name, kind, target)
        with self._engine.begin() as connection:
            self._store(connection, app, OWNER)
        return app

    def add_options(self, name: str, kind: Kind, target: str) -> tuple[App, str]:
        """The entry as it will be stored and the challenge the owner's passkey signs."""
        if self._stopped():
            raise AppRefused("stopped", "clear the emergency stop first")
        app = self._entry_for(name, kind, target)
        if key(app.name) not in {key(a.name) for a in self.apps()} and len(self.apps()) >= (
            MAX_APPS
        ):
            raise AppRefused("too_many", f"at most {MAX_APPS} apps; remove one first")
        nonce = secrets.token_hex(16)
        with self._lock:
            now = self._monotonic()
            self._pending = {k: v for k, v in self._pending.items() if v[1] > now}
            self._pending[key(app.name)] = (nonce, now + ADD_LASTS)
        return app, add_challenge(app.name, app.kind, app.target, nonce)

    def add_confirmed(
        self, name: str, kind: Kind, target: str, credential: object, verifier: AssertionVerifier
    ) -> App:
        """Macro settings: add with a passkey assertion over the challenge from add_options."""
        if self._stopped():
            raise AppRefused("stopped", "clear the emergency stop first")
        app = self._entry_for(name, kind, target)
        with self._lock:
            pending = self._pending.pop(key(app.name), None)
        if pending is None or pending[1] <= self._monotonic():
            raise AppRefused("no_challenge", "ask for a new passkey prompt")
        with self._engine.begin() as connection:
            try:
                actor = verifier.verify_approval(
                    connection,
                    add_challenge(app.name, app.kind, app.target, pending[0]),
                    credential,
                )
            except ApprovalError as error:
                raise AppRefused("verification_failed", error.detail) from None
            self._store(connection, app, actor)
        return app

    def remove(self, name: str) -> App | None:
        """Taking one off needs no passkey: it only takes permission away."""
        wanted = key(name)
        with self._engine.begin() as connection:
            current = self._list(connection)
            found = next((a for a in current if key(a.name) == wanted), None)
            if found is None:
                return None
            self._save(
                connection, [a for a in current if a != found], "apps.removed", found.name, OWNER
            )
        return found

    def set_browser(self, browser: str) -> str:
        if browser != "default" and browser not in self.browsers():
            raise AppRefused("no_browser", f"{browser} isn't installed on this PC")
        with self._engine.begin() as connection:
            self._put(connection, BROWSER_KEY, None if browser == "default" else browser)
            self._event(connection, "apps.browser_set", OWNER, {"browser": browser})
        return browser

    # -- opening ---------------------------------------------------------------------------

    def _open_target(self, app: App) -> None:
        if app.kind == "site":
            target = check_url(app.target)
            browser = self.browser()
            program = None
            if browser != "default":
                program = self.browsers().get(browser)
                if program is None:
                    raise AppRefused("no_browser", f"{browser} isn't installed any more")
            self._launch(program, target)
            return
        if app.kind in ("file", "folder"):
            kind, path = check_document(app.target)
            if kind != app.kind:
                raise AppRefused("not_found", "it isn't there any more")
            self._launch(None, path)
            return
        path = check_path(app.target)
        if app.sha256 is not None and _fingerprint(path) != app.sha256:
            raise AppRefused("changed", "the shortcut changed since it was added")
        self._launch(None, path)

    def open(self, name: str, *, remote: bool, stopped: bool) -> App:
        """Open a listed entry now; raises AppRefused, audited, when it may not."""
        app = self.find(name)
        try:
            if remote:
                raise AppRefused("remote", "apps open only from the dashboard on the PC")
            if stopped:
                raise AppRefused("stopped", "the emergency stop is on")
            if app is None:
                raise AppRefused("not_listed", "that app is not on your list")
            self._open_target(app)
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
            self._event(connection, event, OWNER, data)


def reply(store: AppsStore, request: OpenRequest, *, remote: bool, stopped: bool) -> str | None:
    """What Syrion says to an "open X" message, having opened it or not; None when the message
    should go to the model instead ("start a plan" or "run the tests" name nothing listed)."""
    asked = next((n for n in request.names() if store.find(n) is not None), request.name)
    listed = store.find(asked)
    if listed is None and request.verb in ("start", "run"):
        return None
    name = listed.name if listed else request.name
    try:
        app = store.open(asked, remote=remote, stopped=stopped)
    except AppRefused as error:
        if error.code == "not_listed":
            return (
                f"{name} isn't on your apps list, so I can't open it. Add it in Macro "
                "settings on your PC."
            )
        if error.code == "remote":
            return "I can open apps only from the dashboard on your PC, not from your phone."
        if error.code == "stopped":
            return "The emergency stop is on, so I won't open anything until you resume."
        if error.code == "not_found":
            return f"I couldn't find {name} where it used to be. Add it again in Macro settings."
        if error.code == "changed":
            return (
                f"{name}'s shortcut changed since you added it, so I didn't open it. If you "
                "changed it, add it again in Macro settings."
            )
        if error.code == "no_browser":
            return (
                f"The browser chosen for websites isn't installed, so I didn't open {name}. "
                "Choose another in Macro settings."
            )
        return f"I couldn't open {name} ({error.code})."
    return f"Opening {app.name}."


def start_menu_folders() -> list[Path]:
    """Where Windows keeps Start menu shortcuts: everyone's, then the owner's."""
    folders = []
    for variable in ("ProgramData", "APPDATA"):
        base = os.environ.get(variable)
        if base:
            folders.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [f for f in folders if f.is_dir()]


def start_menu(folders: list[Path] | None = None, limit: int = 500) -> list[Shortcut]:
    """Every Start menu shortcut, by name, without uninstallers: what Macro settings offers."""
    seen: set[str] = set()
    found: list[Shortcut] = []
    for folder in start_menu_folders() if folders is None else folders:
        for shortcut in sorted(folder.rglob("*.lnk")):
            name = shortcut.stem
            if "uninstall" in name.lower() or key(name) in seen or not key(name):
                continue
            seen.add(key(name))
            found.append(Shortcut(name, str(shortcut)))
            if len(found) >= limit:
                return sorted(found, key=lambda s: s.name.lower())
    return sorted(found, key=lambda s: s.name.lower())


def find_shortcuts(text: str, folders: list[Path] | None = None, limit: int = 20) -> list[Path]:
    """Start menu shortcuts whose name contains ``text``, to copy into ``syrion apps add``."""
    wanted = key(text)
    if not wanted:
        return []
    found = [Path(s.path) for s in start_menu(folders) if wanted in key(s.name)]
    return found[:limit]
