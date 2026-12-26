"""What each part of the morning brief reads (ADR-0036). Read-only, and never over the network.

- ``jobs``: the newest run's matches from Job Finder's clone at its last fetched ``origin/main``,
  through the same ``JobFinderReader`` the Jobs page uses. It never fetches; that stays the
  approved ``jobfinder.read``.
- ``inbox``: the notes directly in ``00_Inbox/Mobile``, read as Chat search reads notes, so a
  restricted note, a hidden or restricted folder and an imported-chats folder whose source is off
  are left out. ``suggested`` counts those with a folder suggested today on the Notes page
  (ADR-0038), from the notes agent's memory; the brief itself never asks a model.
- ``projects``: the first open item under the "Next" heading (or "Next (...)", ADR-0047) of each
  note directly in ``03_Projects``, skipping notes marked ``status: done`` or ``archived``.
- ``deadlines``: the open dated lines of ``02_Areas/Renewals.md`` (``- 2027-01-14 Hostinger``),
  due within 30 days or overdue. Only the date and a short name are kept: amounts, currency and
  any run of four or more digits (a card or account number) are cut out first (ADR-0037).
- ``review``: each project's name and commit count from this week's review on the Notes page
  (ADR-0040), from the notes agent's memory, and on a Monday without one, a reminder to run it.
  The brief never reads a repository or asks a model itself.
- ``applications``: how many application notes in ``02_Areas/Career/Applications`` are at each
  status, and how many to follow up (ADR-0041); counts only, read by ``tools/career.py``.
- ``study``: the topic names of this week's study plan on the Applications page (ADR-0042), from
  the career agent's memory, and on a Monday without one, a reminder to plan.
- ``repos``: the names and counts of the repositories with unfinished work from today's check on
  the Developer page (ADR-0046), from the Developer agent's memory; never a branch or file name.

Everything here is untrusted text (X3): cleaned and capped, shown as plain text and never given
to a model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.tools.job_finder import JobRefused
from syrion_runtime.tools.untrusted import clean_text

INBOX = "00_Inbox/Mobile"
PROJECTS = "03_Projects"
MAX_TOP = 5  # job matches named
MAX_INBOX_NAMES = 10
MAX_INBOX_READ = 100  # notes looked at to count what's waiting
MAX_PROJECTS = 20
MAX_TEXT = 200
FINISHED = frozenset({"done", "archived", "dropped", "finished"})
RENEWALS = "02_Areas/Renewals.md"
AHEAD_DAYS = 30  # shown this many days ahead
SOON_DAYS = 7  # "in 7 days or less": also a banner on Home
MAX_DEADLINES = 20
MAX_LINES = 500  # dated lines looked at

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[( |x|X)\]\s+)?(.*\S)\s*$")
_FIELD = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$")

_DATED = re.compile(
    r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[( |x|X)\]\s+)?(\d{4})-(\d{2})-(\d{2})\b[\s:,-]*(.*?)\s*$"
)
_CURRENCY = "$€£¥₱"
_MONEY = re.compile(
    r"(?:[" + _CURRENCY + r"]\s?\d[\d,. ]*\d|[" + _CURRENCY + r"]\s?\d"
    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:CAD|USD|EUR|GBP|PHP|dollars?|pesos?)\b"
    r"|\b(?:CAD|USD|EUR|GBP|PHP)\s?\d[\d,]*(?:\.\d+)?|(?<!\d)\d+[.,]\d{2}(?!\d))"
    r"(?:\s?(?:/|per\s+)(?:yr|year|mo|month|wk|week|annum)\b)?",
    re.IGNORECASE,
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LONG_NUMBER = re.compile(r"\d(?:[\s-]?\d){3,}")
_DASHES = "\u2013\u2014"  # en and em dash
_LEFTOVER = re.compile(r"[\s\-" + _DASHES + r":,;/|()\[\]]+$|^[\s\-" + _DASHES + r":,;/|]+")

Section = dict[str, Any]


def frontmatter(text: str) -> dict[str, str]:
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:40]:
        if line.strip() in ("---", "..."):
            return fields
        found = _FIELD.match(line)
        if found:
            fields.setdefault(found[1].casefold(), found[2].strip("'\"").strip())
    return {}  # never closed: no fields


def title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        found = _HEADING.match(line)
        if found and len(found[1]) == 1:
            return clean_text(found[2], 120) or fallback
    return fallback


def is_next_heading(words: str) -> bool:
    """ "Next", "Next:", "Next (Syrion Phase 8)" or "Next: this month"; not "Nextcloud"."""
    words = words.strip().casefold()
    if words.rstrip(":").strip() == "next":
        return True
    return re.match(r"next\s*(?:\(|:)", words) is not None


def next_item(text: str) -> str | None:
    """The first open list item under the note's "Next" heading, or None."""
    inside = False
    level = 0
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            if inside and len(heading[1]) <= level:
                return None
            if not inside and is_next_heading(heading[2]):
                inside, level = True, len(heading[1])
            continue
        if not inside:
            continue
        item = _ITEM.match(line)
        if item and item[1] not in ("x", "X"):
            words = item[2].replace("**", "").replace("__", "").strip()
            return clean_text(words, MAX_TEXT) or None
    return None


