"""The Jobs page on a paired phone (ADR-0031, part 8a-1b): a card approved with the phone's own
passkey, the read run off the relay's inbox loop, and the matches sent in pages that each fit one
sealed message."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from syrion_runtime.auth.service import MultiRPApprovalVerifier
from syrion_runtime.gateway import ApprovalStatus, PermissionGateway, ToolRegistry
from syrion_runtime.jobs_agent import JobsAgent
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.jobs import (
    KEEP_S,
    PAGE_BYTES,
    REPORT_BYTES,
    RemoteJobs,
    fit,
    fit_guide,
    fit_report,
    paginate,
)
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import JobFinderReader, JobFinderStore, job_finder_tools
from tests.tools.jobfinder_support import JobFinderRepo, git, local_git, match

from .conftest import World
from .support import SimPhone


@dataclass
class Runner:
    """Holds the read's thread until a test lets it run, as a slow git fetch would."""

    waiting: list[Callable[[], None]] = field(default_factory=list)
    hold: bool = False

    def __call__(self, run: Callable[[], None]) -> None:
        if self.hold:
            self.waiting.append(run)
        else:
            run()

    def release(self) -> None:
        while self.waiting:
            self.waiting.pop(0)()


@dataclass
class Jobs:
    world: World
    phone: SimPhone
    gateway: PermissionGateway
    sources: Sources
    store: JobFinderStore
    runner: Runner
    seconds: list[float]

    def ask(self, kind: str, **body: Any) -> dict[str, Any]:
        [answer] = self.world.send(self.phone, {"type": kind, "rid": "r", **body})
        assert answer["type"] == "result"
        return answer

    def approve(self, approval: dict[str, Any]) -> None:
        items = [
            {
                "approval_id": approval["approval_id"],
                "operation_hash": approval["operation_hash"],
            }
        ]
        options = self.ask("approvals.options", items=items)
        credential = self.phone.authenticator.login(options["options"])
        assert self.ask("approvals.approve", items=items, credential=credential)["ok"] is True


def _matches(count: int) -> list[dict[str, Any]]:
    return [
        match(
            f"m{n:03}",
            score=100 - n % 100,
            letter="Dear team,\n\n" + "I build reliable services. " * 120,
            why=["Python " * 40] * 5,
        )
        for n in range(count)
    ]


def _docs() -> dict[str, bytes]:
    """A report and 12 long study guides, as Job Finder writes them (8a-2a)."""
    lesson = "## Today's lesson: PDF export (pamangan.com)\n\n" + "Lesson text. " * 200
    search = "## How the search agent searched today\n\n" + "Searched widely. " * 300
    files = {"reports/2026-12-01.md": f"# Job matches\n\n{lesson}\n\n{search}\n".encode()}
    for n in range(12):
        body = "".join(f"## Section {k}\n\n" + "Explained. " * 300 + "\n\n" for k in range(8))
        files[f"guides/project-{n:02}.md"] = f"# Study guide\n\n_AI wrote it._\n\n{body}".encode()
    return files


@pytest.fixture
def jobs(world: World, tmp_path: Path) -> Jobs:
    repo = JobFinderRepo(Path(os.path.realpath(tmp_path)) / "jobs")
    repo.push(_matches(40), files=_docs())
    clone = repo.make_clone()
    store = JobFinderStore(world.engine, git=local_git, protected=(str(tmp_path / "data"),))
    url = git(clone, "remote", "get-url", "origin")  # `jobs set` wants an https origin
    repo.use_https_origin("https://github.com/example/job-finder.git")
    store.set(clone)
    git(clone, "remote", "set-url", "origin", url)

    sources = Sources(world.engine)
    world.gateway = PermissionGateway(
        world.engine,
        registry=ToolRegistry(job_finder_tools(store, sources, JobFinderReader(local_git))),
        verifier=MultiRPApprovalVerifier(world.local, world.remote),
        clock=world.clock,
    )
    runner = Runner()
    seconds = [1000.0]
    world.jobs = RemoteJobs(
        JobsAgent(world.gateway, store),
        store,
        sources,
        clock=lambda: seconds[0],
        wall=world.clock,
        start=runner,
    )
    phone = SimPhone()
    world.pair(phone)
    return Jobs(world, phone, world.gateway, sources, store, runner, seconds)


