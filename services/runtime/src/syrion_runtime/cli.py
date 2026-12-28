"""Owner command line: ``syrion audit verify``, ``passkey``, ``roots``, ``stop``, ``status``,
``tray``, ``models``, ``ask``, ``system``, ``keys``, ``cloud limits``.

Adding a passkey needs a one-time code from this command, so it needs a shell on this PC. That is
also the recovery path when every passkey is lost (SECURITY §7). The folders file tools may read
are chosen here too, never from the dashboard or by an agent.

``syrion stop`` engages the emergency stop straight in the database, so it works even when the
runtime is hung. It needs no passkey, because stopping only takes authority away. There is no
command to resume: resuming needs a passkey signature in the dashboard (SECURITY §9).

``syrion tray`` (Windows) keeps a tray icon and the Ctrl+Alt+Shift+S hotkey that engage the same
stop. ``syrion-tray`` starts it without a console window and logs to ``tray.log``.

``syrion models`` shows the registered models and whether Ollama has them; ``syrion ask`` sends one
message through the LLM router to the local model and streams the reply (ADR-0018).
``syrion system`` shows what the PC has free and which models fit now (ADR-0019).

``syrion keys set|list|remove groq|gemini|github`` keeps the cloud API keys in Windows Credential
Manager (ADR-0021), and the GitHub token that starts Job Finder runs (ADR-0045). A key is typed or
pasted at a hidden prompt, never given as an argument (that would put it in the shell history), and
is never printed: ``list`` says only whether each key is set.

``syrion cloud limits`` shows each cloud model's daily limits, its spending cap and what was used in
the last 24 hours; ``set`` and ``reset`` change them (ADR-0023). They are changed only here, at the
PC, never from the dashboard, and every change is audited.

``syrion relay setup|enable|disable|status|devices|revoke`` connects the runtime to the relay
(ADR-0024, ADR-0025). It is off until ``enable``. ``setup`` makes the device token, keeps it in
Credential Manager and prints only its SHA-256 for ``php bin/relay token`` on the server. Devices
are paired from the dashboard, and revoked here or there.

``syrion mail connect|disconnect|status|keep`` connects the decoy Gmail account read-only and
keeps its sign-in in Credential Manager (ADR-0064); ``disconnect`` ends it at Google and deletes
every message Syrion kept.

``syrion calendar connect|disconnect|status`` connects the decoy account's Syrion calendar with
two narrow permissions (ADR-0067); events reach it only after the owner approves each one.

``syrion voice setup`` downloads the speech-to-text model and the Piper voice once, pinned by
revision and SHA-256 (ADR-0051); ``syrion voice status`` shows whether they are there.

``syrion backup set|show|create|list|verify|restore`` keeps backups of Syrion's own data (ADR-0052):
one a day into the folder chosen here, the newest 14 kept. Restoring needs the runtime closed and
keeps the database it replaces beside it.

``syrion doctor`` checks, read-only, everything Syrion needs on this PC and prints the command that
fixes each problem (ADR-0055); ``--json`` gives the same for scripts such as the installer.

``syrion apps add|add-site|add-file|list|remove|find|browser`` keeps the apps, websites,
documents and folders Chat and Hands-free may open by name, with no card: "open VS Code", "open
YouTube", "open budget" (ADR-0056, ADR-0057).
The list is changed here, at the PC, or in Macro settings with a passkey; every change is
audited.

``syrion config export|import FILE`` writes the settings chosen with these commands to a JSON
file, and makes them on another PC after showing what would change (ADR-0061). No secrets, no
data, and no passkey-only permissions travel in it.
``syrion update`` gets the latest code from GitHub after a backup, installs what changed and
checks the result; ``--check`` only shows what is new (ADR-0062).
``syrion setup`` sets Syrion up on this PC one question at a time, and can run again at any time
(ADR-0060). ``syrion startup on|off|show`` starts the runtime and the tray at sign-in, with a
Syrion entry in the Start menu. ``syrion runtime start|quit|restart|status`` runs the runtime with
no window and closes it cleanly; ``quit`` closes it, unlike ``syrion stop``, which is the
emergency stop.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import io
import json
import secrets
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Engine, create_engine, inspect

from syrion_runtime import config_file, credentials, doctor, updater, wizard
from syrion_runtime.audit.chain import append_event, verify_chain
from syrion_runtime.auth import AuthError, PasskeyAuth
from syrion_runtime.calendar_agent import cli as calendar_cli
from syrion_runtime.credentials import PROVIDERS, ApiKey, KeyStoreError, Secret
from syrion_runtime.desktop import background, startup
from syrion_runtime.desktop.controller import HOTKEY_LABEL, TrayController
from syrion_runtime.gateway.stop import EmergencyStops, InFlight, check_reason
from syrion_runtime.hardware import GIB, SystemSnapshot, Unavailable
from syrion_runtime.llm import ChatMessage, ChatRequest, LLMError, ModelRegistry
from syrion_runtime.llm.factory import LocalAI, create_local_ai
from syrion_runtime.logging_setup import configure_logging
from syrion_runtime.mail import cli as mail_cli
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.devices import DeviceError, DeviceStore
from syrion_runtime.relay_client.integrity import Fetcher, IntegrityMonitor, SiteState
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.search.permission import INDEXED, ChatSearchPermission
from syrion_runtime.settings import Settings, get_settings
from syrion_runtime.sources import SourceError, Sources
from syrion_runtime.storage import backup as backups
from syrion_runtime.storage.backup import BackupError, BackupService, protected_dirs
from syrion_runtime.storage.database import create_db_engine, ensure_data_dir, upgrade_to_head
from syrion_runtime.tools.apps import AppRefused, AppsStore, find_shortcuts
from syrion_runtime.tools.chat_import import (
    SPEAKERS,
    ImportRefused,
    Kind,
    import_claude_extra,
    read_claude_extra,
    read_export,
)
from syrion_runtime.tools.chat_import import import_chats as import_chats_into
from syrion_runtime.tools.cloud_usage import CloudUsageLedger, Limits, money
from syrion_runtime.tools.job_finder import JobFinderStore, JobRefused
from syrion_runtime.tools.note_backups import BackupError as NoteBackupError
from syrion_runtime.tools.note_backups import NoteBackups
from syrion_runtime.tools.notes import NoteRefused, restore_backup
from syrion_runtime.tools.paths import FileRefused, PathPolicy
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore
from syrion_runtime.tools.roots import Classification, RootError, RootStore
from syrion_runtime.tools.vault import VaultError, VaultStore
from syrion_runtime.voice import PIPER_VOICE, WHISPER_MODELS, VoiceService
from syrion_runtime.voice import models as voice_models
from syrion_runtime.voice.wake import WakeListener

EXIT_OK = 0
EXIT_BROKEN = 1
EXIT_UNAVAILABLE = 2


def _read_only_url(path: Path) -> str:
    """Open the database read-only, so verifying can never change or create it."""
    return f"sqlite+pysqlite:///file:{quote(path.resolve().as_posix())}?mode=ro&uri=true"


def audit_verify(database: Path) -> int:
    if not database.is_file():
        print(f"No database at {database}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    engine = create_engine(_read_only_url(database))
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("audit_events"):
                print("This database has no audit log (run the runtime once to migrate it).")
                return EXIT_UNAVAILABLE
            result = verify_chain(connection)
    finally:
        engine.dispose()

    if not result.ok:
        print(f"FAILED at event #{result.problem_seq}: {result.problem}")
        print(f"Events verified before the failure: {result.count}")
        return EXIT_BROKEN
    if result.count == 0:
        print("OK: the audit log is empty.")
        return EXIT_OK
    print(f"OK: {result.count} events, chain intact.")
    print(f"Newest event: #{result.head_seq}")
    print(f"Head hash:    {result.head_hash}")
    print(
        "Keep the head hash somewhere outside this PC to detect removal of the newest events.",
    )
    print(f"Checked at {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC")
    return EXIT_OK


def _when(ts: int | None) -> str:
    return "-" if ts is None else f"{datetime.fromtimestamp(ts, UTC):%Y-%m-%d %H:%M} UTC"


@contextmanager
def _passkey_auth(settings: Settings) -> Iterator[PasskeyAuth]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield PasskeyAuth(engine, rp_id=settings.rp_id, origins=settings.webauthn_origins)
    finally:
        engine.dispose()


def passkey_enroll(settings: Settings) -> int:
    with _passkey_auth(settings) as auth:
        created = auth.create_enrollment()
    print(f"One-time code: {created.code}")
    print(f"Valid until:   {_when(created.expires_at)} (10 minutes); any older code is cancelled.")
    print(f"Open http://{settings.rp_id}:{settings.port}/enroll/ and enter the code.")
    print(
        "Register two passkeys (for example laptop and phone) so losing one does not lock you out."
    )
    return EXIT_OK


def passkey_list(settings: Settings) -> int:
    with _passkey_auth(settings) as auth:
        passkeys = auth.list_passkeys()
    if not passkeys:
        print("No passkeys yet. Run `syrion passkey enroll` to add one.")
        return EXIT_OK
    for p in passkeys:
        state = "revoked " + _when(p.revoked_at) if p.revoked_at else "active"
        print(f"{p.id}  {p.label:<24}  added {_when(p.created_at)}")
        print(f"{'':32}  last used {_when(p.last_used_at)}  {state}")
    return EXIT_OK


def passkey_revoke(settings: Settings, passkey_id: str) -> int:
    with _passkey_auth(settings) as auth:
        try:
            ended = auth.revoke_passkey(passkey_id, keep_one=False)
        except AuthError:
            print(f"No active passkey with id {passkey_id}.", file=sys.stderr)
            return EXIT_BROKEN
        remaining = [p for p in auth.list_passkeys() if p.revoked_at is None]
    print(f"Revoked. Sessions ended: {ended}.")
    if not remaining:
        print("No active passkeys remain. Run `syrion passkey enroll` to add a new one.")
    return EXIT_OK


@contextmanager
def _root_store(settings: Settings) -> Iterator[RootStore]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
    finally:
        engine.dispose()


def roots_add(settings: Settings, path: str, *, restricted: bool) -> int:
    classification = Classification.RESTRICTED if restricted else Classification.PRIVATE
    with _root_store(settings) as store:
        try:
            root = store.add(path, classification)
        except RootError as error:
            print(f"Not added ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Added {classification.value.upper()} root {root.id}")
    print(f"  {root.path}")
    if restricted:
        print("Nothing inside it can be read, even with an approval.")
    else:
        print("Agents may ask to read inside it; each read still needs your passkey approval.")
    return EXIT_OK


def roots_list(settings: Settings, *, as_json: bool = False) -> int:
    with _root_store(settings) as store:
        roots = store.active()
    if as_json:
        # For scripts such as scripts/windows/Set-SyrionAccess.ps1 (ADR-0017).
        listed = [
            {"id": r.id, "path": r.path, "classification": r.classification.value} for r in roots
        ]
        print(json.dumps(listed))
        return EXIT_OK
    if not roots:
        print("No roots yet. Run `syrion roots add PATH` to allow a folder.")
        return EXIT_OK
    for root in roots:
        print(f"{root.id}  {root.classification.value.upper():<10}  added {_when(root.created_at)}")
        print(f"{'':32}  {root.path}")
    return EXIT_OK


def roots_remove(settings: Settings, root_id: str) -> int:
    with _root_store(settings) as store:
        try:
            root = store.remove(root_id)
        except RootError:
            print(f"No active root with id {root_id}.", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Removed {root.classification.value.upper()} root {root.id}")
    print(f"  {root.path}")
    print("Approvals already granted inside it will fail when they run.")
    return EXIT_OK


@contextmanager
def _vault_stores(settings: Settings) -> Iterator[tuple[VaultStore, Sources]]:
    with _engine(settings) as engine:
        roots = RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
        yield VaultStore(engine, roots), Sources(engine)


def vault_set(settings: Settings, path: str) -> int:
    with _vault_stores(settings) as (vaults, _):
        try:
            vault, added = vaults.set(path)
        except VaultError as error:
            print(f"Vault not set ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print("Vault set:")
    print(f"  {vault.path}")
    for root in added:
        print(f"Added {root.classification.value.upper()} root {root.id}  {root.path}")
    if not added:
        print("Its roots were already in place.")
    print("Notes inside 99_Restricted, or marked `classification: restricted`, are never shown.")
    print("Each search or note opened from the Notes page still needs your approval.")
    return EXIT_OK


def vault_show(settings: Settings) -> int:
    with _vault_stores(settings) as (vaults, sources):
        vault = vaults.get()
        on = sources.enabled("vault")
    if vault is None:
        print("No vault set. Run `syrion vault set PATH` with your Obsidian vault's folder.")
        return EXIT_OK
    print(f"Vault: {vault.path}")
    print(f"Vault notes source: {'on' if on else 'off'}")
    return EXIT_OK


def vault_clear(settings: Settings) -> int:
    with _vault_stores(settings) as (vaults, _):
        cleared = vaults.clear()
    if not cleared:
        print("No vault was set.")
        return EXIT_OK
    print("Vault cleared. The note tools refuse until a vault is set again.")
    print("Its roots stay; remove them with `syrion roots list` and `syrion roots remove ID`.")
    return EXIT_OK


@contextmanager
def _job_stores(settings: Settings) -> Iterator[tuple[JobFinderStore, Sources]]:
    with _engine(settings) as engine:
        yield JobFinderStore(engine, protected=(str(settings.data_dir),)), Sources(engine)


def jobs_set(settings: Settings, path: str) -> int:
    """At the PC, like `vault set`. Runs git only to check the folder; nothing is fetched."""
    with _job_stores(settings) as (store, _):
        try:
            repo = store.set(path)
        except JobRefused as error:
            print(f"Job Finder not set ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print("Job Finder set:")
    print(f"  {repo}")
    print("Syrion reads data/matches.json from GitHub's main through git and never changes")
    print("your files there. Each read from the Jobs page still needs your approval.")
    return EXIT_OK


def jobs_show(settings: Settings) -> int:
    with _job_stores(settings) as (store, sources):
        repo = store.get()
        on = sources.enabled("jobs")
    if repo is None:
        print("Job Finder isn't set. Run `syrion jobs set PATH` with its clone's folder.")
        return EXIT_OK
    print(f"Job Finder: {repo}")
    print(f"Job Finder source: {'on' if on else 'off'}")
    return EXIT_OK


def jobs_clear(settings: Settings) -> int:
    with _job_stores(settings) as (store, _):
        cleared = store.clear()
    if not cleared:
        print("Job Finder wasn't set.")
        return EXIT_OK
    print("Job Finder cleared. The Jobs page refuses until it is set again.")
    return EXIT_OK


@contextmanager
def _project_stores(settings: Settings) -> Iterator[tuple[ProjectsStore, Sources]]:
    with _engine(settings) as engine:
        yield ProjectsStore(engine, protected=(str(settings.data_dir),)), Sources(engine)


def projects_set(settings: Settings, path: str) -> int:
    """At the PC: the folder whose repositories may refresh project notes (ADR-0035)."""
    with _project_stores(settings) as (store, _):
        try:
            folder = store.set(path)
        except ProjectRefused as error:
            print(f"Projects folder not set ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print("Projects folder set:")
    print(f"  {folder}")
    print("A project note names its repository with a frontmatter line such as `repo: DevQuiz`.")
    print("Syrion reads only the README, the roadmap and recent commit messages from the last")
    print("commit, through git, and only after you approve each read on the Notes page.")
    return EXIT_OK


def projects_show(settings: Settings) -> int:
    with _project_stores(settings) as (store, sources):
        folder = store.get()
        on = sources.enabled("code")
    if folder is None:
        print("No projects folder is set. Run `syrion projects set PATH` with the folder that")
        print("holds your code projects.")
        return EXIT_OK
    print(f"Projects folder: {folder}")
    print(f"Code projects source: {'on' if on else 'off'}")
    return EXIT_OK


def projects_clear(settings: Settings) -> int:
    with _project_stores(settings) as (store, _):
        cleared = store.clear()
    if not cleared:
        print("No projects folder was set.")
        return EXIT_OK
    print("Projects folder cleared. Refreshing a project note refuses until it is set again.")
    return EXIT_OK


@contextmanager
def _apps(settings: Settings) -> Iterator[AppsStore]:
    with _engine(settings) as engine:
        yield AppsStore(engine)


def apps_add(settings: Settings, name: str, path: str) -> int:
    """At the PC: an app Chat may open by name with no card (ADR-0056)."""
    with _apps(settings) as store:
        try:
            app = store.add(name, path)
        except AppRefused as error:
            print(f"App not added ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Added {app.name}: {app.path}")
    print(f'Say or type "open {app.name}" in Chat and it opens at once, with no card.')
    return EXIT_OK


def apps_add_site(settings: Settings, name: str, url: str) -> int:
    """At the PC: a website Chat may open by name with no card (ADR-0057)."""
    with _apps(settings) as store:
        try:
            app = store.add(name, url, kind="site")
        except AppRefused as error:
            print(f"Website not added ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Added {app.name}: {app.target}")
    print(f'Say or type "open {app.name}" in Chat and it opens at once, with no card.')
    return EXIT_OK


def apps_add_file(settings: Settings, name: str, path: str) -> int:
    """At the PC: a document or folder Chat may open by name with no card (ADR-0057)."""
    with _apps(settings) as store:
        try:
            app = store.add(name, path, kind="file")
        except AppRefused as error:
            print(f"Not added ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Added {app.name} ({app.kind}): {app.target}")
    print(f'Say or type "open {app.name}" in Chat and it opens at once, with no card.')
    return EXIT_OK


def apps_browser(settings: Settings, browser: str | None) -> int:
    """Show or choose the browser websites open in (ADR-0057)."""
    with _apps(settings) as store:
        installed = store.browsers()
        if browser is not None:
            try:
                store.set_browser(browser)
            except AppRefused as error:
                print(f"Browser not changed ({error.code}): {error.detail}", file=sys.stderr)
                return EXIT_BROKEN
        chosen = store.browser()
    print(f"Websites open in: {chosen}")
    print("Installed: " + ", ".join(["default", *sorted(installed)]))
    return EXIT_OK


def apps_list(settings: Settings) -> int:
    with _apps(settings) as store:
        listed = [(app, store.is_present(app)) for app in store.apps()]
    if not listed:
        print("No apps yet. Add them in Macro settings, or with `syrion apps add NAME PATH`")
        print("(`syrion apps find TEXT` finds Start menu shortcuts) and `syrion apps add-site`.")
        return EXIT_OK
    width = max(len(app.name) for app, _ in listed)
    for app, present in listed:
        missing = "" if present else "  (not found)"
        print(f"{app.name:<{width}}  {app.kind:<6}  {app.target}{missing}")
    return EXIT_OK


def apps_remove(settings: Settings, name: str) -> int:
    with _apps(settings) as store:
        removed = store.remove(name)
    if removed is None:
        print(f"{name} is not on the list.", file=sys.stderr)
        return EXIT_BROKEN
    print(f"Removed {removed.name}. Chat can no longer open it.")
    return EXIT_OK


def apps_find(text: str) -> int:
    found = find_shortcuts(text)
    if not found:
        print(f"No Start menu shortcut matches {text!r}. Give the program's .exe path instead.")
        return EXIT_OK
    for shortcut in found:
        print(f'syrion apps add "{shortcut.stem}" "{shortcut}"')
    return EXIT_OK


def notes_backups(settings: Settings) -> int:
    backups = NoteBackups(settings.data_dir).list()
    if not backups:
        print("No note backups. Syrion saves one before each note edit, kept 30 days.")
        return EXIT_OK
    for backup in backups:
        when = backup.created.astimezone().strftime("%Y-%m-%d %H:%M")
        print(f"{backup.id}  {when}  {backup.bytes:>7} bytes  {backup.path}")
    print("Put one back with `syrion notes restore ID`.")
    return EXIT_OK


def notes_restore(settings: Settings, backup_id: str) -> int:
    """At the PC, like `vault set`: whoever runs commands here already holds that authority."""
    store = NoteBackups(settings.data_dir)
    with _engine(settings) as engine:
        roots = RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
        vaults = VaultStore(engine, roots)
        policy = PathPolicy(roots.views, protected=roots.protected)
        try:
            backup, saved = restore_backup(vaults, policy, store, backup_id)
        except (NoteBackupError, NoteRefused, FileRefused) as error:
            print(f"Not restored ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
        with engine.begin() as connection:
            append_event(
                connection,
                ts=int(datetime.now(UTC).timestamp()),
                type="note.restored",
                actor="owner",
                data={"backup": backup.id, "saved": saved.id if saved else None},
            )
    print(f"Restored {backup.path} from {backup.id}.")
    if saved is not None:
        print(f"The version it replaced is backup {saved.id}; restore that to undo.")
    return EXIT_OK


def import_chats(settings: Settings, path: str, *, dry_run: bool) -> int:
    """At the PC only, like `vault set` (ADR-0034). Nothing is overwritten."""
    kind: Kind = "conversations"
    try:
        try:
            items = read_export(path)
        except ImportRefused as error:
            if error.code != "no_conversations":
                raise
            kind, items = read_claude_extra(path)  # Claude's projects or memories ZIP
    except ImportRefused as error:
        print(f"Not imported ({error.code}): {error.detail}", file=sys.stderr)
        return EXIT_BROKEN
    with _engine(settings) as engine:
        roots = RootStore(engine, protected=protected_dirs(settings.data_dir, engine))
        vaults = VaultStore(engine, roots)
        policy = PathPolicy(roots.views, protected=roots.protected)
        try:
            if kind == "conversations":
                result = import_chats_into(
                    items,
                    vaults,
                    policy,
                    dry_run=dry_run,
                    on_progress=lambda n: print(f"  {n} conversations read…"),
                )
            else:
                result = import_claude_extra(kind, items, vaults, policy, dry_run=dry_run)
        except (ImportRefused, FileRefused) as error:
            print(f"Not imported ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
        if not dry_run:
            with engine.begin() as connection:
                append_event(
                    connection,
                    ts=int(datetime.now(UTC).timestamp()),
                    type="chats.imported",
                    actor="owner",
                    data=result.audit_data(),
                )
        on = Sources(engine).enabled(result.provider)
    label = SPEAKERS[result.provider]
    found = {
        "conversations": f"{label} export: {result.conversations} conversations",
        "projects": f"{label} projects export: {result.conversations} projects",
        "memories": f"{label} memory export: {result.conversations} memory files",
    }
    print(found[result.kind])
    verb = "Would write" if dry_run else "Wrote"
    print(f"  {verb} {result.written} ({result.notes} notes) into")
    print(f"    {result.folder}")
    if result.already:
        print(f"  {result.already} already imported, left alone")
    if result.secret:
        print(f"  {result.secret} left out: they contain something that looks like a key or token")
    if result.starter:
        print(f"  {result.starter} left out: Claude's own example project")
    if result.empty:
        nothing = "no text messages" if result.kind == "conversations" else "empty"
        print(f"  {result.empty} left out: {nothing}")
    if result.unreadable:
        print(f"  {result.unreadable} left out: not readable")
    if dry_run:
        for name in result.names:
            print(f"    e.g. {name}")
        print("Nothing was written. Run it again without --dry-run to import.")
        return EXIT_OK
    if not on:
        print(f"The {label} chats source is off, so Syrion doesn't use these notes yet.")
        print(f"Turn it on in Settings > Sources, or run `syrion sources on {result.provider}`.")
    return EXIT_OK


def sources_list(settings: Settings) -> int:
    with _vault_stores(settings) as (_, sources):
        states = sources.states()
    for state in states:
        mark = "on " if state.enabled else "off"
        print(f"{mark}  {state.info.name:<8}  {state.info.label}: {state.info.description}")
    return EXIT_OK


def sources_switch(settings: Settings, name: str, *, on: bool) -> int:
    with _vault_stores(settings) as (_, sources):
        try:
            changed = sources.enable_at_pc(name) if on else sources.disable(name, actor="owner")
        except SourceError as error:
            print(f"Not changed ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    state = "on" if on else "off"
    print(f"{name} switched {state}." if changed else f"{name} was already {state}.")
    return EXIT_OK


def voice_setup(
    settings: Settings,
    model: str | None,
    *,
    download: voice_models.Download = voice_models.hub_download,
) -> int:
    """Fetch the speech-to-text model and the Piper voice into the data directory, checked."""
    whisper = WHISPER_MODELS[model or settings.voice_model]
    ensure_data_dir(settings.data_dir)
    for spec in (whisper, PIPER_VOICE):
        print(f"{spec.id}: about {spec.approx_mb} MB from {spec.repo} @ {spec.revision[:12]}")
        try:
            folder = voice_models.install(
                settings.data_dir, spec, download=download, progress=lambda m: print(f"  {m}")
            )
        except voice_models.ModelError as error:
            print(f"Refused: {error}. Nothing was kept; run the command again.", file=sys.stderr)
            return 1
        except OSError as error:
            print(f"Download failed: {error}. Run the command again.", file=sys.stderr)
            return 1
        print(f"  checked and saved in {folder}")
    for name in voice_models.remove_retired(settings.data_dir):
        print(f"Removed {name}, a voice Syrion no longer uses.")
    if model and model != settings.voice_model:
        print(f"To use it, start the runtime with SYRION_VOICE_MODEL={model}")
    print("Voice is ready. Restart the runtime, then turn it on in Settings > Voice.")
    return 0


def voice_status(settings: Settings) -> int:
    for name, spec in WHISPER_MODELS.items():
        state = "installed" if voice_models.installed(settings.data_dir, spec) else "not installed"
        chosen = " (in use)" if name == settings.voice_model else ""
        print(f"speech-to-text {name}{chosen}: {state}")
    state = (
        "installed" if voice_models.installed(settings.data_dir, PIPER_VOICE) else "not installed"
    )
    print(f"spoken replies ({PIPER_VOICE.id}): {state}")
    return 0


def voice_wake(settings: Settings, switch: str) -> int:
    """Wake Syrion by voice (ADR-0058), at the PC: on, off or status."""
    voice = VoiceService(settings.data_dir, settings.voice_model)
    with _engine(settings) as engine:
        listener = WakeListener(engine, voice, open_chat=lambda: None)
        if switch == "on":
            listener.turn_on()
        elif switch == "off":
            listener.turn_off()
        on = listener.on
    if not on:
        print("Wake by voice is off.")
    elif not voice.can_listen():
        print("Wake by voice is on, but speech-to-text isn't installed: run `syrion voice setup`.")
    else:
        print('Wake by voice is on: while the runtime runs, "Syrion" near the PC opens Chat.')
    return EXIT_OK


def search_status(settings: Settings) -> int:
    """Chat search's switches and what its index holds (ADR-0033)."""
    with _engine(settings) as engine:
        states = ChatSearchPermission(engine, Sources(engine)).states()
        stats = SearchIndex(engine).stats()
    for state in states:
        if state.on:
            mark, note = "on ", f" (until {_when(state.until)})"
        else:
            mark, note = "off", " (its 90 days ran out)" if state.expired else ""
        print(f"{mark}  {state.switch.name:<6}  {state.switch.label}{note}")
    print(
        f"Index: {stats.documents.get('vault', 0)} notes, {stats.documents.get('chats', 0)} chats, "
        f"{stats.documents.get('jobs', 0)} Job Finder items, "
        f"{stats.documents.get('code', 0)} code project files, "
        f"{stats.passages} passages ({stats.embedded} with embeddings)."
    )
    return EXIT_OK


