"""The application tracker's notes (ADR-0041, part 8b-1).

Each job application is one note directly in ``02_Areas/Career/Applications``, written by the
career agent through an ordinary ``obsidian.create_note`` card and changed through an ordinary
``obsidian.edit_note`` card. Its frontmatter holds what the tracker needs:

    ---
    type: application
    company: "Acme"
    role: "Backend Developer"
    status: applied
    applied: 2026-12-03
    updated: 2026-12-03
    link: "https://..."
    ---

One R0 tool, ``career.read_applications``, reads those notes after the owner approves its card on
the PC: the frontmatter fields above and the note's SHA-256, never the rest of the note. RESTRICTED
notes, hidden files and notes in subfolders are skipped, as Chat search skips them. The brief reads
the same notes under its own switch and keeps only the counts.

Everything read is untrusted text (X3): cleaned and capped, shown as plain text and never given
to a model. Nothing here sends anything anywhere, and Syrion never applies to a job.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from syrion_runtime.brief.sections import frontmatter, stem
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.tools.notes import NoteRefused
from syrion_runtime.tools.untrusted import clean_text
from syrion_runtime.tools.vault import VaultStore

TOOL = "career.read_applications"
FOLDER = "02_Areas/Career/Applications"
STATUSES: tuple[str, ...] = ("applied", "interview", "offer", "rejected", "withdrawn")
FOLLOW_UP_DAYS = 14  # an application at "applied" this long without a change
MAX_APPLICATIONS = 200  # notes read; the result says when there were more
MAX_PAST_DAYS = 366  # how far back an application may be dated
NAME_CHARS = 120  # company and role, each
TEXT_CHARS = 200  # location
LINK_CHARS = 2000

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FIELD_LINE = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$")
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*#^\[\]]+')  # not allowed in a file name, or Obsidian links


class CareerRefused(NoteRefused):
    """A career request refused: same stable codes and quoting rules as the note tools."""


def _day(value: str) -> date | None:
    value = value.strip()
    if not _DATE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _lines(text: str) -> dict[str, str]:
    """The exact frontmatter line of each field, as the note has it, for an edit to replace."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    found: dict[str, str] = {}
    for line in lines[1:40]:
        if line.strip() in ("---", "..."):
            return found
        match = _FIELD_LINE.match(line)
        if match:
            found.setdefault(match[1].casefold(), line)
    return {}


def https_link(value: object) -> str | None:
    link = clean_text(value, LINK_CHARS)
    return link if link.startswith("https://") and not re.search(r"\s", link) else None


@dataclass(frozen=True, slots=True)
class Application:
    path: str  # relative to the vault, with "/"
    sha256: str  # of the note as read; an edit is refused if the note changed since
    company: str
    role: str
    status: str  # one of STATUSES, or "other" for anything else the owner wrote
    applied: str | None  # YYYY-MM-DD
    updated: str | None
    link: str | None
    status_line: str | None  # the exact line, for the status edit
    updated_line: str | None
    job_id: str = ""  # Job Finder's id, when it was logged from the Jobs page

    def follow_up(self, today: date) -> bool:
        """Still at "applied" ``FOLLOW_UP_DAYS`` days after it was applied or last changed."""
        if self.status != "applied":
            return False
        last = _day(self.updated or "") or _day(self.applied or "")
        return last is not None and (today - last).days >= FOLLOW_UP_DAYS

    def public(self, today: date) -> dict[str, Any]:
        return {
            "path": self.path,
            "company": self.company,
            "role": self.role,
            "status": self.status,
            "applied": self.applied,
            "updated": self.updated,
            "link": self.link,
            "job_id": self.job_id,
            "follow_up": self.follow_up(today),
        }

    def kept(self) -> dict[str, Any]:
        """What the career agent keeps for a later status edit; never sent to the page."""
        return {
            "sha256": self.sha256,
            "status_line": self.status_line,
            "updated_line": self.updated_line,
        }