def deadline_name(text: str) -> str | None:
    """A dated line's name with amounts, currency and long numbers cut out (ADR-0037)."""
    words = _CONTROL.sub(" ", text.replace("**", "").replace("__", ""))
    words = _LONG_NUMBER.sub(" ", _MONEY.sub(" ", words))
    words = re.sub(r"[" + _CURRENCY + r"]", " ", words)
    words = re.sub(r"\(\s*\)|\[\s*\]", " ", words)
    words = re.sub(r"\s+([,;:])", r"\1", re.sub(r"\s+", " ", words))
    words = _LEFTOVER.sub("", words).strip()
    return clean_text(words, 120) or None


def deadlines(text: str, today: date) -> Section:
    """The open dated lines due within ``AHEAD_DAYS`` or overdue, soonest first."""
    due: list[dict[str, Any]] = []
    later = 0
    seen = 0
    for line in text.splitlines():
        found = _DATED.match(line)
        if not found or found[1] in ("x", "X"):
            continue
        seen += 1
        if seen > MAX_LINES:
            break
        try:
            when = date(int(found[2]), int(found[3]), int(found[4]))
        except ValueError:
            continue
        days = (when - today).days
        if days > AHEAD_DAYS:
            later += 1
            continue
        level = "overdue" if days < 0 else "soon" if days <= SOON_DAYS else "ahead"
        due.append(
            {
                "date": when.isoformat(),
                "name": deadline_name(found[5]) or "(no name)",
                "days": days,
                "level": level,
            }
        )
    due.sort(key=lambda item: (item["date"], item["name"]))
    return {
        "state": "ok",
        "items": due[:MAX_DEADLINES],
        "more": len(due) > MAX_DEADLINES,
        "later": later,
    }


def stem(relative: str) -> str:
    name = relative.rsplit("/", 1)[-1]
    return name[:-3] if name.casefold().endswith(".md") else name


def _deadlines_off(_: date) -> Section:
    return {"state": "off"}


def _websites_off() -> Section:
    return {"state": "off"}


def _review_off(_: date) -> Section:
    return {"state": "off"}


def _applications_off(_: date) -> Section:
    return {"state": "off"}


def _study_off(_: date) -> Section:
    return {"state": "off"}


def _repos_off(_: date) -> Section:
    return {"state": "off"}


def _mail_off() -> Section:
    return {"state": "off"}


