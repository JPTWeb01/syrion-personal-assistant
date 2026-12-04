"""The Productivity agent's task list (ADR-0047, part 7g).

One R0 tool, ``productivity.read_tasks``, runs after the owner approves its card on the Tasks page,
on the PC only. It reads the open items under the "Next" heading of each note directly in
``03_Projects`` (skipping notes marked done or archived, RESTRICTED notes and hidden folders, as
the brief reads them). A heading counts when it says "Next", or "Next" followed by words in
brackets or after a colon (``## Next (Syrion Phase 8)``). An item is a top-level list line, with
any indented lines under it; ticked ``[x]`` items and empty ones (``1.``) are skipped. The first
``YYYY-MM-DD`` in an item is its due day.

Marking an item done is ``obsidian.edit_note`` with the edits ``done_edits`` builds: the item
leaves the "Next" list, the numbered items after it are renumbered, and it is added at the top of a
"Done" list with today's date, made after the "Next" list at the same level if the note has none.
The ``updated:`` line becomes today. The edit tool checks the note is still the version read,
keeps a backup first and keeps the note's own line endings.

Everything shown is untrusted text (X3): cleaned and capped, shown as plain text and never given
to a model. The edits carry the note's own lines back to the same note.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from syrion_runtime.brief.sections import (
    FINISHED,
    PROJECTS,
    frontmatter,
    is_next_heading,
    stem,
    title,
)
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.tools.notes import NoteRefused, apply_edits
from syrion_runtime.tools.untrusted import clean_text
from syrion_runtime.tools.vault import VaultStore

TOOL = "productivity.read_tasks"
MAX_NOTES = 40
MAX_TASKS = 30  # per note
TASK_CHARS = 300
DONE = "done"

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(?:[-*+]|(\d{1,3})([.)]))\s+(?:\[( |x|X)\]\s+)?(.*\S)\s*$")
_EMPTY_ITEM = re.compile(r"^(?:[-*+]|\d{1,3}[.)])\s*(?:\[[ xX]\])?\s*$")
_NUMBERED = re.compile(r"^(\d{1,3})([.)])(\s+)")
_DAY = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_FIELD_UPDATED = re.compile(r"^updated\s*:", re.IGNORECASE)


class TasksRefused(NoteRefused):
    """A task request refused: same stable codes and quoting rules as the note tools."""


def _is_done_heading(words: str) -> bool:
    return words.strip().casefold().rstrip(":").strip() == DONE


def _due(text: str) -> str | None:
    for found in _DAY.finditer(text):
        try:
            return date(int(found[1]), int(found[2]), int(found[3])).isoformat()
        except ValueError:
            continue
    return None


@dataclass(frozen=True, slots=True)
class Task:
    index: int  # its place among the open items, from 0
    text: str  # cleaned, to show
    due: str | None
    start: int  # line numbers in the note, end exclusive
    end: int
    words: str  # the item's own words, as the note has them


@dataclass(frozen=True, slots=True)
class NoteTasks:
    path: str  # relative to the vault, with "/"
    name: str
    status: str | None
    sha256: str
    text: str  # the note with "\n" line breaks
    tasks: tuple[Task, ...]
    more: bool  # more open items than MAX_TASKS
    heading: bool  # the note has a "Next" heading

    def public(self) -> dict[str, Any]:
        return {
            "note": self.path,
            "name": self.name,
            "status": self.status,
            "next_heading": self.heading,
            "tasks": [{"index": t.index, "text": t.text, "due": t.due} for t in self.tasks],
            "more": self.more,
        }


def _section(lines: list[str]) -> tuple[int, int, int] | None:
    """The first "Next" section: its heading line, the line after its end, and its level."""
    for number, line in enumerate(lines):
        heading = _HEADING.match(line)
        if heading and is_next_heading(heading[2]):
            level = len(heading[1])
            for end in range(number + 1, len(lines)):
                inner = _HEADING.match(lines[end])
                if inner and len(inner[1]) <= level:
                    return number, end, level
            return number, len(lines), level
    return None


def _items(lines: list[str], start: int, end: int) -> list[tuple[int, int, re.Match[str]]]:
    """Each open top-level item in lines[start:end]: its first line, its end, and its match."""
    found: list[tuple[int, int, re.Match[str]]] = []
    number = start
    while number < end:
        item = _ITEM.match(lines[number])
        if item is None:
            number += 1
            continue
        last = number + 1
        while last < end and lines[last][:1] in (" ", "\t") and lines[last].strip():
            last += 1  # its indented lines go with it
        if item[3] not in ("x", "X"):
            found.append((number, last, item))
        number = last
    return found


def parse_tasks(path: str, sha256: str, raw: str) -> NoteTasks:
    text = raw.lstrip("﻿").replace("\r\n", "\n")
    lines = text.split("\n")
    name = title(text, clean_text(stem(path), 120))
    status = clean_text(frontmatter(text).get("status", "").casefold(), 40) or None
    section = _section(lines)
    tasks: list[Task] = []
    more = False
    if section is not None:
        heading, end, _ = section
        for start, last, item in _items(lines, heading + 1, end):
            if len(tasks) >= MAX_TASKS:
                more = True
                break
            words = item[4]
            shown = clean_text(words.replace("**", "").replace("__", ""), TASK_CHARS)
            if not shown:
                continue
            tasks.append(Task(len(tasks), shown, _due(words), start, last, words))
    return NoteTasks(path, name, status, sha256, text, tuple(tasks), more, section is not None)


def read_tasks(vault_reader: VaultReader) -> tuple[list[NoteTasks], bool]:
    """Every open project note's tasks, in name order; whether there were more notes."""
    vault = vault_reader.vault()
    if vault is None:
        raise TasksRefused("source_off", "the vault is switched off in Settings")
    listed = vault_reader.folder_notes(vault, PROJECTS)
    if listed is None:
        raise TasksRefused("no_projects_folder", f"the vault has no {PROJECTS} folder")
    found: list[NoteTasks] = []
    more = False
    for path in listed:
        note = vault_reader.read(vault, path)
        if note is None:
            continue
        if frontmatter(note.text).get("status", "").casefold() in FINISHED:
            continue
        if len(found) >= MAX_NOTES:
            more = True
            break
        found.append(parse_tasks(path, note.sha256, note.text))
    return found, more


