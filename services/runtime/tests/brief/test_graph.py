"""The LangGraph that builds the brief: an off section reads nothing, a failing one is alone."""

from __future__ import annotations

from typing import Any

from syrion_runtime.brief.graph import build_graph, run_graph
from syrion_runtime.brief.sections import BriefReaders


class Reads:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def section(self, name: str) -> Any:
        def read() -> dict[str, Any]:
            self.calls.append(name)
            if name == "inbox":
                raise OSError("disk went away")
            return {"state": "ok", "name": name}

        return read


def test_off_sections_are_not_read_and_a_failure_stays_in_its_section() -> None:
    reads = Reads()
    graph = build_graph(
        BriefReaders(reads.section("jobs"), reads.section("inbox"), reads.section("projects"))
    )
    out = run_graph(graph, {"jobs": False, "inbox": True, "projects": True, "phone": False})
    assert out == {
        "jobs": {"state": "off"},
        "inbox": {"state": "error"},
        "projects": {"state": "ok", "name": "projects"},
        "deadlines": {"state": "off"},
        "websites": {"state": "off"},
        "review": {"state": "off"},
        "applications": {"state": "off"},
        "study": {"state": "off"},
        "repos": {"state": "off"},
        "mail": {"state": "off"},
    }
    assert sorted(reads.calls) == ["inbox", "projects"]


def test_everything_off_reads_nothing() -> None:
    reads = Reads()
    graph = build_graph(
        BriefReaders(reads.section("jobs"), reads.section("inbox"), reads.section("projects"))
    )
    out = run_graph(graph, {})
    assert out == {
        key: {"state": "off"}
        for key in (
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
    }
    assert reads.calls == []
