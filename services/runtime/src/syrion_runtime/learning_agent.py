"""The Learning agent (ADR-0050, part 7j): study progress and a quiz from the owner's own notes.

It runs in-process like the other agents (SECURITY §4: no HTTP route proposes or executes) and has
three things to propose:
- ``learning.read_study``, with no parameters, to count the steps ticked in each study plan;
- ``obsidian.edit_note`` to tick one loaded step. The page names a note from the last load and a
  step's place in it, never a path of its own or the text to write: the agent builds the edit from
  the note as it was read, and the edit tool refuses it if the note changed since;
- ``obsidian.read_note`` for the one note the owner picks to be quizzed on. Only the local model
  reads it; the page gets the questions, never the note's text, and nothing is written.

The last load is kept in memory for the rest of the local day, with each note's text, so a tick
card can be built without reading again; the page gets it without the text.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.learning import QUIZ_MODEL, Quiz, quiz
from syrion_runtime.project_refresh import DraftRouter
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.study_plan import STUDY_FOLDER
from syrion_runtime.tools.note_backups import KEEP, NoteBackups
from syrion_runtime.tools.notes import EDIT_TOOL, READ_TOOL
from syrion_runtime.tools.study_progress import (
    MAX_NOTES,
    TOOL,
    StudyNote,
    StudyRefused,
    parse_study,
    tick_edits,
)
from syrion_runtime.tools.vault import VaultStore

AGENT_ID = "learning"
PC_ONLY = " Approve it on this PC; a phone can't approve study changes."
PATH_CHARS = 400


def _local_today() -> date:
    return datetime.now().astimezone().date()


class LearningAgent:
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
        self._router: DraftRouter | None = None
        self._lock = threading.Lock()
        # Today's last load: the day, when it ran, whether there were more notes, and the notes.
        self._kept: tuple[date, int, bool, tuple[StudyNote, ...]] | None = None
        # What each waiting tick card changes in the kept load once it has run.
        self._writes: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._quiz: Quiz | None = None  # the last quiz, until the runtime restarts

    def attach_router(self, router: DraftRouter) -> None:
        """The local AI's router, for the quiz; only the local model is used."""
        self._router = router

    def _vault_on(self) -> Any:
        vault = self._reader.vault()
        if vault is None:
            if self._vaults.get() is None:
                raise StudyRefused("no_vault", "run `syrion vault set PATH` at the PC")
            raise StudyRefused("source_off", "the vault is switched off in Settings")
        return vault

    def _folder(self) -> str:
        vault = self._vault_on()
        path = self._reader.absolute(vault, STUDY_FOLDER)
        if path is None or self._reader.folder_notes(vault, STUDY_FOLDER) is None:
            raise StudyRefused("no_study_folder", f"the vault has no {STUDY_FOLDER} folder")
        return path

    # -- proposals ------------------------------------------------------------------------------

    def propose_read(self) -> PendingApproval:
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=TOOL,
                target=self._folder(),
                params={},
                scope=f"Count the steps ticked in each study plan in {STUDY_FOLDER}",
                data_read=(
                    f"Up to {MAX_NOTES} notes directly in {STUDY_FOLDER}, skipping RESTRICTED "
                    "ones: each note's title and its checkbox steps with the heading above each. "
                    "The notes are kept in memory until midnight, so a step can be ticked without "
                    "reading them again."
                ),
                data_written_or_sent=(
                    "Nothing is written and nothing leaves the PC. No model reads any of it."
                ),
                destination="Only the Learning page that asked",
                expected_result="Each plan's steps, and how many are done",
                risks="None: nothing is changed." + PC_ONLY,
            )
        )

    def propose_tick(self, path: str, index: int) -> PendingApproval:
        if self._backups is None:
            raise StudyRefused("no_backups", "the runtime has nowhere to keep backups")
        note = self._find(path)
        edits, changed = tick_edits(note, index)
        step = note.steps[index]
        vault = self._reader.vault()
        target = self._reader.absolute(vault, note.path) if vault is not None else None
        if vault is None or target is None:
            raise StudyRefused("source_off", "the vault is switched off in Settings")
        pending = self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=EDIT_TOOL,
                target=target,
                params={"sha256": note.sha256, "edits": edits},
                scope=f"Tick in {note.name}: {step.text}",
                data_read="That one note, to check it is still the version you loaded",
                data_written_or_sent=(
                    "That one step's [ ] becomes [x], shown as old and new text; nothing else in "
                    f"the note changes. First, a copy of the note as it is now goes to "
                    f"{self._backups.folder}, kept {KEEP.days} days; restore it with "
                    "`syrion notes restore`. Nothing leaves the PC, but Syncthing copies the "
                    "changed note to your phone."
                ),
                destination=f"{note.path} in your vault",
                expected_result=f"{step.text}: done",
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
            updated = parse_study(note.path, sha, changed)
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

    def propose_quiz(self, path: str) -> PendingApproval:
        vault = self._vault_on()
        names = [n for n in path.replace("\\", "/").split("/") if n]
        relative = "/".join(names)
        if not names or not names[-1].casefold().endswith(".md"):
            raise StudyRefused("not_a_note", "pick a .md note")
        target = self._reader.absolute(vault, relative)
        if target is None:
            raise StudyRefused("invalid_path", "that isn't a note in your vault")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=READ_TOOL,
                target=target,
                params={},
                scope=f"Quiz me on the note {relative}",
                data_read="The full text of that one note, unless it turns out RESTRICTED",
                data_written_or_sent=(
                    f"Only your local model ({QUIZ_MODEL}) reads the note, to write up to 5 "
                    "questions with their answers. Nothing is written and nothing leaves the PC."
                ),
                destination="Only the Learning page that asked",
                expected_result="Up to 5 questions on the note, each with its answer hidden",
                risks=(
                    "None: nothing is changed. The questions are only as good as the local model."
                ),
            )
        )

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

    def make_quiz(self, result: dict[str, Any]) -> Quiz:
        """The questions on a note just read; the note's text goes to the local model only."""
        made = quiz(self._router, str(result.get("path", "")), str(result.get("text", "")))
        with self._lock:
            self._quiz = made
        return made

    def last_quiz(self) -> Quiz | None:
        with self._lock:
            return self._quiz

    def _remember(self, result: dict[str, Any]) -> dict[str, Any]:
        """Keep the load for today; the page gets it without the notes' text."""
        notes: list[StudyNote] = []
        for raw in result.get("notes", []):
            kept = raw.get("kept", {})
            notes.append(parse_study(raw["note"], kept.get("sha256", ""), kept.get("text", "")))
        at = int(datetime.now().timestamp())
        with self._lock:
            self._kept = (self._today(), at, bool(result.get("more")), tuple(notes))
        return self.shown() or {}

    # -- what the page sees ---------------------------------------------------------------------

    def _loaded(self) -> tuple[date, int, bool, tuple[StudyNote, ...]] | None:
        with self._lock:
            kept = self._kept
            if kept is not None and kept[0] != self._today():
                self._kept = kept = None
                self._writes.clear()
        return kept

    def _find(self, path: str) -> StudyNote:
        kept = self._loaded()
        if kept is None:
            raise StudyRefused("not_loaded", "load your study plans first")
        for note in kept[3]:
            if note.path == path:
                return note
        raise StudyRefused("not_loaded", "that note isn't in the last load; load again")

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
