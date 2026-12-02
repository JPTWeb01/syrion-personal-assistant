"""Plain text from untrusted data, such as Job Finder's files (threat X3)."""

from __future__ import annotations

import re
import unicodedata

# Same characters as the approval card refuses, plus every other format character (category Cf).
_DECEPTIVE = re.compile("[؜​‌‎‏‪-‮⁠⁦-⁩﻿]")


def clean_text(value: object, limit: int, *, lines: bool = False) -> str:
    """Plain text from untrusted data: no invisible, bidi or control characters, at most limit."""
    if not isinstance(value, str):
        return ""
    text = value.encode("utf-8", "replace").decode("utf-8")  # lone surrogates become "?"
    text = _DECEPTIVE.sub("", text)
    keep = "\n" if lines else ""
    text = "".join(
        c
        for c in text
        if c in keep or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn")
    )
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