def search_switch(settings: Settings, name: str, *, on: bool) -> int:
    with _engine(settings) as engine:
        permission = ChatSearchPermission(engine, Sources(engine))
        try:
            if on:
                changed = permission.enable_at_pc(name)
            else:
                changed = permission.disable(name, actor="owner")
                if name in INDEXED:
                    SearchIndex(engine).clear(name)  # forgotten now, not at the next pass
        except SourceError as error:
            print(f"Not changed ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    state = "on" if on else "off"
    print(f"Chat search {name} switched {state}." if changed else f"{name} was already {state}.")
    if changed and on:
        print("It lasts 90 days. Syrion indexes it within 10 minutes if it is running.")
    return EXIT_OK


def mail_command(args: argparse.Namespace) -> int:
    settings = get_settings()
    with _engine(settings) as engine:
        if args.mail_command == "connect":
            return mail_cli.connect(engine, credentials.default_secret_store(), args.client_file)
        if args.mail_command == "disconnect":
            return mail_cli.disconnect(engine, credentials.default_secret_store())
        if args.mail_command == "keep":
            return mail_cli.keep(engine, args.days)
        return mail_cli.status(engine, credentials.default_secret_store())


def calendar_command(args: argparse.Namespace) -> int:
    settings = get_settings()
    with _engine(settings) as engine:
        if args.calendar_command == "connect":
            return calendar_cli.connect(
                engine, credentials.default_secret_store(), args.client_file
            )
        if args.calendar_command == "disconnect":
            return calendar_cli.disconnect(engine, credentials.default_secret_store())
        return calendar_cli.status(engine, credentials.default_secret_store())


def search_rebuild(settings: Settings) -> int:
    with _engine(settings) as engine:
        gone = SearchIndex(engine).clear()
    print(f"Index cleared ({gone} documents). Syrion rebuilds it within 10 minutes if running.")
    return EXIT_OK


_PROVIDER_LABELS = {"groq": "Groq", "gemini": "Gemini", "github": "GitHub"}
_FREE_TIER_NOTES = {
    "groq": (
        "Syrion uses Groq's free plan only. Check that the Groq account has no card:",
        "console.groq.com, Settings, Billing. Without a card Groq can't charge anything.",
    ),
    "gemini": (
        "Syrion uses Gemini's free tier only. Make the key in a Google Cloud project with no",
        "billing account. Google may use free-tier requests and have people read them, so",
        "Syrion never sends PRIVATE content to Gemini.",
    ),
    "github": (
        "Syrion uses it only to start Job Finder's daily workflow after you approve each start",
        "with your passkey on this PC. Make it a fine-grained token for the job-finder repository",
        "only, with only Actions: Read and write, and an expiry date.",
    ),
}
_KEY_EVENTS = {"groq": "cloud", "gemini": "cloud", "github": "github"}


def _audit_key_change(settings: Settings, event: str, provider: str, **data: object) -> None:
    """The change and the provider, never anything about the key itself."""
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            append_event(
                connection,
                ts=int(datetime.now(UTC).timestamp()),
                type=event,
                actor="owner",
                data={"provider": provider, **data},
            )
    finally:
        engine.dispose()


def _key_word(provider: str) -> str:
    return "token" if provider == "github" else "API key"


def keys_set(settings: Settings, provider: str) -> int:
    label = _PROVIDER_LABELS[provider]
    what = _key_word(provider)
    store = credentials.default_key_store()
    try:
        replaced = store.get(provider) is not None
    except KeyStoreError:
        replaced = True  # an unreadable key is being replaced
    try:
        key = ApiKey(getpass.getpass(f"Paste the {label} {what} (it won't be shown): "))
        store.set(provider, key)
    except KeyStoreError as error:
        print(f"Not saved: {error}", file=sys.stderr)
        return EXIT_BROKEN
    except (EOFError, KeyboardInterrupt):
        print("Not saved.", file=sys.stderr)
        return EXIT_BROKEN
    _audit_key_change(settings, f"{_KEY_EVENTS[provider]}.key_set", provider, replaced=replaced)
    target = credentials.TARGET_PREFIX + provider
    action = "Replaced" if replaced else "Saved"
    print(f"{action} the {label} {what} in Credential Manager ({target}).")
    print("It is stored for this Windows account only.")
    for line in _FREE_TIER_NOTES[provider]:
        print(line)
    if provider == "github":
        print("Restart the runtime, then use Start a fresh run on the Jobs page.")
    else:
        print("Nothing is sent to the cloud without your approval for each message.")
    return EXIT_OK


def keys_list() -> int:
    store = credentials.default_key_store()
    for provider in PROVIDERS:
        try:
            state = "set" if store.get(provider) is not None else "not set"
        except KeyStoreError as error:
            state = f"unreadable ({error})"
        print(f"{provider:<8} {state}")
    return EXIT_OK


def keys_remove(settings: Settings, provider: str) -> int:
    label = _PROVIDER_LABELS[provider]
    what = _key_word(provider)
    try:
        removed = credentials.default_key_store().remove(provider)
    except KeyStoreError as error:
        print(f"Not removed: {error}", file=sys.stderr)
        return EXIT_BROKEN
    if not removed:
        print(f"No {label} {what} was set.")
        return EXIT_OK
    _audit_key_change(settings, f"{_KEY_EVENTS[provider]}.key_removed", provider)
    if provider == "github":
        print(
            "Removed the GitHub token. Syrion can't start Job Finder runs until one is set again."
        )
        print("To stop the token working anywhere, also delete it on GitHub:")
        print("Settings, Developer settings, Personal access tokens, Fine-grained tokens.")
        return EXIT_OK
    print(f"Removed the {label} API key. {label} models can't be used until a key is set again.")
    print(f"To stop the key working anywhere, also delete it in {label}'s console.")
    return EXIT_OK


@contextmanager
def _ledger(settings: Settings) -> Iterator[CloudUsageLedger]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield CloudUsageLedger(engine, ModelRegistry())
    finally:
        engine.dispose()


def _count(value: int | None) -> str:
    return "no limit" if value is None else f"{value:,}"


def cloud_limits_show(settings: Settings) -> int:
    with _ledger(settings) as ledger:
        summary = ledger.summary()
    for m in summary.models:
        spec, limits, day = m.spec, m.limits, m.day
        source = "set by you" if limits.changed else "default"
        print(f"{spec.provider}/{spec.name} ({source})")
        print(
            f"  requests a day: {_count(limits.daily_requests)} "
            f"(free tier: {_count(spec.free_requests_per_day)}), "
            f"used in the last 24 hours: {day.requests:,}"
        )
        print(
            f"  tokens a day:   {_count(limits.daily_tokens)} "
            f"(free tier: {_count(spec.free_tokens_per_day)}), "
            f"used in the last 24 hours: {day.tokens:,}"
        )
        print(
            f"  spending cap:   {money(limits.spend_cap_micro_usd)} a month "
            f"(charged this month: {money(m.month.charged_micro_usd)})"
        )
    print("Free tier only: requests are charged $0. Free-tier limits checked on the providers'")
    print("pages; change Syrion's with `syrion cloud limits set MODEL --requests N`.")
    return EXIT_OK


def _parse_usd(text: str) -> int:
    try:
        micro = Decimal(text.removeprefix("$")) * 1_000_000
    except InvalidOperation:
        raise ValueError(f"{text!r} is not an amount in dollars") from None
    if micro != micro.to_integral_value():
        raise ValueError("the cap can't be smaller than a millionth of a dollar")
    return int(micro)


def _print_limits(model: str, limits: Limits) -> None:
    tokens = (
        "no token limit" if limits.daily_tokens is None else f"{limits.daily_tokens:,} tokens a day"
    )
    print(
        f"{model}: {limits.daily_requests:,} requests a day, {tokens}, "
        f"spending cap {money(limits.spend_cap_micro_usd)} a month"
    )


def cloud_limits_set(
    settings: Settings,
    model: str,
    *,
    requests: int | None,
    tokens: int | None,
    no_token_limit: bool,
    spend_cap: str | None,
) -> int:
    if requests is None and tokens is None and not no_token_limit and spend_cap is None:
        print("Nothing to change: give --requests, --tokens, --no-token-limit or --spend-cap.")
        return EXIT_BROKEN
    try:
        cap = None if spend_cap is None else _parse_usd(spend_cap)
        with _ledger(settings) as ledger:
            spec = ModelRegistry().get(model)
            limits = ledger.set_limits(
                model,
                daily_requests=requests,
                daily_tokens=tokens,
                no_token_limit=no_token_limit,
                spend_cap_micro_usd=cap,
            )
    except (LLMError, ValueError) as error:
        detail = error.detail if isinstance(error, LLMError) else str(error)
        print(f"Not changed: {detail}", file=sys.stderr)
        return EXIT_BROKEN
    _print_limits(model, limits)
    if limits.daily_requests > spec.free_requests_per_day:
        print(
            f"Above the free tier's {spec.free_requests_per_day:,} requests a day: "
            f"{spec.provider} will refuse the rest as rate limited."
        )
    free_tokens = spec.free_tokens_per_day
    if free_tokens is not None and (
        limits.daily_tokens is None or limits.daily_tokens > free_tokens
    ):
        print(
            f"Above the free tier's {free_tokens:,} tokens a day: "
            f"{spec.provider} will refuse the rest as rate limited."
        )
    if cap:
        print("Syrion uses the free tier only, which charges $0, so the cap matters only once a")
        print("paid tier is added as its own reviewed change (ADR-0023).")
    return EXIT_OK


def cloud_limits_reset(settings: Settings, model: str) -> int:
    try:
        with _ledger(settings) as ledger:
            limits = ledger.reset_limits(model)
    except LLMError as error:
        print(f"Not changed: {error.detail}", file=sys.stderr)
        return EXIT_BROKEN
    _print_limits(model, limits)
    print("These are Syrion's defaults, a tenth below the free tier's limits.")
    return EXIT_OK


@contextmanager
def _stops(settings: Settings) -> Iterator[EmergencyStops]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield EmergencyStops(engine)
    finally:
        engine.dispose()


def _print_in_flight(in_flight: list[InFlight]) -> None:
    if not in_flight:
        return
    print(f"{len(in_flight)} operation(s) were already running and could not be cancelled:")
    for item in in_flight:
        print(f"  {item.approval_id}  {item.tool}  agent {item.agent_id}")


def stop(settings: Settings, reason: str | None) -> int:
    try:
        reason = check_reason(reason)
    except ValueError as error:
        print(f"Not stopped: {error}", file=sys.stderr)
        return EXIT_BROKEN
    with _stops(settings) as stops:
        result = stops.engage("cli", reason)
    if result.already_stopped:
        print(f"Already stopped (stop {result.stop_id}). Nothing new was cancelled.")
    else:
        print(f"EMERGENCY STOP engaged (stop {result.stop_id}).")
        print(f"Cancelled {result.cancelled} pending or approved operation(s).")
    _print_in_flight(result.in_flight)
    print("Nothing can be proposed, approved or run until you resume with a passkey in the")
    print("dashboard. Restarting the runtime does not clear the stop.")
    return EXIT_OK


def status(settings: Settings) -> int:
    with _stops(settings) as stops:
        state = stops.status()
    if state is None:
        print("Running: no emergency stop is active.")
        return EXIT_OK
    print(f"STOPPED since {_when(state.engaged_at)} (stop {state.stop_id}, from {state.source}).")
    if state.reason:
        print(f"  Reason: {state.reason}")
    _print_in_flight(state.in_flight)
    print("Resume with a passkey in the dashboard.")
    return EXIT_OK


@contextmanager
def _local_ai(settings: Settings) -> Iterator[LocalAI]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    local = create_local_ai(settings, engine)
    try:
        yield local
    finally:
        local.close()
        engine.dispose()


def _print_models(local: LocalAI) -> list[str]:
    """The model table with whether each fits now; returns the models that are not installed."""
    listed = local.router.models()
    fits = local.guard.assess_all()
    print(
        f"{'MODEL':<30} {'WHERE':<7}  {'CONTEXT':>7}  {'TOOLS':<5}  {'INSTALLED':<9}  "
        f"{'FITS NOW':<8}  ROLE"
    )
    notes = []
    for item in listed:
        spec = item.spec
        fit = fits[spec.name]
        if spec.cloud:  # "installed" means its API key is set; it uses nothing on this PC
            where, fits_now = "cloud", "-"
            installed = {True: "key set", False: "no key", None: "?"}[item.installed]
        else:
            where = "this PC"
            fits_now = "loaded" if fit.loaded else ("yes" if fit.ok else "NO")
            installed = {True: "yes", False: "NO", None: "?"}[item.installed]
        if not fit.ok:
            notes.append(f"  {spec.name}: {fit.reason}")
        default = "  (default)" if item.default else ""
        tools = "yes" if spec.tools else "no"
        columns = (
            f"{spec.name:<30} {where:<7}  {spec.num_ctx:>7}  {tools:<5}  {installed:<9}  "
            f"{fits_now:<8}"
        )
        print(f"{columns}  {spec.role}{default}")
    if notes:
        print()
        print("Does not fit now:")
        for note in notes:
            print(note)
    return [i.spec.name for i in listed if i.installed is False and not i.spec.cloud]


def models(settings: Settings) -> int:
    with _local_ai(settings) as local:
        health = local.router.health()["ollama"]
        if health.ok:
            print(f"Ollama {health.version or '(unknown version)'} at {settings.ollama_url}")
        else:
            print(f"Ollama is not reachable at {settings.ollama_url}: {health.detail}")
        print()
        missing = _print_models(local)
    if missing:
        print()
        print("Install a missing model with: ollama pull " + " ".join(missing))
    print()
    print("Cloud models need an API key (syrion keys set groq|gemini) and your approval for")
    print("each message, which arrives in a later phase. Until then they are always refused.")
    return EXIT_OK if health.ok else EXIT_UNAVAILABLE


def _gib(value: int) -> str:
    return f"{value / GIB:.1f} GiB"


def _print_snapshot(snapshot: SystemSnapshot) -> None:
    cpu, memory, disk, gpus = snapshot.cpu, snapshot.memory, snapshot.disk, snapshot.gpus
    if isinstance(cpu, Unavailable):
        print(f"{'CPU':<8} unavailable: {cpu.reason}")
    else:
        print(f"{'CPU':<8} {cpu.percent:.0f}% in use, {cpu.cores} logical cores")
    if isinstance(memory, Unavailable):
        print(f"{'RAM':<8} unavailable: {memory.reason}")
    else:
        print(f"{'RAM':<8} {_gib(memory.available_bytes)} free of {_gib(memory.total_bytes)}")
    if isinstance(disk, Unavailable):
        print(f"{'Disk':<8} unavailable: {disk.reason}")
    else:
        free, total = _gib(disk.free_bytes), _gib(disk.total_bytes)
        print(f"{'Disk':<8} {free} free of {total} (data folder {disk.path})")
    if isinstance(gpus, Unavailable):
        print(f"{'GPU':<8} unavailable: {gpus.reason}")
        return
    for gpu in gpus.devices:
        driver = f", driver {gpus.driver}" if gpus.driver else ""
        label = f"GPU {gpu.index}"
        print(f"{label:<8} {gpu.name}{driver}")
        extra = ""
        if gpu.utilization_percent is not None:
            extra += f", load {gpu.utilization_percent}%"
        if gpu.temperature_c is not None:
            extra += f", {gpu.temperature_c} C"
        free, total = _gib(gpu.memory_free_bytes), _gib(gpu.memory_total_bytes)
        used = _gib(gpu.memory_used_bytes)
        print(f"{'':<8} VRAM {free} free of {total} ({used} used){extra}")


def system(settings: Settings) -> int:
    with _local_ai(settings) as local:
        _print_snapshot(local.monitor.snapshot())
        health = local.router.health()["ollama"]
        if not health.ok:
            print(f"{'Ollama':<8} not reachable at {settings.ollama_url}: {health.detail}")
        else:
            loaded = local.guard.loaded_now()
            if loaded is None:
                held = "loaded models unknown"
            elif loaded:
                held = "loaded: " + ", ".join(
                    f"{m.name} ({_gib(m.vram_bytes)} VRAM)" for m in loaded
                )
            else:
                held = "no model loaded"
            print(f"{'Ollama':<8} {health.version or '(unknown version)'}, {held}")
        print()
        _print_models(local)
    return EXIT_OK


def ask(settings: Settings, text: str, *, model: str | None, think: bool) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):  # a Windows console may not encode every reply
        sys.stdout.reconfigure(errors="replace")
    try:
        request = ChatRequest(
            messages=(ChatMessage(role="user", content=text),), model=model, think=think
        )
    except ValueError as error:
        print(f"Not sent: {error}", file=sys.stderr)
        return EXIT_BROKEN
    with _local_ai(settings) as local:
        router = local.router
        try:
            spec = router.registry.get(model)
            print(f"[{spec.name} on {spec.provider}]", file=sys.stderr)
            thinking = False
            usage = None
            for chunk in router.stream(request):
                if chunk.thinking:  # shown with --think; a model that always thinks is just noted
                    if not thinking:
                        print("Thinking: " if think else "(thinking...)", end="", file=sys.stderr)
                        thinking = True
                    if think:
                        print(chunk.thinking, end="", file=sys.stderr, flush=True)
                if chunk.content:
                    if thinking:
                        print("\n", file=sys.stderr)
                        thinking = False
                    print(chunk.content, end="", flush=True)
                for call in chunk.tool_calls:
                    print(f"\n[suggested tool call, not run: {call.name}]", flush=True)
                usage = chunk.usage or usage
            print(flush=True)
        except LLMError as error:
            print(f"\nNo reply ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_UNAVAILABLE
    if usage is not None:
        print(
            f"[{usage.prompt_tokens} + {usage.completion_tokens} tokens, {usage.total_ms} ms]",
            file=sys.stderr,
        )
    return EXIT_OK


def tray(settings: Settings) -> int:
    if sys.platform == "win32":
        return _run_tray(settings)
    print("The tray icon and hotkey are Windows only. Use `syrion stop`.", file=sys.stderr)
    return EXIT_UNAVAILABLE


if sys.platform == "win32":

    def _run_tray(settings: Settings) -> int:
        from syrion_runtime.desktop.tray import (
            TrayAlreadyRunningError,
            TrayApp,
            TrayUnavailableError,
        )

        with _stops(settings) as stops:
            controller = TrayController(stops, dashboard_url=f"http://localhost:{settings.port}/")

            def ready(app: TrayApp) -> None:
                print("Syrion tray running. The tray menu engages the emergency stop.")
                if app.hotkey_registered:
                    print(f"So does {HOTKEY_LABEL}, from any program.")
                else:
                    print(f"{HOTKEY_LABEL} is used by another program, so it is not available.")
                print("Quit from the tray menu or with Ctrl+C.", flush=True)

            app = TrayApp(controller, on_ready=ready)
            try:
                app.run()
            except TrayAlreadyRunningError:
                print("The Syrion tray is already running.", file=sys.stderr)
                return EXIT_BROKEN
            except TrayUnavailableError as error:
                print(f"The tray could not start: {error}", file=sys.stderr)
                return EXIT_UNAVAILABLE
        return EXIT_OK


def tray_main() -> int:
    """``syrion-tray``: the tray with no console, logging to tray.log in the data directory."""
    settings = get_settings()
    ensure_data_dir(settings.data_dir)
    configure_logging(settings.log_level, settings.data_dir / "tray.log")
    return tray(settings)


@contextmanager
def _engine(settings: Settings) -> Iterator[Engine]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield engine
    finally:
        engine.dispose()


def _audit(engine: Engine, event: str, **data: object) -> None:
    with engine.begin() as connection:
        append_event(
            connection,
            ts=int(datetime.now(UTC).timestamp()),
            type=event,
            actor="owner",
            data=dict(data),
        )


def relay_setup(settings: Settings) -> int:
    """A new device token. The old one stops working once the server has the new hash."""
    store = credentials.default_secret_store()
    token = secrets.token_bytes(32)
    try:
        replaced = store.get(relay_config.TOKEN_SECRET) is not None
    except KeyStoreError:
        replaced = True
    try:
        store.set(relay_config.TOKEN_SECRET, Secret(token))
    except KeyStoreError as error:
        print(f"Not saved: {error}", file=sys.stderr)
        return EXIT_BROKEN
    digest = hashlib.sha256(token).hexdigest()
    with _engine(settings) as engine:
        _audit(engine, "relay.token_set", replaced=replaced)
    print(f"{'Replaced' if replaced else 'Saved'} the relay device token in Credential Manager.")
    print("On the server, run this once (it is the token's SHA-256, not the token):")
    print(f"  php bin/relay token {digest}")
    print("Then `syrion relay enable` and restart the runtime.")
    return EXIT_OK


def relay_enable(settings: Settings, url: str | None) -> int:
    with _engine(settings) as engine:
        try:
            config = relay_config.enable(engine, url)
        except relay_config.RelayConfigError as error:
            print(f"Not enabled: {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
        _audit(engine, "relay.enabled", url=config.url)
    print(f"Relay enabled: {config.url}")
    try:
        has_token = credentials.default_secret_store().get(relay_config.TOKEN_SECRET) is not None
    except KeyStoreError:
        has_token = False
    if not has_token:
        print("No device token yet: run `syrion relay setup` first.")
    print("Restart the runtime to connect.")
    return EXIT_OK


def relay_disable(settings: Settings) -> int:
    with _engine(settings) as engine:
        was = relay_config.disable(engine)
        if was:
            _audit(engine, "relay.disabled")
    print(
        "Relay disabled; the runtime stops polling within 30 seconds. Paired devices stay paired."
        if was
        else "The relay was not enabled."
    )
    return EXIT_OK


def relay_status(settings: Settings) -> int:
    with _engine(settings) as engine:
        config = relay_config.load(engine)
        devices = DeviceStore(engine, credentials.default_secret_store(), clock=_utc_now).devices()
    if config is None:
        print("Relay: not set up (`syrion relay setup`, then `syrion relay enable`).")
    else:
        print(f"Relay: {config.url} ({'enabled' if config.enabled else 'disabled'})")
    try:
        has_token = credentials.default_secret_store().get(relay_config.TOKEN_SECRET) is not None
        token = "set" if has_token else "not set"
    except KeyStoreError as error:
        token = f"unreadable ({error})"
    print(f"Device token: {token}")
    print(f"Paired devices: {len(devices)}")
    with _engine(settings) as engine:
        r2 = relay_config.remote_r2(engine)
    print(f"High-risk (R2) approvals from a phone: {'allowed' if r2 else 'refused (PC only)'}")
    return EXIT_OK


def relay_r2(settings: Settings, allow: bool) -> int:
    """Whether a paired phone may approve R2 operations, such as each cloud chat message."""
    with _engine(settings) as engine:
        changed = relay_config.set_remote_r2(engine, allow)
        if changed:
            _audit(engine, "relay.remote_high_risk", allowed=allow)
    if allow:
        print("A paired phone may now approve high-risk (R2) operations, with its passkey.")
        print("Only the site's integrity check guards the page it signs on (ADR-0027).")
    else:
        print("High-risk (R2) approvals are refused from a phone; approve them on this PC.")
    print("Takes effect at once; no restart needed.")
    return EXIT_OK


def relay_check(settings: Settings) -> int:
    """Check the relay's site against the release manifest now, and print the result."""
    with _engine(settings) as engine:
        config = relay_config.load(engine)
    if config is None:
        print("Relay: not set up.", file=sys.stderr)
        return EXIT_BROKEN
    fetcher = Fetcher()
    try:
        monitor = IntegrityMonitor(
            site=config.url, fetcher=fetcher, clock=_utc_now, record=lambda event, data: None
        )
        status = monitor.check()
    finally:
        fetcher.close()
    print(f"Site {config.url}: {status.state.value}")
    if status.commit:
        print(f"Release: {status.commit}")
    if status.detail:
        print(f"Detail: {status.detail}")
    for path in status.files:
        print(f"  differs: {path}")
    print("The running runtime keeps its own result; it checks every 15 minutes.")
    return EXIT_OK if status.state is SiteState.OK else EXIT_BROKEN


def _utc_now() -> datetime:
    return datetime.now(UTC)


def relay_devices(settings: Settings) -> int:
    with _engine(settings) as engine:
        devices = DeviceStore(engine, credentials.default_secret_store(), clock=_utc_now).devices(
            include_revoked=True
        )
    if not devices:
        print("No paired devices. Pair one from the dashboard's Pair page.")
        return EXIT_OK
    for d in devices:
        state = "revoked " + _when(d.revoked_at) if d.revoked_at else "active"
        print(f"{d.id}  {d.label:<24}  paired {_when(d.created_at)}  {state}")
    return EXIT_OK


def relay_revoke(settings: Settings, device: str) -> int:
    with _engine(settings) as engine:
        store = DeviceStore(engine, credentials.default_secret_store(), clock=_utc_now)
        try:
            store.revoke(device)
        except DeviceError:
            print(f"No active device with id {device}.", file=sys.stderr)
            return EXIT_BROKEN
    print("Revoked the device and its passkey. The relay drops it at the runtime's next poll.")
    return EXIT_OK


# -- backups (ADR-0052) --------------------------------------------------------------------------


def _size(value: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024  # type: ignore[assignment]
    return str(value)


def _local(at: datetime) -> str:
    return at.astimezone().strftime("%Y-%m-%d %H:%M")


def backup_set(settings: Settings, path: str) -> int:
    with _engine(settings) as engine:
        roots = [r.path for r in RootStore(engine).active()]
        try:
            folder = backups.set_dir(engine, path, data_dir=settings.data_dir, roots=roots)
        except BackupError as error:
            print(f"Backup folder not set ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print("Backup folder set:")
    print(f"  {folder}")
    print("Only you, SYSTEM and Administrators can open it. Backups are not encrypted.")
    print(f"While Syrion runs it makes one backup a day here and keeps the newest {backups.KEEP}.")
    print("Restart Syrion if it is running, or run `syrion backup create` now.")
    return EXIT_OK


def backup_show(settings: Settings) -> int:
    with _engine(settings) as engine:
        status = BackupService(engine, settings.database_path).status()
    if status["folder"] is None:
        print("No backup folder yet. Choose one with `syrion backup set PATH`.")
        return EXIT_OK
    print(f"Folder: {status['folder']}" + ("" if status["folder_ok"] else "  (not found)"))
    print(f"One backup a day while Syrion runs; the newest {status['keep']} are kept.")
    newest = status["newest"]
    if newest is None:
        print("No backups yet.")
    else:
        made = datetime.fromtimestamp(newest["created_at"], UTC)
        print(f"Newest: {newest['name']}  {_size(newest['bytes'])}  made {_local(made)}")
        count = status["count"]
        plural = "" if count == 1 else "s"
        print(f"In the folder: {count} backup{plural}, {_size(status['total_bytes'])}")
    if status["last_error"]:
        print(f"The last automatic backup failed ({status['last_error']}).")
    if status["stale"]:
        print("Warning: no backup in the last 3 days.")
    return EXIT_OK


def backup_create(settings: Settings) -> int:
    with _engine(settings) as engine:
        service = BackupService(engine, settings.database_path)
        try:
            made = service.run_once(manual=True)
        except BackupError as error:
            print(f"No backup made ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Backup made: {made.path}  ({_size(made.size)})")
    print("Backups made by hand are never deleted by the daily clean-up.")
    return EXIT_OK


def backup_list(settings: Settings) -> int:
    with _engine(settings) as engine:
        folder = backups.get_dir(engine)
    if folder is None:
        print("No backup folder yet. Choose one with `syrion backup set PATH`.")
        return EXIT_OK
    files = backups.listing(folder)
    if not files:
        print(f"No backups in {folder} yet.")
        return EXIT_OK
    for item in files:
        kind = "by hand" if item.manual else "daily"
        print(f"{item.name}  {_size(item.size):>9}  {_local(item.created_at)}  {kind}")
    return EXIT_OK


def _backup_path(settings: Settings, name: str) -> Path:
    """A bare file name means the one in the backup folder."""
    path = Path(name)
    if path.parent == Path(".") and not path.exists():
        with _engine(settings) as engine:
            folder = backups.get_dir(engine)
        if folder is not None:
            return folder / name
    return path


def backup_verify(settings: Settings, name: str) -> int:
    path = _backup_path(settings, name)
    with tempfile.TemporaryDirectory(prefix="syrion-verify-") as work:
        try:
            manifest = backups.verify(path, Path(work))
        except BackupError as error:
            print(f"Backup NOT OK ({error.code}): {error.detail}", file=sys.stderr)
            return EXIT_BROKEN
    print(f"Backup OK: {path}")
    print(f"  made {manifest.created_at} by Syrion {manifest.version}, schema {manifest.schema}")
    print(f"  database {_size(manifest.database_bytes)}, SHA-256 matches, integrity check ok")
    print(
        f"  {manifest.tables.get('audit_events', 0)} audit events, "
        f"{manifest.tables.get('chat_messages', 0)} chat messages"
    )
    return EXIT_OK


def backup_restore(settings: Settings, name: str, *, yes: bool) -> int:
    path = _backup_path(settings, name)
    if backups.runtime_running(settings.host, settings.port):
        print(
            f"Syrion is running (http://{settings.host}:{settings.port}). Close it first with "
            "`syrion runtime quit` (or close its window), then run this again.",
            file=sys.stderr,
        )
        return EXIT_UNAVAILABLE
    print(f"This replaces Syrion's data in {settings.data_dir} with the backup:")
    print(f"  {path}")
    print("The current database is kept beside it as syrion.db.before-restore-<time>.")
    if not yes:
        answer = input("Type RESTORE to continue: ")
        if answer.strip() != "RESTORE":
            print("Nothing was changed.")
            return EXIT_BROKEN
    try:
        restored = backups.restore(
            path,
            data_dir=settings.data_dir,
            upgrade=upgrade_to_head,
            engine_for=create_db_engine,
        )
    except BackupError as error:
        print(f"Not restored ({error.code}): {error.detail}", file=sys.stderr)
        return EXIT_BROKEN
    print(f"Restored the backup made {restored.manifest.created_at}.")
    if restored.kept_as is not None:
        print(f"The database it replaced is kept as {restored.kept_as.name}.")
    print("Next:")
    print("  1. Start Syrion and sign in with your passkey.")
    print("  2. On a new PC, your old passkey may not work: run `syrion passkey enroll` to add")
    print("     one, then revoke the old one with `syrion passkey revoke ID`.")
    print("  3. API keys and the relay are not in backups: run `syrion keys set NAME` and")
    print("     `syrion relay setup` again if you used them, then pair your phone again.")
    return EXIT_OK


def doctor_run(settings: Settings, *, as_json: bool = False) -> int:
    checks = doctor.run_checks(settings)
    if as_json:
        print(json.dumps(doctor.as_json(checks), indent=2))
    else:
        print(doctor.report(checks))
    return EXIT_BROKEN if any(c.state == "fail" for c in checks) else EXIT_OK


# -- running Syrion (ADR-0060) -------------------------------------------------------------------

START_WAIT_S = 60.0
QUIT_WAIT_S = 30.0


def _windows_only(what: str) -> bool:
    if startup.supported():
        return True
    print(f"{what} is Windows only. Run the runtime with `uv run syrion-runtime`.", file=sys.stderr)
    return False


def _running(settings: Settings) -> bool:
    return backups.runtime_running(settings.host, settings.port)


def runtime_status(settings: Settings) -> int:
    address = f"http://localhost:{settings.port}/"
    print(f"Syrion is running: {address}" if _running(settings) else "Syrion is not running.")
    return EXIT_OK


def runtime_start(settings: Settings) -> int:
    if not _windows_only("Starting with no window"):
        return EXIT_UNAVAILABLE
    if _running(settings):
        print(f"Syrion is already running: http://localhost:{settings.port}/")
        return EXIT_OK
    program = startup.program(startup.Places.for_this_user(), "syrion-background")
    if not program.is_file():
        print(f"{program} is missing: run `uv sync` in services/runtime.", file=sys.stderr)
        return EXIT_UNAVAILABLE
    background.launch(program)
    if not background.wait_until(lambda: _running(settings), START_WAIT_S):
        log_file = settings.data_dir / background.LOG_FILE
        print(f"Syrion did not answer within a minute; see {log_file}.", file=sys.stderr)
        return EXIT_BROKEN
    print(f"Syrion is running: http://localhost:{settings.port}/")
    return EXIT_OK


def runtime_quit(settings: Settings) -> int:
    if not _running(settings):
        print("Syrion is not running.")
        return EXIT_OK
    ensure_data_dir(settings.data_dir)
    background.request_quit(settings.data_dir)
    if not background.wait_until(lambda: not _running(settings), QUIT_WAIT_S):
        print(
            "Syrion did not close within 30 seconds. Close its window, or end it in Task Manager.",
            file=sys.stderr,
        )
        return EXIT_BROKEN
    print("Syrion closed.")
    return EXIT_OK


def runtime_restart(settings: Settings) -> int:
    code = runtime_quit(settings)
    return code if code != EXIT_OK else runtime_start(settings)


def startup_show(settings: Settings) -> int:
    if not _windows_only("Start at sign-in"):
        return EXIT_UNAVAILABLE
    places = startup.Places.for_this_user()
    found = startup.present(places)
    if startup.starts_at_sign_in(places):
        print("Syrion starts when you sign in.")
    else:
        print("Syrion does not start at sign-in. Turn it on with `syrion startup on`.")
    for path in found:
        print(f"  {path}")
    return EXIT_OK


def startup_on(settings: Settings) -> int:
    if not _windows_only("Start at sign-in"):
        return EXIT_UNAVAILABLE
    places = startup.Places.for_this_user()
    if missing := startup.missing_programs(places):
        names = ", ".join(p.name for p in missing)
        print(f"Missing {names}: run `uv sync` in services/runtime first.", file=sys.stderr)
        return EXIT_UNAVAILABLE
    with _engine(settings) as engine:
        store = AppsStore(engine)
        preferred, browsers = store.browser(), store.browsers()
    try:
        written = startup.turn_on(
            places,
            port=settings.port,
            browsers=browsers,
            preferred=preferred,
            write=startup.write_lnk,
        )
    except (startup.StartupError, OSError) as error:
        print(f"Not turned on: {error}", file=sys.stderr)
        return EXIT_BROKEN
    for path in written:
        print(f"Added {path}")
    print("Syrion and its tray icon start at your next sign-in; Start > Syrion opens Chat.")
    if not _running(settings):
        print("To start it now: `syrion runtime start`.")
    return EXIT_OK


def startup_off(settings: Settings) -> int:
    if not _windows_only("Start at sign-in"):
        return EXIT_UNAVAILABLE
    removed = startup.turn_off(startup.Places.for_this_user())
    for path in removed:
        print(f"Removed {path}")
    print("Syrion no longer starts at sign-in." if removed else "Nothing to remove.")
    return EXIT_OK


def config_export(settings: Settings, path: str) -> int:
    """Write this PC's settings to a new file (ADR-0061)."""
    target = Path(path).expanduser()
    with _engine(settings) as engine:
        config = config_file.collect(config_file.Stores(engine, settings))
    try:
        config_file.write(target, config)
    except FileExistsError:
        print(
            f"{target} is already there. Choose another name, or delete it first.", file=sys.stderr
        )
        return EXIT_BROKEN
    except OSError as error:
        print(f"Not written: {error}", file=sys.stderr)
        return EXIT_BROKEN
    print(f"Settings written to {target.resolve()}")
    print("It holds folder paths, app names and the relay's address: keep it where you keep")
    print("your backups. " + config_file.SECRETS_NOTE)
    print("On another PC: `syrion config import FILE`, or give it to `syrion setup`.")
    return EXIT_OK


def config_import(settings: Settings, path: str, *, yes: bool) -> int:
    """Show what a settings file would change, ask, then make each change (ADR-0061)."""
    source = Path(path.strip().strip('"')).expanduser().resolve()
    try:
        config = config_file.read(source)
    except config_file.ConfigFileError as error:
        print(f"Not imported: {source}: {error}.", file=sys.stderr)
        return EXIT_BROKEN
    with _engine(settings) as engine:
        stores = config_file.Stores(engine, settings)
        changes = config_file.plan(stores, config)
        todo = [c.apply for c in changes if c.apply is not None]
        made = f", exported {config.exported_at}" if config.exported_at else ""
        print(f"Settings file {source}{made}:")
        for change in changes:
            print(f"  {'+' if change.apply else '='} {change.text}")
        reminders = config_file.reminders(config)
        if reminders:
            print("Not imported, because they need your passkey; turn them on in the dashboard:")
            for line in reminders:
                print(f"  {line}")
        if not todo:
            print("Nothing to change: this PC already has these settings.")
            return EXIT_OK
        print(f"+ is a change ({len(todo)}), = is already so. Nothing is removed or turned off.")
        if not yes:
            try:
                answer = input(f"Make these {len(todo)} changes? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return EXIT_OK
        failed = 0
        for change in changes:
            if change.apply is None:
                continue
            try:
                print(f"  {change.apply()}")
            except config_file.REFUSED as error:
                failed += 1
                detail = getattr(error, "detail", "") or str(error)
                print(f"  Not changed: {change.text}: {detail}", file=sys.stderr)
    print(config_file.SECRETS_NOTE)
    if failed:
        print(f"{failed} of {len(todo)} changes were refused; see above.")
    if _running(settings):
        print("Restart Syrion to use them: `syrion runtime restart`.")
    return EXIT_BROKEN if failed else EXIT_OK


def setup_run(settings: Settings, *, yes: bool) -> int:
    def passkeys() -> int:
        with _passkey_auth(settings) as auth:
            return sum(p.revoked_at is None for p in auth.list_passkeys())

    kit = wizard.Kit(
        restore=lambda name: backup_restore(settings, name, yes=True),
        import_config=lambda path: config_import(settings, path, yes=False),
        voice_setup=lambda: voice_setup(settings, None),
        passkeys=passkeys,
        enroll=lambda: passkey_enroll(settings),
    )
    return wizard.Wizard(settings, kit, yes=yes).run()


def update_run(settings: Settings, *, check: bool, yes: bool) -> int:
    def backup() -> Path:
        with _engine(settings) as engine:
            return BackupService(engine, settings.database_path).run_once(manual=True).path

    kit = updater.Kit(
        data_dir=settings.data_dir,
        backup=backup,
        running=lambda: _running(settings),
        quit=lambda: runtime_quit(settings),
        start=lambda: runtime_start(settings),
        dashboard_built=lambda: settings.dashboard_path is not None,
    )
    return updater.update(kit, check=check, yes=yes)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="syrion", description="Syrion owner tools")
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="audit log tools")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    verify = audit_commands.add_parser("verify", help="check the audit log hash chain")
    verify.add_argument(
        "--database",
        type=Path,
        default=None,
        help="path to syrion.db (default: the runtime's data directory)",
    )
    passkey = commands.add_parser("passkey", help="dashboard passkeys")
    passkey_commands = passkey.add_subparsers(dest="passkey_command", required=True)
    passkey_commands.add_parser("enroll", help="print a one-time code to add a passkey")
    passkey_commands.add_parser("list", help="list passkeys")
    revoke = passkey_commands.add_parser("revoke", help="revoke a passkey and end its sessions")
    revoke.add_argument("passkey_id", help="the id shown by `syrion passkey list`")
    roots = commands.add_parser("roots", help="folders file tools may read")
    roots_commands = roots.add_subparsers(dest="roots_command", required=True)
    add = roots_commands.add_parser("add", help="allow a folder (or forbid one with --restricted)")
    add.add_argument("path", help="an existing folder")
    add.add_argument(
        "--restricted",
        action="store_true",
        help="never readable, even with an approval (for a folder inside an allowed one)",
    )
    roots_list_command = roots_commands.add_parser("list", help="list the active roots")
    roots_list_command.add_argument(
        "--json", action="store_true", help="print the roots as JSON, for scripts"
    )
    remove = roots_commands.add_parser("remove", help="stop using a root")
    remove.add_argument("root_id", help="the id shown by `syrion roots list`")
    vault = commands.add_parser("vault", help="the Obsidian vault the note tools read")
    vault_commands = vault.add_subparsers(dest="vault_command", required=True)
    vault_set_command = vault_commands.add_parser("set", help="use this folder as the vault")
    vault_set_command.add_argument("path", help=r"the vault's folder, such as C:\Vault")
    vault_commands.add_parser("show", help="show the vault and whether its source is on")
    vault_commands.add_parser("clear", help="forget the vault (its roots stay)")
    jobs = commands.add_parser("jobs", help="the Job Finder clone the Jobs page reads")
    jobs_commands = jobs.add_subparsers(dest="jobs_command", required=True)
    jobs_set_command = jobs_commands.add_parser("set", help="use this clone of Job Finder")
    jobs_set_command.add_argument("path", help=r"the clone's folder, such as C:\job-finder")
    jobs_commands.add_parser("show", help="show the clone and whether its source is on")
    jobs_commands.add_parser("clear", help="forget the clone (its files stay)")
    projects = commands.add_parser(
        "projects", help="the folder of code projects that refresh project notes"
    )
    projects_commands = projects.add_subparsers(dest="projects_command", required=True)
    projects_set_command = projects_commands.add_parser(
        "set", help="use this folder of code projects"
    )
    projects_set_command.add_argument(
        "path", help=r"the folder, such as C:\Users\you\Documents\git-project"
    )
    projects_commands.add_parser("show", help="show the folder and whether its source is on")
    projects_commands.add_parser("clear", help="forget the folder (its files stay)")
    imports = commands.add_parser("import", help="bring outside data into the vault")
    import_commands = imports.add_subparsers(dest="import_command", required=True)
    import_chats_command = import_commands.add_parser(
        "chats",
        help=r"a ChatGPT or Claude export ZIP (or Claude's projects or memories ZIP) into "
        r"05_Archive\AI Chats (never overwrites)",
    )
    import_chats_command.add_argument("path", help="the export ZIP, or its conversations.json")
    import_chats_command.add_argument(
        "--dry-run", action="store_true", help="count what would be written, write nothing"
    )
    notes = commands.add_parser("notes", help="backups of notes Syrion changed")
    notes_commands = notes.add_subparsers(dest="notes_command", required=True)
    notes_commands.add_parser("backups", help="list note backups, newest first (kept 30 days)")
    restore = notes_commands.add_parser("restore", help="put a backup back in the vault")
    restore.add_argument("backup_id", help="the id shown by `syrion notes backups`")
    sources = commands.add_parser(
        "sources", help="switch the vault, Job Finder and cloud chat on or off"
    )
    sources_commands = sources.add_subparsers(dest="sources_command")
    sources_commands.add_parser("list", help="show each source and whether it is on")
    for state in ("on", "off"):
        switch = sources_commands.add_parser(state, help=f"switch a source {state}")
        switch.add_argument("name", help="vault, jobs, mail, groq or gemini")
    search = commands.add_parser(
        "search", help="Chat search over your notes, past chats, Job Finder and code projects"
    )
    search_commands = search.add_subparsers(dest="search_command")
    search_commands.add_parser("status", help="show the switches and what the index holds")
    for state in ("on", "off"):
        switch = search_commands.add_parser(state, help=f"switch Chat search {state} for a source")
        switch.add_argument("name", help="vault, chats, jobs, code, mail or phone")
    search_commands.add_parser("rebuild", help="forget the index; Syrion builds it again")
    mail = commands.add_parser("mail", help="the decoy Gmail account, read-only (ADR-0064)")
    mail_commands = mail.add_subparsers(dest="mail_command")
    mail_connect = mail_commands.add_parser(
        "connect", help="sign in to the decoy account in the browser, read-only"
    )
    mail_connect.add_argument(
        "client_file", type=Path, help="the Desktop app client JSON from Google Cloud"
    )
    mail_commands.add_parser(
        "disconnect", help="end the sign-in and delete every message Syrion kept"
    )
    mail_commands.add_parser("status", help="show the account, the last check and the counts")
    mail_keep = mail_commands.add_parser("keep", help="how many days messages are kept (7-365)")
    mail_keep.add_argument("days", type=int)
    calendar = commands.add_parser(
        "calendar", help="the Syrion calendar in the decoy Google account (ADR-0067)"
    )
    calendar_commands = calendar.add_subparsers(dest="calendar_command")
    calendar_connect = calendar_commands.add_parser(
        "connect", help="sign in to the decoy account and make the Syrion calendar there"
    )
    calendar_connect.add_argument(
        "client_file",
        type=Path,
        nargs="?",
        help="the Desktop app client JSON; Mail's client is reused when left out",
    )
    calendar_commands.add_parser("disconnect", help="end the calendar sign-in at Google")
    calendar_commands.add_parser("status", help="show the account and the events")
    voice = commands.add_parser("voice", help="push-to-talk and spoken replies on this PC")
    voice_commands = voice.add_subparsers(dest="voice_command")
    voice_setup_command = voice_commands.add_parser(
        "setup", help="download the speech-to-text model and the voice (pinned, checked)"
    )
    voice_setup_command.add_argument(
        "--model", choices=sorted(WHISPER_MODELS), default=None, help="default: base.en"
    )
    voice_commands.add_parser("status", help="show whether the voice models are installed")
    wake_command = voice_commands.add_parser(
        "wake", help='"Syrion" near the PC opens Chat (off by default; ADR-0058)'
    )
    wake_command.add_argument("switch", choices=("on", "off", "status"))
    stop_command = commands.add_parser(
        "stop", help="emergency stop: cancel pending work and refuse new operations"
    )
    stop_command.add_argument("--reason", default=None, help="a note shown in the dashboard")
    commands.add_parser("status", help="show whether an emergency stop is active")
    commands.add_parser(
        "tray", help=f"Windows: tray icon and {HOTKEY_LABEL} hotkey for the emergency stop"
    )
    commands.add_parser("models", help="list the registered models and whether Ollama has them")
    ask_command = commands.add_parser("ask", help="send one message to the local model")
    ask_command.add_argument("text", help="the message")
    ask_command.add_argument("--model", default=None, help="a registered model (see syrion models)")
    ask_command.add_argument("--think", action="store_true", help="reason first and show it")
    commands.add_parser("system", help="show CPU, RAM, disk and GPU now, and which models fit")
    keys = commands.add_parser(
        "keys", help="cloud API keys and the GitHub token in Windows Credential Manager"
    )
    keys_commands = keys.add_subparsers(dest="keys_command", required=True)
    keys_set_command = keys_commands.add_parser("set", help="save a key (asked for, never shown)")
    keys_set_command.add_argument("provider", choices=PROVIDERS)
    keys_commands.add_parser("list", help="show which keys are set (never the keys)")
    keys_remove_command = keys_commands.add_parser("remove", help="delete a saved key")
    keys_remove_command.add_argument("provider", choices=PROVIDERS)
    cloud = commands.add_parser("cloud", help="cloud models: daily limits and spending caps")
    cloud_commands = cloud.add_subparsers(dest="cloud_command", required=True)
    limits = cloud_commands.add_parser(
        "limits", help="show the limits and today's use; `set` or `reset` to change them"
    )
    limits_commands = limits.add_subparsers(dest="limits_command")
    cloud_models = [m.name for m in ModelRegistry().all() if m.cloud]
    limits_set = limits_commands.add_parser("set", help="change a model's limits")
    limits_set.add_argument("model", choices=cloud_models)
    limits_set.add_argument("--requests", type=int, help="requests in 24 hours")
    tokens_group = limits_set.add_mutually_exclusive_group()
    tokens_group.add_argument("--tokens", type=int, help="tokens (prompt and reply) in 24 hours")
    tokens_group.add_argument(
        "--no-token-limit", action="store_true", help="count requests only, not tokens"
    )
    limits_set.add_argument(
        "--spend-cap", help="most a month may be charged, in dollars (the free tier charges $0)"
    )
    limits_reset = limits_commands.add_parser("reset", help="go back to Syrion's defaults")
    limits_reset.add_argument("model", choices=cloud_models)
    relay = commands.add_parser("relay", help="reach Syrion from a phone through the relay")
    relay_commands = relay.add_subparsers(dest="relay_command", required=True)
    relay_commands.add_parser("setup", help="make the device token and print its hash")
    relay_enable_command = relay_commands.add_parser("enable", help="start using the relay")
    relay_enable_command.add_argument(
        "--url",
        default=None,
        help=f"the relay's https address (default {relay_config.DEFAULT_URL})",
    )
    relay_commands.add_parser("disable", help="stop using the relay")
    relay_commands.add_parser("status", help="show the relay settings")
    relay_commands.add_parser("devices", help="list paired devices")
    relay_revoke_command = relay_commands.add_parser("revoke", help="unpair a device")
    relay_revoke_command.add_argument("device", help="the id shown by `syrion relay devices`")
    relay_r2_command = relay_commands.add_parser(
        "r2", help="whether a phone may approve high-risk (R2) operations (default: deny)"
    )
    relay_r2_command.add_argument("choice", choices=["allow", "deny"])
    relay_commands.add_parser("check", help="check the relay's site against the release now")
    backup = commands.add_parser("backup", help="backups of Syrion's own data (ADR-0052)")
    backup_commands = backup.add_subparsers(dest="backup_command")
    backup_set_command = backup_commands.add_parser("set", help="choose the backup folder")
    backup_set_command.add_argument("path", help=r"a full path, for example H:\Syrion-backups")
    backup_commands.add_parser("show", help="show the folder and the newest backup")
    backup_commands.add_parser("create", help="make a backup now (never deleted by the clean-up)")
    backup_commands.add_parser("list", help="list the backups in the folder, newest first")
    backup_verify_command = backup_commands.add_parser("verify", help="check a backup")
    backup_verify_command.add_argument("file", help="a backup's file name or full path")
    backup_restore_command = backup_commands.add_parser(
        "restore", help="replace Syrion's data with a backup (Syrion must be closed)"
    )
    backup_restore_command.add_argument("file", help="a backup's file name or full path")
    backup_restore_command.add_argument(
        "--yes", action="store_true", help="do not ask to type RESTORE"
    )
    doctor_command = commands.add_parser(
        "doctor", help="check everything Syrion needs and how to fix what is missing"
    )
    doctor_command.add_argument("--json", action="store_true", help="print the checks as JSON")
    config = commands.add_parser("config", help="settings as a file, to keep or take to another PC")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    config_export_command = config_commands.add_parser(
        "export", help="write this PC's settings to a new JSON file (no secrets)"
    )
    config_export_command.add_argument("file", help="the file to write, e.g. syrion-config.json")
    config_import_command = config_commands.add_parser(
        "import", help="show what a settings file changes, then make the changes"
    )
    config_import_command.add_argument("file", help="a file from `syrion config export`")
    config_import_command.add_argument(
        "--yes", action="store_true", help="make the changes without asking"
    )
    setup_command = commands.add_parser("setup", help="set Syrion up on this PC, step by step")
    setup_command.add_argument(
        "--yes", action="store_true", help="take every default; skip questions that need a path"
    )
    update_command = commands.add_parser(
        "update", help="get the latest Syrion from GitHub, with a backup first"
    )
    update_command.add_argument(
        "--check", action="store_true", help="only show what is new; change nothing"
    )
    update_command.add_argument("--yes", action="store_true", help="update without asking")
    startup_command = commands.add_parser(
        "startup", help="start Syrion and its tray at sign-in, with a Start menu entry"
    )
    startup_command.add_argument("switch", nargs="?", choices=("on", "off", "show"), default="show")
    runtime_command = commands.add_parser(
        "runtime", help="start the runtime with no window, or close it (not the emergency stop)"
    )
    runtime_command.add_argument("action", choices=("start", "quit", "restart", "status"))
    apps = commands.add_parser("apps", help="apps Chat may open by name")
    apps_commands = apps.add_subparsers(dest="apps_command", required=True)
    apps_add_command = apps_commands.add_parser("add", help="let Chat open an app by name")
    apps_add_command.add_argument("name", help='what you will call it, for example "VS Code"')
    apps_add_command.add_argument("path", help="the program (.exe) or its shortcut (.lnk)")
    apps_commands.add_parser("list", help="the apps Chat may open")
    apps_remove_command = apps_commands.add_parser("remove", help="take an app off the list")
    apps_remove_command.add_argument("name")
    apps_site_command = apps_commands.add_parser("add-site", help="let Chat open a website by name")
    apps_site_command.add_argument("name", help='what you will call it, for example "YouTube"')
    apps_site_command.add_argument("url", help="its address, for example youtube.com")
    apps_file_command = apps_commands.add_parser(
        "add-file", help="let Chat open a document or folder by name"
    )
    apps_file_command.add_argument("name", help='what you will call it, for example "Budget"')
    apps_file_command.add_argument("path", help="the document or folder's full path")
    apps_browser_command = apps_commands.add_parser(
        "browser", help="show or choose the browser websites open in"
    )
    apps_browser_command.add_argument(
        "browser", nargs="?", choices=["default", "chrome", "edge", "firefox"]
    )
    apps_find_command = apps_commands.add_parser("find", help="find Start menu shortcuts")
    apps_find_command.add_argument("text", help="part of the app's name")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit" and args.audit_command == "verify":
        database = args.database or get_settings().database_path
        return audit_verify(database)
    if args.command == "passkey":
        settings = get_settings()
        if args.passkey_command == "enroll":
            return passkey_enroll(settings)
        if args.passkey_command == "list":
            return passkey_list(settings)
        if args.passkey_command == "revoke":
            return passkey_revoke(settings, args.passkey_id)
    if args.command == "roots":
        settings = get_settings()
        if args.roots_command == "add":
            return roots_add(settings, args.path, restricted=args.restricted)
        if args.roots_command == "list":
            return roots_list(settings, as_json=args.json)
        if args.roots_command == "remove":
            return roots_remove(settings, args.root_id)
    if args.command == "vault":
        settings = get_settings()
        if args.vault_command == "set":
            return vault_set(settings, args.path)
        if args.vault_command == "show":
            return vault_show(settings)
        if args.vault_command == "clear":
            return vault_clear(settings)
    if args.command == "jobs":
        settings = get_settings()
        if args.jobs_command == "set":
            return jobs_set(settings, args.path)
        if args.jobs_command == "show":
            return jobs_show(settings)
        return jobs_clear(settings)
    if args.command == "projects":
        settings = get_settings()
        if args.projects_command == "set":
            return projects_set(settings, args.path)
        if args.projects_command == "show":
            return projects_show(settings)
        return projects_clear(settings)
    if args.command == "import":
        return import_chats(get_settings(), args.path, dry_run=args.dry_run)
    if args.command == "notes":
        settings = get_settings()
        if args.notes_command == "backups":
            return notes_backups(settings)
        return notes_restore(settings, args.backup_id)
    if args.command == "sources":
        settings = get_settings()
        if args.sources_command in (None, "list"):
            return sources_list(settings)
        return sources_switch(settings, args.name, on=args.sources_command == "on")
    if args.command == "search":
        settings = get_settings()
        if args.search_command in (None, "status"):
            return search_status(settings)
        if args.search_command == "rebuild":
            return search_rebuild(settings)
        return search_switch(settings, args.name, on=args.search_command == "on")
    if args.command == "mail":
        return mail_command(args)
    if args.command == "calendar":
        return calendar_command(args)
    if args.command == "voice":
        settings = get_settings()
        if args.voice_command == "setup":
            return voice_setup(settings, args.model)
        if args.voice_command == "wake":
            return voice_wake(settings, args.switch)
        return voice_status(settings)
    if args.command == "backup":
        settings = get_settings()
        if args.backup_command == "set":
            return backup_set(settings, args.path)
        if args.backup_command == "create":
            return backup_create(settings)
        if args.backup_command == "list":
            return backup_list(settings)
        if args.backup_command == "verify":
            return backup_verify(settings, args.file)
        if args.backup_command == "restore":
            return backup_restore(settings, args.file, yes=args.yes)
        return backup_show(settings)
    if args.command == "doctor":
        return doctor_run(get_settings(), as_json=args.json)
    if args.command == "setup":
        return setup_run(get_settings(), yes=args.yes)
    if args.command == "update":
        return update_run(get_settings(), check=args.check, yes=args.yes)
    if args.command == "config":
        if args.config_command == "export":
            return config_export(get_settings(), args.file)
        return config_import(get_settings(), args.file, yes=args.yes)
    if args.command == "startup":
        return {"on": startup_on, "off": startup_off, "show": startup_show}[args.switch](
            get_settings()
        )
    if args.command == "runtime":
        actions = {
            "start": runtime_start,
            "quit": runtime_quit,
            "restart": runtime_restart,
            "status": runtime_status,
        }
        return actions[args.action](get_settings())
    if args.command == "apps":
        if args.apps_command == "find":
            return apps_find(args.text)
        settings = get_settings()
        if args.apps_command == "add":
            return apps_add(settings, args.name, args.path)
        if args.apps_command == "remove":
            return apps_remove(settings, args.name)
        if args.apps_command == "add-file":
            return apps_add_file(settings, args.name, args.path)
        if args.apps_command == "add-site":
            return apps_add_site(settings, args.name, args.url)
        if args.apps_command == "browser":
            return apps_browser(settings, args.browser)
        return apps_list(settings)
    if args.command == "stop":
        return stop(get_settings(), args.reason)
    if args.command == "status":
        return status(get_settings())
    if args.command == "tray":
        settings = get_settings()
        if sys.platform == "win32":
            configure_logging(settings.log_level)
        return tray(settings)
    if args.command == "models":
        return models(get_settings())
    if args.command == "ask":
        return ask(get_settings(), args.text, model=args.model, think=args.think)
    if args.command == "system":
        return system(get_settings())
    if args.command == "keys":
        if args.keys_command == "set":
            return keys_set(get_settings(), args.provider)
        if args.keys_command == "list":
            return keys_list()
        if args.keys_command == "remove":
            return keys_remove(get_settings(), args.provider)
    if args.command == "cloud" and args.cloud_command == "limits":
        settings = get_settings()
        if args.limits_command == "set":
            return cloud_limits_set(
                settings,
                args.model,
                requests=args.requests,
                tokens=args.tokens,
                no_token_limit=args.no_token_limit,
                spend_cap=args.spend_cap,
            )
        if args.limits_command == "reset":
            return cloud_limits_reset(settings, args.model)
        return cloud_limits_show(settings)
    if args.command == "relay":
        settings = get_settings()
        if args.relay_command == "setup":
            return relay_setup(settings)
        if args.relay_command == "enable":
            return relay_enable(settings, args.url)
        if args.relay_command == "disable":
            return relay_disable(settings)
        if args.relay_command == "status":
            return relay_status(settings)
        if args.relay_command == "devices":
            return relay_devices(settings)
        if args.relay_command == "revoke":
            return relay_revoke(settings, args.device)
        if args.relay_command == "r2":
            return relay_r2(settings, args.choice == "allow")
        if args.relay_command == "check":
            return relay_check(settings)
    return EXIT_UNAVAILABLE  # pragma: no cover - argparse rejects anything else


if __name__ == "__main__":
    sys.exit(main())
