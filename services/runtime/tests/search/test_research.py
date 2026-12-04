"""The Research agent on a real vault and index (ADR-0048), and its note."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import Engine, select

from syrion_runtime.llm.registry import DEFAULT_MODELS, ModelRegistry
from syrion_runtime.research import (
    CloudAnswer,
    Research,
    Source,
    clean_answer,
    clean_question,
    research_note,
    research_path,
)
from syrion_runtime.research_agent import ResearchAgent
from syrion_runtime.search.indexer import Indexer, VaultReader
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.search.retrieve import Retriever
from syrion_runtime.storage.models import AuditEvent
from syrion_runtime.tools.vault import VaultStore
from tests.auth.test_research_api import FakeRouter

DAY = date(2026, 12, 4)


def _research(**kw: Any) -> Research:
    base: dict[str, Any] = {
        "question": "What goes in adobo?",
        "day": DAY,
        "asked_at": 1,
        "answer": "Vinegar and garlic [1].",
        "sources": (Source(1, "vault", "Recipes/Adobo.md", "Recipes/Adobo.md", "Chicken"),),
        "note": None,
        "fallback": None,
    }
    base.update(kw)
    return Research(**base)


def test_the_question_is_one_clean_line() -> None:
    assert clean_question("  what\n goes‮ in\tadobo? ") == "what goes in adobo?"
    assert clean_question(42) == ""


def test_the_answer_keeps_lines_without_blank_runs() -> None:
    assert clean_answer("\n\nOne [1].\n\n\n- two​\n\n") == "One [1].\n\n- two"


def test_the_note_name_comes_from_the_question() -> None:
    assert research_path(_research()) == "04_Resources/Research/2026-12-04 What goes in adobo.md"
    weird = _research(question="../../etc/passwd: [[x]]?")
    assert research_path(weird) == "04_Resources/Research/2026-12-04 etc passwd x.md"
    assert research_path(_research(question="???")).endswith("2026-12-04 research.md")


def test_the_note_never_makes_links_the_text_didnt_mean() -> None:
    text = research_note(
        _research(
            answer="See [[Secret]] and ![embed](x) [1].",
            cloud=CloudAnswer("openai/gpt-oss-120b", "Soy sauce too."),
        )
    )
    assert "[[Secret]]" not in text
    assert "[ [Secret]]" in text
    assert "## From openai/gpt-oss-120b (cloud, its own knowledge)" in text
    assert "- [1] Recipes/Adobo.md" in text
    assert text.startswith("---\ntype: research\ncreated: 2026-12-04\n---\n")


def test_the_note_says_when_nothing_answered() -> None:
    assert "Nothing in my notes answered this." in research_note(_research(answer="", sources=()))


def test_a_real_search_is_audited_as_research_without_the_question(
    make_indexer: Callable[..., Indexer],
    permission: ChatSearchPermission,
    engine: Engine,
    reader: VaultReader,
    vaults: VaultStore,
) -> None:
    permission.enable_at_pc("vault")
    indexer = make_indexer()
    indexer.run_pass()
    retriever = Retriever(
        engine=engine,
        index=indexer.index,
        indexer=indexer,
        permission=permission,
        reader=reader,
        embedder=indexer.embedder,
    )
    agent = ResearchAgent(None, vaults, reader, None)  # type: ignore[arg-type]
    router = FakeRouter(ModelRegistry(DEFAULT_MODELS))
    agent.attach(router, retriever, None)  # type: ignore[arg-type]
    research = agent.ask("what goes in adobo garlic")
    assert research["sources"][0]["path"] == "Recipes/Adobo.md"
    assert "family secret" not in json.dumps(research)  # a RESTRICTED note is never used
    with engine.connect() as c:
        rows = list(c.execute(select(AuditEvent).where(AuditEvent.type == "chat.searched")))
    assert [r.actor for r in rows] == ["agent:research"]
    assert "garlic" not in json.dumps([r.data for r in rows])
