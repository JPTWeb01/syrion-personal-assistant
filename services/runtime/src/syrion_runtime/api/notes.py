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
          {"type": "cancel"}                                 the card waiting, if any
  server  {"type": "approval_needed", "approval": {...}}
          {"type": "result", "approval_id", "tool", "result": {...}}
          {"type": "ended", "approval_id", "status"}         denied, expired or cancelled
          {"type": "refused", "code", "detail"}              not proposed, or failed when run
          {"type": "error", "code"}                          a malformed or untimely frame
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar, Literal, Protocol

from fastapi import APIRouter, FastAPI, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from syrion_runtime.api.approvals import approval_response
from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.gateway import ApprovalStatus, GatewayError, PendingApproval
from syrion_runtime.notes_agent import NotesAgent
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import JobRefused
from syrion_runtime.tools.notes import MAX_EDITS, QUERY_MAX, WRITE_CHARS, NoteRefused
from syrion_runtime.tools.paths import FileRefused
from syrion_runtime.tools.vault import VaultStore

POLL_S = 0.5
MAX_FRAME_CHARS = 4 * WRITE_CHARS  # a write's text, with room for JSON escapes
ENDED = frozenset({ApprovalStatus.DENIED, ApprovalStatus.EXPIRED, ApprovalStatus.CANCELLED})

router = APIRouter(prefix="/api/notes", responses=ERRORS)


class NotesStatusResponse(BaseModel):
    vault: str | None  # the folder set with `syrion vault set`, or None
    enabled: bool  # the vault source switch


@router.get("", operation_id="getNotesStatus", response_model=NotesStatusResponse)
def notes_status(request: Request, _: CurrentSession) -> NotesStatusResponse:
    # Only what the runtime has recorded; nothing on disk is read without an approval.
    vaults: VaultStore = request.app.state.vaults
    sources: Sources = request.app.state.sources
    vault = vaults.get()
    return NotesStatusResponse(
        vault=vault.path if vault else None, enabled=sources.enabled("vault")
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


class CancelFrame(BaseModel):
    type: Literal["cancel"]


Frame = Annotated[
    SearchFrame | OpenFrame | CreateFrame | EditFrame | MoveFrame | CancelFrame,
    Field(discriminator="type"),
]


class _Frame(BaseModel):
    frame: Frame


class CardAgent(Protocol):
    """What a connection needs from an in-process agent once it has proposed a card."""

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None: ...

    def execute(self, pending: PendingApproval) -> dict[str, Any]: ...

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None: ...


class CardConnection:
    """One page's link to an agent: propose one card at a time, run it once approved.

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
        self._events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def run(self) -> None:
        reader = asyncio.create_task(self._read())
        try:
            while True:
                try:
                    kind, value = await asyncio.wait_for(
                        self._events.get(), POLL_S if self._card is not None else None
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
            card, self._card = self._card, None
            if card is not None:
                self._cancel(card, self.CLOSED_REASON, "runtime")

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
            card, self._card = self._card, None
            if card is not None:
                await asyncio.to_thread(self._cancel, card, "cancelled by owner", "owner")
                await self._send(
                    {"type": "ended", "approval_id": card.approval_id, "status": "cancelled"}
                )
            return True
        if self._card is not None:
            await self._send({"type": "error", "code": "busy"})  # decide the card first
            return True
        try:
            card = await asyncio.to_thread(self._propose, frame)
        except (NoteRefused, FileRefused, JobRefused) as error:
            await self._send({"type": "refused", "code": error.code, "detail": error.detail})
            return True
        except GatewayError as error:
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
            return True
        self._card = card
        await self._send(
            {"type": "approval_needed", "approval": approval_response(card).model_dump(mode="json")}
        )
        return True

    def _parse(self, value: object) -> BaseModel:
        raise NotImplementedError

    def _propose(self, frame: Any) -> PendingApproval:
        raise NotImplementedError

    async def _watch(self) -> bool:
        """Look at the waiting card: run it once approved, report it once it can't be."""
        card = self._card
        if card is None:
            return True
        record = await asyncio.to_thread(self._agent.status, card)
        if record is None:
            return True
        status, expires_at = record
        if status is ApprovalStatus.PENDING and expires_at <= datetime.now(UTC):
            status = ApprovalStatus.EXPIRED
        if status in ENDED:
            self._card = None
            await self._send(
                {"type": "ended", "approval_id": card.approval_id, "status": status.value}
            )
            return True
        if status is not ApprovalStatus.APPROVED:
            return True
        self._card = None
        if not await self._signed_in():
            self._cancel(card, "session ended", "runtime")
            return False
        try:
            result = await asyncio.to_thread(self._agent.execute, card)
        except GatewayError as error:
            # Only the code: a tool's detail goes to the runtime log, not the page.
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        await self._send(
            {
                "type": "result",
                "approval_id": card.approval_id,
                "tool": card.operation.tool,
                "result": result,
            }
        )
        return True


class NotesConnection(CardConnection):
    CLOSED_REASON = "notes page closed"
    MAX_FRAME_CHARS = MAX_FRAME_CHARS

    def __init__(
        self, websocket: ChatSocket, *, agent: NotesAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._notes = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(
        self, frame: SearchFrame | OpenFrame | CreateFrame | EditFrame | MoveFrame
    ) -> PendingApproval:
        agent = self._notes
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
