"""Syrion's settings as a file to read, keep or take to another PC (ADR-0061).

``syrion config export FILE`` writes the settings the owner chose with ``syrion`` commands at the
PC: the vault, Job Finder and projects folders, the backup folder, the roots, the source switches,
the apps list and its browser, the cloud limits, the relay's address and wake by voice. It is a
JSON file meant to be read.

``syrion config import FILE`` shows what it would change, asks, then makes each change through the
same store a ``syrion`` command uses, with the same checks and the same audit events. It only adds
and sets: it never removes or switches anything off. A change refused here (a folder this PC
doesn't have, say) is reported and the rest go on.

Nothing secret is in the file: no API keys, relay token, passkeys or paired devices, and no data.
Permissions that need the owner's passkey, or that last 90 days, are not imported either: Chat
search and Morning brief switches and the websites Syrion checks are listed in the file, and
import names them so the owner can turn them on again in the dashboard.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.llm import LLMError, ModelRegistry
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.settings import Settings
from syrion_runtime.sources import SOURCES, SourceError, Sources
from syrion_runtime.storage import backup as backups
from syrion_runtime.storage.backup import BackupError, protected_dirs
from syrion_runtime.tools.apps import KINDS, AppRefused, AppsStore, Kind, key
from syrion_runtime.tools.cloud_usage import CloudUsageLedger
from syrion_runtime.tools.job_finder import JobFinderStore, JobRefused
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore
from syrion_runtime.tools.roots import Classification, RootError, RootStore
from syrion_runtime.tools.vault import VaultError, VaultStore
from syrion_runtime.voice import VoiceService
from syrion_runtime.voice.wake import WakeListener
from syrion_runtime.websites.service import WebsiteService

VERSION = 1
MAX_BYTES = 256 * 1024
FOLDERS = ("vault", "jobs", "projects", "backups")
SECRETS_NOTE = (
    "Not in the file, on purpose: API keys (`syrion keys set`), the relay's device token "
    "(`syrion relay setup`), passkeys (`syrion passkey enroll`), paired devices and your data "
    "(a backup carries those: `syrion backup restore`)."
)
# What a change may raise when its store refuses it.
REFUSED = (
    AppRefused,
    BackupError,
    JobRefused,
    LLMError,
    ProjectRefused,
    relay_config.RelayConfigError,
    RootError,
    SourceError,
    ValueError,
    VaultError,
)


class ConfigFileError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RootEntry:
    path: str
    restricted: bool


@dataclass(frozen=True, slots=True)
class AppEntry:
    name: str
    kind: Kind
    target: str


@dataclass(frozen=True, slots=True)
class LimitEntry:
    model: str
    daily_requests: int
    daily_tokens: int | None
    spend_cap_micro_usd: int


@dataclass(frozen=True, slots=True)
class SiteEntry:
    url: str
    enabled: bool
    every: int


@dataclass(frozen=True, slots=True)
class ConfigFile:
    exported_at: str = ""
    folders: dict[str, str] = field(default_factory=dict)
    roots: tuple[RootEntry, ...] = ()
    sources: tuple[str, ...] = ()
    browser: str = "default"
    apps: tuple[AppEntry, ...] = ()
    cloud_limits: tuple[LimitEntry, ...] = ()
    relay: str | None = None  # the address, when the relay was on
    wake: bool = False
    chat_search: tuple[str, ...] = ()
    brief: tuple[str, ...] = ()
    websites: tuple[SiteEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class Change:
    """One line of an import's plan: ``apply`` is None when this PC already has it."""

    text: str
    apply: Callable[[], str] | None


# -- reading this PC's settings ------------------------------------------------------------------


class Stores:
    """The stores the ``syrion`` commands use, on one engine."""

    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings
        self.roots = RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
        self.vault = VaultStore(engine, self.roots)
        self.jobs = JobFinderStore(engine, protected=(str(settings.data_dir),))
        self.projects = ProjectsStore(engine, protected=(str(settings.data_dir),))
        self.sources = Sources(engine)
        self.apps = AppsStore(engine)
        self.registry = ModelRegistry()
        self.ledger = CloudUsageLedger(engine, self.registry)

    def wake(self) -> WakeListener:
        voice = VoiceService(self.settings.data_dir, self.settings.voice_model)
        return WakeListener(self.engine, voice, open_chat=lambda: None)

    def folders(self) -> dict[str, str]:
        vault = self.vault.get()
        backup_dir = backups.get_dir(self.engine)
        found = {
            "vault": vault.path if vault else None,
            "jobs": self.jobs.get(),
            "projects": self.projects.get(),
            "backups": str(backup_dir) if backup_dir else None,
        }
        return {name: value for name, value in found.items() if value}

    def cloud_limits(self) -> list[LimitEntry]:
        found = []
        for spec in self.registry.all():
            if not spec.cloud:
                continue
            limits = self.ledger.limits(spec)
            if limits.changed:
                found.append(
                    LimitEntry(
                        spec.name,
                        limits.daily_requests,
                        limits.daily_tokens,
                        limits.spend_cap_micro_usd,
                    )
                )
        return found


