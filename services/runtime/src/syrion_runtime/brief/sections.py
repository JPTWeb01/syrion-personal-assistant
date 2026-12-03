"""What each part of the morning brief reads (ADR-0036). Read-only, and never over the network.

- ``jobs``: the newest run's matches from Job Finder's clone at its last fetched ``origin/main``,
  through the same ``JobFinderReader`` the Jobs page uses. It never fetches; that stays the
  approved ``jobfinder.read``.
- ``inbox``: the notes directly in ``00_Inbox/Mobile``, read as Chat search reads notes, so a
  restricted note, a hidden or restricted folder and an imported-chats folder whose source is off
  are left out.
- ``projects``: the first open item under the "Next" heading of each note directly in
  ``03_Projects``, skipping notes marked ``status: done`` or ``archived``.

Everything here is untrusted text (X3): cleaned and capped, shown as plain text and never given
to a model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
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

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[( |x|X)\]\s+)?(.*\S)\s*$")
_FIELD = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*?)\s*$")

Section = dict[str, Any]


def _frontmatter(text: str) -> dict[str, str]:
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


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        found = _HEADING.match(line)
        if found and len(found[1]) == 1:
            return clean_text(found[2], 120) or fallback
    return fallback


def next_item(text: str) -> str | None:
    """The first open list item under the note's "Next" heading, or None."""
    inside = False
    level = 0
    for line in text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            if inside and len(heading[1]) <= level:
                return None
            if not inside and heading[2].strip().casefold().rstrip(":") == "next":
                inside, level = True, len(heading[1])
            continue
        if not inside:
            continue
        item = _ITEM.match(line)
        if item and item[1] not in ("x", "X"):
            words = item[2].replace("**", "").replace("__", "").strip()
            return clean_text(words, MAX_TEXT) or None
    return None


def _stem(relative: str) -> str:
    name = relative.rsplit("/", 1)[-1]
    return name[:-3] if name.casefold().endswith(".md") else name


@dataclass(frozen=True, slots=True)
class BriefReaders:
    jobs: Callable[[], Section]
    inbox: Callable[[], Section]
    projects: Callable[[], Section]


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


def inbox_section(reader: VaultReader) -> Section:
    vault = reader.vault()
    if vault is None:
        return {"state": "unavailable", "code": "no_vault"}
    listed = reader.folder_notes(vault, INBOX)
    if listed is None:
        return {"state": "unavailable", "code": "no_folder"}
    waiting = [path for path in listed[:MAX_INBOX_READ] if reader.read(vault, path) is not None]
    return {
        "state": "ok",
        "count": len(waiting),
        "more": len(listed) > MAX_INBOX_READ,
        "notes": [clean_text(_stem(path), 120) for path in waiting[:MAX_INBOX_NAMES]],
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
        status = _frontmatter(note.text).get("status", "").casefold()
        if status in FINISHED:
            continue
        items.append(
            {
                "note": path,
                "name": _title(note.text, clean_text(_stem(path), 120)),
                "status": clean_text(status, 40) or None,
                "next": next_item(note.text),
            }
        )
    return {"state": "ok", "items": items, "more": more}


def readers(jobs: JobsSource, vault: VaultReader) -> BriefReaders:
    return BriefReaders(
        jobs=lambda: jobs_section(jobs),
        inbox=lambda: inbox_section(vault),
        projects=lambda: projects_section(vault),
    )
