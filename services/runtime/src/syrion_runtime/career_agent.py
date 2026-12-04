"""The career agent (ADR-0041, part 8b-1): the application tracker on the Applications page.

It runs in-process, like the notes agent (SECURITY §4: no HTTP route proposes or executes). It can
propose these things, and its registry entry allows no other tool:

- reading the application notes in ``02_Areas/Career/Applications`` (``career.read_applications``),
- a new application note there (``obsidian.create_note``), from a Job Finder match or the form,
- a status change on one of them (``obsidian.edit_note``, with a backup first),
- reading the gaps in this week's Job Finder matches for a study plan (``career.read_gaps``,
  ADR-0042), and saving that plan as a new note in ``02_Areas/Career/Study``,
- reading one Job Finder match's research, the project notes and the study guides that touch its
  tech stack for an interview prep page (``career.read_prep``, ADR-0043), and saving that page as
  a new note in ``02_Areas/Career/Interviews``,
- for an interview logged by hand, reading the project notes and study guides that touch the tech
  stack the owner typed (``career.read_stack_prep``, ADR-0044), saved the same way.

Every card is approved with a passkey on this PC. The page never sends a path to write, a note's
text or an edit: it names the job or the note, and the agent builds the rest itself. Only the
study plan uses a model, and only the local one; nothing it reads or writes leaves the PC. Syrion
never applies to a job.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.project_refresh import DraftRouter
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.study_plan import (
    STUDY_FOLDER,
    STUDY_MODEL,
    StudyPlan,
    plan,
    plan_note,
    plan_path,
)
from syrion_runtime.tools.career import (
    FOLDER,
    STATUSES,
    TOOL,
    Application,
    CareerRefused,
    application_note,
    check_new,
    parse_application,
    status_edits,
)
from syrion_runtime.tools.interview_prep import (
    PREP_FOLDER,
    STACK_TARGET,
    STACK_TOOL,
    Prep,
    prep_note,
    prep_path,
    study_topics,
    typed_stack,
)
from syrion_runtime.tools.interview_prep import TOOL as PREP_TOOL
from syrion_runtime.tools.job_finder import JobFinderStore, JobRefused
from syrion_runtime.tools.note_backups import KEEP, NoteBackups
from syrion_runtime.tools.notes import CREATE_TOOL, EDIT_TOOL, check_create
from syrion_runtime.tools.paths import FileRefused, components
from syrion_runtime.tools.study_gaps import DAYS, MAX_MATCHES, since_of, week_of
from syrion_runtime.tools.study_gaps import TOOL as GAPS_TOOL
from syrion_runtime.tools.vault import Vault, VaultStore

AGENT_ID = "career"
DESTINATION = "Only the Applications page that asked, on this PC"
PC_ONLY = " Approve it on this PC; a phone can't approve career changes."


@dataclass(frozen=True, slots=True)
class Applications:
    """The last read, kept in memory so a status change knows the note's version and lines."""

    items: tuple[Application, ...]
    more: bool


class CareerAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        vaults: VaultStore,
        vault_reader: VaultReader,
        backups: NoteBackups | None = None,
        jobfinder: JobFinderStore | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        self._gateway = gateway
        self._vaults = vaults
        self._reader = vault_reader
        self._backups = backups
        self._jobfinder = jobfinder
        self._today = today
        self._lock = threading.Lock()
        self._kept: Applications | None = None
        self._router: DraftRouter | None = None
        self._plan: StudyPlan | None = None
        self._prep: Prep | None = None
        # The application each waiting prep card is for.
        self._preps: dict[str, Application] = {}
        # What each waiting write card changes in the kept list once it has run.
        self._writes: dict[str, Callable[[dict[str, Any]], None]] = {}

    def attach_router(self, router: DraftRouter) -> None:
        """The local AI's router, for the study plan; only the local model is used."""
        self._router = router

    # -- paths ----------------------------------------------------------------------------------

    def _vault(self) -> Vault:
        vault = self._vaults.get()
        if vault is None:
            raise CareerRefused("no_vault", "run `syrion vault set PATH` at the PC")
        if self._reader.vault() is None:
            raise CareerRefused("source_off", "the vault is switched off in Settings")
        return vault

    def _absolute(self, vault: Vault, relative: str) -> str:
        path = vault.path
        for name in relative.split("/"):
            path = self._vaults.flavour.join(path, name)
        try:
            components(path, self._vaults.flavour)
        except FileRefused as error:
            raise CareerRefused("invalid_path", error.detail) from None
        return path

    def _folder(self) -> tuple[Vault, str]:
        """The applications folder; refused when it isn't there (Syrion never makes folders)."""
        vault = self._vault()
        folder = self._absolute(vault, FOLDER)
        if not os.path.isdir(folder) or self._reader.folder_notes(vault, FOLDER) is None:
            raise CareerRefused("no_career_folder", f"create the {FOLDER} folder first")
        return vault, folder

    # -- what the page sees ---------------------------------------------------------------------

    def kept(self) -> Applications | None:
        with self._lock:
            return self._kept

    def _find(self, path: str) -> Application:
        kept = self.kept()
        if kept is None:
            raise CareerRefused("not_loaded", "load your applications first")
        for application in kept.items:
            if application.path == path:
                return application
        raise CareerRefused("not_loaded", "that note isn't in the last load; load again")

    # -- proposals ------------------------------------------------------------------------------

    def propose_read(self) -> PendingApproval:
        _, folder = self._folder()
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=TOOL,
                target=folder,
                params={},
                scope=f"Read your job applications in {FOLDER}",
                data_read=(
                    f"The notes directly in {FOLDER}: only their company, role, status, dates "
                    "and link lines, and each note's fingerprint. RESTRICTED notes are skipped."
                ),
                data_written_or_sent="Nothing is written. Nothing leaves the PC.",
                destination=DESTINATION,
                expected_result="Your applications, newest first, with a Follow up? tag",
                risks="None: nothing is changed, and no model sees your applications." + PC_ONLY,
            )
        )

    def propose_applied(
        self,
        *,
        company: str,
        role: str,
        applied: str | None = None,
        link: str | None = None,
        location: str = "",
        score: int | None = None,
        job_id: str = "",
    ) -> PendingApproval:
        """A new application note; from a Job Finder match when ``job_id`` is set."""
        today = self._today()
        new = check_new(
            company=company,
            role=role,
            applied=applied or today.isoformat(),
            link=link,
            location=location,
            score=score,
            job_id=job_id,
            today=today,
        )
        kept = self.kept()
        if kept is not None and new.job_id:
            for application in kept.items:
                if application.job_id == new.job_id:
                    raise CareerRefused("already_logged", "this job is already logged")
        vault, _ = self._folder()
        relative, text = application_note(new)
        pending = self._propose_note(
            vault,
            relative,
            text,
            scope=f"Log that you applied: a new note {relative}",
            expected=f"New application note {relative}",
            risks=(
                "None beyond the new note. It is refused if that job is already logged, so "
                "nothing is overwritten. Syrion doesn't apply or send anything." + PC_ONLY
            ),
        )

        def written(result: dict[str, Any]) -> None:
            sha = result.get("sha256")
            if not isinstance(sha, str):
                return
            added = parse_application(relative, sha, text)
            with self._lock:
                if self._kept is not None:
                    items = (added, *(a for a in self._kept.items if a.path != relative))
                    self._kept = replace(self._kept, items=items)

        with self._lock:
            self._writes[pending.approval_id] = written
        return pending

    def _propose_note(
        self, vault: Vault, relative: str, text: str, *, scope: str, expected: str, risks: str
    ) -> PendingApproval:
        """An ordinary create card for a note the agent wrote; never overwrites."""
        check_create({"text": text})
        target = self._absolute(vault, relative)
        lines = text.count("\n")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=CREATE_TOOL,
                target=target,
                params={"text": text},
                scope=scope,
                data_read="Nothing",
                data_written_or_sent=(
                    f"A new note in your vault with the text shown ({lines} lines). Nothing leaves "
                    "the PC, but Syncthing copies the note to your phone."
                ),
                destination=f"{relative} in your vault",
                expected_result=expected,
                risks=risks,
            )
        )

    def propose_status(self, path: str, status: str) -> PendingApproval:
        if self._backups is None:
            raise CareerRefused("no_backups", "the runtime has nowhere to keep backups")
        if status not in STATUSES:
            raise CareerRefused("invalid_status", "the status is one of " + ", ".join(STATUSES))
        application = self._find(path)
        today = self._today()
        edits = status_edits(application, status, today)
        vault, _ = self._folder()
        target = self._absolute(vault, application.path)
        name = application.role or application.company or application.path
        days = KEEP.days
        pending = self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=EDIT_TOOL,
                target=target,
                params={"sha256": application.sha256, "edits": edits},
                scope=f"Change {name} from {application.status} to {status}",
                data_read="That one note, to check it is still the version you loaded",
                data_written_or_sent=(
                    "The status and updated lines of that note, shown as old and new text. "
                    f"First, a copy of the note as it is now goes to {self._backups.folder}, kept "
                    f"{days} days; restore it with `syrion notes restore`. Nothing leaves the PC, "
                    "but Syncthing copies the changed note to your phone."
                ),
                destination=f"{application.path} in your vault",
                expected_result=f"{name}: {status}",
                risks=(
                    "Refused if the note changed after you loaded it (for example, Syncthing "
                    "brought an edit from your phone), so no one's edit is lost." + PC_ONLY
                ),
            )
        )
        day = today.isoformat()

        def written(result: dict[str, Any]) -> None:
            sha = result.get("sha256")
            if not isinstance(sha, str):
                return
            changed = replace(
                application,
                sha256=sha,
                status=status,
                updated=day,
                status_line=f"status: {status}",
                updated_line=f"updated: {day}",
            )
            with self._lock:
                if self._kept is not None:
                    items = tuple(
                        changed if a.path == application.path else a for a in self._kept.items
                    )
                    self._kept = replace(self._kept, items=items)

        with self._lock:
            self._writes[pending.approval_id] = written
        return pending

    # -- the weekly study plan (ADR-0042) ------------------------------------------------------

    def propose_plan(self) -> PendingApproval:
        """Read the gaps in this week's best Job Finder matches, for the local model to plan."""
        repo = self._jobfinder.get() if self._jobfinder is not None else None
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        today = self._today()
        since = since_of(today)
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=GAPS_TOOL,
                target=repo,
                params={"since": since.isoformat()},
                scope=(
                    f"Plan your study for {week_of(today)} from the gaps in the Job Finder "
                    f"matches of the last {DAYS} days (since {since.isoformat()})"
                ),
                data_read=(
                    f"Job Finder's matches as last downloaded (no new download): of the best "
                    f"{MAX_MATCHES} eligible ones found since that day, only their score, gaps "
                    "and tech stack, never the company, title, letter or link; and the names of "
                    "its study guides. Never profile.json, seen.json or the clone's files."
                ),
                data_written_or_sent=(
                    f"Nothing is written. Your local model ({STUDY_MODEL}) groups the gaps into "
                    "topics with small steps; nothing leaves the PC. If it isn't running, the "
                    "tech names the gaps mention most are shown instead."
                ),
                destination="The local model on this PC, then the Applications page that asked",
                expected_result=(
                    "Up to 5 topics to study this week, on the Applications page. The brief shows "
                    "only the topic names."
                ),
                risks=(
                    "Job postings are treated as data; the model's steps can still be off, so "
                    "each topic shows how many matches asked for it." + PC_ONLY
                ),
            )
        )

    def make_plan(self, result: dict[str, Any]) -> StudyPlan:
        """The plan for what ``career.read_gaps`` returned, kept for the rest of the week."""
        today = self._today()
        study = plan(self._router, result, today, week_of(today))
        with self._lock:
            self._plan = study
        return study

    def last_plan(self) -> StudyPlan | None:
        """This ISO week's plan, or None once the week has changed."""
        with self._lock:
            study = self._plan
            if study is not None and study.week != week_of(self._today()):
                self._plan = study = None
        return study

    def plan_brief(self, today: date) -> dict[str, Any]:
        """The brief's "Study this week": topic names only (ADR-0042)."""
        study = self.last_plan()
        if study is None or study.week != week_of(today):
            return {
                "state": "ok",
                "week": week_of(today),
                "planned": False,
                "remind": today.weekday() == 0,  # a Monday
                "topics": [],
            }
        return {
            "state": "ok",
            "week": study.week,
            "planned": True,
            "remind": False,
            "topics": [t.name for t in study.topics],
        }

    def propose_plan_note(self) -> PendingApproval:
        """Save this week's plan as a new note in 02_Areas/Career/Study; never overwrites."""
        study = self.last_plan()
        if study is None:
            raise CareerRefused("no_plan", "plan this week first")
        vault = self._vault()
        if not os.path.isdir(self._absolute(vault, STUDY_FOLDER)):
            raise CareerRefused("no_study_folder", f"create the {STUDY_FOLDER} folder first")
        relative = plan_path(study)
        return self._propose_note(
            vault,
            relative,
            plan_note(study),
            scope=f"Save your study plan for {study.week}: a new note {relative}",
            expected=f"New study plan note {relative}",
            risks=(
                "None beyond the new note. It is refused if that week's plan is already saved, "
                "so nothing is overwritten." + PC_ONLY
            ),
        )

    # -- the interview prep page (ADR-0043) -----------------------------------------------------

    def propose_prep(self, path: str) -> PendingApproval:
        """Read one interview's Job Finder research, matching project notes and guides."""
        application = self._find(path)
        if not application.job_id:
            raise CareerRefused("no_research", "only a job logged from Job Finder has research")
        if application.status != "interview":
            raise CareerRefused("not_interview", "prepare once the status is interview")
        repo = self._jobfinder.get() if self._jobfinder is not None else None
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        name = " - ".join(p for p in (application.company, application.role) if p)
        pending = self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=PREP_TOOL,
                target=repo,
                params={"job_id": application.job_id},
                scope=f"Prepare for your interview: {name}",
                data_read=(
                    "That one match in Job Finder's matches as last downloaded (no new "
                    "download): its research, interview questions, gaps and tech stack; the "
                    "titles of the study guide sections that mention that stack; and the name, "
                    "status and Next item of the notes in 03_Projects that mention it. RESTRICTED "
                    "notes are skipped. Never profile.json, seen.json or the clone's files."
                ),
                data_written_or_sent="Nothing is written. No model is used; nothing leaves the PC.",
                destination=DESTINATION,
                expected_result="An interview prep page on the Applications page",
                risks=(
                    "None: nothing is changed. Job Finder's research was written by its models "
                    "from the web, so check the facts." + PC_ONLY
                ),
            )
        )
        with self._lock:
            self._preps[pending.approval_id] = application
        return pending

    def propose_stack_prep(self, path: str, stack: object) -> PendingApproval:
        """For an interview logged by hand: the project notes and guides that touch its stack."""
        application = self._find(path)
        if application.status != "interview":
            raise CareerRefused("not_interview", "prepare once the status is interview")
        techs = typed_stack(stack)
        name = " - ".join(p for p in (application.company, application.role) if p)
        pending = self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=STACK_TOOL,
                target=STACK_TARGET,
                params={"stack": techs},
                scope=f"Prepare for your interview: {name}",
                data_read=(
                    "The name, status and Next item of the notes in 03_Projects that mention "
                    "the techs you typed (RESTRICTED notes are skipped), this week's study plan "
                    "topics, and, only when Job Finder is set and switched on, the titles of its "
                    "study guide sections that mention them. No Job Finder match, profile.json or "
                    "seen.json is read."
                ),
                data_written_or_sent="Nothing is written. No model is used; nothing leaves the PC.",
                destination=DESTINATION,
                expected_result="An interview prep page on the Applications page",
                risks="None: nothing is changed." + PC_ONLY,
            )
        )
        with self._lock:
            self._preps[pending.approval_id] = application
        return pending

    def _keep_prep(self, application: Application, result: dict[str, Any]) -> Prep:
        study = self.last_plan()
        topics = [t.name for t in study.topics] if study is not None else []
        stack = (
            result["stack"] if "stack" in result else result.get("job", {}).get("tech_stack", [])
        )
        prep = Prep(
            path=application.path,
            company=application.company,
            role=application.role,
            day=self._today(),
            read=result,
            study=study_topics(topics, stack),
        )
        with self._lock:
            self._prep = prep
        return prep

    def last_prep(self) -> Prep | None:
        """The last prep page, kept until another one or a restart."""
        with self._lock:
            return self._prep

    def propose_prep_note(self) -> PendingApproval:
        """Save the prep page as a new note in 02_Areas/Career/Interviews; never overwrites."""
        prep = self.last_prep()
        if prep is None:
            raise CareerRefused("no_prep", "prepare for an interview first")
        vault = self._vault()
        if not os.path.isdir(self._absolute(vault, PREP_FOLDER)):
            raise CareerRefused("no_interview_folder", f"create the {PREP_FOLDER} folder first")
        relative = prep_path(prep)
        return self._propose_note(
            vault,
            relative,
            prep_note(prep),
            scope=f"Save your interview prep: a new note {relative}",
            expected=f"New interview prep note {relative}",
            risks=(
                "None beyond the new note. It is refused if a prep note for that job is already "
                "there, so nothing is overwritten." + PC_ONLY
            ),
        )

    # -- running cards --------------------------------------------------------------------------

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        with self._lock:
            written = self._writes.pop(pending.approval_id, None)
            application = self._preps.pop(pending.approval_id, None)
        result = self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)
        if pending.operation.tool == TOOL:
            return self._remember(result)
        if application is not None and pending.operation.tool in (PREP_TOOL, STACK_TOOL):
            self._keep_prep(application, result)
        if written is not None:
            written(result)
        return result

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        with self._lock:
            self._writes.pop(pending.approval_id, None)
            self._preps.pop(pending.approval_id, None)
        self._gateway.cancel(pending.approval_id, reason, actor=actor)

    def _remember(self, result: dict[str, Any]) -> dict[str, Any]:
        """Keep the read for later status changes; the page gets it without the kept lines."""
        items: list[Application] = []
        shown: list[dict[str, Any]] = []
        for raw in result.get("applications", []):
            kept = raw.get("kept", {})
            items.append(
                Application(
                    path=raw["path"],
                    sha256=kept.get("sha256", ""),
                    company=raw["company"],
                    role=raw["role"],
                    status=raw["status"],
                    applied=raw["applied"],
                    updated=raw["updated"],
                    link=raw["link"],
                    job_id=raw.get("job_id", ""),
                    status_line=kept.get("status_line"),
                    updated_line=kept.get("updated_line"),
                )
            )
            shown.append({k: v for k, v in raw.items() if k != "kept"})
        with self._lock:
            self._kept = Applications(items=tuple(items), more=bool(result.get("more")))
        return {**result, "applications": shown}

    def shown(self) -> list[dict[str, Any]] | None:
        """The kept list as the page shows it, with today's Follow up? tags."""
        kept = self.kept()
        if kept is None:
            return None
        today = self._today()
        return [a.public(today) for a in kept.items]
