"""The Productivity agent (ADR-0047, part 7g): every project's Next list on one Tasks page.

It runs in-process like the other agents (SECURITY §4: no HTTP route proposes or executes) and has
two things to propose: ``productivity.read_tasks``, with no parameters, and ``obsidian.edit_note``
to move one loaded item to the note's Done list. The page names a note from the last load and an
item's place in it, never a path of its own or the text to write: the agent builds the edits from
the note as it was read, and the edit tool refuses them if the note changed since.

The last load is kept in memory for the rest of the local day, with each note's text, so a Done
card can be built without reading again; the page gets it without the text.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from syrion_runtime.brief.sections import PROJECTS
from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.tools.note_backups import KEEP, NoteBackups
from syrion_runtime.tools.notes import EDIT_TOOL
from syrion_runtime.tools.tasks import (
    MAX_NOTES,
    TOOL,
    NoteTasks,
    TasksRefused,
    done_edits,
    parse_tasks,
)
from syrion_runtime.tools.vault import VaultStore

AGENT_ID = "productivity"
PC_ONLY = " Approve it on this PC; a phone can't approve task changes."


def _local_today() -> date:
    return datetime.now().astimezone().date()


class ProductivityAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        vaults: VaultStore,
        vault_reader: VaultReader,
        backups: NoteBackups | None = None,
        *,
        today: Callable[[], date] = _local_today,
    ) -> None:
        self._gateway = gateway
        self._vaults = vaults
        self._reader = vault_reader
        self._backups = backups
        self._today = today
        self._lock = threading.Lock()
        # Today's last load: the day, when it ran, whether there were more notes, and the notes.
        self._kept: tuple[date, int, bool, tuple[NoteTasks, ...]] | None = None
        # What each waiting Done card changes in the kept load once it has run.
        self._writes: dict[str, Callable[[dict[str, Any]], None]] = {}

    def _folder(self) -> str:
        vault = self._reader.vault()
        if vault is None:
            if self._vaults.get() is None:
                raise TasksRefused("no_vault", "run `syrion vault set PATH` at the PC")
            raise TasksRefused("source_off", "the vault is switched off in Settings")
        path = self._reader.absolute(vault, PROJECTS)
        if path is None or self._reader.folder_notes(vault, PROJECTS) is None:
            raise TasksRefused("no_projects_folder", f"the vault has no {PROJECTS} folder")
        return path

    # -- proposals ------------------------------------------------------------------------------

    def propose_read(self) -> PendingApproval:
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=TOOL,
                target=self._folder(),
                params={},
                scope="Gather the Next list of each open note in 03_Projects",
                data_read=(
                    f"Up to {MAX_NOTES} notes directly in 03_Projects, skipping those marked done "
                    "or archived and RESTRICTED ones: each note's title, status and the items "
                    "under its Next heading. The notes are kept in memory until midnight, so an "
                    "item can be marked done without reading them again."
                ),
                data_written_or_sent=(
                    "Nothing is written and nothing leaves the PC. No model reads any of it."
                ),
                destination="Only the Tasks page that asked",
                expected_result="Each project's open Next items, with the dated ones first",
                risks="None: nothing is changed." + PC_ONLY,
            )
        )

    def propose_done(self, path: str, index: int) -> PendingApproval:
        if self._backups is None:
            raise TasksRefused("no_backups", "the runtime has nowhere to keep backups")
        note = self._find(path)
        today = self._today()
        edits, changed = done_edits(note, index, today)
        task = next(t for t in note.tasks if t.index == index)
        vault = self._reader.vault()
        target = self._reader.absolute(vault, note.path) if vault is not None else None
        if vault is None or target is None:
            raise TasksRefused("source_off", "the vault is switched off in Settings")
        pending = self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=EDIT_TOOL,
                target=target,
                params={"sha256": note.sha256, "edits": edits},
                scope=f"Mark done in {note.name}: {task.text}",
                data_read="That one note, to check it is still the version you loaded",
                data_written_or_sent=(
                    "That note's Next list without the item, renumbered, the item at the top of "
                    "its Done list with today's date (a Done heading is added if there is none) "
                    "and its updated line, shown as old and new text. First, a copy of the note "
                    f"as it is now goes to {self._backups.folder}, kept "
                    f"{KEEP.days} days; restore it with `syrion notes restore`. "
                    "Nothing leaves the PC, but Syncthing copies the changed note to your phone."
                ),
                destination=f"{note.path} in your vault",
                expected_result=f"{task.text}: done",
                risks=(
                    "Refused if the note changed after you loaded it (for example, Syncthing "
                    "brought an edit from your phone), so no one's edit is lost." + PC_ONLY
                ),
            )
        )

        def written(result: dict[str, Any]) -> None:
            sha = result.get("sha256")
            if not isinstance(sha, str):
                return
            updated = parse_tasks(note.path, sha, changed)
            with self._lock:
                if self._kept is not None:
                    day, at, more, notes = self._kept
                    self._kept = (
                        day,
                        at,
                        more,
                        tuple(updated if n.path == note.path else n for n in notes),
                    )

        with self._lock:
            self._writes[pending.approval_id] = written
        return pending

    # -- what runs once approved ---------------------------------------------------------------

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        with self._lock:
            written = self._writes.pop(pending.approval_id, None)
        result = self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)
        if pending.operation.tool == TOOL:
            return self._remember(result)
        if written is not None:
            written(result)
        return result

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        with self._lock:
            self._writes.pop(pending.approval_id, None)
        self._gateway.cancel(pending.approval_id, reason, actor=actor)

    def _remember(self, result: dict[str, Any]) -> dict[str, Any]:
        """Keep the load for today; the page gets it without the notes' text."""
        notes: list[NoteTasks] = []
        for raw in result.get("notes", []):
            kept = raw.get("kept", {})
            notes.append(parse_tasks(raw["note"], kept.get("sha256", ""), kept.get("text", "")))
        at = int(datetime.now().timestamp())
        with self._lock:
            self._kept = (self._today(), at, bool(result.get("more")), tuple(notes))
        return self.shown() or {}

    # -- what the page sees ---------------------------------------------------------------------

    def _loaded(self) -> tuple[date, int, bool, tuple[NoteTasks, ...]] | None:
        with self._lock:
            kept = self._kept
            if kept is not None and kept[0] != self._today():
                self._kept = kept = None
                self._writes.clear()
        return kept

    def _find(self, path: str) -> NoteTasks:
        kept = self._loaded()
        if kept is None:
            raise TasksRefused("not_loaded", "load your tasks first")
        for note in kept[3]:
            if note.path == path:
                return note
        raise TasksRefused("not_loaded", "that note isn't in the last load; load again")

    def shown(self) -> dict[str, Any] | None:
        """Today's last load as the page shows it, or None once the day has changed."""
        kept = self._loaded()
        if kept is None:
            return None
        day, at, more, notes = kept
        return {
            "today": day.isoformat(),
            "loaded_at": at,
            "notes": [n.public() for n in notes],
            "more": more,
        }