@dataclass(frozen=True, slots=True)
class BriefReaders:
    jobs: Callable[[], Section]
    inbox: Callable[[], Section]
    projects: Callable[[], Section]
    deadlines: Callable[[date], Section] = _deadlines_off
    websites: Callable[[], Section] = _websites_off
    review: Callable[[date], Section] = _review_off
    applications: Callable[[date], Section] = _applications_off
    study: Callable[[date], Section] = _study_off
    repos: Callable[[date], Section] = _repos_off
    mail: Callable[[], Section] = _mail_off


def jobs_section(source: JobsSource) -> Section:
    repo = source.repo()
    if repo is None:
        return {"state": "unavailable", "code": "not_set"}
    try:
        read = source.latest(repo)
    except JobRefused as refused:
        return {"state": "unavailable", "code": refused.code}
    newest = read["brief"]
    wanted = set(newest["top"])
    top = [
        {
            "id": m["id"],
            "title": m["title"],
            "company": m["company"],
            "score": m["score"],
            "url": m["url"],
        }
        for m in read["matches"]
        if m["id"] in wanted
    ][:MAX_TOP]
    return {
        "state": "ok",
        "date": newest["date"],
        "new": newest["new"],
        "committed": read["committed"],
        "top": top,
    }


def _none_suggested() -> frozenset[str]:
    return frozenset()


def inbox_section(
    reader: VaultReader, suggested: Callable[[], frozenset[str]] = _none_suggested
) -> Section:
    vault = reader.vault()
    if vault is None:
        return {"state": "unavailable", "code": "no_vault"}
    listed = reader.folder_notes(vault, INBOX)
    if listed is None:
        return {"state": "unavailable", "code": "no_folder"}
    waiting = [path for path in listed[:MAX_INBOX_READ] if reader.read(vault, path) is not None]
    with_folder = suggested()
    return {
        "state": "ok",
        "count": len(waiting),
        "suggested": sum(path in with_folder for path in waiting),
        "more": len(listed) > MAX_INBOX_READ,
        "notes": [clean_text(stem(path), 120) for path in waiting[:MAX_INBOX_NAMES]],
    }


def projects_section(reader: VaultReader) -> Section:
    vault = reader.vault()
    if vault is None:
        return {"state": "unavailable", "code": "no_vault"}
    listed = reader.folder_notes(vault, PROJECTS)
    if listed is None:
        return {"state": "unavailable", "code": "no_folder"}
    items: list[dict[str, Any]] = []
    more = False
    for path in listed:
        if len(items) >= MAX_PROJECTS:
            more = True
            break
        note = reader.read(vault, path)
        if note is None:
            continue
        status = frontmatter(note.text).get("status", "").casefold()
        if status in FINISHED:
            continue
        items.append(
            {
                "note": path,
                "name": title(note.text, clean_text(stem(path), 120)),
                "status": clean_text(status, 40) or None,
                "next": next_item(note.text),
            }
        )
    return {"state": "ok", "items": items, "more": more}


def deadlines_section(reader: VaultReader, today: date) -> Section:
    vault = reader.vault()
    if vault is None:
        return {"state": "unavailable", "code": "no_vault"}
    note = reader.read(vault, RENEWALS)
    if note is None:
        return {"state": "unavailable", "code": "no_note"}
    return deadlines(note.text, today)


def readers(
    jobs: JobsSource,
    vault: VaultReader,
    suggested: Callable[[], frozenset[str]] = _none_suggested,
    websites: Callable[[], Section] = _websites_off,
    review: Callable[[date], Section] = _review_off,
    applications: Callable[[date], Section] = _applications_off,
    study: Callable[[date], Section] = _study_off,
    repos: Callable[[date], Section] = _repos_off,
    mail: Callable[[], Section] = _mail_off,
) -> BriefReaders:
    return BriefReaders(
        jobs=lambda: jobs_section(jobs),
        inbox=lambda: inbox_section(vault, suggested),
        projects=lambda: projects_section(vault),
        deadlines=lambda today: deadlines_section(vault, today),
        websites=websites,
        review=review,
        applications=applications,
        study=study,
        repos=repos,
        mail=mail,
    )
