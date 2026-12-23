"""The Jobs page on a paired phone, through the relay (ADR-0031, part 8a-1b).

The phone asks for a card exactly as the PC's Jobs page does; the jobs agent proposes it, and the
phone approves it with its passkey through ``approvals.options`` and ``approvals.approve``. Each
phone may have one card or one read at a time.

The read itself (a git fetch of up to a minute) runs on a thread of its own, never in the relay's
inbox loop, so an emergency stop sent meanwhile is still handled at once. The phone asks how it is
going with ``jobs.state`` and, once it is ready, takes the matches in pages that each fit one
sealed message (``crypto.MAX_PLAINTEXT``). A match too long for one page is shortened, and marked
``trimmed`` so the phone can say so. The newest report's lesson travels with the state (shortened
to ``REPORT_BYTES``), and the study guides come in pages of their own with ``jobs.guide`` (8a-2a);
a guide too long for one page keeps its first sections and is marked ``trimmed``.

A finished read is PRIVATE data in the runtime's memory: it is dropped when the phone says it has
every page (``jobs.done``), when it asks again, or after ``KEEP_S`` seconds, whichever is first.
Nothing is written to disk.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from syrion_runtime.api.approvals import approval_response
from syrion_runtime.api.notes import ENDED
from syrion_runtime.gateway import ApprovalStatus, PendingApproval
from syrion_runtime.gateway.errors import GatewayError
from syrion_runtime.jobs_agent import JobsAgent
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import SOURCE, JobFinderStore, JobRefused

logger = logging.getLogger(__name__)

DESTINATION = "Only the paired phone that asked, sealed end to end through the relay"
PAGE_BYTES = 20 * 1024  # matches per page, well inside one sealed message with its wrapping
REPORT_BYTES = 8 * 1024  # the report's part of the state answer, beside the brief
KEEP_S = 300.0  # a finished read waits this long for the phone to take it
# Emptied in this order until a match fits one page: the longest, least-needed fields first.
TRIM_ORDER = (
    "questions",
    "facts",
    "company_summary",
    "ask_them",
    "gaps",
    "why",
    "tech_stack",
    "score_reason",
    "letter",
)


class RemoteJobsError(Exception):
    """A refusal sent back to the phone as its code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def fit(match: dict[str, Any], limit: int = PAGE_BYTES) -> dict[str, Any]:
    """The match, shortened to fit ``limit`` bytes when it doesn't."""
    if _size(match) <= limit:
        return match
    short = {**match, "trimmed": True}
    for name in TRIM_ORDER:
        short[name] = [] if isinstance(short.get(name), list) else ""
        if _size(short) <= limit:
            break
    return short


def fit_guide(guide: dict[str, Any], limit: int = PAGE_BYTES) -> dict[str, Any]:
    """The guide, without its last sections until it fits ``limit`` bytes."""
    if _size(guide) <= limit:
        return guide
    short = {**guide, "sections": list(guide.get("sections", [])), "trimmed": True}
    while short["sections"] and _size(short) > limit:
        short["sections"].pop()
    if _size(short) > limit:
        short["note"] = ""
    return short


