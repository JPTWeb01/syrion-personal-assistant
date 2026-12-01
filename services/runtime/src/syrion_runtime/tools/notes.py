"""obsidian.read_note and obsidian.search: reading the vault through the gateway (ADR-0029).

Both are R0. Every check that needs only the path runs when the operation is proposed and again on
the frozen operation before it runs: the vault is set, the vault source is on, the target is inside
the vault, not under a dot-folder or a RESTRICTED folder, and the path policy allows it. The checks
that need a note's text (frontmatter, secret patterns) run inside the executor, after the approval
is consumed; a RESTRICTED note is refused there and nothing of it is returned (S-14).

Notes are text shown to the owner. Links inside them are never followed, embedded files are never
read, and in this part nothing a note says reaches a model (S-10).
"""

from __future__ import annotations

from typing import Any

from syrion_runtime.canonical import sha256_hex
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.sources import Sources
from syrion_runtime.tools import fs
from syrion_runtime.tools.paths import FileRefused, PathPolicy
from syrion_runtime.tools.vault import (
    NoteClass,
    Vault,
    VaultStore,
    content_class,
    hidden_name,
    restricted_name,
)

READ_TOOL = "obsidian.read_note"
SEARCH_TOOL = "obsidian.search"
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


def _relative(names: tuple[str, ...]) -> str:
    return "/".join(names)


def _clip(line: str) -> str:
    line = line.strip()
    return line if len(line) <= LINE_CHARS else line[: LINE_CHARS - 1] + "…"


def note_tools(policy: PathPolicy, vaults: VaultStore, sources: Sources) -> list[ToolSpec]:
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
        return vaults.relative(vault, path) is None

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

    return [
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