# -- marking an item done -------------------------------------------------------------------------


def done_edits(note: NoteTasks, index: int, today: date) -> tuple[list[dict[str, str]], str]:
    """The edit card's changes to move one item to the Done list, and the note as it will be."""
    task = next((t for t in note.tasks if t.index == index), None)
    if task is None:
        raise TasksRefused("not_loaded", "that item isn't in the last load; load again")
    lines = note.text.split("\n")
    section = _section(lines)
    if section is None:
        raise TasksRefused("not_loaded", "that item isn't in the last load; load again")
    heading, end, level = section
    first = lines[task.start]
    numbered = _NUMBERED.match(first)

    # The Next list without the item, renumbered from its first number.
    kept = lines[heading : task.start] + lines[task.end : end]
    # From the list's own first number, which may be the item's.
    first_number = next(
        (
            int(match[1])
            for line in lines[heading + 1 : end]
            if (match := _NUMBERED.match(line)) is not None and _ITEM.match(line) is not None
        ),
        1,
    )
    counter = first_number - 1
    renumbered: list[str] = []
    for line in kept:
        match = _NUMBERED.match(line)
        if match is not None and _ITEM.match(line) is not None:
            counter += 1
            line = f"{counter}{match[2]}{match[3]}{line[match.end() :]}"
        renumbered.append(line)
    # Like the note's own template: an emptied numbered list keeps one "1."
    if (
        numbered is not None
        and not _items(renumbered, 1, len(renumbered))
        and not any(_EMPTY_ITEM.match(line) for line in renumbered[1:])
    ):
        renumbered.insert(1 + _leading_blank(renumbered), f"1{numbered[2]}")

    entry = [f"- {today.isoformat()} {task.words}", *lines[task.start + 1 : task.end]]
    edits: list[dict[str, str]] = []
    done_line = _done_heading(lines, heading, end)
    old_block = "\n".join(lines[heading:end])
    if done_line is None:
        body, blanks = _trim(renumbered)
        new_lines = [
            *body,
            "",
            f"{'#' * level} Done",
            *entry,
            *(blanks or ([""] if end < len(lines) else [])),
        ]
    else:
        new_lines = renumbered
        old = "\n" + lines[done_line]
        tail = "\n" if done_line + 1 < len(lines) else ""
        edits.append({"old": old + tail, "new": old + "\n" + "\n".join(entry) + tail})
    edits.insert(0, {"old": old_block, "new": "\n".join(new_lines)})

    updated = next(
        (n for n in range(1, min(len(lines), 40)) if _FIELD_UPDATED.match(lines[n])), None
    )
    day = f"updated: {today.isoformat()}"
    if (
        updated is not None
        and lines[0].strip() == "---"
        and updated < heading
        and lines[updated].strip() != day
        and all(lines[n].strip() not in ("---", "...") for n in range(1, updated))
    ):
        edits.append({"old": "\n" + lines[updated] + "\n", "new": "\n" + day + "\n"})

    try:
        changed = apply_edits(note.text, [(e["old"], e["new"]) for e in edits])
    except NoteRefused as error:
        raise TasksRefused(error.code, error.detail) from None
    after = parse_tasks(note.path, note.sha256, changed)
    if len(after.tasks) != len(note.tasks) - 1 and not note.more:
        raise TasksRefused("edit_mismatch", "the note's Next list couldn't be changed safely")
    return edits, changed


