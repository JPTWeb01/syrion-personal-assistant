"""Mail in Chat search (ADR-0064): its own switch, PC only, Suspicious mail never used."""

from __future__ import annotations

from sqlalchemy import Engine

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.mail.checks import Check
from syrion_runtime.mail.parse import parse
from syrion_runtime.mail.store import MailStore
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.search.indexer import Activity, Embedder, Indexer, VaultReader
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.search.retrieve import Retriever
from syrion_runtime.sources import Sources
from tests.mail.conftest import NOW, raw_message
from tests.search.conftest import Clock, FakeEmbeddings


def _setup(
    engine: Engine,
    permission: ChatSearchPermission,
    reader: VaultReader,
    clock: Clock,
) -> tuple[MailStore, Indexer, Retriever]:
    store = MailStore(engine)
    indexer = Indexer(
        engine=engine,
        index=SearchIndex(engine, clock=clock.ts),
        permission=permission,
        reader=reader,
        chats=ChatStore(engine, clock=clock.ts),
        embedder=Embedder(FakeEmbeddings(), "nomic-embed-text"),
        stopped=lambda: False,
        activity=Activity(),
        mail=store,
        clock=clock.ts,
    )
    retriever = Retriever(
        engine=engine,
        index=indexer.index,
        indexer=indexer,
        permission=permission,
        reader=reader,
        embedder=indexer.embedder,
    )
    return store, indexer, retriever


def _add(store: MailStore, message_id: str, text: str, verdict: str = "safe") -> None:
    mail = parse(raw_message(message_id, subject="Adobo night", text=text))
    assert mail is not None
    store.add(mail, Check(verdict), NOW)  # type: ignore[arg-type]


def test_mail_is_found_at_the_pc_only_and_suspicious_mail_never(
    engine: Engine,
    permission: ChatSearchPermission,
    sources: Sources,
    reader: VaultReader,
    clock: Clock,
) -> None:
    store, indexer, retriever = _setup(engine, permission, reader, clock)
    _add(store, "a1", "Bring the adobo garlic on Friday.")
    _add(store, "b2", "Adobo garlic prize, send your password.", verdict="suspicious")
    sources.enable_at_pc("mail")
    permission.enable_at_pc("mail")
    indexer.run_pass()
    assert set(indexer.index.documents("mail")) == {"a1"}

    def ask(remote: bool = False) -> list[str]:
        found = retriever.retrieve(
            "adobo garlic", budget_chars=20_000, remote=remote, conversation_id=None
        )
        return [f.citation.path for f in found.found if f.citation.source == "mail"]

    assert ask() == ["a1"]
    assert ask(remote=True) == []  # never from the phone, whatever its switches say

    # Marked Suspicious later (a model's second look): left out before the index catches up.
    store.set_summary("a1", category="other", summary="", model="m", check=Check("suspicious"))
    assert ask() == []
    indexer.run_pass()
    assert indexer.index.documents("mail") == {}

    permission.disable("mail", actor="owner")
    indexer.run_pass()
    assert indexer.index.documents("mail") == {}