def parse_application(path: str, sha256: str, text: str) -> Application:
    fields = frontmatter(text)
    lines = _lines(text)
    status = fields.get("status", "").casefold()
    applied = fields.get("applied", "")
    updated = fields.get("updated", "")
    return Application(
        path=path,
        sha256=sha256,
        company=clean_text(fields.get("company", ""), NAME_CHARS),
        role=clean_text(fields.get("role", ""), NAME_CHARS) or clean_text(stem(path), NAME_CHARS),
        status=status if status in STATUSES else "other",
        applied=applied if _day(applied) else None,
        updated=updated if _day(updated) else None,
        link=https_link(fields.get("link", "")),
        status_line=lines.get("status"),
        updated_line=lines.get("updated"),
        job_id=clean_text(fields.get("job_id", ""), 120),
    )


def read_applications(vault_reader: VaultReader) -> tuple[list[Application], bool]:
    """Every application note directly in the folder, newest first; whether there were more."""
    vault = vault_reader.vault()
    if vault is None:
        raise CareerRefused("source_off", "the vault is switched off in Settings")
    listed = vault_reader.folder_notes(vault, FOLDER)
    if listed is None:
        raise CareerRefused("no_career_folder", f"the vault has no {FOLDER} folder")
    found: list[Application] = []
    for path in listed[:MAX_APPLICATIONS]:
        note = vault_reader.read(vault, path)
        if note is not None:
            found.append(parse_application(path, note.sha256, note.text))
    found.sort(key=lambda a: (a.updated or a.applied or "", a.path), reverse=True)
    return found, len(listed) > MAX_APPLICATIONS


def counts(applications: list[Application], today: date) -> dict[str, Any]:
    """What the brief shows: how many at each status, and how many to follow up. No names."""
    by_status = dict.fromkeys((*STATUSES, "other"), 0)
    for application in applications:
        by_status[application.status] += 1
    return {
        "total": len(applications),
        "statuses": by_status,
        "follow_up": sum(a.follow_up(today) for a in applications),
    }


def applications_section(vault_reader: VaultReader, today: date) -> dict[str, Any]:
    """The brief's "Applications" (ADR-0041): counts only, never a company or a role."""
    try:
        applications, more = read_applications(vault_reader)
    except CareerRefused as refused:
        code = "no_vault" if refused.code == "source_off" else "no_folder"
        return {"state": "unavailable", "code": code}
    return {"state": "ok", **counts(applications, today), "more": more}


# -- writing a new application note -------------------------------------------------------------


def _quoted(value: str) -> str:
    """A frontmatter value in double quotes, safe for any text the owner typed."""
    return '"' + value.replace("\\", "/").replace('"', "'") + '"'


def _plain(value: str) -> str:
    """Text for the note's body: one line, and no wiki link or embed can start."""
    return value.replace("[[", "[ [").replace("![", "! [")


def file_name(company: str, role: str) -> str:
    """``Acme - Backend Developer.md``: safe on Windows and in Obsidian links."""

    def part(text: str) -> str:
        text = _UNSAFE_NAME.sub(" ", text)
        return re.sub(r"\s+", " ", text).strip(" .")[:80].strip(" .")

    name = " - ".join(p for p in (part(company), part(role)) if p)
    if not name:
        raise CareerRefused("invalid_params", "name the company or the role")
    return name + ".md"


@dataclass(frozen=True, slots=True)
class NewApplication:
    company: str
    role: str
    applied: date
    link: str | None = None
    location: str = ""
    score: int | None = None  # Job Finder's match score
    job_id: str = ""  # Job Finder's id for the match


