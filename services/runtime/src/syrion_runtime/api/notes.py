"""The Notes page's link to the notes agent (ADR-0029, ADR-0030), and the vault's status.

The WebSocket at /api/notes/ws carries requests to the in-process notes agent, as the chat's
carries messages; it never proposes or executes by itself. It needs a dashboard session and an
Origin header naming the runtime's own origin, like the chat's.

The agent proposes one card at a time and sends it as ``approval_needed``. The owner approves or
denies it like any other card, on the PC or on a paired phone. The agent watches the card; once it
is approved, it runs it and sends the result here, and nowhere else. A denied, expired or cancelled
card sends ``ended`` and nothing else. Closing the page cancels a card still waiting.

Protocol, one JSON object per text frame:
  client  {"type": "search", "query": str, "folder": str}   folder relative to the vault, "" = all
          {"type": "open", "path": str}                      a note relative to the vault
          {"type": "create", "path": str, "text": str}       a new note
          {"type": "edit", "path": str, "sha256": str,       changes to a note, against the
           "edits": [{"old": str, "new": str}, ...]}          hash its read returned
          {"type": "move", "path": str, "to": str}           a new name or folder for a note
          {"type": "refresh", "path": str, "sha256": str,    refresh a project note from the
           "text": str}                                       repository its repo: line names
          {"type": "sort"}                                   suggest folders for the phone inbox
          {"type": "moves", "moves": [{"path", "to"}, ...]}  one move card per note, at once
          {"type": "review"}                                 review this week's projects
          {"type": "save_review"}                            save that review as a new note
          {"type": "cancel", "approval_id"?: str}            that card, or every card waiting
  server  {"type": "approval_needed", "approval": {...}}
          {"type": "result", "approval_id", "tool", "result": {...}}
          {"type": "ended", "approval_id", "status"}         denied, expired or cancelled
          {"type": "refused", "code", "detail"}              not proposed, or failed when run
           (with "approval_id" when an approved card failed to run)
          {"type": "error", "code"}                          a malformed or untimely frame
          {"type": "drafting", "path"}                       the local model is drafting
          {"type": "draft", "path", "text"}                  the note as the edit card leaves it
          {"type": "sorting"}                                the local model is suggesting
          {"type": "suggestions", "sort": {...}}             a folder (or none) for each note
          {"type": "batch", "approvals": [...],              the move cards, and the moves that
           "refused": [{"path", "code"}, ...]}                were refused before a card
          {"type": "reviewing"}                              the local model is summarising
          {"type": "review", "review": {...}}                what changed and what's next

A refresh (ADR-0035) is two cards: ``projects.read_repo`` first; once it has run and its result
is sent, the local model drafts the note's new Stack, Now and Next, and an ordinary edit card
against the version the page opened follows, with the ``draft`` frame before it.

Sorting the phone inbox (ADR-0038) is one ``obsidian.read_inbox`` card; once it has run, the
local model (or, without it, simple rules) suggests a folder for each note and ``suggestions``
follows. The owner changes what they like, and ``moves`` proposes an ordinary
``obsidian.move_note`` card for each note at once. They are approved together or one by one on
the PC; each runs as soon as it is approved, and a cancel naming one card discards only that one.
The suggestions are also kept in memory until midnight, for the Notes page and the brief.

The weekly project review (ADR-0040) is one ``projects.review`` card; once it has run, the local
model (or, without it, nothing: the page shows the commit list) writes what changed for each
project and ``review`` follows. It is kept in memory for the rest of the ISO week. ``save_review``
proposes an ordinary ``obsidian.create_note`` card for ``04_Reviews/<week>.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar, Literal, Protocol

from fastapi import APIRouter, FastAPI, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from syrion_runtime.api.approvals import approval_response
from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.gateway import ApprovalStatus, GatewayError, PendingApproval
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.notes_agent import InboxSort, NotesAgent
from syrion_runtime.project_refresh import DraftRefused
from syrion_runtime.sources import Sources
from syrion_runtime.tools.cloud import CloudRefused
from syrion_runtime.tools.job_finder import JobRefused
from syrion_runtime.tools.notes import (
    MAX_EDITS,
    MOVE_TOOL,
    QUERY_MAX,
    READ_INBOX_TOOL,
    SORT_NOTES,
    WRITE_CHARS,
    NoteRefused,
)
from syrion_runtime.tools.paths import FileRefused
from syrion_runtime.tools.project_repo import TOOL as REPO_TOOL
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore
from syrion_runtime.tools.project_review import TOOL as REVIEW_TOOL
from syrion_runtime.tools.vault import VaultStore
from syrion_runtime.weekly_review import WeeklyReview

POLL_S = 0.5
# What a proposal can be refused with; each carries a stable code and a detail that quotes nothing.
REFUSALS = (
    NoteRefused,
    FileRefused,
    JobRefused,
    ProjectRefused,
    DraftRefused,
    LLMError,
    GatewayError,
    CloudRefused,
)
MAX_FRAME_CHARS = 4 * WRITE_CHARS  # a write's text, with room for JSON escapes
ENDED = frozenset({ApprovalStatus.DENIED, ApprovalStatus.EXPIRED, ApprovalStatus.CANCELLED})

router = APIRouter(prefix="/api/notes", responses=ERRORS)


class InboxSuggestion(BaseModel):
    path: str  # the note, relative to the vault
    name: str
    folder: str | None  # where it would go, or None to leave it in the inbox
    by: Literal["model", "rules", "none"]


class InboxSortResponse(BaseModel):
    day: str  # the suggestions are kept until midnight
    folders: list[str]  # where a note may go
    fallback: str | None  # why the local model wasn't used, or None when it was
    suggestions: list[InboxSuggestion]


def sort_response(sort: InboxSort) -> InboxSortResponse:
    return InboxSortResponse(
        day=sort.day.isoformat(),
        folders=list(sort.folders),
        fallback=sort.fallback,
        suggestions=[
            InboxSuggestion(path=s.path, name=s.name, folder=s.folder, by=s.by)
            for s in sort.suggestions
        ],
    )


class ReviewCommitResponse(BaseModel):
    commit: str
    date: str
    subject: str


class ReviewProjectResponse(BaseModel):
    note: str  # relative to the vault
    name: str
    repo: str | None
    code: str | None  # why the repository wasn't read, or None
    next: str | None
    commits: list[ReviewCommitResponse]
    left_out: int  # subjects left out because they looked like a key
    more: bool  # more commits than were read
    summary: list[str]  # the local model's lines; empty when it wasn't used
    by: Literal["model", "list", "quiet", "none"]


class WeeklyReviewResponse(BaseModel):
    day: str
    week: str  # 2026-W49; kept in memory until the week changes
    since: str  # the first day looked at
    projects: list[ReviewProjectResponse]
    more: bool
    fallback: str | None  # why the local model wasn't used, or None


def review_response(review: WeeklyReview) -> WeeklyReviewResponse:
    return WeeklyReviewResponse(
        day=review.day.isoformat(),
        week=review.week,
        since=review.since,
        more=review.more,
        fallback=review.fallback,
        projects=[
            ReviewProjectResponse(
                note=p.note,
                name=p.name,
                repo=p.repo,
                code=p.code,
                next=p.next,
                commits=[
                    ReviewCommitResponse(commit=c.commit, date=c.date, subject=c.subject)
                    for c in p.commits
                ],
                left_out=p.left_out,
                more=p.more,
                summary=list(p.summary),
                by=p.by,
            )
            for p in review.projects
        ],
    )


class NotesStatusResponse(BaseModel):
    vault: str | None  # the folder set with `syrion vault set`, or None
    enabled: bool  # the vault source switch
    projects: str | None = None  # the folder set with `syrion projects set`, or None
    code_enabled: bool = False  # the "code" source switch (ADR-0035)
    sort: InboxSortResponse | None = None  # today's inbox suggestions (ADR-0038), from memory
    review: WeeklyReviewResponse | None = None  # this week's project review (ADR-0040)


@router.get("", operation_id="getNotesStatus", response_model=NotesStatusResponse)
def notes_status(request: Request, _: CurrentSession) -> NotesStatusResponse:
    # Only what the runtime has recorded; nothing on disk is read without an approval.
    vaults: VaultStore = request.app.state.vaults
    sources: Sources = request.app.state.sources
    projects: ProjectsStore = request.app.state.projects
    agent: NotesAgent = request.app.state.notes_agent
    vault = vaults.get()
    sort = agent.last_sort()
    review = agent.last_review()
    return NotesStatusResponse(
        vault=vault.path if vault else None,
        enabled=sources.enabled("vault"),
        projects=projects.get(),
        code_enabled=sources.enabled("code"),
        sort=sort_response(sort) if sort is not None else None,
        review=review_response(review) if review is not None else None,
    )


class SearchFrame(BaseModel):
    type: Literal["search"]
    query: str = Field(min_length=1, max_length=QUERY_MAX)
    folder: str = Field(default="", max_length=512)


class OpenFrame(BaseModel):
    type: Literal["open"]
    path: str = Field(min_length=1, max_length=512)


class CreateFrame(BaseModel):
    type: Literal["create"]
    path: str = Field(min_length=1, max_length=512)
    text: str = Field(max_length=WRITE_CHARS)


class Change(BaseModel):
    old: str = Field(max_length=WRITE_CHARS)
    new: str = Field(max_length=WRITE_CHARS)


class EditFrame(BaseModel):
    type: Literal["edit"]
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(min_length=64, max_length=64)
    edits: list[Change] = Field(min_length=1, max_length=MAX_EDITS)


class MoveFrame(BaseModel):
    type: Literal["move"]
    path: str = Field(min_length=1, max_length=512)
    to: str = Field(min_length=1, max_length=512)


class RefreshFrame(BaseModel):
    type: Literal["refresh"]
    path: str = Field(min_length=1, max_length=512)
    sha256: str = Field(min_length=64, max_length=64)
    text: str = Field(max_length=WRITE_CHARS)  # the note as the page opened it


class SortFrame(BaseModel):
    type: Literal["sort"]


class MoveItem(BaseModel):
    path: str = Field(min_length=1, max_length=512)
    to: str = Field(min_length=1, max_length=512)


class MovesFrame(BaseModel):
    type: Literal["moves"]
    moves: list[MoveItem] = Field(min_length=1, max_length=SORT_NOTES)


class ReviewFrame(BaseModel):
    type: Literal["review"]


class SaveReviewFrame(BaseModel):
    type: Literal["save_review"]


class CancelFrame(BaseModel):
    type: Literal["cancel"]
    approval_id: str | None = Field(default=None, max_length=64)  # None: every card waiting


Frame = Annotated[
    SearchFrame
    | OpenFrame
    | CreateFrame
    | EditFrame
    | MoveFrame
    | RefreshFrame
    | SortFrame
    | MovesFrame
    | ReviewFrame
    | SaveReviewFrame
    | CancelFrame,
    Field(discriminator="type"),
]


class _Frame(BaseModel):
    frame: Frame


class CardAgent(Protocol):
    """What a connection needs from an in-process agent once it has proposed a card."""

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None: ...

    def execute(self, pending: PendingApproval) -> dict[str, Any]: ...

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None: ...


@dataclass
class Batch:
    """Several cards proposed at once (the inbox's moves), and what was refused before a card."""

    cards: list[PendingApproval]
    refused: list[dict[str, str]] = field(default_factory=list)


class CardConnection:
    """One page's link to an agent: propose one card (or one batch) at a time, run each once
    approved.

    A page's own connection says how to read its frames (``_parse``) and what each proposes
    (``_propose``); a cancel frame, the card watch and the result are the same for every page.
    """

    CLOSED_REASON: ClassVar[str] = "page closed"
    MAX_FRAME_CHARS: ClassVar[int] = 4096

    def __init__(
        self, websocket: ChatSocket, *, agent: CardAgent, auth: SessionCheck, token: str
    ) -> None:
        self._ws = websocket
        self._agent = agent
        self._auth = auth
        self._token = token
        self._card: PendingApproval | None = None
        self._batch: dict[str, PendingApproval] = {}
        self._events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def run(self) -> None:
        reader = asyncio.create_task(self._read())
        try:
            while True:
                try:
                    kind, value = await asyncio.wait_for(
                        self._events.get(), POLL_S if self._waiting() else None
                    )
                except TimeoutError:
                    if not await self._watch():
                        return
                    continue
                if kind == "closed":
                    return
                if not await self._on_client(value):
                    return
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            for card in self._take(None):
                self._cancel(card, self.CLOSED_REASON, "runtime")

    def _waiting(self) -> bool:
        return self._card is not None or bool(self._batch)

    def _take(self, approval_id: str | None) -> list[PendingApproval]:
        """Stop watching that card, or every card when approval_id is None, and return them."""
        if approval_id is None:
            cards = [c for c in (self._card, *self._batch.values()) if c is not None]
            self._card, self._batch = None, {}
            return cards
        if self._card is not None and self._card.approval_id == approval_id:
            card, self._card = self._card, None
            return [card]
        if approval_id in self._batch:
            return [self._batch.pop(approval_id)]
        return []

    async def _read(self) -> None:
        try:
            while True:
                await self._events.put(("client", await self._ws.receive_text()))
        except (WebSocketDisconnect, RuntimeError):
            await self._events.put(("closed", None))

    async def _send(self, frame: dict[str, Any]) -> None:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await self._ws.send_json(frame)

    def _cancel(self, card: PendingApproval, reason: str, actor: str) -> None:
        with contextlib.suppress(GatewayError, ValueError):  # already decided or expired
            self._agent.cancel(card, reason, actor=actor)

    async def _signed_in(self) -> bool:
        if await asyncio.to_thread(self._auth.authenticate, self._token) is not None:
            return True
        await self._send({"type": "error", "code": "unauthenticated"})
        await self._ws.close(code=1008)
        return False

    async def _on_client(self, text: str) -> bool:
        if len(text) > self.MAX_FRAME_CHARS:
            await self._send({"type": "error", "code": "frame_too_large"})
            return True
        try:
            frame = self._parse(json.loads(text))
        except (ValueError, ValidationError):
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        if not await self._signed_in():
            return False
        if isinstance(frame, CancelFrame):
            for card in self._take(frame.approval_id):
                await asyncio.to_thread(self._cancel, card, "cancelled by owner", "owner")
                await self._send(
                    {"type": "ended", "approval_id": card.approval_id, "status": "cancelled"}
                )
            return True
        if self._waiting():
            await self._send({"type": "error", "code": "busy"})  # decide the card first
            return True
        try:
            if await self._handled(frame):
                return True
            proposed = await asyncio.to_thread(self._propose, frame)
        except REFUSALS as error:
            await self._refused(error)
            return True
        if isinstance(proposed, Batch):
            await self._offer_batch(proposed)
        else:
            await self._offer(proposed)
        return True

    async def _offer(self, card: PendingApproval) -> None:
        self._card = card
        await self._send(
            {"type": "approval_needed", "approval": approval_response(card).model_dump(mode="json")}
        )

    async def _offer_batch(self, batch: Batch) -> None:
        self._batch = {card.approval_id: card for card in batch.cards}
        await self._send(
            {
                "type": "batch",
                "approvals": [
                    approval_response(card).model_dump(mode="json") for card in batch.cards
                ],
                "refused": batch.refused,
            }
        )

    async def _refused(self, error: Exception) -> None:
        if isinstance(error, GatewayError):
            # A validator's refusal arrives as invalid_params with the tool's words after it;
            # they never quote a note. Pass on the tool's own code where there is one.
            code, _, detail = error.detail.partition(": ")
            known = error.code == "invalid_params" and code.isidentifier()
            await self._send(
                {
                    "type": "refused",
                    "code": code if known else error.code,
                    "detail": detail if known else "",
                }
            )
            return
        code, detail = getattr(error, "code", "refused"), getattr(error, "detail", "")
        await self._send({"type": "refused", "code": code, "detail": detail})

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        """What follows a card's result on this page, if anything."""

    async def _handled(self, frame: Any) -> bool:
        """Answer a frame that needs no card (a research question); False to propose one."""
        return False

    def _parse(self, value: object) -> BaseModel:
        raise NotImplementedError

    def _propose(self, frame: Any) -> PendingApproval | Batch:
        raise NotImplementedError

    def _shown(self, card: PendingApproval, result: dict[str, Any]) -> dict[str, Any]:
        """What of a result the page is sent; all of it unless a page says otherwise."""
        return result

    async def _watch(self) -> bool:
        """Look at the waiting cards: run each once approved, report each once it can't be."""
        if self._card is not None and await self._settle(self._card) is False:
            return False
        for card in list(self._batch.values()):
            if await self._settle(card) is False:
                return False
        return True

    async def _settle(self, card: PendingApproval) -> bool | None:
        """None while the card waits; True once it ran or ended; False if the session ended."""
        record = await asyncio.to_thread(self._agent.status, card)
        if record is None:
            return None
        status, expires_at = record
        if status is ApprovalStatus.PENDING and expires_at <= datetime.now(UTC):
            status = ApprovalStatus.EXPIRED
        if status in ENDED:
            self._take(card.approval_id)
            await self._send(
                {"type": "ended", "approval_id": card.approval_id, "status": status.value}
            )
            return True
        if status is not ApprovalStatus.APPROVED:
            return None
        self._take(card.approval_id)
        if not await self._signed_in():
            self._cancel(card, "session ended", "runtime")
            return False
        try:
            result = await asyncio.to_thread(self._agent.execute, card)
        except GatewayError as error:
            # Only the code: a tool's detail goes to the runtime log, not the page.
            await self._send(
                {
                    "type": "refused",
                    "approval_id": card.approval_id,
                    "code": error.code,
                    "detail": "",
                }
            )
            return True
        await self._send(
            {
                "type": "result",
                "approval_id": card.approval_id,
                "tool": card.operation.tool,
                "result": self._shown(card, result),
            }
        )
        await self._after(card, result)
        return True


class NotesConnection(CardConnection):
    CLOSED_REASON = "notes page closed"
    MAX_FRAME_CHARS = MAX_FRAME_CHARS

    def __init__(
        self, websocket: ChatSocket, *, agent: NotesAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._notes = agent
        self._refresh: RefreshFrame | None = None  # the note a read card was proposed for

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(
        self,
        frame: SearchFrame
        | OpenFrame
        | CreateFrame
        | EditFrame
        | MoveFrame
        | RefreshFrame
        | SortFrame
        | MovesFrame
        | ReviewFrame
        | SaveReviewFrame,
    ) -> PendingApproval | Batch:
        agent = self._notes
        self._refresh = None
        if isinstance(frame, ReviewFrame):
            return agent.propose_review()
        if isinstance(frame, SaveReviewFrame):
            return agent.propose_review_note()
        if isinstance(frame, SortFrame):
            return agent.propose_sort()
        if isinstance(frame, MovesFrame):
            return self._propose_moves(frame)
        if isinstance(frame, RefreshFrame):
            card = agent.propose_repo_read(frame.path, frame.text)
            self._refresh = frame
            return card
        if isinstance(frame, SearchFrame):
            return agent.propose_search(frame.query, frame.folder)
        if isinstance(frame, OpenFrame):
            return agent.propose_open(frame.path)
        if isinstance(frame, CreateFrame):
            return agent.propose_create(frame.path, frame.text)
        if isinstance(frame, EditFrame):
            edits = [{"old": c.old, "new": c.new} for c in frame.edits]
            return agent.propose_edit(frame.path, frame.sha256, edits)
        return agent.propose_move(frame.path, frame.to)

    def _propose_moves(self, frame: MovesFrame) -> Batch:
        """One move card per note. A note refused before its card doesn't stop the others."""
        batch = Batch([])
        seen: set[str] = set()
        try:
            for move in frame.moves:
                if move.path in seen:
                    batch.refused.append({"path": move.path, "code": "duplicate"})
                    continue
                seen.add(move.path)
                try:
                    batch.cards.append(self._notes.propose_move(move.path, move.to))
                except REFUSALS as error:
                    code = getattr(error, "code", "refused")
                    if isinstance(error, GatewayError):
                        tool_code = error.detail.partition(": ")[0]
                        if error.code == "invalid_params" and tool_code.isidentifier():
                            code = tool_code
                    batch.refused.append({"path": move.path, "code": code})
        except BaseException:
            for card in batch.cards:  # never leave a card no page is watching
                self._cancel(card, "batch not offered", "runtime")
            raise
        return batch

    def _shown(self, card: PendingApproval, result: dict[str, Any]) -> dict[str, Any]:
        if card.operation.tool == REVIEW_TOOL:
            # The commits follow in the review frame, with the local model's lines.
            projects = result.get("projects", [])
            return {
                "since": result.get("since"),
                "projects": len(projects),
                "with_repo": sum(1 for p in projects if p.get("code") is None),
            }
        if card.operation.tool != READ_INBOX_TOOL:
            return result
        # The notes' text went to the local model; the page needs only their names.
        notes = [{"path": n["path"], "name": n["name"]} for n in result.get("notes", [])]
        return {**result, "notes": notes}

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        refresh, self._refresh = self._refresh, None
        if card.operation.tool == MOVE_TOOL:
            self._notes.moved(str(result.get("from", "")))
            return
        if card.operation.tool == REVIEW_TOOL:
            await self._send({"type": "reviewing"})
            try:
                review = await asyncio.to_thread(self._notes.summarize_review, result)
            except REFUSALS as error:
                await self._refused(error)
                return
            await self._send(
                {"type": "review", "review": review_response(review).model_dump(mode="json")}
            )
            return
        if card.operation.tool == READ_INBOX_TOOL:
            await self._send({"type": "sorting"})
            try:
                sort = await asyncio.to_thread(self._notes.suggest_folders, result)
            except REFUSALS as error:
                await self._refused(error)
                return
            await self._send(
                {"type": "suggestions", "sort": sort_response(sort).model_dump(mode="json")}
            )
            return
        if refresh is None or card.operation.tool != REPO_TOOL:
            return
        await self._send({"type": "drafting", "path": refresh.path})
        try:
            draft, edit = await asyncio.to_thread(
                self._notes.draft_refresh, refresh.path, refresh.sha256, refresh.text, result
            )
        except REFUSALS as error:
            await self._refused(error)
            return
        await self._send({"type": "draft", "path": refresh.path, "text": draft.text})
        await self._offer(edit)


@router.websocket("/ws")
async def notes_socket(websocket: WebSocket) -> None:
    app = websocket.app
    origin = websocket.headers.get("origin", "").lower().rstrip("/")
    if origin not in app.state.post_origins:
        await websocket.close(code=1008)
        return
    token = websocket.cookies.get(COOKIE) or ""
    auth = app.state.auth
    if await asyncio.to_thread(auth.authenticate, token) is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await NotesConnection(websocket, agent=app.state.notes_agent, auth=auth, token=token).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