def collect(stores: Stores) -> ConfigFile:
    relay = relay_config.load(stores.engine)
    websites = WebsiteService(stores.engine, stopped=lambda: False).sites()
    return ConfigFile(
        exported_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        folders=stores.folders(),
        roots=tuple(RootEntry(r.path, r.restricted) for r in stores.roots.active()),
        sources=tuple(s.info.name for s in stores.sources.states() if s.enabled),
        browser=stores.apps.browser(),
        apps=tuple(AppEntry(a.name, a.kind, a.target) for a in stores.apps.apps()),
        cloud_limits=tuple(stores.cloud_limits()),
        relay=relay.url if relay and relay.enabled else None,
        wake=stores.wake().on,
        chat_search=tuple(
            s.switch.name
            for s in ChatSearchPermission(stores.engine, stores.sources).states()
            if s.on
        ),
        brief=tuple(
            s.switch.name for s in BriefPermission(stores.engine, stores.sources).states() if s.on
        ),
        websites=tuple(SiteEntry(s.url, s.enabled, s.every) for s in websites),
    )


def to_json(config: ConfigFile) -> dict[str, Any]:
    return {
        "syrion_config": VERSION,
        "exported_at": config.exported_at,
        "folders": dict(config.folders),
        "roots": [{"path": r.path, "restricted": r.restricted} for r in config.roots],
        "sources": list(config.sources),
        "apps": {
            "browser": config.browser,
            "list": [{"name": a.name, "kind": a.kind, "target": a.target} for a in config.apps],
        },
        "cloud_limits": [
            {
                "model": limit.model,
                "daily_requests": limit.daily_requests,
                "daily_tokens": limit.daily_tokens,
                "spend_cap_micro_usd": limit.spend_cap_micro_usd,
            }
            for limit in config.cloud_limits
        ],
        "relay": config.relay,
        "wake_by_voice": config.wake,
        "turn_on_again": {
            "chat_search": list(config.chat_search),
            "brief": list(config.brief),
            "websites": [
                {"url": s.url, "enabled": s.enabled, "every": s.every} for s in config.websites
            ],
        },
    }


def write(path: Path, config: ConfigFile) -> None:
    """Write a new file; never one that is already there."""
    text = json.dumps(to_json(config), indent=2, ensure_ascii=False) + "\n"
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


# -- reading a file ------------------------------------------------------------------------------


def _get(raw: dict[str, Any], name: str, kind: type | tuple[type, ...], default: Any) -> Any:
    value = raw.get(name, default)
    if value is None and default is None:
        return None
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ConfigFileError(f"{name} has the wrong type")
    return value


def _strings(raw: dict[str, Any], name: str) -> tuple[str, ...]:
    values = _get(raw, name, list, [])
    if not all(isinstance(v, str) for v in values):
        raise ConfigFileError(f"{name} must be a list of names")
    return tuple(values)


