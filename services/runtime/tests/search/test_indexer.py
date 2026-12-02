"""The indexer reads what obsidian.search may read, and nothing RESTRICTED (S-14, T-17)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.search.indexer import Indexer, VaultReader
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.sources import Sources
from tests.search.conftest import FakeEmbeddings


def test_nothing_is_indexed_while_the_switches_are_off(
    make_indexer: Callable[..., Indexer],
) -> None:
    indexer = make_indexer()
    indexer.run_pass()
    assert indexer.index.stats().passages == 0


def test_the_vault_is_indexed_without_restricted_hidden_or_other_files(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission
) -> None:
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    paths = set(indexer.index.documents("vault"))
    assert "Recipes/Adobo.md" in paths
    assert not any(
        p.startswith(("Money_Restricted", ".obsidian")) or p.endswith(("Secret.md", ".txt"))
        for p in paths
    )
    hits = indexer.index.search("adobo", ["vault"])
    assert {h.path for h in hits} == {"Recipes/Adobo.md"}
    assert indexer.index.stats().embedded == indexer.index.stats().passages


def test_changes_deletions_and_new_restrictions_are_followed(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission, notes: Path
) -> None:
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    (notes / "note.md").unlink()
    (notes / "Recipes" / "Adobo.md").write_text(
        "---\nclassification: restricted\n---\nnow secret\n", encoding="utf-8"
    )
    (notes / "projects" / "syrion.md").write_text("Syrion relay phase", encoding="utf-8")
    indexer.run_pass()
    paths = set(indexer.index.documents("vault"))
    assert "note.md" not in paths
    assert "Recipes/Adobo.md" not in paths
    assert [h.text for h in indexer.index.search("relay", ["vault"])] == ["Syrion relay phase"]


def test_switching_off_or_the_source_off_forgets_the_vault(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission, sources: Sources
) -> None:
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    sources.disable("vault", actor="owner")
    indexer.run_pass()
    assert indexer.index.documents("vault") == {}


def test_imported_chats_are_indexed_only_while_their_source_is_on(
    make_indexer: Callable[..., Indexer],
    permission: ChatSearchPermission,
    sources: Sources,
    notes: Path,
    reader: VaultReader,
) -> None:
    folder = notes / "05_Archive" / "AI Chats" / "ChatGPT"
    folder.mkdir(parents=True)
    (folder / "2026-11-20 Kare-kare (abcdef12).md").write_text(
        "# Kare-kare\nPeanut sauce and oxtail\n", encoding="utf-8"
    )
    path = "05_Archive/AI Chats/ChatGPT/2026-11-20 Kare-kare (abcdef12).md"
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    assert path not in indexer.index.documents("vault")  # the ChatGPT source starts off
    vault = reader.vault()
    assert vault is not None
    assert reader.read(vault, path) is None
    sources.enable_at_pc("chatgpt")
    indexer.run_pass()
    assert path in indexer.index.documents("vault")
    assert {h.path for h in indexer.index.search("oxtail", ["vault"])} == {path}
    sources.disable("chatgpt", actor="owner")
    assert reader.read(vault, path) is None  # retrieval re-reads every hit, so it stops at once
    indexer.run_pass()
    assert path not in indexer.index.documents("vault")


def test_past_chats_are_indexed_as_questions_and_answers(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission, engine: Engine
) -> None:
    chats = ChatStore(engine)
    conversation = chats.start("adobo?")
    chats.add_user(conversation, "How do I cook adobo?")
    chats.add_assistant(
        conversation, content="Simmer chicken in vinegar.", model="m", status="complete"
    )
    permission.enable_at_pc("chats")
    indexer = make_indexer()
    indexer.run_pass()
    hits = indexer.index.search("vinegar", ["chats"])
    assert [h.path for h in hits] == [conversation]
    assert "How do I cook adobo?" in hits[0].text


def test_no_embedding_model_means_words_only(
    make_indexer: Callable[..., Indexer],
    permission: ChatSearchPermission,
    embeddings: FakeEmbeddings,
) -> None:
    embeddings.present = False
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    assert indexer.index.stats().embedded == 0
    assert indexer.index.search("garlic", ["vault"])
    assert not indexer.status.embedding_available


def test_an_emergency_stop_skips_the_pass(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission
) -> None:
    permission.enable_at_pc("vault")
    indexer = make_indexer(stopped=True)
    indexer.run_pass()
    assert indexer.index.stats().passages == 0
