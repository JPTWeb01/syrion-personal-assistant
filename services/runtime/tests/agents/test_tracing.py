"""LangSmith tracing stays off (ADR-0036): nothing about a brief leaves the PC."""

from __future__ import annotations

import os
from typing import Any

import pytest
from langsmith import utils as langsmith_utils

from syrion_runtime.agents.tracing import KEYS, OFF, force_tracing_off
from syrion_runtime.brief.graph import build_graph, run_graph
from syrion_runtime.brief.sections import BriefReaders


def test_tracing_is_forced_off_and_keys_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in OFF:
        monkeypatch.setenv(name, "true")
    for name in KEYS:
        monkeypatch.setenv(name, "lsv2-not-a-real-key")
    force_tracing_off()
    assert all(os.environ[name] == "false" for name in OFF)
    assert not [name for name in KEYS if name in os.environ]
    langsmith_utils.get_env_var.cache_clear()
    assert not langsmith_utils.tracing_is_enabled()


def test_a_brief_run_creates_no_langsmith_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-not-a-real-key")

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a LangSmith client was created")

    monkeypatch.setattr("langsmith.Client.__init__", refuse)
    section = {"state": "ok"}
    graph = build_graph(
        BriefReaders(
            lambda: section,
            lambda: section,
            lambda: section,
            lambda _: section,
            websites=lambda: section,
            review=lambda _: section,
            applications=lambda _: section,
            study=lambda _: section,
            repos=lambda _: section,
            mail=lambda: section,
        )
    )
    langsmith_utils.get_env_var.cache_clear()
    names = (
        "jobs",
        "inbox",
        "projects",
        "deadlines",
        "websites",
        "review",
        "applications",
        "study",
        "repos",
        "mail",
    )
    out = run_graph(graph, dict.fromkeys(names, True))
    assert out == dict.fromkeys(names, section)
    assert "LANGSMITH_API_KEY" not in os.environ
    assert not langsmith_utils.tracing_is_enabled()


def test_a_brief_run_never_calls_orjson(monkeypatch: pytest.MonkeyPatch) -> None:
    """orjson comes with LangGraph (through langsmith and langgraph-sdk) and is skipped in the
    dependency audit while PYSEC-2026-4403..4406 have no fixed release. That is only safe while
    nothing Syrion runs calls it: tracing is off and no remote LangGraph client is used."""
    import orjson
    from langsmith._internal import _orjson

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("orjson was called")

    for module in (orjson, _orjson):
        monkeypatch.setattr(module, "dumps", refuse)
        monkeypatch.setattr(module, "loads", refuse)
    section = {"state": "ok", "items": [{"title": 'a "quoted" title', "n": 1}]}
    graph = build_graph(
        BriefReaders(
            lambda: section,
            lambda: section,
            lambda: section,
            lambda _: section,
            websites=lambda: section,
            review=lambda _: section,
            applications=lambda _: section,
            study=lambda _: section,
            repos=lambda _: section,
            mail=lambda: section,
        )
    )
    names = (
        "jobs",
        "inbox",
        "projects",
        "deadlines",
        "websites",
        "review",
        "applications",
        "study",
        "repos",
        "mail",
    )
    out = run_graph(graph, dict.fromkeys(names, True))
    assert out == dict.fromkeys(names, section)