def _leading_blank(lines: list[str]) -> int:
    count = 0
    for line in lines[1:]:
        if line.strip():
            break
        count += 1
    return 0 if count == len(lines) - 1 else count


def _trim(lines: list[str]) -> tuple[list[str], list[str]]:
    """The lines without their trailing blank lines, and those blank lines."""
    cut = len(lines)
    while cut > 1 and not lines[cut - 1].strip():
        cut -= 1
    return lines[:cut], lines[cut:]


def _done_heading(lines: list[str], heading: int, end: int) -> int | None:
    """The note's one "Done" heading outside the Next list, or None. Two of them: refused."""
    found = [
        n
        for n, line in enumerate(lines)
        if not heading <= n < end
        and (match := _HEADING.match(line)) is not None
        and _is_done_heading(match[2])
    ]
    if len(found) > 1:
        raise TasksRefused("two_done_lists", "the note has more than one Done heading")
    return found[0] if found else None


# -- the read tool --------------------------------------------------------------------------------


def task_tools(
    vaults: VaultStore,
    vault_reader: VaultReader,
    today: Callable[[], date] = date.today,
) -> list[ToolSpec]:
    """``productivity.read_tasks``: R0, approved on the PC only."""

    def folder() -> str:
        vault = vault_reader.vault()
        if vault is None:
            if vaults.get() is None:
                raise TasksRefused("no_vault", "run `syrion vault set PATH` at the PC")
            raise TasksRefused("source_off", "the vault is switched off in Settings")
        path = vault_reader.absolute(vault, PROJECTS)
        if path is None or vault_reader.folder_notes(vault, PROJECTS) is None:
            raise TasksRefused("no_projects_folder", f"the vault has no {PROJECTS} folder")
        return path

    def validate(operation: OperationFields) -> None:
        if operation.params:
            raise TasksRefused("invalid_params", "this tool takes no parameters")
        if folder() != operation.target:
            raise TasksRefused("vault_moved", "the vault changed since this was proposed")

    def execute(operation: OperationRequest) -> dict[str, Any]:
        validate(operation)
        notes, more = read_tasks(vault_reader)
        return {
            "today": today().isoformat(),
            # The agent keeps each note's text to build a Done edit and strips it before the page;
            # the gateway records only the result's hash and size.
            "notes": [n.public() | {"kept": {"sha256": n.sha256, "text": n.text}} for n in notes],
            "more": more,
        }

    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