def _int(raw: dict[str, Any], name: str) -> int:
    value = raw.get(name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ConfigFileError(f"{name} must be a whole number")
    return value


def parse(data: object) -> ConfigFile:
    if not isinstance(data, dict) or "syrion_config" not in data:
        raise ConfigFileError("this is not a Syrion settings file")
    version = data["syrion_config"]
    if version != VERSION:
        raise ConfigFileError(
            f"it is version {version!r}; this Syrion reads version {VERSION}: update Syrion first"
        )
    folders = _get(data, "folders", dict, {})
    for name, value in folders.items():
        if name not in FOLDERS or not isinstance(value, str):
            raise ConfigFileError(f"folders.{name} is not a folder Syrion keeps")
    roots = []
    for item in _get(data, "roots", list, []):
        if not isinstance(item, dict):
            raise ConfigFileError("each root needs a path")
        roots.append(
            RootEntry(_get(item, "path", str, ""), bool(_get(item, "restricted", bool, False)))
        )
    apps_raw = _get(data, "apps", dict, {})
    apps = []
    for item in _get(apps_raw, "list", list, []):
        if not isinstance(item, dict) or item.get("kind", "app") not in KINDS:
            raise ConfigFileError("each app needs a name, a kind and a target")
        apps.append(
            AppEntry(
                _get(item, "name", str, ""), item.get("kind", "app"), _get(item, "target", str, "")
            )
        )
    limits = []
    for item in _get(data, "cloud_limits", list, []):
        if not isinstance(item, dict):
            raise ConfigFileError("each cloud limit needs a model")
        limits.append(
            LimitEntry(
                _get(item, "model", str, ""),
                _int(item, "daily_requests"),
                None if item.get("daily_tokens") is None else _int(item, "daily_tokens"),
                _int(item, "spend_cap_micro_usd"),
            )
        )
    again = _get(data, "turn_on_again", dict, {})
    sites = []
    for item in _get(again, "websites", list, []):
        if not isinstance(item, dict):
            raise ConfigFileError("each website needs an address")
        sites.append(
            SiteEntry(
                _get(item, "url", str, ""), bool(item.get("enabled", True)), _int(item, "every")
            )
        )
    return ConfigFile(
        exported_at=_get(data, "exported_at", str, ""),
        folders=dict(folders),
        roots=tuple(roots),
        sources=_strings(data, "sources"),
        browser=_get(apps_raw, "browser", str, "default"),
        apps=tuple(apps),
        cloud_limits=tuple(limits),
        relay=_get(data, "relay", str, None),
        wake=_get(data, "wake_by_voice", bool, False),
        chat_search=_strings(again, "chat_search"),
        brief=_strings(again, "brief"),
        websites=tuple(sites),
    )


def read(path: Path) -> ConfigFile:
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ConfigFileError(f"it is over {MAX_BYTES // 1024} KB")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigFileError("there is no such file") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigFileError(f"it can't be read: {error}") from None
    return parse(data)


# -- importing -----------------------------------------------------------------------------------


def _same_path(a: str | None, b: str) -> bool:
    return a is not None and os.path.normcase(os.path.normpath(a)) == os.path.normcase(
        os.path.normpath(b)
    )


def _usd(micro: int) -> str:
    return f"${micro / 1_000_000:,.2f}"


def plan(stores: Stores, config: ConfigFile) -> list[Change]:
    """Every change the file asks for, in the order import makes them."""
    changes: list[Change] = []
    current = stores.folders()
    labels = {
        "vault": "Vault",
        "jobs": "Job Finder",
        "projects": "Projects folder",
        "backups": "Backup folder",
    }
    setters: dict[str, Callable[[str], str]] = {
        "vault": lambda p: stores.vault.set(p)[0].path,
        "jobs": stores.jobs.set,
        "projects": stores.projects.set,
        "backups": lambda p: str(
            backups.set_dir(
                stores.engine,
                p,
                data_dir=stores.settings.data_dir,
                roots=[r.path for r in stores.roots.active()],
            )
        ),
    }
    # The backup folder last: it may not be inside a root, so it is checked against all of them.
    for name in ("vault", "jobs", "projects"):
        if name in config.folders:
            changes.append(
                _folder(labels[name], current.get(name), config.folders[name], setters[name])
            )

    active = stores.roots.active()
    for entry in config.roots:
        kind = "restricted" if entry.restricted else "private"
        text = f"Root ({kind}): {entry.path}"
        if any(_same_path(r.path, entry.path) and r.restricted == entry.restricted for r in active):
            changes.append(Change(text, None))
        else:
            changes.append(Change(text, _add_root(stores, entry)))

    if "backups" in config.folders:
        changes.append(
            _folder(
                labels["backups"],
                current.get("backups"),
                config.folders["backups"],
                setters["backups"],
            )
        )

    on = {s.info.name for s in stores.sources.states() if s.enabled}
    for name in config.sources:
        label = SOURCES[name].label if name in SOURCES else name
        text = f"Source on: {label}"
        changes.append(Change(text, None if name in on else _source_on(stores, name)))

    listed = {key(a.name): a for a in stores.apps.apps()}
    for app in config.apps:
        text = f"App {app.name} ({app.kind}): {app.target}"
        have = listed.get(key(app.name))
        if have and have.kind == app.kind and _same_path(have.target, app.target):
            changes.append(Change(text, None))
        else:
            changes.append(Change(text, _add_app(stores, app)))
    if config.browser != stores.apps.browser():
        changes.append(
            Change(f"Websites open in: {config.browser}", _browser(stores, config.browser))
        )

    for limit in config.cloud_limits:
        tokens = (
            "no token limit" if limit.daily_tokens is None else f"{limit.daily_tokens:,} tokens"
        )
        text = (
            f"Cloud limits for {limit.model}: {limit.daily_requests:,} requests and {tokens} a "
            f"day, spending cap {_usd(limit.spend_cap_micro_usd)} a month"
        )
        changes.append(
            Change(text, None if _same_limits(stores, limit) else _limits(stores, limit))
        )

    if config.relay is not None:
        relay = relay_config.load(stores.engine)
        same = relay is not None and relay.enabled and relay.url == config.relay
        changes.append(
            Change(f"Relay: {config.relay}", None if same else _relay(stores, config.relay))
        )

    if config.wake:
        listener = stores.wake()
        changes.append(Change("Wake by voice: on", None if listener.on else _wake(listener)))
    return changes


def _folder(label: str, now: str | None, wanted: str, setter: Callable[[str], str]) -> Change:
    if _same_path(now, wanted):
        return Change(f"{label}: {wanted}", None)
    text = f"{label}: {wanted}" + (f" (now {now})" if now else "")
    return Change(text, lambda: f"{label} set: {setter(wanted)}")


def _add_root(stores: Stores, entry: RootEntry) -> Callable[[], str]:
    def apply() -> str:
        # Setting the vault may have added it already.
        if any(
            _same_path(r.path, entry.path) and r.restricted == entry.restricted
            for r in stores.roots.active()
        ):
            return f"Root already there: {entry.path}"
        kind = Classification.RESTRICTED if entry.restricted else Classification.PRIVATE
        root = stores.roots.add(entry.path, kind)
        return f"Root added: {root.path}"

    return apply


def _source_on(stores: Stores, name: str) -> Callable[[], str]:
    def apply() -> str:
        stores.sources.enable_at_pc(name)
        return f"Source on: {name}"

    return apply


def _add_app(stores: Stores, entry: AppEntry) -> Callable[[], str]:
    def apply() -> str:
        app = stores.apps.add(entry.name, entry.target, kind=entry.kind)
        return f"App added: {app.name}"

    return apply


def _browser(stores: Stores, browser: str) -> Callable[[], str]:
    return lambda: f"Websites open in: {stores.apps.set_browser(browser)}"


def _same_limits(stores: Stores, limit: LimitEntry) -> bool:
    try:
        spec = stores.registry.get(limit.model)
    except LLMError:
        return False
    now = stores.ledger.limits(spec)
    return now.changed and (now.daily_requests, now.daily_tokens, now.spend_cap_micro_usd) == (
        limit.daily_requests,
        limit.daily_tokens,
        limit.spend_cap_micro_usd,
    )


def _limits(stores: Stores, limit: LimitEntry) -> Callable[[], str]:
    def apply() -> str:
        stores.ledger.set_limits(
            limit.model,
            daily_requests=limit.daily_requests,
            daily_tokens=limit.daily_tokens,
            no_token_limit=limit.daily_tokens is None,
            spend_cap_micro_usd=limit.spend_cap_micro_usd,
        )
        return f"Cloud limits set: {limit.model}"

    return apply


def _relay(stores: Stores, url: str) -> Callable[[], str]:
    def apply() -> str:
        config = relay_config.enable(stores.engine, url)
        _audit(stores.engine, "relay.enabled", url=config.url)
        return f"Relay enabled: {config.url}"

    return apply


def _wake(listener: WakeListener) -> Callable[[], str]:
    def apply() -> str:
        listener.turn_on()
        return "Wake by voice on"

    return apply


def _audit(engine: Engine, event: str, **data: object) -> None:
    """The audit event ``syrion relay enable`` records (relay_config doesn't record one)."""
    with engine.begin() as connection:
        append_event(
            connection,
            ts=int(datetime.now(UTC).timestamp()),
            type=event,
            actor="owner",
            data=dict(data),
        )


def reminders(config: ConfigFile) -> list[str]:
    """What the file lists but import leaves for the owner to turn on in the dashboard."""
    lines = []
    if config.chat_search:
        lines.append("Chat search, in Settings: " + ", ".join(config.chat_search))
    if config.brief:
        lines.append("Morning brief, in Settings: " + ", ".join(config.brief))
    if config.websites:
        lines.append("Websites, on the Websites page: " + ", ".join(s.url for s in config.websites))
    return lines