def check_new(
    *,
    company: str,
    role: str,
    applied: str,
    link: str | None,
    location: str,
    score: int | None,
    job_id: str,
    today: date,
) -> NewApplication:
    """What the page sent, cleaned; refuses what can't go in a note."""
    company = clean_text(company, NAME_CHARS)
    role = clean_text(role, NAME_CHARS)
    if not company or not role:
        raise CareerRefused("invalid_params", "name both the company and the role")
    day = _day(applied)
    if day is None:
        raise CareerRefused("invalid_params", "the date is YYYY-MM-DD")
    if day > today:
        raise CareerRefused("invalid_date", "the date can't be in the future")
    if day < today - timedelta(days=MAX_PAST_DAYS):
        raise CareerRefused("invalid_date", "the date is more than a year ago")
    clean_link = None
    if link:
        clean_link = https_link(link)
        if clean_link is None:
            raise CareerRefused("invalid_link", "the link starts with https://")
    if score is not None and not 0 <= score <= 100:
        raise CareerRefused("invalid_params", "the score is 0 to 100")
    return NewApplication(
        company=company,
        role=role,
        applied=day,
        link=clean_link,
        location=clean_text(location, TEXT_CHARS),
        score=score,
        job_id=clean_text(job_id, 120),
    )


def application_note(new: NewApplication) -> tuple[str, str]:
    """The new note's path relative to the vault, and its text."""
    path = f"{FOLDER}/{file_name(new.company, new.role)}"
    day = new.applied.isoformat()
    lines = [
        "---",
        "type: application",
        f"company: {_quoted(new.company)}",
        f"role: {_quoted(new.role)}",
        "status: applied",
        f"applied: {day}",
        f"updated: {day}",
    ]
    if new.link:
        lines.append(f"link: {_quoted(new.link)}")
    if new.location:
        lines.append(f"location: {_quoted(new.location)}")
    if new.score is not None:
        lines.append(f"score: {new.score}")
    if new.job_id:
        lines.append(f"job_id: {_quoted(new.job_id)}")
    lines.append(f"source: {'Job Finder' if new.job_id else 'manual'}")
    lines += [
        "---",
        "",
        f"# {_plain(new.role)} at {_plain(new.company)}",
        "",
        f"Applied on {day}.",
        "",
        "## Notes",
        "",
    ]
    return path, "\n".join(lines)


def status_edits(application: Application, status: str, today: date) -> list[dict[str, str]]:
    """The edit card's changes: the status line, and the updated line (added if missing)."""
    if status not in STATUSES:
        raise CareerRefused("invalid_status", "the status is one of " + ", ".join(STATUSES))
    if application.status == status:
        raise CareerRefused("same_status", f"it is already {status}")
    if application.status_line is None:
        raise CareerRefused("no_status_line", "the note has no status: line in its frontmatter")
    new_status = f"status: {status}"
    day = f"updated: {today.isoformat()}"
    if application.updated_line is None:
        return [{"old": application.status_line, "new": f"{new_status}\n{day}"}]
    if application.updated_line == day:
        return [{"old": application.status_line, "new": new_status}]
    return [
        {"old": application.status_line, "new": new_status},
        {"old": application.updated_line, "new": day},
    ]


# -- the read tool ------------------------------------------------------------------------------


def career_tools(
    vaults: VaultStore,
    vault_reader: VaultReader,
    today: Callable[[], date] = date.today,
) -> list[ToolSpec]:
    """``career.read_applications``: R0, approved on the PC only."""

    def folder() -> str:
        vault = vault_reader.vault()
        if vault is None:
            if vaults.get() is None:
                raise CareerRefused("no_vault", "run `syrion vault set PATH` at the PC")
            raise CareerRefused("source_off", "the vault is switched off in Settings")
        path = vault_reader.absolute(vault, FOLDER)
        if path is None or vault_reader.folder_notes(vault, FOLDER) is None:
            raise CareerRefused("no_career_folder", f"the vault has no {FOLDER} folder")
        return path

    def validate(operation: OperationFields) -> None:
        if operation.params:
            raise CareerRefused("invalid_params", "this tool takes no parameters")
        if folder() != operation.target:
            raise CareerRefused("vault_moved", "the vault changed since this was proposed")

    def execute(operation: OperationRequest) -> dict[str, Any]:
        validate(operation)
        applications, more = read_applications(vault_reader)
        day = today()
        return {
            "applications": [a.public(day) | {"kept": a.kept()} for a in applications],
            "more": more,
            "follow_up_days": FOLLOW_UP_DAYS,
        }

    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
