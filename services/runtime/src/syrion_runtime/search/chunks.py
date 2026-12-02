"""Splitting a note or a conversation into passages for the index (ADR-0033).

A note is split at its headings, then each section into passages of about ``TARGET`` characters
at paragraph or line breaks, with a little of the previous passage repeated so a sentence cut in
two is still found. Frontmatter is left out. Each passage keeps the heading path it sits under,
which the citation shows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from syrion_runtime.tools.untrusted import clean_text

TARGET = 1500  # characters per passage
OVERLAP = 200
MAX_PASSAGE = 3000  # under the column's 4,000 even after cleaning
HEADING_CHARS = 300
MAX_PASSAGES_PER_DOC = 400
SEP = f" {chr(0x203A)} "  # between heading levels in a citation

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FRONTMATTER = re.compile(r"\A﻿?---\r?\n.*?\r?\n(---|\.\.\.)\s*(\r?\n|\Z)", re.DOTALL)


@dataclass(frozen=True, slots=True)
class Passage:
    heading: str
    text: str


def _strip_frontmatter(text: str) -> str:
    return _FRONTMATTER.sub("", text, count=1)


def _pieces(text: str) -> list[str]:
    """Cut a section's text into pieces near TARGET, at blank lines, then lines, then spaces."""
    text = text.strip()
    out: list[str] = []
    while len(text) > TARGET:
        window = text[:TARGET]
        cut = max(window.rfind("\n\n"), -1)
        if cut < TARGET // 3:
            cut = window.rfind("\n")
        if cut < TARGET // 3:
            cut = window.rfind(" ")
        if cut < TARGET // 3:
            cut = TARGET
        out.append(text[:cut].strip())
        start = max(cut - OVERLAP, 0)
        # Repeat the end of this piece, from a word boundary.
        space = text.find(" ", start, cut)
        text = text[space + 1 if 0 <= space < cut else cut :].strip()
    if text:
        out.append(text)
    return out


def split_note(title: str, text: str) -> list[Passage]:
    """The note's passages, headed title, heading, subheading, joined by SEP."""
    body = _strip_frontmatter(text)
    trail: list[tuple[int, str]] = []
    sections: list[tuple[str, list[str]]] = [(title, [])]
    for line in body.splitlines():
        match = _HEADING.match(line)
        if match:
            level, name = len(match.group(1)), match.group(2)
            trail = [(lvl, n) for lvl, n in trail if lvl < level] + [(level, name)]
            sections.append((SEP.join([title, *(n for _, n in trail)]), []))
        else:
            sections[-1][1].append(line)
    passages: list[Passage] = []
    for heading, lines in sections:
        clean_heading = clean_text(heading, HEADING_CHARS)
        section = clean_text("\n".join(lines), MAX_PASSAGE * MAX_PASSAGES_PER_DOC, lines=True)
        for piece in _pieces(section):
            if piece:
                passages.append(Passage(clean_heading, piece[:MAX_PASSAGE]))
            if len(passages) >= MAX_PASSAGES_PER_DOC:
                return passages
    return passages


def split_text(heading: str, text: str) -> list[Passage]:
    """Plain text under one heading (a Job Finder match), cut near TARGET. Lines starting with
    "#" are kept as text: they come from job postings, not from the owner."""
    clean_heading = clean_text(heading, HEADING_CHARS) or "Job Finder"
    section = clean_text(text, MAX_PASSAGE * MAX_PASSAGES_PER_DOC, lines=True)
    passages: list[Passage] = []
    for piece in _pieces(section):
        if piece:
            passages.append(Passage(clean_heading, piece[:MAX_PASSAGE]))
        if len(passages) >= MAX_PASSAGES_PER_DOC:
            break
    return passages


def split_conversation(title: str, turns: list[tuple[str, str]]) -> list[Passage]:
    """A past conversation's passages: each owner message with the answer that followed."""
    heading = clean_text(title, HEADING_CHARS) or "Chat"
    passages: list[Passage] = []
    for question, answer in turns:
        text = clean_text(f"You asked: {question}\nSyrion answered: {answer}", 20_000, lines=True)
        for piece in _pieces(text):
            passages.append(Passage(heading, piece[:MAX_PASSAGE]))
            if len(passages) >= MAX_PASSAGES_PER_DOC:
                return passages
    return passages
