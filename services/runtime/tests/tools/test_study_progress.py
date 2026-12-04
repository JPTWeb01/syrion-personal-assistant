"""Study progress parsing and the one-line tick edit (ADR-0050, part 7j)."""

from __future__ import annotations

import pytest

from syrion_runtime.tools.study_progress import (
    MAX_STEPS,
    StudyRefused,
    parse_study,
    tick_edits,
)


def test_steps_take_the_heading_above_and_skip_the_frontmatter() -> None:
    note = parse_study(
        "S/a.md",
        "0" * 64,
        "---\ntags:\n- [ ] not a step\n---\n# Plan\n- [ ] Before any topic\n## Go\n"
        "  - [X] Indented and done\n* [ ] **Bold** step\n- [ ]\n- [x] [[Link]] step\n",
    )
    assert note.name == "Plan"
    assert [(s.topic, s.text, s.done) for s in note.steps] == [
        ("", "Before any topic", False),
        ("Go", "Indented and done", True),
        ("Go", "Bold step", False),
        ("Go", "[[Link]] step", True),
    ]
    assert note.done == 2


def test_too_many_steps_says_there_are_more() -> None:
    text = "\n".join(f"- [ ] Step {n}" for n in range(MAX_STEPS + 5))
    note = parse_study("S/a.md", "0" * 64, text)
    assert len(note.steps) == MAX_STEPS
    assert note.more


def test_a_tick_changes_only_that_box() -> None:
    note = parse_study("S/a.md", "0" * 64, "## A\n- [ ] One  \n- [ ] Two\n")
    edits, changed = tick_edits(note, 0)
    assert edits == [{"old": "- [ ] One  ", "new": "- [x] One  "}]
    assert changed == "## A\n- [x] One  \n- [ ] Two\n"


def test_identical_steps_with_identical_context_are_refused() -> None:
    note = parse_study("S/a.md", "0" * 64, "- [ ] Same\n- [ ] Same\n")
    with pytest.raises(StudyRefused) as refused:
        tick_edits(note, 0)
    assert refused.value.code == "edit_ambiguous"
    # The second one has the first above it, which is unique.
    assert tick_edits(note, 1)[1] == "- [ ] Same\n- [x] Same\n"