def fit_report(report: dict[str, Any] | None, limit: int = REPORT_BYTES) -> dict[str, Any] | None:
    """The report's lesson and search summary, shortened to fit ``limit`` bytes."""
    if report is None or _size(report) <= limit:
        return report
    short: dict[str, Any] = {**report, "search": None, "trimmed": True}
    lesson = short.get("lesson")
    if lesson is not None and _size(short) > limit:
        text = lesson.get("text", "")
        while text and _size({**short, "lesson": {**lesson, "text": text}}) > limit - 4:
            text = text[: len(text) * 3 // 4]
        short["lesson"] = {**lesson, "text": text.rstrip() + "…" if text else ""}
    return short


def paginate(
    items: list[dict[str, Any]],
    limit: int = PAGE_BYTES,
    shorten: Callable[[dict[str, Any], int], dict[str, Any]] = fit,
) -> list[list[dict[str, Any]]]:
    """The matches (or guides) in order, as pages of at most ``limit`` bytes each."""
    pages: list[list[dict[str, Any]]] = []
    page: list[dict[str, Any]] = []
    used = 2  # the list's brackets
    for match in items:
        item = shorten(match, limit - 2)
        length = _size(item) + 1  # and its comma
        if page and used + length > limit:
            pages.append(page)
            page, used = [], 2
        page.append(item)
        used += length
    if page or not pages:
        pages.append(page)
    return pages


@dataclass
class _Load:
    card: PendingApproval
    state: str = "waiting"  # waiting, loading, ready, refused, ended
    code: str = ""  # the refusal's code, or how the card ended
    header: dict[str, Any] = field(default_factory=dict)
    pages: list[list[dict[str, Any]]] = field(default_factory=list)
    guides: list[list[dict[str, Any]]] = field(default_factory=list)
    done_at: float = 0.0


def _thread(run: Callable[[], None]) -> None:
    threading.Thread(target=run, name="syrion-jobs-remote", daemon=True).start()


class RemoteJobs:
    def __init__(
        self,
        agent: JobsAgent,
        store: JobFinderStore,
        sources: Sources,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = lambda: datetime.now(UTC),
        start: Callable[[Callable[[], None]], None] = _thread,
    ) -> None:
        self._agent = agent
        self._store = store
        self._sources = sources
        self._clock = clock
        self._wall = wall
        self._start = start
        self._lock = threading.Lock()
        self._loads: dict[str, _Load] = {}

    def active(self) -> bool:
        """Whether a phone is waiting on a card or a read, so the relay should poll often."""
        with self._lock:
            return any(load.state in ("waiting", "loading") for load in self._loads.values())

    def status(self, device: str) -> dict[str, Any]:
        return {"repo": self._store.get(), "enabled": self._sources.enabled(SOURCE)}

    def read(self, device: str) -> dict[str, Any]:
        """Propose a read for this phone, replacing a card or read it had."""
        self._drop(device, "replaced by a new request")
        try:
            card = self._agent.propose_read(destination=DESTINATION)
        except JobRefused as error:
            raise RemoteJobsError(error.code) from None
        except GatewayError as error:
            # A validator's refusal arrives as invalid_params with the tool's code first.
            code = error.detail.partition(": ")[0]
            if error.code == "invalid_params" and code.isidentifier():
                raise RemoteJobsError(code) from None
            raise
        with self._lock:
            self._loads[device] = _Load(card)
        return {"approval": approval_response(card).model_dump(mode="json")}

    def cancel(self, device: str) -> dict[str, Any]:
        with self._lock:
            load = self._loads.get(device)
            waiting = load is not None and load.state == "waiting"
            if waiting:
                del self._loads[device]
        if not waiting or load is None:
            return {"cancelled": False}
        self._cancel(load.card, "cancelled by owner", "owner")
        return {"cancelled": True}

    def state(self, device: str) -> dict[str, Any]:
        """Where this phone's request is; runs its card once it has been approved."""
        self._expire()
        with self._lock:
            load = self._loads.get(device)
        if load is None:
            return {"state": "none"}
        if load.state == "waiting":
            self._watch(device, load)
        with self._lock:
            if load.state in ("refused", "ended"):
                self._loads.pop(device, None)
            if load.state == "ready":
                return {
                    "state": "ready",
                    **load.header,
                    "pages": len(load.pages),
                    "guide_pages": len(load.guides),
                }
            if load.state in ("refused", "ended"):
                return {"state": load.state, "code": load.code}
            return {"state": load.state, "approval_id": load.card.approval_id}

    def page(self, device: str, number: object) -> dict[str, Any]:
        self._expire()
        with self._lock:
            load = self._loads.get(device)
            if load is None or load.state != "ready":
                raise RemoteJobsError("not_ready")
            if type(number) is not int or not 0 <= number < len(load.pages):
                raise RemoteJobsError("bad_page")
            return {"page": number, "matches": load.pages[number]}

    def guide(self, device: str, number: object) -> dict[str, Any]:
        self._expire()
        with self._lock:
            load = self._loads.get(device)
            if load is None or load.state != "ready":
                raise RemoteJobsError("not_ready")
            if type(number) is not int or not 0 <= number < len(load.guides):
                raise RemoteJobsError("bad_page")
            return {"page": number, "guides": load.guides[number]}

    def done(self, device: str) -> dict[str, Any]:
        with self._lock:
            load = self._loads.get(device)
            if load is not None and load.state == "ready":
                del self._loads[device]
        return {}

    # -- inside ----------------------------------------------------------------------------------

    def _drop(self, device: str, reason: str) -> None:
        with self._lock:
            load = self._loads.pop(device, None)
        if load is not None and load.state == "waiting":
            self._cancel(load.card, reason, "runtime")

    def _cancel(self, card: PendingApproval, reason: str, actor: str) -> None:
        with contextlib.suppress(GatewayError, ValueError):  # already decided or expired
            self._agent.cancel(card, reason, actor=actor)

    def _expire(self) -> None:
        now = self._clock()
        with self._lock:
            for device, load in list(self._loads.items()):
                if load.state == "ready" and now - load.done_at > KEEP_S:
                    del self._loads[device]

    def _watch(self, device: str, load: _Load) -> None:
        record = self._agent.status(load.card)
        if record is None:
            return
        status, expires_at = record
        if status is ApprovalStatus.PENDING and expires_at <= self._wall():
            status = ApprovalStatus.EXPIRED
        with self._lock:
            if load.state != "waiting":
                return
            if status in ENDED:
                load.state, load.code = "ended", status.value
                return
            if status is not ApprovalStatus.APPROVED:
                return
            load.state = "loading"
        self._start(lambda: self._run(load))

    def _run(self, load: _Load) -> None:
        try:
            result = self._agent.execute(load.card)
        except GatewayError as error:
            # Only the code: a tool's detail goes to the runtime log, not the phone.
            with self._lock:
                load.state, load.code = "refused", error.code
            return
        except Exception:  # the phone must hear that it failed
            logger.exception("jobs: the phone's read failed")
            with self._lock:
                load.state, load.code = "refused", "failed"
            return
        matches = result.get("matches", [])
        guides = result.get("guides", [])
        header = {k: v for k, v in result.items() if k not in ("matches", "guides")}
        header["total"] = len(matches)
        header["report"] = fit_report(result.get("report"))
        pages = paginate(matches)
        guide_pages = paginate(guides, shorten=fit_guide) if guides else []
        with self._lock:
            load.header, load.pages, load.guides = header, pages, guide_pages
            load.state, load.done_at = "ready", self._clock()
