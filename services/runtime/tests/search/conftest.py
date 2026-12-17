"""A real vault, roots and database (the tools tests' fixtures), and the search parts on them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.search.code import CodeSource
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.search.indexer import Activity, Embedder, Indexer, VaultReader
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.sources import Sources
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from tests.tools.conftest import base, data_dir, engine, store, vault

__all__ = ["base", "data_dir", "engine", "store", "vault"]


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


class FakeEmbeddings:
    """A tiny embedding model: one dimension per word of a fixed vocabulary."""

    VOCAB = ("adobo", "chicken", "vinegar", "syrion", "phase", "relay", "garlic", "food")

    def __init__(self, *, installed: bool = True) -> None:
        self.present = installed
        self.calls: list[list[str]] = []

    def installed(self) -> set[str]:
        return {"nomic-embed-text:latest"} if self.present else {"qwen3:8b"}

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        # The last dimension stands for every other word, so unrelated texts are far apart.
        return [[float(t.casefold().count(w)) for w in self.VOCAB] + [0.01] for t in texts]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def sources(engine: Engine) -> Sources:
    return Sources(engine)


@pytest.fixture
def permission(engine: Engine, sources: Sources, clock: Clock) -> ChatSearchPermission:
    return ChatSearchPermission(engine, sources, clock=clock)


@pytest.fixture
def notes(vault: Path) -> Path:
    (vault / "Recipes").mkdir()
    (vault / "Recipes" / "Adobo.md").write_text(
        "---\ntags: food\n---\n# Adobo\nChicken, vinegar, soy sauce and garlic.\n"
        "## Tips\nBrown the garlic first.\n",
        encoding="utf-8",
    )
    (vault / "Recipes" / "Secret.md").write_text(
        "---\nclassification: restricted\n---\nadobo family secret\n", encoding="utf-8"
    )
    (vault / "Money_Restricted").mkdir()
    (vault / "Money_Restricted" / "bank.md").write_text("adobo budget", encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "cache.md").write_text("adobo", encoding="utf-8")
    (vault / "Recipes" / "Sinigang.txt").write_text("adobo in a text file", encoding="utf-8")
    return vault


@pytest.fixture
def vaults(engine: Engine, store: RootStore, notes: Path) -> VaultStore:
    vaults = VaultStore(engine, store)
    vaults.set(notes)
    return vaults


@pytest.fixture
def reader(store: RootStore, vaults: VaultStore, sources: Sources) -> VaultReader:
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def embeddings() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def make_indexer(
    engine: Engine,
    permission: ChatSearchPermission,
    reader: VaultReader,
    embeddings: FakeEmbeddings,
    clock: Clock,
) -> Callable[..., Indexer]:
    def make(
        *, stopped: bool = False, jobs: JobsSource | None = None, code: CodeSource | None = None
    ) -> Indexer:
        return Indexer(
            engine=engine,
            index=SearchIndex(engine, clock=clock.ts),
            permission=permission,
            reader=reader,
            chats=ChatStore(engine, clock=clock.ts),
            embedder=Embedder(embeddings, "nomic-embed-text"),
            stopped=lambda: stopped,
            activity=Activity(),
            jobs=jobs,
            code=code,
            clock=clock.ts,
        )

    return make
