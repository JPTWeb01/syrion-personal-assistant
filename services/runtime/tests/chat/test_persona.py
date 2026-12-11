"""Chat's local model is told it is Syrion, polite and willing, and the owner's time (ADR-0053)."""

from __future__ import annotations

from datetime import datetime

import pytest

from syrion_runtime.chat.persona import part_of_day, persona


@pytest.mark.parametrize(
    ("hour", "part"),
    [
        (0, "night"),
        (4, "night"),
        (5, "morning"),
        (11, "morning"),
        (12, "afternoon"),
        (17, "afternoon"),
        (18, "evening"),
        (21, "evening"),
        (22, "night"),
        (23, "night"),
    ],
)
def test_the_part_of_day(hour: int, part: str) -> None:
    assert part_of_day(hour) == part


def test_the_persona_names_syrion_and_the_local_time() -> None:
    text = persona(datetime(2026, 12, 11, 7, 5))
    assert text.startswith("You are Syrion")
    assert "Friday 11 December 2026, 07:05 (morning)" in text
    assert "polite" in text


def test_willing_never_means_pretending() -> None:
    text = persona(datetime(2026, 12, 11, 22, 30))
    assert "(night)" in text
    # It can't act from Chat, so it must not claim to have done anything.
    assert "Never say you have done something you haven't" in text
    assert 'call them "the owner"' in text  # it talks to them as "you"
    assert "their approval in Syrion" in text
    assert "use no emoji" in text
