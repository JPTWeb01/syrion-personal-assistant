"""The note tools: reading the vault (ADR-0029) and changing it (ADR-0030), through the gateway.

Both are R0. Every check that needs only the path runs when the operation is proposed and again on
the frozen operation before it runs: the vault is set, the vault source is on, the target is inside
the vault, not under a dot-folder or a RESTRICTED folder, and the path policy allows it. The checks
that need a note's text (frontmatter, secret patterns) run inside the executor, after the approval
is consumed; a RESTRICTED note is refused there and nothing of it is returned (S-14).

Notes are text shown to the owner. Links inside them are never followed, embedded files are never
read, and in this part nothing a note says reaches a model (S-10).

obsidian.create_note, obsidian.edit_note and obsidian.move_note are R1 and approved only on the PC.
Their parameters are exactly what is written: the whole text of a new note, or for an edit the
pieces to replace and the SHA-256 of the note they were taken from. An edit is refused with
``changed`` if the note no longer has that hash (Syncthing brought a change from the phone, say),
and the note's bytes are backed up outside the vault before it is replaced. A move never replaces
a note. Nothing writes into a RESTRICTED or hidden folder, changes a RESTRICTED note, or writes text
that would make a note RESTRICTED (a secret, or ``classification: restricted``).

The imported chats' folders (ADR-0034) need their own source on too: while one is off, a note in it
is refused with ``source_off`` and a search walks past the folder.

obsidian.read_inbox (ADR-0038) is R0 and approved only on the PC: it reads the name and opening
text of up to ``SORT_NOTES`` notes directly in ``00_Inbox/Mobile`` (RESTRICTED ones skipped) and
lists the folders a note may be moved to, two levels deep, never a hidden, RESTRICTED, inbox,
template, attachment or imported-chats folder. The notes agent hands that to the local model to
suggest a folder for each; every move is still its own obsidian.move_note card.
"""

from __future__ import annotations

import itertools
import os
import re
from typing import Any

from syrion_runtime.canonical import sha256_hex
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.sources import Sources
from syrion_runtime.tools import fs
from syrion_runtime.tools.note_backups import Backup, NoteBackups
from syrion_runtime.tools.paths import FileRefused, PathPolicy
from syrion_runtime.tools.vault import (
    ARCHIVE_SOURCES,
    CHATS_FOLDER,
    NoteClass,
    Vault,
    VaultStore,
    archive_source,
    content_class,
    hidden_name,
    restricted_name,
)

READ_TOOL = "obsidian.read_note"
SEARCH_TOOL = "obsidian.search"
CREATE_TOOL = "obsidian.create_note"
EDIT_TOOL = "obsidian.edit_note"
MOVE_TOOL = "obsidian.move_note"
READ_INBOX_TOOL = "obsidian.read_inbox"
WRITE_TOOLS = frozenset({CREATE_TOOL, EDIT_TOOL, MOVE_TOOL})
SOURCE = "vault"

READ_LIMIT = 1024 * 1024  # bytes per note
QUERY_MAX = 200  # characters
MAX_NOTES = 5000  # notes a search may open
MAX_FOLDER_ENTRIES = 2000  # entries listed per folder
MAX_TOTAL_BYTES = 64 * 1024 * 1024  # bytes a search may read in all
MAX_RESULTS = 50
LINES_PER_NOTE = 3
LINE_CHARS = 200
NOTE_SUFFIX = ".md"
WRITE_CHARS = 40_000  # characters a create or an edit may carry in all (the card's limit is 64 KiB)
MAX_EDITS = 50
SHA256 = re.compile(r"^[0-9a-f]{64}$")
INBOX = ("00_Inbox", "Mobile")  # the phone inbox, below the vault
SORT_NOTES = 15  # notes read for one sort
SORT_CHARS = 1_000  # characters of each note's opening text
MAX_DESTINATIONS = 60  # folders offered as destinations
SKIPPED_LABELS = frozenset({"templates", "template", "attachments", "attachment", "assets"})
_NUMBER = re.compile(r"^\d+[_\s.-]+")


