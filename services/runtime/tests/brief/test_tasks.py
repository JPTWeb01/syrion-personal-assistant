"""The Productivity agent's task list and Done edits (ADR-0047, part 7g)."""

from __future__ import annotations

from datetime import date

import pytest

from syrion_runtime.brief.sections import is_next_heading, next_item
from syrion_runtime.tools.notes import apply_edits
from syrion_runtime.tools.tasks import NoteTasks, TasksRefused, done_edits, parse_tasks

SHA = "0" * 64
TODAY = date(2026, 12, 4)

NOTE = """---
status: active
updated: 2026-12-01
---
# Shop

## Now
- One product live

## Next
1. Photos for the 10 draft products
2. About / Contact text
3. Renew the domain before 2027-01-14

## Decisions
- Keep the cart
"""


def _note(text: str = NOTE) -> NoteTasks:
    return parse_tasks("03_Projects/Shop.md", SHA, text)


def _done(text: str, index: int) -> str:
    edits, changed = done_edits(_note(text), index, TODAY)
    assert apply_edits(text, [(e["old"], e["new"]) for e in edits]) == changed
    return changed


# -- reading ---------------------------------------------------------------------------------------


def test_reads_the_open_items_with_their_due_days() -> None:
    note = _note()
    assert note.name == "Shop"
    assert note.status == "active"
    assert note.heading is True
    assert [(t.index, t.text, t.due) for t in note.tasks] == [
        (0, "Photos for the 10 draft products", None),
        (1, "About / Contact text", None),
        (2, "Renew the domain before 2027-01-14", "2027-01-14"),
    ]
    assert note.public()["tasks"][2] == {
        "index": 2,
        "text": "Renew the domain before 2027-01-14",
        "due": "2027-01-14",
    }
    assert "text" not in note.public()  # never the note itself


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("Next", True),
        ("next:", True),
        ("Next (Syrion Phase 8)", True),
        ("Next: this month", True),
        ("Nextcloud", False),
        ("Next steps", False),
        ("Now", False),
    ],
)
def test_which_headings_are_a_next_list(words: str, expected: bool) -> None:
    assert is_next_heading(words) is expected


def test_the_brief_reads_a_next_heading_with_words_in_brackets() -> None:
    text = "# Job Finder\n\n## Next (Syrion Phase 8)\n1. Morning brief\n"
    assert next_item(text) == "Morning brief"
    assert [t.text for t in _note(text).tasks] == ["Morning brief"]


def test_skips_ticked_and_empty_items_and_keeps_sub_headings_inside() -> None:
    text = (
        "## Next\n1.\n- [x] shipped\n- [ ] open one\n* starred\n\n"
        "### Later\n+ inside a sub-heading\n## Other\n- outside\n"
    )
    assert [t.text for t in _note(text).tasks] == [
        "open one",
        "starred",
        "inside a sub-heading",
    ]


def test_a_note_without_a_next_heading_or_with_an_empty_list() -> None:
    assert _note("# Plain\n\nNo lists here.\n").heading is False
    empty = _note("## Next\n1.\n\n## Decisions\n")
    assert empty.heading is True
    assert empty.tasks == ()


def test_windows_line_endings_and_a_bom_are_read() -> None:
    note = _note("﻿" + NOTE.replace("\n", "\r\n"))
    assert len(note.tasks) == 3
    assert "\r" not in note.text


def test_an_impossible_date_is_not_a_due_day() -> None:
    assert _note("## Next\n- call on 2026-13-40, then 2026-12-20\n").tasks[0].due == "2026-12-20"


def test_shown_text_is_cleaned_and_capped() -> None:
    (task,) = _note("## Next\n- **Bold** ‮flip " + "x" * 400 + "\n").tasks
    assert task.text.startswith("Bold flip")
    assert "‮" not in task.text
    assert len(task.text) <= 300


# -- marking done ----------------------------------------------------------------------------------


def test_done_moves_the_first_item_and_adds_a_done_list_after_next() -> None:
    changed = _done(NOTE, 0)
    assert changed == NOTE.replace("updated: 2026-12-01", "updated: 2026-12-04").replace(
        "## Next\n1. Photos for the 10 draft products\n2. About / Contact text\n"
        "3. Renew the domain before 2027-01-14\n\n",
        "## Next\n1. About / Contact text\n2. Renew the domain before 2027-01-14\n\n"
        "## Done\n- 2026-12-04 Photos for the 10 draft products\n\n",
    )


def test_done_renumbers_from_the_lists_own_first_number() -> None:
    text = "## Next\n3) a\n4) b\n5) c\n"
    assert _done(text, 1) == "## Next\n3) a\n4) c\n\n## Done\n- 2026-12-04 b\n"


def test_done_adds_to_the_top_of_an_existing_done_list() -> None:
    text = "## Next\n- a\n- b\n\n## Done\n- 2026-11-01 old\n"
    assert _done(text, 1) == "## Next\n- a\n\n## Done\n- 2026-12-04 b\n- 2026-11-01 old\n"


def test_done_with_the_done_heading_last_and_no_final_line_break() -> None:
    text = "## Next\n- a\n\n## Done"
    assert _done(text, 0) == "## Next\n\n## Done\n- 2026-12-04 a"


def test_done_on_the_last_numbered_item_keeps_an_empty_one() -> None:
    text = "## Next\n1. only\n\n## Decisions\n- x\n"
    assert _done(text, 0) == "## Next\n1.\n\n## Done\n- 2026-12-04 only\n\n## Decisions\n- x\n"


def test_done_on_the_last_bullet_leaves_the_list_empty() -> None:
    assert _done("## Next\n- only\n", 0) == "## Next\n\n## Done\n- 2026-12-04 only\n"


def test_done_carries_the_items_indented_lines() -> None:
    text = "## Next\n1. parent\n   - detail\n2. other\n"
    assert _done(text, 0) == ("## Next\n1. other\n\n## Done\n- 2026-12-04 parent\n   - detail\n")


def test_done_keeps_the_heading_level_and_ignores_a_done_heading_inside_next() -> None:
    text = "### Next\n- a\n#### Done\n- inside\n"
    changed = _done(text, 0)
    assert "### Done\n- 2026-12-04 a" in changed


def test_done_refuses_two_done_lists() -> None:
    with pytest.raises(TasksRefused) as refused:
        done_edits(_note("## Next\n- a\n## Done\n## Done\n"), 0, TODAY)
    assert refused.value.code == "two_done_lists"


def test_done_refuses_an_item_that_was_not_loaded() -> None:
    with pytest.raises(TasksRefused) as refused:
        done_edits(_note(), 7, TODAY)
    assert refused.value.code == "not_loaded"


def test_done_leaves_the_updated_line_alone_when_it_is_already_today_or_missing() -> None:
    today = NOTE.replace("updated: 2026-12-01", "updated: 2026-12-04")
    edits, _ = done_edits(_note(today), 0, TODAY)
    assert len(edits) == 1
    edits, _ = done_edits(_note("# Shop\nupdated: 2026-01-01\n## Next\n- a\n"), 0, TODAY)
    assert len(edits) == 1  # not frontmatter: left alone


def test_done_edits_are_small_and_never_touch_other_sections() -> None:
    edits, _ = done_edits(_note(), 1, TODAY)
    for edit in edits:
        assert "Keep the cart" not in edit["old"]
        assert "One product live" not in edit["old"]
