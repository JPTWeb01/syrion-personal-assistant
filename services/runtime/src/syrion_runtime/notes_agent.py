"""The notes agent (ADR-0029, ADR-0030): proposes searches, reads and changes for the Notes page.

It runs in-process, like the chat (SECURITY §4: no HTTP route proposes or executes). The page names
what it wants with paths relative to the vault; the agent turns them into absolute paths, fills in
the approval card and submits it. The gateway decides everything else: the tools check the vault,
the source switch, the path policy and the note's classification, at proposal and again at run.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.inbox_sort import SORT_MODEL, Suggestion, suggest
from syrion_runtime.project_refresh import (
    DRAFT_MODEL,
    Draft,
    DraftRefused,
    DraftRouter,
    check_local,
    draft_refresh,
)
from syrion_runtime.tools.note_backups import KEEP, NoteBackups
from syrion_runtime.tools.notes import (
    CREATE_TOOL,
    EDIT_TOOL,
    INBOX,
    LINES_PER_NOTE,
    MAX_RESULTS,
    MOVE_TOOL,
    READ_INBOX_TOOL,
    READ_TOOL,
    SEARCH_TOOL,
    SORT_CHARS,
    SORT_NOTES,
    NoteRefused,
    check_create,
    check_edit,
    check_query,
)
from syrion_runtime.tools.paths import FileRefused, components
from syrion_runtime.tools.project_repo import (
    COMMITS,
    ProjectRefused,
    ProjectsStore,
    RepoReader,
    repo_line,
)
from syrion_runtime.tools.project_repo import TOOL as REPO_TOOL
from syrion_runtime.tools.project_review import DAYS, MAX_COMMITS, since_of, week_of
from syrion_runtime.tools.project_review import TOOL as REVIEW_TOOL
from syrion_runtime.tools.vault import Vault, VaultStore
from syrion_runtime.weekly_review import (
    REVIEW_FOLDER,
    REVIEW_MODEL,
    WeeklyReview,
    review_note,
    review_path,
    summarize,
)

AGENT_ID = "notes"
MAX_RELATIVE = 512  # characters
DESTINATION = "Only the Notes page that asked, on this PC"
PC_ONLY = " Approve it on this PC; a phone can't approve note changes."


def _card_path(names: tuple[str, ...]) -> str:
    return "/".join(names) if names else "the whole vault"


@dataclass(frozen=True, slots=True)
class InboxSort:
    """The last sort's suggestions, kept in memory until midnight (ADR-0038)."""

    day: date
    folders: tuple[str, ...]
    suggestions: tuple[Suggestion, ...]
    fallback: str | None  # why the local model wasn't used, or None


class NotesAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        vaults: VaultStore,
        backups: NoteBackups | None = None,
        projects: ProjectsStore | None = None,
        reader: RepoReader | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._gateway = gateway
        self._vaults = vaults
        self._backups = backups
        self._projects = projects
        self._reader = reader or RepoReader()
        self._today = today
        self._router: DraftRouter | None = None
        self._sort: InboxSort | None = None
        self._sort_lock = threading.Lock()
        self._review: WeeklyReview | None = None

    def attach_router(self, router: DraftRouter) -> None:
        """The local AI's router, which starts after the gateway; drafting needs it."""
        self._router = router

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

    def propose_repo_read(self, path: str, text: str) -> PendingApproval:
        """The first card of a project refresh (ADR-0035): read the repository the note's
        ``repo:`` line names. The draft and the edit card come after it is approved."""
        _, names = self._note(path)
        value = repo_line(text)
        if value is None:
            raise ProjectRefused("no_repo_line", "add a repo: line to the note's frontmatter")
        root = self._projects.get() if self._projects is not None else None
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        repo = self._reader.resolve(root, value)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=REPO_TOOL,
                target=repo,
                params={"repo": value},
                scope=(
                    f"Read the repository {value} to refresh the note {_card_path(names)}: its "
                    f"README, its roadmap and the last {COMMITS} commit messages"
                ),
                data_read=(
                    "From the repository's last commit, through git: the README, ROADMAP.md and "
                    f"the last {COMMITS} commit subjects. Never the working folder, uncommitted or "
                    "ignored files (.env, private/), or anything that looks like a key."
                ),
                data_written_or_sent=(
                    f"Nothing is written. Your local model ({DRAFT_MODEL}) then drafts new Stack, "
                    "Now and Next sections; nothing leaves the PC"
                ),
                destination="The local model on this PC, then the Notes page that asked",
                expected_result=(
                    "A second card with the exact changes to the note, for you to approve"
                ),
                risks=(
                    "The repository's text is treated as data; the draft can still be wrong, "
                    "so read the second card before you approve it"
                ),
            )
        )

    def draft_refresh(
        self, path: str, sha256: str, text: str, facts: dict[str, Any]
    ) -> tuple[Draft, PendingApproval]:
        """The second card of a project refresh: the local model's new Stack, Now and Next, as
        an ordinary edit card against the version of the note the page opened."""
        self._note(path)
        if self._router is None:
            raise DraftRefused("no_model", "the local AI isn't running")
        check_local(self._router)
        draft = draft_refresh(self._router, text, facts, self._today())
        return draft, self.propose_edit(path, sha256, draft.edits)

    def propose_sort(self) -> PendingApproval:
        """The first step of sorting the phone inbox (ADR-0038): read its notes on the PC."""
        target, names = self._absolute(self._vault(), "/".join(INBOX))
        where = _card_path(names)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=READ_INBOX_TOOL,
                target=target,
                params={},
                scope=f"Read the notes in {where} and suggest a folder for each",
                data_read=(
                    f"The names and first {SORT_CHARS:,} characters of up to {SORT_NOTES} notes "
                    f"directly in {where}, and the names of your vault's folders. RESTRICTED "
                    "notes, 99_Restricted and hidden folders are skipped."
                ),
                data_written_or_sent=(
                    f"Nothing is written or moved. Your local model ({SORT_MODEL}) reads the notes "
                    "to suggest folders; nothing leaves the PC. If it isn't running, simple word "
                    "rules suggest instead."
                ),
                destination="The local model on this PC, then the Notes page that asked",
                expected_result=(
                    "A suggested folder for each note. Nothing moves until you approve that "
                    "note's own move card."
                ),
                risks=(
                    "The notes' text is treated as data; a suggestion can still be wrong, so "
                    "check each move." + PC_ONLY
                ),
            )
        )

    def suggest_folders(self, result: dict[str, Any]) -> InboxSort:
        """Suggestions for what ``obsidian.read_inbox`` returned, kept until midnight."""
        folders = [f for f in result.get("folders", []) if isinstance(f, str)]
        notes = [n for n in result.get("notes", []) if isinstance(n, dict)]
        suggestions, fallback = suggest(self._router, notes, folders)
        sort = InboxSort(self._today(), tuple(folders), tuple(suggestions), fallback)
        with self._sort_lock:
            self._sort = sort
        return sort

    def last_sort(self) -> InboxSort | None:
        """Today's suggestions, without the notes Syrion has moved since; None after midnight."""
        with self._sort_lock:
            sort = self._sort
            if sort is not None and sort.day != self._today():
                self._sort = sort = None
        return sort

    def suggested(self) -> frozenset[str]:
        """The inbox notes with a suggested folder today, for the morning brief."""
        sort = self.last_sort()
        if sort is None:
            return frozenset()
        return frozenset(s.path for s in sort.suggestions if s.folder is not None)

    def moved(self, path: str) -> None:
        """A note Syrion moved leaves today's suggestions."""
        with self._sort_lock:
            sort = self._sort
            if sort is None:
                return
            kept = tuple(s for s in sort.suggestions if s.path != path)
            if len(kept) != len(sort.suggestions):
                self._sort = InboxSort(sort.day, sort.folders, kept, sort.fallback)

    def propose_review(self) -> PendingApproval:
        """The weekly project review (ADR-0040): read each project's last 7 days of commits."""
        self._vault()
        root = self._projects.get() if self._projects is not None else None
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        today = self._today()
        since = since_of(today)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=REVIEW_TOOL,
                target=root,
                params={"since": since.isoformat()},
                scope=(
                    f"Review your projects for {week_of(today)}: the commits of the last {DAYS} "
                    f"days (since {since.isoformat()}) in each repository a note in 03_Projects "
                    "names with its repo: line"
                ),
                data_read=(
                    "The title and first Next item of each open note in 03_Projects, and through "
                    f"git the subjects of up to {MAX_COMMITS} commits since that day in each named "
                    "repository. Never the working folder, any file in it, the network, or a "
                    "commit subject that looks like a key. RESTRICTED notes are skipped."
                ),
                data_written_or_sent=(
                    f"Nothing is written. Your local model ({REVIEW_MODEL}) writes what changed "
                    "from the commit subjects; nothing leaves the PC. If it isn't running, the "
                    "plain list of commits is shown instead."
                ),
                destination="The local model on this PC, then the Notes page that asked",
                expected_result=(
                    "What changed and what's next for each project, on the Notes page. The "
                    "brief shows only each project's name and commit count."
                ),
                risks=(
                    "Commit subjects are treated as data; the model's summary can still be "
                    "wrong, so the commits stay one click away." + PC_ONLY
                ),
            )
        )

    def summarize_review(self, result: dict[str, Any]) -> WeeklyReview:
        """The review for what ``projects.review`` returned, kept for the rest of the week."""
        today = self._today()
        review = summarize(self._router, result, today, week_of(today))
        with self._sort_lock:
            self._review = review
        return review

    def last_review(self) -> WeeklyReview | None:
        """This ISO week's review, or None once the week has changed."""
        with self._sort_lock:
            review = self._review
            if review is not None and review.week != week_of(self._today()):
                self._review = review = None
        return review

    def review_brief(self, today: date) -> dict[str, Any]:
        """The brief's "Projects this week": names and commit counts only (ADR-0040)."""
        review = self.last_review()
        if review is None or review.week != week_of(today):
            return {
                "state": "ok",
                "week": week_of(today),
                "reviewed": False,
                "remind": today.weekday() == 0,  # a Monday
                "items": [],
            }
        return {
            "state": "ok",
            "week": review.week,
            "reviewed": True,
            "remind": False,
            "items": [
                {"name": p.name, "commits": len(p.commits), "more": p.more}
                for p in review.projects
                if p.by != "none"
            ],
        }

    def propose_review_note(self) -> PendingApproval:
        """Save this week's review as a new note in 04_Reviews; never overwrites."""
        review = self.last_review()
        if review is None:
            raise NoteRefused("no_review", "review your projects first")
        folder, _ = self._absolute(self._vault(), REVIEW_FOLDER)
        if not os.path.isdir(folder):
            raise NoteRefused("no_review_folder", f"create the {REVIEW_FOLDER} folder first")
        return self.propose_create(review_path(review), review_note(review))

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        self._gateway.cancel(pending.approval_id, reason, actor=actor)
