"""The morning brief as a LangGraph graph (ADR-0036).

The read nodes run side by side, one per section, then ``compose`` puts the brief together. A
node whose switch is off returns ``{"state": "off"}`` without reading anything, and a node that
fails returns ``{"state": "error"}``, so one broken source never stops the rest of the brief.

The brief proposes nothing: its allowlist in the agent registry is empty, so the gateway refuses
any tool it asks for. Its reads are the ones its standing switches allow, through the same
checked readers Chat search uses. No model sees the brief.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from syrion_runtime.agents.tracing import force_tracing_off
from syrion_runtime.brief.permission import SECTIONS
from syrion_runtime.brief.sections import BriefReaders, Section

logger = logging.getLogger(__name__)

BriefGraph = CompiledStateGraph[Any, Any, Any, Any]


class BriefState(TypedDict, total=False):
    allowed: dict[str, bool]
    today: date
    jobs: Section
    inbox: Section
    projects: Section
    deadlines: Section
    websites: Section
    review: Section
    applications: Section
    study: Section
    repos: Section
    mail: Section
    brief: dict[str, Any]


def _node(name: str, read: Any, *, dated: bool = False) -> Any:
    def run(state: BriefState) -> dict[str, Section]:
        if not state["allowed"].get(name):
            return {name: {"state": "off"}}
        try:
            return {name: read(state["today"]) if dated else read()}
        except Exception as error:  # noqa: BLE001 - one failing section leaves the others
            logger.warning("brief: the %s section failed (%s)", name, type(error).__name__)
            return {name: {"state": "error"}}

    return run


def _compose(state: BriefState) -> dict[str, Any]:
    return {"brief": {name: state.get(name, {"state": "error"}) for name in SECTIONS}}


def build_graph(readers: BriefReaders) -> BriefGraph:
    force_tracing_off()
    graph = StateGraph(BriefState)
    graph.add_node("jobs", _node("jobs", readers.jobs))
    graph.add_node("inbox", _node("inbox", readers.inbox))
    graph.add_node("projects", _node("projects", readers.projects))
    graph.add_node("deadlines", _node("deadlines", readers.deadlines, dated=True))
    graph.add_node("websites", _node("websites", readers.websites))
    graph.add_node("review", _node("review", readers.review, dated=True))
    graph.add_node("applications", _node("applications", readers.applications, dated=True))
    graph.add_node("study", _node("study", readers.study, dated=True))
    graph.add_node("repos", _node("repos", readers.repos, dated=True))
    graph.add_node("mail", _node("mail", readers.mail))
    graph.add_node("compose", _compose)
    for name in SECTIONS:
        graph.add_edge(START, name)
    graph.add_edge(list(SECTIONS), "compose")
    graph.add_edge("compose", END)
    return graph.compile()


def run_graph(
    graph: BriefGraph, allowed: dict[str, bool], today: date | None = None
) -> dict[str, Any]:
    out = graph.invoke({"allowed": allowed, "today": today or date.today()})
    brief: dict[str, Any] = out["brief"]
    return brief