def test_the_phone_loads_every_match_in_pages(jobs: Jobs) -> None:
    status = jobs.ask("jobs.status")
    assert status["ok"] is True
    assert status["repo"] == jobs.store.get()
    assert status["enabled"] is True

    card = jobs.ask("jobs.read")["approval"]
    assert card["tool"] == "jobfinder.read"
    assert card["destination"].startswith("Only the paired phone that asked")
    assert jobs.ask("jobs.state")["state"] == "waiting"

    jobs.approve(card)
    ready = jobs.ask("jobs.state")
    assert ready["state"] == "ready"
    assert ready["total"] == 40
    assert ready["brief"]["new"] == 40
    assert ready["pages"] > 1  # 40 long matches don't fit one message

    got: list[dict[str, Any]] = []
    for number in range(ready["pages"]):
        page = jobs.ask("jobs.page", page=number)
        assert page["page"] == number
        got.extend(page["matches"])
    assert [m["id"] for m in got] == sorted(m["id"] for m in got)
    assert len(got) == 40
    assert got[0]["letter"].startswith("Dear team,")

    # The newest report rides with the state, shortened to its share of the message.
    assert ready["report"]["lesson"]["topic"] == "PDF export (pamangan.com)"
    assert _size(ready["report"]) <= REPORT_BYTES
    assert _size(ready) < crypto.MAX_PLAINTEXT
    # The study guides come in pages of their own.
    assert ready["guide_pages"] > 1
    guides: list[dict[str, Any]] = []
    for number in range(ready["guide_pages"]):
        page = jobs.ask("jobs.guide", page=number)
        assert page["page"] == number
        assert _size(page) < crypto.MAX_PLAINTEXT
        guides.extend(page["guides"])
    assert [g["project"] for g in guides] == [f"project-{n:02}" for n in range(12)]
    assert guides[0]["sections"][0]["title"] == "Section 0"
    assert jobs.ask("jobs.guide", page=ready["guide_pages"])["error"] == "bad_page"

    jobs.ask("jobs.done")
    assert jobs.ask("jobs.state")["state"] == "none"  # the PC forgot the matches
    assert jobs.ask("jobs.page", page=0)["error"] == "not_ready"
    assert jobs.ask("jobs.guide", page=0)["error"] == "not_ready"


def test_the_read_runs_off_the_inbox_and_a_stop_still_gets_through(jobs: Jobs) -> None:
    jobs.runner.hold = True
    card = jobs.ask("jobs.read")["approval"]
    jobs.approve(card)
    assert jobs.ask("jobs.state")["state"] == "loading"
    assert jobs.world.client._dispatcher.chat_active() is True  # the PC keeps polling often

    stop = jobs.ask("stop.engage", reason="test")  # answered while git would still be fetching
    assert stop["ok"] is True

    jobs.runner.release()
    # The approval was already given, but the gateway checks the stop before running.
    assert jobs.ask("jobs.state") == {
        "type": "result",
        "rid": "r",
        "ok": True,
        "state": "refused",
        "code": "stopped",
    }
    assert jobs.world.client._dispatcher.chat_active() is False


def test_discarding_the_card_cancels_it(jobs: Jobs) -> None:
    card = jobs.ask("jobs.read")["approval"]
    assert jobs.ask("jobs.cancel")["cancelled"] is True
    record = jobs.gateway.get(card["approval_id"])
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    assert jobs.ask("jobs.state")["state"] == "none"
    assert jobs.ask("jobs.cancel")["cancelled"] is False


def test_a_new_read_replaces_the_waiting_card(jobs: Jobs) -> None:
    first = jobs.ask("jobs.read")["approval"]
    second = jobs.ask("jobs.read")["approval"]
    assert first["approval_id"] != second["approval_id"]
    record = jobs.gateway.get(first["approval_id"])
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED


def test_a_denied_card_ends_the_request(jobs: Jobs) -> None:
    card = jobs.ask("jobs.read")["approval"]
    jobs.gateway.deny(card["approval_id"], card["operation_hash"], "denied by owner")
    answer = jobs.ask("jobs.state")
    assert (answer["state"], answer["code"]) == ("ended", "denied")
    assert jobs.ask("jobs.state")["state"] == "none"


def test_an_expired_card_ends_the_request(jobs: Jobs) -> None:
    jobs.ask("jobs.read")
    jobs.world.clock.advance(hours=1)
    answer = jobs.ask("jobs.state")
    assert (answer["state"], answer["code"]) == ("ended", "expired")


