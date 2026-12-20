"""docs/COMMANDS.md lists every ``syrion`` command, and none that doesn't exist."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from syrion_runtime.cli import build_parser

COMMANDS = Path(__file__).resolve().parents[3] / "docs" / "COMMANDS.md"


def _commands(parser: argparse.ArgumentParser, name: str = "syrion") -> set[str]:
    """Each command that does something: the leaves, and groups that also run on their own."""
    found: set[str] = set()
    groups = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not any(group.required for group in groups):
        found.add(name)
    for group in groups:
        for word, child in group.choices.items():
            found |= _commands(child, f"{name} {word}")
    return found


def test_every_command_is_listed_and_exists() -> None:
    listed = re.findall(r"^\| `(syrion [^`]*)`", COMMANDS.read_text(encoding="utf-8"), re.M)
    real = _commands(build_parser())
    # A bare group (`syrion backup`) is covered by the commands inside it.
    missing = {c for c in real if not any(f"{row} ".startswith(f"{c} ") for row in listed)}
    unknown = {row for row in listed if not any(f"{row} ".startswith(f"{c} ") for c in real)}
    assert missing == set(), "add these to docs/COMMANDS.md"
    assert unknown == set(), "these are not syrion commands"
