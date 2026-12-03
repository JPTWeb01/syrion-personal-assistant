"""A real vault with an inbox and project notes, the brief's switches and readers on it."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from tests.search.conftest import Clock, clock, sources
from tests.tools.conftest import base, data_dir, engine, store, vault

__all__ = ["base", "clock", "data_dir", "engine", "sources", "store", "vault"]

PROJECT = """---
status: active
repo: Syrion
---
# Syrion

## Now
- Phase 7a

## Next
- [x] Agent registry
- [ ] **Morning brief** on the dashboard
- [ ] Agent center
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def brief_vault(vault: Path) -> Path:
    inbox = vault / "00_Inbox" / "Mobile"
    write(inbox / "Call the dentist.md", "Tuesday")
    write(inbox / "Recipe idea.md", "Sinigang")
    write(inbox / "Pin.md", "---\nclassification: restricted\n---\n1234")
    write(inbox / "photo.jpg", "not a note")
    write(inbox / "Older" / "Nested.md", "not directly in the inbox")
    projects = vault / "03_Projects"
    write(projects / "Syrion.md", PROJECT)
    write(projects / "DevQuiz.md", "# DevQuiz\n\n## Next\n1. Write the quiz bank\n")
    write(projects / "Old site.md", "---\nstatus: Archived\n---\n# Old site\n## Next\n- Nothing\n")
    write(projects / "Bare.md", "Just a line, no headings.")
    return vault


@pytest.fixture
def reader(engine: Engine, store: RootStore, brief_vault: Path, sources: Sources) -> VaultReader:
    vaults = VaultStore(engine, store)
    vaults.set(brief_vault)
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def permission(engine: Engine, sources: Sources, clock: Clock) -> BriefPermission:
    return BriefPermission(engine, sources, clock=clock)
