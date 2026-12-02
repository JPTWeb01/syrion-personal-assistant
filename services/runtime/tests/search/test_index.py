"""The index: words and embeddings, fused; deletes really delete."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, func, select, text

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.search import index as index_module
from syrion_runtime.search.chunks import Passage
from syrion_runtime.search.index import IndexFull, SearchIndex, fts_query
from syrion_runtime.storage.models import SearchChunk, SearchDoc


def _put(
    index: SearchIndex,
    source: str,
    path: str,
    *texts: str,
    vectors: list[list[float]] | None = None,
) -> None:
    index.put(
        source,
        path,
        sha256="0" * 64,
        size=1,
        mtime=1,
        classification="private",
        passages=[Passage(path, t) for t in texts],
        embeddings=vectors,
    )


def test_the_query_is_quoted_words_never_fts_syntax() -> None:
    assert fts_query('adobo NEAR(" chicken) OR * -vinegar') == (
        '"adobo" OR "near" OR "chicken" OR "vinegar"'
    )
    assert fts_query("what is the") is None
    assert fts_query("") is None


def test_words_find_passages_in_the_allowed_sources_only(engine: Engine) -> None:
    index = SearchIndex(engine)
    _put(index, "vault", "Adobo.md", "Chicken with vinegar and garlic", "Serve with rice")
    _put(index, "chats", "c1", "You asked about adobo vinegar")
    hits = index.search("How much vinegar?", ["vault"])
    assert [(h.path, h.text) for h in hits] == [("Adobo.md", "Chicken with vinegar and garlic")]
    assert {h.source for h in index.search("vinegar", ["vault", "chats"])} == {"vault", "chats"}
    assert index.search("vinegar", []) == []
    assert index.search("nothing matches", ["vault"]) == []


def test_embeddings_find_meaning_without_shared_words(engine: Engine) -> None:
    index = SearchIndex(engine)
    _put(index, "vault", "a.md", "alpha", "beta", vectors=[[1.0, 0.0], [0.0, 1.0]])
    hits = index.search("zzz", ["vault"], vector=[0.1, 0.9])
    assert [h.text for h in hits] == ["beta"]  # alpha is too far to count
    hits = index.search("zzz", ["vault"], vector=[0.6, 0.8])
    assert [h.text for h in hits] == ["beta", "alpha"]


def test_replacing_a_document_replaces_its_passages_and_fts_rows(engine: Engine) -> None:
    index = SearchIndex(engine)
    _put(index, "vault", "a.md", "old words here")
    _put(index, "vault", "a.md", "new words here")
    assert index.search("old", ["vault"]) == []
    assert [h.text for h in index.search("new", ["vault"])] == ["new words here"]
    with engine.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM search_fts WHERE search_fts MATCH 'words'")
            ).scalar()
            == 1
        )


def test_clear_forgets_a_source(engine: Engine) -> None:
    index = SearchIndex(engine)
    _put(index, "vault", "a.md", "vault words")
    _put(index, "chats", "c", "chat words")
    assert index.clear("vault") == 1
    assert index.search("words", ["vault", "chats"])[0].source == "chats"
    index.clear()
    assert index.stats().passages == 0


def test_deleting_a_conversation_deletes_its_passages(engine: Engine) -> None:
    chats = ChatStore(engine)
    conversation = chats.start("hello")
    index = SearchIndex(engine)
    _put(index, "chats", conversation, "hello there")
    chats.delete(conversation, actor="owner")
    with engine.connect() as c:
        assert c.execute(select(func.count()).select_from(SearchDoc)).scalar() == 0
        assert c.execute(select(func.count()).select_from(SearchChunk)).scalar() == 0
    assert index.search("hello", ["chats"]) == []


def test_the_caps_refuse_more(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(index_module, "MAX_PASSAGES", 2)
    index = SearchIndex(engine)
    _put(index, "vault", "a.md", "one", "two")
    with pytest.raises(IndexFull):
        _put(index, "vault", "b.md", "three")
    _put(index, "vault", "a.md", "replaced", "fits")  # replacing frees its own room


def test_stats_and_unembedded(engine: Engine) -> None:
    index = SearchIndex(engine)
    _put(index, "vault", "a.md", "one", "two")
    assert index.stats().passages == 2
    assert index.stats().embedded == 0
    waiting = index.unembedded(10)
    index.set_embeddings([(cid, [1.0, 2.0]) for cid, _, _ in waiting])
    assert index.stats().embedded == 2
    assert index.unembedded(10) == []