def test_a_finished_read_is_forgotten_if_the_phone_never_takes_it(jobs: Jobs) -> None:
    jobs.approve(jobs.ask("jobs.read")["approval"])
    assert jobs.ask("jobs.state")["state"] == "ready"
    jobs.seconds[0] += KEEP_S + 1
    assert jobs.ask("jobs.page", page=0)["error"] == "not_ready"
    assert jobs.ask("jobs.state")["state"] == "none"


def test_pages_are_checked(jobs: Jobs) -> None:
    jobs.approve(jobs.ask("jobs.read")["approval"])
    pages = jobs.ask("jobs.state")["pages"]
    for bad in (-1, pages, "0", None, 1.0):
        assert jobs.ask("jobs.page", page=bad)["error"] == "bad_page"


def test_a_switched_off_source_refuses_at_once(jobs: Jobs) -> None:
    jobs.sources.disable("jobs", actor="owner")
    assert jobs.ask("jobs.status")["enabled"] is False
    assert jobs.ask("jobs.read")["error"] == "source_off"


def test_without_jobs_the_requests_are_unavailable(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "jobs.read", "rid": "r"})
    assert answer["error"] == "unavailable"


# -- pages ---------------------------------------------------------------------------------------


def _size(message: dict[str, Any]) -> int:
    return len(json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode())


def test_every_page_fits_one_sealed_message() -> None:
    matches = [
        {
            "id": f"x{n}",
            "title": "Développeur·se " * 20,
            "letter": "é" * 8000,
            "questions": [{"question": "q" * 600, "talking_points": ["t" * 600] * 10}] * 20,
        }
        for n in range(30)
    ]
    pages = paginate(matches)
    assert sum(len(page) for page in pages) == 30
    for page in pages:
        answer = {"type": "result", "rid": "r" * 64, "ok": True, "page": 999, "matches": page}
        assert _size(answer) < crypto.MAX_PLAINTEXT


def test_a_match_too_long_for_a_page_is_trimmed_and_marked() -> None:
    long = {
        "id": "x",
        "title": "Developer",
        "questions": [{"question": "q" * 600, "talking_points": ["t" * 600] * 10}] * 20,
        "letter": "Dear team",
        "why": ["fits"],
    }
    short = fit(long)
    assert short["trimmed"] is True
    assert short["questions"] == []
    assert short["letter"] == "Dear team"  # only what had to go
    assert short["why"] == ["fits"]
    small = {"id": "y", "title": "Developer"}
    assert fit(small) is small
    assert _size(short) <= PAGE_BYTES


def test_no_matches_is_one_empty_page() -> None:
    assert paginate([]) == [[]]


def test_a_guide_too_long_for_a_page_keeps_its_first_sections() -> None:
    sections = [{"title": f"S{n}", "text": "é" * 3000} for n in range(10)]
    guide = {"project": "p", "note": "AI wrote it.", "sections": sections}
    short = fit_guide(guide)
    assert short["trimmed"] is True
    assert 0 < len(short["sections"]) < 10
    assert short["sections"] == sections[: len(short["sections"])]
    assert _size(short) <= PAGE_BYTES
    small = {"project": "q", "note": "", "sections": sections[:1]}
    assert fit_guide(small) is small
    for page in paginate([guide] * 4, shorten=fit_guide):
        answer = {"type": "result", "rid": "r" * 64, "ok": True, "page": 999, "guides": page}
        assert _size(answer) < crypto.MAX_PLAINTEXT


def test_a_long_report_drops_the_search_then_shortens_the_lesson() -> None:
    report = {"date": "2026-12-01", "lesson": {"topic": "T", "text": "é" * 3000}, "search": "s"}
    assert fit_report(report) is report  # fits as it is
    long = {**report, "search": "s" * 9000}
    short = fit_report(long)
    assert short is not None
    assert short["search"] is None
    assert short["lesson"] == report["lesson"]
    assert short["trimmed"] is True
    longer = {**long, "lesson": {"topic": "T", "text": "é" * 9000}}
    shortest = fit_report(longer)
    assert shortest is not None
    assert shortest["lesson"]["text"].endswith("…")
    assert _size(shortest) <= REPORT_BYTES
    assert fit_report(None) is None
