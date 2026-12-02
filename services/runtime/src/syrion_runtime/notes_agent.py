"""The notes agent (ADR-0029, ADR-0030): proposes searches, reads and changes for the Notes page.

It runs in-process, like the chat (SECURITY §4: no HTTP route proposes or executes). The page names
what it wants with paths relative to the vault; the agent turns them into absolute paths, fills in
the approval card and submits it. The gateway decides everything else: the tools check the vault,
the source switch, the path policy and the note's classification, at proposal and again at run.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.tools.note_backups import KEEP, NoteBackups
from syrion_runtime.tools.notes import (
    CREATE_TOOL,
    EDIT_TOOL,
    LINES_PER_NOTE,
    MAX_RESULTS,
    MOVE_TOOL,
    READ_TOOL,
    SEARCH_TOOL,
    NoteRefused,
    check_create,
    check_edit,
    check_query,
)
from syrion_runtime.tools.paths import FileRefused, components
from syrion_runtime.tools.vault import Vault, VaultStore

AGENT_ID = "notes"
MAX_RELATIVE = 512  # characters
DESTINATION = "Only the Notes page that asked, on this PC"
PC_ONLY = " Approve it on this PC; a phone can't approve note changes."


def _card_path(names: tuple[str, ...]) -> str:
    return "/".join(names) if names else "the whole vault"


class NotesAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        vaults: VaultStore,
        backups: NoteBackups | None = None,
    ) -> None:
        self._gateway = gateway
        self._vaults = vaults
        self._backups = backups

    def _vault(self) -> Vault:
        vault = self._vaults.get()
        if vault is None:
            raise NoteRefused("no_vault", "run `syrion vault set PATH` at the PC")
        return vault

    def _absolute(self, vault: Vault, relative: str) -> tuple[str, tuple[str, ...]]:
        """A vault-relative path with ``/`` separators as an absolute one. Refuses anything odd."""
        if len(relative) > MAX_RELATIVE:
            raise NoteRefused("invalid_path", "the path is too long")
        names = tuple(relative.strip().strip("/").split("/")) if relative.strip() else ()
        path = vault.path
        for name in names:
            path = self._vaults.flavour.join(path, name)
        try:
            components(path, self._vaults.flavour)  # every name checked: no "..", ":" or "\\"
        except FileRefused as error:
            raise NoteRefused("invalid_path", error.detail) from None
        return path, names

    def propose_search(self, query: str, folder: str) -> PendingApproval:
        check_query({"query": query})
        vault = self._vault()
        target, names = self._absolute(vault, folder)
        where = _card_path(names)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=SEARCH_TOOL,
                target=target,
                params={"query": query},
                scope=f"Search {where} and its subfolders for: {query.strip()}",
                data_read=(
                    "The names and matching lines of the notes there. RESTRICTED notes, "
                    "99_Restricted and hidden folders (.obsidian, .trash) are skipped."
                ),
                data_written_or_sent="Nothing is written, and nothing leaves the PC",
                destination=DESTINATION,
                expected_result=(
                    f"Up to {MAX_RESULTS} matching notes, each with up to {LINES_PER_NOTE} lines"
                ),
                risks="The matching lines are shown on the Notes page",
            )
        )

    def propose_open(self, path: str) -> PendingApproval:
        vault = self._vault()
        target, names = self._absolute(vault, path)
        if not names:
            raise NoteRefused("not_a_note", "open a .md note")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=READ_TOOL,
                target=target,
                params={},
                scope=f"Open the note {_card_path(names)}",
                data_read="The full text of that one note, unless it turns out RESTRICTED",
                data_written_or_sent="Nothing is written, and nothing leaves the PC",
                destination=DESTINATION,
                expected_result="The note's text, shown on the Notes page",
                risks="The whole note is shown on the Notes page",
            )
        )

    def _note(self, path: str) -> tuple[str, tuple[str, ...]]:
        target, names = self._absolute(self._vault(), path)
        if not names or not names[-1].casefold().endswith(".md"):
            raise NoteRefused("not_a_note", "a .md note")
        return target, names

    def propose_create(self, path: str, text: str) -> PendingApproval:
        check_create({"text": text})
        target, names = self._note(path)
        where = _card_path(names)
        lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=CREATE_TOOL,
                target=target,
                params={"text": text},
                scope=f"Create the new note {where}",
                data_read="Nothing",
                data_written_or_sent=(
                    f"A new note in your vault with the text shown ({lines} lines). Nothing leaves "
                    "the PC, but Syncthing copies the note to your phone."
                ),
                destination=f"{where} in your vault",
                expected_result=f"New note {where}",
                risks=(
                    "None beyond the new note. It is refused if a note with that name exists, "
                    "so nothing is overwritten." + PC_ONLY
                ),
            )
        )

    def propose_edit(self, path: str, sha256: str, edits: list[dict[str, str]]) -> PendingApproval:
        check_edit({"sha256": sha256, "edits": edits})
        if self._backups is None:
            raise NoteRefused("no_backups", "the runtime has nowhere to keep backups")
        target, names = self._note(path)
        where = _card_path(names)
        days = KEEP.days
        count = f"{len(edits)} change{'' if len(edits) == 1 else 's'}"
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=EDIT_TOOL,
                target=target,
                params={"sha256": sha256, "edits": edits},
                scope=f"Edit the note {where}: {count}, each shown as old and new text",
                data_read="That one note, to check it is still the version you edited",
                data_written_or_sent=(
                    f"The changed note. First, a copy of the note as it is now goes to "
                    f"{self._backups.folder}, kept {days} days; restore it with "
                    "`syrion notes restore`. Nothing leaves the PC, but Syncthing copies the "
                    "changed note to your phone."
                ),
                destination=f"{where} in your vault",
                expected_result=f"Edit {where} ({count})",
                risks=(
                    "Refused if the note changed after you opened it (for example, Syncthing "
                    "brought an edit from your phone), so no one's edit is lost." + PC_ONLY
                ),
            )
        )

    def propose_move(self, path: str, to: str) -> PendingApproval:
        target, names = self._note(path)
        destination, to_names = self._note(to)
        where, there = _card_path(names), _card_path(to_names)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=MOVE_TOOL,
                target=target,
                params={"to": destination},
                scope=f"Move the note {where} to {there}",
                data_read="That one note, to check it isn't RESTRICTED",
                data_written_or_sent=(
                    "The same note under its new name or folder; its text doesn't change. "
                    "Nothing leaves the PC; Syncthing moves it on your phone too."
                ),
                destination=f"{there} in your vault",
                expected_result=f"Move {where} to {there}",
                risks=(
                    "Links to it in other notes aren't updated (Obsidian updates them only when "
                    "you move a note in Obsidian). Refused if a note already has the new name, "
                    "so nothing is overwritten. Undo it by moving it back." + PC_ONLY
                ),
            )
        )

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        self._gateway.cancel(pending.approval_id, reason, actor=actor)
