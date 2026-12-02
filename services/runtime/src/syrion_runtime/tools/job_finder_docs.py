"""Job Finder's daily report and study guides, as plain text (ADR-0031, part 8a-2a).

Job Finder writes Markdown: ``reports/YYYY-MM-DD.md`` each morning and ``guides/<project>.md``
when its study agent explores one of the owner's projects. Syrion reads them from the same commit
as the matches, in the same approved read, and keeps only:

- from the newest report, the "Today's lesson" and "How the search agent searched today" sections
  (the matches part repeats ``data/matches.json``);
- from each guide, its sections.

Both are written by Job Finder's models from job postings and code, so they are untrusted like the
matches (threat X3). Markdown is never rendered: links keep only their words, emphasis and table
pipes are removed, and the result goes through the same cleaning as every match field.
"""

from __future__ import annotations

import re
from typing import Any

from syrion_runtime.tools.untrusted import clean_text

REPORTS_DIR = "reports"
GUIDES_DIR = "guides"
MAX_DOC_BYTES = 256 * 1024  # a report or guide larger than this is skipped
MAX_GUIDES = 30
MAX_SECTIONS = 15
LESSON_CHARS = 4000
SEARCH_CHARS = 6000
SECTION_CHARS = 4000
TITLE_CHARS = 200

REPORT_NAME = re.compile(r"^reports/(\d{4}-\d{2}-\d{2})\.md$")
GUIDE_NAME = re.compile(r"^guides/([A-Za-z0-9][A-Za-z0-9._-]{0,99})\.md$")
LESSON = "Today's lesson"
SEARCH = "How the search"

_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_EMPHASIS = re.compile(r"\*\*|__|`")
_ITALIC = re.compile(r"(?<![\w*])[_*]([^_*\n]+)[_*](?![\w*])")
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$|^\s*\|\s*:?-+:?\s*\|\s*$")
_HEADING = re.compile(r"^#{1,6}\s+")
_BULLET = re.compile(r"^(\s*)[-*+]\s+")


def _inline(text: str) -> str:
    text = _LINK.sub(r"\1", text)
    text = _EMPHASIS.sub("", text)
    return _ITALIC.sub(r"\1", text)


def plain(markdown: str) -> str:
    """Markdown as plain text with its line breaks: what a person reading the raw file would see,
    less the link targets, emphasis marks and table rules."""
    lines: list[str] = []
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if _TABLE_RULE.match(line) or _RULE.match(line):
            continue
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
            cells = [_inline(cell.strip()) for cell in stripped[1:-1].split("|")]
            line = " · ".join(cell for cell in cells if cell)
        else:
            line = _HEADING.sub("", line)
            line = _BULLET.sub(r"\1• ", line)
            line = _inline(line)
        if not line.strip() and (not lines or not lines[-1].strip()):
            continue  # no runs of blank lines
        lines.append(line)
    return "\n".join(lines).strip()


def sections(markdown: str) -> tuple[str, list[tuple[str, str]]]:
    """The text before the first ``## `` heading, and each ``## `` section's title and body."""
    intro: list[str] = []
    found: list[tuple[str, list[str]]] = []
    for line in markdown.splitlines():
        if line.startswith("## "):
            found.append((line[3:].strip(), []))
        elif found:
            found[-1][1].append(line)
        elif not line.startswith("# "):  # the document's own title
            intro.append(line)
    return "\n".join(intro), [(title, "\n".join(body)) for title, body in found]


def _decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def parse_report(data: bytes, date: str) -> dict[str, Any] | None:
    """The report's lesson and search summary, or None when it has neither."""
    text = _decode(data)
    if text is None:
        return None
    lesson: dict[str, str] | None = None
    search: str | None = None
    for title, body in sections(text)[1]:
        if lesson is None and title.startswith(LESSON):
            topic = title[len(LESSON) :].lstrip(" :—-")
            lesson = {
                "topic": clean_text(_inline(topic), TITLE_CHARS),
                "text": clean_text(plain(body), LESSON_CHARS, lines=True),
            }
        elif search is None and title.startswith(SEARCH):
            search = clean_text(plain(body), SEARCH_CHARS, lines=True)
    if lesson is None and not search:
        return None
    return {"date": date, "lesson": lesson, "search": search or None}


def parse_guide(data: bytes, project: str) -> dict[str, Any] | None:
    """A guide's sections as plain text, or None when it can't be read or is empty."""
    text = _decode(data)
    if text is None:
        return None
    intro, found = sections(text)
    parts = [
        {
            "title": clean_text(_inline(title), TITLE_CHARS),
            "text": clean_text(plain(body), SECTION_CHARS, lines=True),
        }
        for title, body in found[:MAX_SECTIONS]
    ]
    parts = [part for part in parts if part["title"] and part["text"]]
    if not parts:
        return None
    return {
        "project": clean_text(project, 100),
        "note": clean_text(plain(intro), 600, lines=True),
        "sections": parts,
    }
