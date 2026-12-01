"""The notes agent (ADR-0029): proposes note searches and reads for the dashboard's Notes page.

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
from syrion_runtime.tools.notes import (
    LINES_PER_NOTE,
    MAX_RESULTS,
    READ_TOOL,
    SEARCH_TOOL,
    NoteRefused,
    check_query,
)
from syrion_runtime.tools.paths import FileRefused, components
from syrion_runtime.tools.vault import Vault, VaultStore

AGENT_ID = "notes"
MAX_RELATIVE = 512  # characters
DESTINATION = "Only the Notes page that asked, on this PC"


def _card_path(names: tuple[str, ...]) -> str:
    return "/".join(names) if names else "the whole vault"


class NotesAgent:
    def __init__(self, gateway: PermissionGateway, vaults: VaultStore) -> None:
        self._gateway = gateway
        self._vaults = vaults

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

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        self._gateway.cancel(pending.approval_id, reason, actor=actor)
