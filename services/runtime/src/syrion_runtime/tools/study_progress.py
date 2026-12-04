"""The Learning agent's study progress (ADR-0050, part 7j).

One R0 tool, ``learning.read_study``, runs after the owner approves its card on the Learning page,
on the PC only. It reads the notes directly in ``02_Areas/Career/Study`` (the folder the Career
agent saves weekly study plans in, ADR-0042), skipping RESTRICTED notes and hidden ones, newest
name first. In each, a step is a checkbox list line (``- [ ] Read the docs``), and a step belongs
to the nearest heading above it. Done is ``[x]``. Progress is counted here from the note, never by
a model.

Ticking a step is ``obsidian.edit_note`` with the edit ``tick_edits`` builds: that one line's
``[ ]`` becomes ``[x]``, nothing else. The edit tool checks the note is still the version read,
keeps a backup first and keeps the note's own line endings.

Everything shown is untrusted text (X3): cleaned and capped, shown as plain text and never given
to a model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from syrion_runtime.brief.sections import stem, title
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.study_plan import STUDY_FOLDER
from syrion_runtime.tools.notes import NoteRefused, apply_edits
from syrion_runtime.tools.untrusted import clean_text
from syrion_runtime.tools.vault import VaultStore

TOOL = "learning.read_study"
MAX_NOTES = 20
MAX_STEPS = 60  # per note
STEP_CHARS = 200
TOPIC_CHARS = 80

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_STEP = re.compile(r"^(\s*[-*+]\s+\[)( |x|X)(\]\s+)(.*\S)\s*$")


class StudyRefused(NoteRefused):
    """A study request refused: same stable codes and quoting rules as the note tools."""


@dataclass(frozen=True, slots=True)
class Step:
    index: int  # its place among the note's steps, from 0
    topic: str  # the heading above it, cleaned, or "" before any heading
    text: str  # cleaned, to show
    done: bool
    line: int  # its line number in the note


@dataclass(frozen=True, slots=True)
class StudyNote:
    path: str  # relative to the vault, with "/"
    name: str
    sha256: str
    text: str  # the note with "\n" line breaks
    steps: tuple[Step, ...]
    more: bool  # more steps than MAX_STEPS

    @property
    def done(self) -> int:
        return sum(1 for s in self.steps if s.done)

    def public(self) -> dict[str, Any]:
        return {
            "note": self.path,
            "name": self.name,
            "done": self.done,
            "total": len(self.steps),
            "steps": [
                {"index": s.index, "topic": s.topic, "text": s.text, "done": s.done}
                for s in self.steps
            ],
            "more": self.more,
        }


def parse_study(path: str, sha256: str, raw: str) -> StudyNote:
    text = raw.lstrip("﻿").replace("\r\n", "\n")
    lines = text.split("\n")
    name = title(text, clean_text(stem(path), 120))
    topic = ""
    steps: list[Step] = []
    more = False
    in_front = bool(lines) and lines[0].strip() == "---"
    for number, line in enumerate(lines):
        if in_front:
            if number > 0 and line.strip() in ("---", "..."):
                in_front = False
            continue
        heading = _HEADING.match(line)
        if heading:
            # The note's one top heading is its title, not a topic.
            topic = "" if len(heading[1]) == 1 else clean_text(heading[2], TOPIC_CHARS)
            continue
        step = _STEP.match(line)
        if step is None:
            continue
        shown = clean_text(step[4].replace("**", "").replace("__", ""), STEP_CHARS)
        if not shown:
            continue
        if len(steps) >= MAX_STEPS:
            more = True
            break
        steps.append(Step(len(steps), topic, shown, step[2] != " ", number))
    return StudyNote(path, name, sha256, text, tuple(steps), more)


def read_study(vault_reader: VaultReader) -> tuple[list[StudyNote], bool]:
    """The study notes, newest name first (weekly plans are named by week); whether there were
    more notes."""
    vault = vault_reader.vault()
    if vault is None:
        raise StudyRefused("source_off", "the vault is switched off in Settings")
    listed = vault_reader.folder_notes(vault, STUDY_FOLDER)
    if listed is None:
        raise StudyRefused("no_study_folder", f"the vault has no {STUDY_FOLDER} folder")
    found: list[StudyNote] = []
    more = False
    for path in sorted(listed, key=str.casefold, reverse=True):
        note = vault_reader.read(vault, path)
        if note is None:
            continue
        if len(found) >= MAX_NOTES:
            more = True
            break
        found.append(parse_study(path, note.sha256, note.text))
    return found, more


def tick_edits(note: StudyNote, index: int) -> tuple[list[dict[str, str]], str]:
    """The edit card's one change to tick a step, and the note as it will be."""
    step = next((s for s in note.steps if s.index == index), None)
    if step is None:
        raise StudyRefused("not_loaded", "that step isn't in the last load; load again")
    if step.done:
        raise StudyRefused("already_done", "that step is already ticked")
    lines = note.text.split("\n")
    match = _STEP.match(lines[step.line])
    if match is None:
        raise StudyRefused("not_loaded", "that step isn't in the last load; load again")
    line = lines[step.line]
    ticked = f"{line[: match.start(2)]}x{line[match.end(2) :]}"
    # The line alone, or with the lines above it until it is the only such place in the note.
    for above in range(step.line + 1):
        first = step.line - above
        old = "\n".join(lines[first : step.line + 1])
        if note.text.count(old) == 1:
            new = "\n".join([*lines[first : step.line], ticked])
            break
    else:
        raise StudyRefused("edit_ambiguous", "that step can't be told apart from another")
    try:
        changed = apply_edits(note.text, [(old, new)])
    except NoteRefused as error:
        raise StudyRefused(error.code, error.detail) from None
    after = parse_study(note.path, note.sha256, changed)
    if after.done != note.done + 1 or not after.steps[index].done:
        raise StudyRefused("edit_mismatch", "the step couldn't be ticked safely")
    return [{"old": old, "new": new}], changed


def progress_tools(
    vaults: VaultStore,
    vault_reader: VaultReader,
    today: Callable[[], date] = date.today,
) -> list[ToolSpec]:
    """``learning.read_study``: R0, approved on the PC only."""

    def folder() -> str:
        vault = vault_reader.vault()
        if vault is None:
            if vaults.get() is None:
                raise StudyRefused("no_vault", "run `syrion vault set PATH` at the PC")
            raise StudyRefused("source_off", "the vault is switched off in Settings")
        path = vault_reader.absolute(vault, STUDY_FOLDER)
        if path is None or vault_reader.folder_notes(vault, STUDY_FOLDER) is None:
            raise StudyRefused("no_study_folder", f"the vault has no {STUDY_FOLDER} folder")
        return path

    def validate(operation: OperationFields) -> None:
        if operation.params:
            raise StudyRefused("invalid_params", "this tool takes no parameters")
        if folder() != operation.target:
            raise StudyRefused("vault_moved", "the vault changed since this was proposed")

    def execute(operation: OperationRequest) -> dict[str, Any]:
        validate(operation)
        notes, more = read_study(vault_reader)
        return {
            "today": today().isoformat(),
            # The agent keeps each note's text to build a tick edit and strips it before the
            # page; the gateway records only the result's hash and size.
            "notes": [n.public() | {"kept": {"sha256": n.sha256, "text": n.text}} for n in notes],
            "more": more,
        }

    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
