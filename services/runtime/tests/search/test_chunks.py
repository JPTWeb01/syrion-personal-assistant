"""Splitting notes and chats into passages."""

from __future__ import annotations

from syrion_runtime.search.chunks import (
    MAX_PASSAGE,
    SEP,
    TARGET,
    split_conversation,
    split_note,
)


def test_frontmatter_is_left_out_and_headings_head_their_passages() -> None:
    text = (
        "---\nclassification: private\ntags: x\n---\n"
        "Intro line\n# Adobo\nChicken\n## Tips\nGarlic\n# Other\nMore\n"
    )
    passages = split_note("Food", text)
    assert [(p.heading, p.text) for p in passages] == [
        ("Food", "Intro line"),
        (f"Food{SEP}Adobo", "Chicken"),
        (f"Food{SEP}Adobo{SEP}Tips", "Garlic"),
        (f"Food{SEP}Other", "More"),
    ]
    assert all("classification" not in p.text for p in passages)


def test_long_sections_are_cut_near_the_target_with_overlap() -> None:
    paragraph = " ".join(f"word{n}" for n in range(1200))
    passages = split_note("Long", paragraph)
    assert len(passages) > 1
    assert all(len(p.text) <= MAX_PASSAGE for p in passages)
    assert all(len(p.text) <= TARGET for p in passages)
    # The start of each passage repeats the end of the one before.
    first_words = passages[1].text.split()[:3]
    assert " ".join(first_words) in passages[0].text


def test_invisible_and_control_characters_are_removed() -> None:
    passages = split_note("T‮", "a​b\x07c")
    assert passages[0].heading == "T"
    assert passages[0].text == "abc"


def test_a_conversation_pairs_each_question_with_its_answer() -> None:
    passages = split_conversation("Dinner", [("adobo?", "Chicken and vinegar."), ("rice?", "Yes.")])
    assert [p.text for p in passages] == [
        "You asked: adobo?\nSyrion answered: Chicken and vinegar.",
        "You asked: rice?\nSyrion answered: Yes.",
    ]
    assert passages[0].heading == "Dinner"