class NoteRefused(ValueError):  # noqa: N818 - a refusal, like FileRefused
    """A note tool refused. ``code`` is stable; the detail never quotes a note's content."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def check_query(params: dict[str, Any]) -> str:
    if set(params) != {"query"}:
        raise NoteRefused("invalid_params", "this tool takes one parameter, query")
    query = params["query"]
    if not isinstance(query, str) or not 1 <= len(query) <= QUERY_MAX:
        raise NoteRefused("invalid_params", f"the query is 1 to {QUERY_MAX} characters")
    if not query.isprintable() or not query.strip():
        raise NoteRefused("invalid_params", "the query is one line of text")
    return query


def _text_param(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise NoteRefused("invalid_params", f"{name} is text")
    if "\r" in value:
        raise NoteRefused("invalid_params", f"{name} uses \\n line breaks only")
    return value


def check_create(params: dict[str, Any]) -> str:
    if set(params) != {"text"}:
        raise NoteRefused("invalid_params", "this tool takes one parameter, text")
    text = _text_param(params["text"], "text")
    if len(text) > WRITE_CHARS:
        raise NoteRefused("too_large", f"a new note is at most {WRITE_CHARS} characters")
    if content_class(text) is NoteClass.RESTRICTED:
        raise NoteRefused("restricted", "the text would make the note RESTRICTED")
    return text


def check_edit(params: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    if set(params) != {"sha256", "edits"}:
        raise NoteRefused("invalid_params", "this tool takes sha256 and edits")
    sha = params["sha256"]
    if not isinstance(sha, str) or not SHA256.match(sha):
        raise NoteRefused("invalid_params", "sha256 is 64 lowercase hex digits")
    raw = params["edits"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EDITS:
        raise NoteRefused("invalid_params", f"edits is a list of 1 to {MAX_EDITS} changes")
    edits: list[tuple[str, str]] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"old", "new"}:
            raise NoteRefused("invalid_params", "each change has old and new")
        old = _text_param(item["old"], "old")
        new = _text_param(item["new"], "new")
        if old == new:
            raise NoteRefused("invalid_params", "a change must change something")
        if not old and len(raw) > 1:
            raise NoteRefused("invalid_params", "an empty old fills an empty note, on its own")
        edits.append((old, new))
    if sum(len(old) + len(new) for old, new in edits) > WRITE_CHARS:
        raise NoteRefused("too_large", f"the changes are at most {WRITE_CHARS} characters")
    if any(content_class(new) is NoteClass.RESTRICTED for _, new in edits if new):
        raise NoteRefused("restricted", "the text would make the note RESTRICTED")
    return sha, edits


def apply_edits(text: str, edits: list[tuple[str, str]]) -> str:
    """Each old must appear exactly once in text; all are replaced at once. Order doesn't matter."""
    if len(edits) == 1 and not edits[0][0]:
        if text:
            raise NoteRefused("edit_mismatch", "the note is no longer empty")
        return edits[0][1]
    spans: list[tuple[int, int, str]] = []
    for old, new in edits:
        start = text.find(old)
        if start < 0:
            raise NoteRefused("edit_mismatch", "a part to change is no longer in the note")
        if text.find(old, start + 1) >= 0:
            raise NoteRefused("edit_ambiguous", "a part to change appears more than once")
        spans.append((start, start + len(old), new))
    spans.sort()
    for before, after in itertools.pairwise(spans):
        if before[1] > after[0]:
            raise NoteRefused("edit_overlap", "two changes overlap")
    parts: list[str] = []
    position = 0
    for start, end, new in spans:
        parts += [text[position:start], new]
        position = end
    parts.append(text[position:])
    return "".join(parts)


def decode_note(data: bytes) -> tuple[str, bool, bool]:
    """The text with "\\n" line breaks, and whether the file had a BOM and "\\r\\n" breaks."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NoteRefused("not_text", "the note is not UTF-8 text") from None
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), data.startswith(b"\xef\xbb\xbf"), crlf


def encode_note(text: str, *, bom: bool, crlf: bool) -> bytes:
    """Back to the file's own form, so an edit doesn't change every line ending."""
    if crlf:
        text = text.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def _relative(names: tuple[str, ...]) -> str:
    return "/".join(names)


def _clip(line: str) -> str:
    line = line.strip()
    return line if len(line) <= LINE_CHARS else line[: LINE_CHARS - 1] + "…"


def note_tools(
    policy: PathPolicy,
    vaults: VaultStore,
    sources: Sources,
    backups: NoteBackups | None = None,
) -> list[ToolSpec]:
    """The read tools, and the write tools when there is somewhere to keep backups."""
    flavour = policy.flavour

    def common(target: str, *, folder: bool) -> tuple[Vault, tuple[str, ...]]:
        vault = vaults.get()
        if vault is None:
            raise NoteRefused("no_vault", "run `syrion vault set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise NoteRefused("source_off", "vault notes are switched off in Settings")
        names = vaults.relative(vault, target)
        if names is None:
            raise NoteRefused("outside_vault", "not inside the vault")
        archive = archive_source(names)
        if archive is not None and not sources.enabled(archive):
            raise NoteRefused(
                "source_off", f"{ARCHIVE_SOURCES[archive]} chats are switched off in Settings"
            )
        if any(hidden_name(n) for n in names):
            raise NoteRefused("hidden", "inside a hidden folder")
        if vaults.folder_restricted(vault, target, folder=folder):
            raise NoteRefused("restricted", "inside a RESTRICTED folder")
        policy.check(target)  # RESTRICTED roots, runtime data, the roots themselves
        return vault, names

    # -- read one note ------------------------------------------------------------------------

    def validate_read(operation: OperationFields) -> None:
        if operation.params:
            raise NoteRefused("invalid_params", "this tool takes no parameters")
        _, names = common(operation.target, folder=False)
        if not names or not names[-1].casefold().endswith(NOTE_SUFFIX):
            raise NoteRefused("not_a_note", "open a .md note")
        fs.check_file(operation.target)

    def execute_read(operation: OperationRequest) -> dict[str, Any]:
        _, names = common(operation.target, folder=False)
        data = fs.read_file(operation.target, READ_LIMIT)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise NoteRefused("not_text", "the note is not UTF-8 text") from None
        classification = content_class(text)
        if classification is NoteClass.RESTRICTED:
            raise NoteRefused("restricted", "the note is RESTRICTED")
        return {
            "path": _relative(names),
            "classification": classification.value,
            "bytes": len(data),
            "sha256": sha256_hex(data),
            "text": text,
        }

    # -- search ---------------------------------------------------------------------------------

    def validate_search(operation: OperationFields) -> None:
        check_query(operation.params)
        common(operation.target, folder=True)
        fs.check_directory(operation.target)

    def skip_folder(vault: Vault, path: str, name: str) -> bool:
        if hidden_name(name) or restricted_name(name) or policy.hidden(path):
            return True
        try:
            policy.check(path)
        except FileRefused:
            return True
        names = vaults.relative(vault, path)
        if names is None:
            return True
        archive = archive_source(names)
        return archive is not None and not sources.enabled(archive)

    def execute_search(operation: OperationRequest) -> dict[str, Any]:
        vault, top = common(operation.target, folder=True)
        needle = check_query(operation.params).strip().casefold()
        results: list[dict[str, Any]] = []
        searched = 0
        read_bytes = 0
        truncated = False
        pending = [operation.target]
        while pending:
            folder = pending.pop()
            try:
                entries, cut = fs.list_directory(folder, MAX_FOLDER_ENTRIES)
            except FileRefused:
                continue  # moved, a link, or gone since it was listed
            truncated = truncated or cut
            folders: list[str] = []
            for entry in sorted(entries, key=lambda e: e.name.casefold()):
                path = flavour.join(folder, entry.name)
                if entry.kind == "directory":
                    if not skip_folder(vault, path, entry.name):
                        folders.append(path)
                    continue
                if (
                    entry.kind != "file"
                    or hidden_name(entry.name)
                    or not entry.name.casefold().endswith(NOTE_SUFFIX)
                ):
                    continue
                if searched >= MAX_NOTES or len(results) >= MAX_RESULTS:
                    truncated = True
                    pending.clear()
                    break
                if entry.size is not None and read_bytes + entry.size > MAX_TOTAL_BYTES:
                    truncated = True
                    pending.clear()
                    break
                try:
                    data = fs.read_file(path, READ_LIMIT)
                    text = data.decode("utf-8-sig")
                except (FileRefused, UnicodeDecodeError):
                    continue  # too large, a link, not text: left out, as a listing would
                searched += 1
                read_bytes += len(data)
                classification = content_class(text)
                if classification is NoteClass.RESTRICTED:
                    continue  # skipped without a trace
                name_match = needle in entry.name.casefold()
                lines = [
                    {"line": number, "text": _clip(line)}
                    for number, line in enumerate(text.splitlines(), start=1)
                    if needle in line.casefold()
                ][:LINES_PER_NOTE]
                if name_match or lines:
                    names = vaults.relative(vault, path) or ()
                    results.append(
                        {
                            "path": _relative(names),
                            "classification": classification.value,
                            "name_match": name_match,
                            "lines": lines,
                        }
                    )
            # Depth first, in name order.
            pending.extend(reversed(folders))
        return {
            "folder": _relative(top),
            "results": results,
            "notes_searched": searched,
            "truncated": truncated,
        }

    # -- the phone inbox, for sorting (ADR-0038) -------------------------------------------------

    def inbox_target(target: str) -> tuple[Vault, tuple[str, ...]]:
        vault, names = common(target, folder=True)
        if tuple(n.casefold() for n in names) != tuple(n.casefold() for n in INBOX):
            raise NoteRefused("not_the_inbox", "only " + "/".join(INBOX) + " is sorted")
        return vault, names

    def validate_read_inbox(operation: OperationFields) -> None:
        if operation.params:
            raise NoteRefused("invalid_params", "this tool takes no parameters")
        inbox_target(operation.target)
        fs.check_directory(operation.target)

    def destination(vault: Vault, path: str, name: str) -> bool:
        """Whether a folder may be offered as somewhere to move a note."""
        if skip_folder(vault, path, name) or vaults.folder_restricted(vault, path, folder=True):
            return False
        names = vaults.relative(vault, path) or ()
        if names and names[0].casefold() == INBOX[0].casefold():
            return False
        if len(names) >= 2 and tuple(n.casefold() for n in names[:2]) == tuple(
            n.casefold() for n in CHATS_FOLDER
        ):
            return False
        return _NUMBER.sub("", name).strip().casefold() not in SKIPPED_LABELS

    def destinations(vault: Vault) -> tuple[list[str], bool]:
        found: list[str] = []
        cut = False
        level = [vault.path]
        for _ in range(2):
            below: list[str] = []
            for folder in level:
                try:
                    entries, more = fs.list_directory(folder, MAX_FOLDER_ENTRIES)
                except FileRefused:
                    continue
                cut = cut or more
                for entry in sorted(entries, key=lambda e: e.name.casefold()):
                    if entry.kind != "directory":
                        continue
                    path = flavour.join(folder, entry.name)
                    if not destination(vault, path, entry.name):
                        continue
                    if len(found) >= MAX_DESTINATIONS:
                        return found, True
                    found.append(_relative(vaults.relative(vault, path) or ()))
                    below.append(path)
            level = below
        return found, cut

    def execute_read_inbox(operation: OperationRequest) -> dict[str, Any]:
        vault, names = inbox_target(operation.target)
        entries, cut = fs.list_directory(operation.target, MAX_FOLDER_ENTRIES)
        notes: list[dict[str, Any]] = []
        skipped = 0
        more = cut
        for entry in sorted(entries, key=lambda e: e.name.casefold()):
            if (
                entry.kind != "file"
                or hidden_name(entry.name)
                or not entry.name.casefold().endswith(NOTE_SUFFIX)
            ):
                continue
            if len(notes) >= SORT_NOTES:
                more = True
                break
            path = flavour.join(operation.target, entry.name)
            try:
                text = fs.read_file(path, READ_LIMIT).decode("utf-8-sig")
            except (FileRefused, UnicodeDecodeError):
                skipped += 1
                continue
            if content_class(text) is NoteClass.RESTRICTED:
                skipped += 1  # never shown, never given to the model
                continue
            notes.append(
                {
                    "path": _relative((*names, entry.name)),
                    "name": entry.name[: -len(NOTE_SUFFIX)],
                    "text": text[:SORT_CHARS],
                }
            )
        folders, folders_cut = destinations(vault)
        return {
            "folder": _relative(names),
            "notes": notes,
            "skipped": skipped,
            "more": more,
            "folders": folders,
            "folders_more": folders_cut,
        }

    # -- write (ADR-0030) -----------------------------------------------------------------------

    def note_target(target: str) -> tuple[str, ...]:
        _, names = common(target, folder=False)
        if not names or not names[-1].casefold().endswith(NOTE_SUFFIX):
            raise NoteRefused("not_a_note", "a .md note")
        return names

    def validate_create(operation: OperationFields) -> None:
        check_create(operation.params)
        note_target(operation.target)
        if os.path.lexists(operation.target):
            raise NoteRefused("exists", "a note with that name exists")

    def execute_create(operation: OperationRequest) -> dict[str, Any]:
        text = check_create(operation.params)
        names = note_target(operation.target)
        data = text.encode("utf-8")
        fs.write_new_file(operation.target, data)
        return {"path": _relative(names), "bytes": len(data), "sha256": sha256_hex(data)}

    def validate_edit(operation: OperationFields) -> None:
        check_edit(operation.params)
        note_target(operation.target)
        fs.check_file(operation.target)

    def execute_edit(operation: OperationRequest) -> dict[str, Any]:
        if backups is None:  # never registered without them
            raise NoteRefused("no_backups", "the runtime has nowhere to keep backups")
        sha, edits = check_edit(operation.params)
        names = note_target(operation.target)
        data = fs.read_file(operation.target, READ_LIMIT)
        if sha256_hex(data) != sha:
            raise NoteRefused("changed", "the note changed since it was read; open it again")
        text, bom, crlf = decode_note(data)
        if content_class(text) is NoteClass.RESTRICTED:
            raise NoteRefused("restricted", "the note is RESTRICTED")
        changed = apply_edits(text, edits)
        if content_class(changed) is NoteClass.RESTRICTED:
            raise NoteRefused("restricted", "the change would make the note RESTRICTED")
        new = encode_note(changed, bom=bom, crlf=crlf)
        if len(new) > READ_LIMIT:
            raise NoteRefused("too_large", f"a note is at most {READ_LIMIT} bytes")
        backup = backups.save(_relative(names), data)
        fs.replace_file(operation.target, new, sha, READ_LIMIT)
        return {
            "path": _relative(names),
            "bytes": len(new),
            "sha256": sha256_hex(new),
            "backup": backup.id,
        }

    def check_move(params: dict[str, Any]) -> str:
        if set(params) != {"to"} or not isinstance(params["to"], str):
            raise NoteRefused("invalid_params", "this tool takes one parameter, to")
        return params["to"]

    def validate_move(operation: OperationFields) -> None:
        destination = check_move(operation.params)
        note_target(operation.target)
        note_target(destination)
        if destination == operation.target:
            raise NoteRefused("invalid_params", "the note is already there")
        fs.check_file(operation.target)
        same = flavour.key(destination) == flavour.key(operation.target)  # a change of case
        if not same and os.path.lexists(destination):
            raise NoteRefused("exists", "a note with that name exists")

    def execute_move(operation: OperationRequest) -> dict[str, Any]:
        destination = check_move(operation.params)
        names = note_target(operation.target)
        to = note_target(destination)
        text, _, _ = decode_note(fs.read_file(operation.target, READ_LIMIT))
        if content_class(text) is NoteClass.RESTRICTED:
            raise NoteRefused("restricted", "the note is RESTRICTED")
        fs.move_file(operation.target, destination)
        return {"from": _relative(names), "to": _relative(to)}

    tools = [
        ToolSpec(
            READ_TOOL,
            RiskTier.R0,
            reversible=True,
            validate=validate_read,
            execute=execute_read,
        ),
        ToolSpec(
            SEARCH_TOOL,
            RiskTier.R0,
            reversible=True,
            validate=validate_search,
            execute=execute_search,
        ),
    ]
    if backups is None:
        return tools
    return [
        *tools,
        # Reading the inbox only leads to moves, so it comes with the write tools (ADR-0038).
        ToolSpec(
            READ_INBOX_TOOL,
            RiskTier.R0,
            reversible=True,
            validate=validate_read_inbox,
            execute=execute_read_inbox,
            local_only=True,
        ),
        *(
            ToolSpec(
                name,
                RiskTier.R1,
                reversible=True,
                validate=validate,
                execute=execute,
                local_only=True,
            )
            for name, validate, execute in (
                (CREATE_TOOL, validate_create, execute_create),
                (EDIT_TOOL, validate_edit, execute_edit),
                (MOVE_TOOL, validate_move, execute_move),
            )
        ),
    ]


def restore_target(vaults: VaultStore, policy: PathPolicy, relative: str) -> str:
    """Where a backup goes back to, checked like a write: inside the vault, no hidden or
    RESTRICTED folder, allowed by the path policy. Used only by ``syrion notes restore``."""
    vault = vaults.get()
    if vault is None:
        raise NoteRefused("no_vault", "run `syrion vault set PATH` first")
    path = vault.path
    for name in relative.split("/"):
        path = vaults.flavour.join(path, name)
    names = vaults.relative(vault, path)
    if not names or any(hidden_name(n) for n in names):
        raise NoteRefused("invalid_path", "the backup's path is not a note in the vault")
    if vaults.folder_restricted(vault, path, folder=False):
        raise NoteRefused("restricted", "inside a RESTRICTED folder")
    policy.check(path)
    return path


def restore_backup(
    vaults: VaultStore, policy: PathPolicy, backups: NoteBackups, backup_id: str
) -> tuple[Backup, Backup | None]:
    """Put a backup back where it came from. The note there now is backed up first, so a restore
    can be undone too. Returns the backup restored and the new backup (None if nothing was there,
    or it already had that content)."""
    backup, data = backups.get(backup_id)
    target = restore_target(vaults, policy, backup.path)
    if not os.path.lexists(target):
        fs.write_new_file(target, data)
        return backup, None
    current = fs.read_file(target, READ_LIMIT)
    if current == data:
        return backup, None
    saved = backups.save(backup.path, current)
    fs.replace_file(target, data, sha256_hex(current), READ_LIMIT)
    return backup, saved
