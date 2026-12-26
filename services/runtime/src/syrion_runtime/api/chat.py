"""Dashboard chat (ADR-0020): a streaming WebSocket and the history routes.

The WebSocket at /api/chat/ws needs a dashboard session and an Origin header naming the runtime's
own origin (or a configured dashboard origin). Browsers send cookies with cross-site WebSocket
handshakes and there is no CORS preflight, so a missing Origin is refused here even though the
LocalOnly middleware allows it for plain requests.

Each reply goes through the LLM router: the emergency stop, the resource guard and the circuit
breaker all apply, and the chosen model is never swapped for another (ADR-0009). With the model
"auto", Chat picks the best local model that fits now before anything is sent (ADR-0063); a failure
after that is reported, never retried with another model. The router runs in
a worker thread. The Stop button, an emergency stop and closing the chat all end the reply at once
and keep what had arrived, marked "stopped"; the worker then closes the connection to Ollama as soon
as its read returns, which may be after Ollama has finished loading the model.

A cloud model (ADR-0022) needs the owner's approval for each message. A send to one makes a
cloud.chat approval card with everything that would leave the PC and sends it as
``approval_needed``; nothing is stored yet. The owner approves the card with a passkey through the
approvals API, then sends ``approved``, or sends ``discard``. Only after the gateway has consumed
the approval and the provider has started answering is the owner's message stored. A failure is
reported, never answered by another provider: the dashboard offers the choices, each a new card.
Closing the chat cancels a card still waiting.

A send may carry one attachment (ADR-0032): a Job Finder match, today's top matches, a study guide
or a vault note, which the dashboard already has on screen. It is cleaned, stored with the owner's
message and given to the model fenced as data, not instructions. With one, a cloud request is
always PRIVATE.

Chat search (ADR-0033): unless the owner unticks "Search my data", a send first searches the
sources Settings allows (the vault, past chats, Job Finder, code projects; from a phone only with
the phone switch) and gives the model what it found, fenced as data. ``started`` says where the
passages came from, or why nothing was searched, and the answer is stored with those citations,
never the passages' text. With passages, a cloud request is always PRIVATE.

Opening apps (ADR-0056): a message that is only "open X" (or "launch X", "Syrion, start X"),
with X an app the owner listed at the PC, opens it at once and is answered "Opening X." by Syrion
herself, model ``syrion``, without a model or a card. It is matched before any model sees the
message, refused from a phone and during an emergency stop, and audited.

Protocol, one JSON object per text frame:
  client  {"type": "send", "content": str, "model": str | null, "conversation_id": str | null,
           "public": bool, "history": "full" | "new",      these two matter for cloud models
           "attachment": {"kind", "title", "text", "trimmed"} | null,
           "search": bool}                                  Chat search, on unless unticked
           model: a registered name, "auto" (ADR-0063), or null for the default
          {"type": "approved", "approval_id": str}        after the passkey approval
          {"type": "discard", "approval_id": str}
          {"type": "stop"}
  server  {"type": "refused", "code", "detail"}            nothing was stored
          {"type": "approval_needed", "approval": {...}, "context_messages"}   a cloud card
          {"type": "started", "conversation_id", "model", "seq", "context_messages",
           "sources": [{"n", "source", "path", "heading"}], "search": str | null}
          {"type": "delta", "content"}
          {"type": "tool_calls", "calls": [{"name", "arguments"}]}   shown only, never run
          {"type": "done", "status", "seq", "error_code", "detail"}
          {"type": "error", "code"}                         a malformed or untimely client frame
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import threading
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from syrion_runtime.api.approvals import approval_response
from syrion_runtime.api.auth import COOKIE, ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.auth import PasskeyAuth
from syrion_runtime.chat import auto
from syrion_runtime.chat.attachments import (
    KINDS,
    TEXT_CHARS,
    Attachment,
    AttachmentError,
    AttachmentKind,
    make_attachment,
    model_text,
)
from syrion_runtime.chat.cloud import CLOUD_CONTEXT_TOKENS, CloudChat, CloudProposal
from syrion_runtime.chat.context import REPLY_TOKENS, build_context, search_budget_chars
from syrion_runtime.chat.persona import persona
from syrion_runtime.chat.store import ChatStore, ChatStoreError, ConversationSummary, Message
from syrion_runtime.gateway import EmergencyStops, GatewayError
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.factory import LocalAI
from syrion_runtime.llm.registry import ModelSpec, estimate_tokens
from syrion_runtime.llm.types import MAX_MESSAGE_CHARS, ChatRequest, Chunk, ToolCall
from syrion_runtime.search.citations import Citation
from syrion_runtime.search.indexer import Activity
from syrion_runtime.search.retrieve import Retrieval, Retriever
from syrion_runtime.tools import apps as app_tools
from syrion_runtime.tools.apps import AppsStore
from syrion_runtime.tools.cloud import CloudRefused

STOP_POLL_S = 0.5
MAX_FRAME_CHARS = MAX_MESSAGE_CHARS + TEXT_CHARS + 8192
# Replies Syrion gives herself, with no model: "Opening VS Code." (ADR-0056).
APP_MODEL = "syrion"
ConversationId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


# -- HTTP ------------------------------------------------------------------------------------------


class ConversationResponse(BaseModel):
    id: str
    title: str
    created_at: int
    updated_at: int
    messages: int


class ToolCallResponse(BaseModel):
    name: str
    arguments: dict[str, Any]


class AttachmentResponse(BaseModel):
    kind: AttachmentKind
    title: str
    text: str
    trimmed: bool


CITED = ("vault", "chats", "jobs", "code", "mail")


class CitationResponse(BaseModel):
    n: int
    source: Literal["vault", "chats", "jobs", "code", "mail"]
    path: str
    heading: str


class MessageResponse(BaseModel):
    seq: int
    role: Literal["user", "assistant"]
    content: str
    tool_calls: list[ToolCallResponse]
    model: str | None
    status: Literal["complete", "stopped", "error"]
    error_code: str | None
    created_at: int
    attachment: AttachmentResponse | None = None
    sources: list[CitationResponse] = []


class ConversationListResponse(BaseModel):
    conversations: list[ConversationResponse]


class ConversationDetailResponse(BaseModel):
    conversation: ConversationResponse
    messages: list[MessageResponse]


class DeleteResponse(BaseModel):
    conversations: int
    messages: int


class DeleteAllRequest(BaseModel):
    confirm: Literal[True]  # the dashboard asks first; a stray POST cannot wipe the history


def _conversation(c: ConversationSummary) -> ConversationResponse:
    return ConversationResponse(
        id=c.id,
        title=c.title,
        created_at=c.created_at,
        updated_at=c.updated_at,
        messages=c.messages,
    )


def _message(m: Message) -> MessageResponse:
    return MessageResponse(
        seq=m.seq,
        role=m.role,
        content=m.content,
        tool_calls=[ToolCallResponse(name=c.name, arguments=c.arguments) for c in m.tool_calls],
        model=m.model,
        status=m.status,
        error_code=m.error_code,
        created_at=m.created_at,
        attachment=_attachment(m.attachment),
        sources=[_source(c) for c in m.sources if c.source in CITED],
    )


def _source(c: Citation) -> CitationResponse:
    return CitationResponse.model_validate(
        {"n": c.n, "source": c.source, "path": c.path, "heading": c.heading}
    )


def _attachment(a: Attachment | None) -> AttachmentResponse | None:
    if a is None or a.kind not in KINDS:
        return None
    return AttachmentResponse.model_validate(
        {"kind": a.kind, "title": a.title, "text": a.text, "trimmed": a.trimmed}
    )


def _store(request: Request) -> ChatStore:
    store: ChatStore = request.app.state.chat
    return store


Store = Annotated[ChatStore, Depends(_store)]
router = APIRouter(prefix="/api/chat", responses=ERRORS)


@router.get(
    "/conversations", operation_id="listConversations", response_model=ConversationListResponse
)
def list_conversations(_: CurrentSession, store: Store) -> ConversationListResponse:
    return ConversationListResponse(conversations=[_conversation(c) for c in store.conversations()])


@router.get(
    "/conversations/{conversation_id}",
    operation_id="getConversation",
    response_model=ConversationDetailResponse,
)
def get_conversation(
    conversation_id: ConversationId, _: CurrentSession, store: Store
) -> ConversationDetailResponse:
    summary, messages = store.get(conversation_id)
    return ConversationDetailResponse(
        conversation=_conversation(summary), messages=[_message(m) for m in messages]
    )


@router.post(
    "/conversations/{conversation_id}/delete",
    operation_id="deleteConversation",
    dependencies=SAME_ORIGIN,
    response_model=DeleteResponse,
)
def delete_conversation(
    conversation_id: ConversationId, session: CurrentSession, store: Store
) -> DeleteResponse:
    count = store.delete(conversation_id, actor=f"passkey:{session.passkey_id}")
    return DeleteResponse(conversations=1, messages=count)


@router.post(
    "/conversations/delete-all",
    operation_id="deleteAllConversations",
    dependencies=SAME_ORIGIN,
    response_model=DeleteResponse,
)
def delete_all_conversations(
    _body: DeleteAllRequest, session: CurrentSession, store: Store
) -> DeleteResponse:
    conversations, messages = store.delete_all(actor=f"passkey:{session.passkey_id}")
    return DeleteResponse(conversations=conversations, messages=messages)


# -- WebSocket -------------------------------------------------------------------------------------


class AttachmentFrame(BaseModel):
    kind: AttachmentKind
    title: str = Field(min_length=1, max_length=400)
    text: str = Field(min_length=1, max_length=TEXT_CHARS)
    trimmed: bool = False


class SendFrame(BaseModel):
    type: Literal["send"]
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    model: str | None = Field(default=None, max_length=128)
    conversation_id: ConversationId | None = None
    # Cloud models only: "This contains nothing private" ticked, and whether the earlier messages
    # go too ("full") or only this one ("new").
    public: bool = False
    history: Literal["full", "new"] = "full"
    attachment: AttachmentFrame | None = None
    search: bool = True  # Chat search (ADR-0033), as far as Settings allows

    def attached(self) -> Attachment | None:
        """The attachment, cleaned; raises AttachmentError when it can't be used."""
        a = self.attachment
        if a is None:
            return None
        attachment = make_attachment(a.kind, a.title, a.text, trimmed=a.trimmed)
        if len(model_text(self.content, attachment)) > MAX_MESSAGE_CHARS:
            raise AttachmentError("message_too_long")
        return attachment


class CardFrame(BaseModel):
    type: Literal["approved", "discard"]
    approval_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class StopFrame(BaseModel):
    type: Literal["stop"]


@dataclass(frozen=True, slots=True)
class _Card:
    """A cloud card waiting for the owner, and the send it came from."""

    proposal: CloudProposal
    frame: SendFrame
    model: str
    retrieval: Retrieval


def _prepended(first: Chunk | None, rest: Generator[Chunk, None, Any]) -> Iterator[Chunk]:
    """The cloud reply with its first chunk, already read, put back; closing it closes the rest."""
    try:
        if first is not None:
            yield first
            yield from rest
    finally:
        rest.close()


Event = tuple[str, Any]


class _Reply:
    """One reply being streamed: the worker thread and how it reports back."""

    def __init__(self) -> None:
        self.cancel = threading.Event()
        self.thread: asyncio.Future[None] | None = None


class ChatSocket(Protocol):
    """What a chat needs from its transport: the dashboard's WebSocket, or a relay device's
    envelopes (ADR-0025). ``receive_text`` raises WebSocketDisconnect when the transport ends."""

    async def receive_text(self) -> str: ...

    async def send_json(self, data: Any) -> None: ...

    async def close(self, code: int = 1000) -> None: ...


class SessionCheck(Protocol):
    """Whether the caller may still chat: checked again for every message."""

    def authenticate(self, token: str | None) -> object | None: ...


class ChatConnection:
    def __init__(
        self,
        websocket: ChatSocket,
        *,
        local_ai: LocalAI,
        cloud: CloudChat,
        store: ChatStore,
        stops: EmergencyStops,
        auth: SessionCheck,
        token: str,
        retriever: Retriever | None = None,
        activity: Activity | None = None,
        remote: bool = False,
        apps: AppsStore | None = None,
    ) -> None:
        self._ws = websocket
        self._apps = apps
        self._retriever = retriever
        self._activity = activity or Activity()
        self._remote = remote
        self._ai = local_ai
        self._cloud = cloud
        self._card: _Card | None = None
        self._store = store
        self._stops = stops
        self._auth = auth
        self._token = token
        self._events: asyncio.Queue[Event] = asyncio.Queue()
        self._previous: _Reply | None = None

    async def run(self) -> None:
        reader = asyncio.create_task(self._read())
        try:
            while True:
                kind, value = await self._events.get()
                if kind == "closed":
                    return
                if kind == "client" and not await self._on_client(value, replying=None):
                    return
                # chunks of a reply that already ended are dropped
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            card, self._card = self._card, None
            if card is not None:
                await self._discard(card, "chat closed", actor="runtime")

    async def _discard(self, card: _Card, reason: str, *, actor: str = "owner") -> None:
        try:
            await asyncio.to_thread(self._discard_now, card, reason, actor)
        except asyncio.CancelledError:
            # The socket's task is being cancelled (the server closing it, or shutting down).
            # Cancelling the wait can cancel the thread's job before it starts, so cancel the card
            # here: a card never outlives its chat. If the thread did it, this finds it decided.
            self._discard_now(card, reason, actor)
            raise

    def _discard_now(self, card: _Card, reason: str, actor: str) -> None:
        with contextlib.suppress(GatewayError, ValueError):  # already decided or expired
            self._cloud.discard(card.proposal.pending.approval_id, reason, actor=actor)

    async def _read(self) -> None:
        try:
            while True:
                text = await self._ws.receive_text()
                await self._events.put(("client", text))
        except (WebSocketDisconnect, RuntimeError):
            await self._events.put(("closed", None))

    async def _send(self, frame: dict[str, Any]) -> None:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await self._ws.send_json(frame)

    async def _on_client(self, text: str, *, replying: _Reply | None) -> bool:
        """Handle one client frame; False when the session has ended."""
        if len(text) > MAX_FRAME_CHARS:
            await self._send({"type": "error", "code": "frame_too_large"})
            return True
        try:
            data = json.loads(text)
            kind = data.get("type") if isinstance(data, dict) else None
        except ValueError:
            kind = None
        if kind == "stop":
            if replying is not None:
                replying.cancel.set()
            return True
        if kind not in ("send", "approved", "discard"):
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        if replying is not None:
            await self._send({"type": "error", "code": "busy"})
            return True
        try:
            frame: SendFrame | CardFrame = (
                SendFrame.model_validate(data) if kind == "send" else CardFrame.model_validate(data)
            )
        except ValidationError:
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        if isinstance(frame, SendFrame) and self._card is not None:
            await self._send({"type": "error", "code": "busy"})  # decide the card first
            return True
        if isinstance(frame, CardFrame) and (
            self._card is None or self._card.proposal.pending.approval_id != frame.approval_id
        ):
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        # The socket can outlive the session: check it again for every message.
        if await asyncio.to_thread(self._auth.authenticate, self._token) is None:
            await self._send({"type": "error", "code": "unauthenticated"})
            await self._ws.close(code=1008)
            return False
        if isinstance(frame, CardFrame):
            card, self._card = self._card, None
            if card is None:  # checked above; for the type checker
                return True
            if frame.type == "discard":
                await self._discard(card, "discarded by owner")
                await self._send({"type": "refused", "code": "discarded", "detail": ""})
                return True
            return await self._send_approved(card)
        return await self._reply(frame)

    async def _reply(self, frame: SendFrame) -> bool:
        if self._previous is not None and self._previous.thread is not None:
            await asyncio.wait({self._previous.thread})  # one reply from this chat at a time
        try:
            frame.attached()
        except AttachmentError as error:
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        if self._apps is not None and frame.attachment is None:
            request = app_tools.parse_open(frame.content)
            said = None if request is None else await asyncio.to_thread(self._open_app, request)
            if said is not None:
                return await self._start(
                    frame,
                    iter([Chunk(content=said, done=True)]),
                    frame.conversation_id,
                    APP_MODEL,
                    0,
                    Retrieval(note="skipped"),
                )
        if self._is_cloud(frame.model):
            return await self._propose(frame)
        try:
            prepared = await asyncio.to_thread(self._prepare, frame)
        except LLMError as error:
            await self._send({"type": "refused", "code": error.code, "detail": error.detail})
            return True
        except ChatStoreError as error:
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        return await self._start(frame, *prepared)

    def _open_app(self, request: app_tools.OpenRequest) -> str | None:
        """Open a listed app, in a thread; what Syrion says, or None for the model to answer."""
        if self._apps is None:
            return None
        stopped = self._stops.status() is not None
        return app_tools.reply(self._apps, request, remote=self._remote, stopped=stopped)

    def _is_cloud(self, model: str | None) -> bool:
        try:
            return self._ai.router.registry.get(model).cloud
        except LLMError:
            return False  # _prepare refuses it with unknown_model

    async def _propose(self, frame: SendFrame) -> bool:
        """Make the cloud card and show it; nothing is stored or sent yet."""
        try:
            card = await asyncio.to_thread(self._make_card, frame)
        except (LLMError, CloudRefused) as error:
            await self._send({"type": "refused", "code": error.code, "detail": error.detail})
            return True
        except (ChatStoreError, GatewayError) as error:
            # A gateway refusal's detail can repeat a validator's words; only the code goes out.
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        self._card = card
        await self._send(
            {
                "type": "approval_needed",
                "approval": approval_response(card.proposal.pending).model_dump(mode="json"),
                "context_messages": card.proposal.context_messages,
            }
        )
        return True

    def _make_card(self, frame: SendFrame) -> _Card:
        router = self._ai.router
        spec = router.registry.get(frame.model)
        if self._stops.status() is not None:
            raise LLMError("stopped", "the emergency stop is on; resume it in the dashboard")
        health = router.provider_health(spec.provider)
        if not health.ok:  # say so before the owner reads and approves a card for nothing
            raise LLMError("not_configured", health.detail)
        history: list[Message] = []
        if frame.conversation_id is not None:
            _, history = self._store.get(frame.conversation_id)
        capped = min(spec.num_ctx, CLOUD_CONTEXT_TOKENS)
        retrieval = self._search(frame, dataclasses.replace(spec, num_ctx=capped))
        proposal = self._cloud.propose(
            spec=spec,
            history=history,
            new_message=frame.content,
            classification="PUBLIC" if frame.public else "PRIVATE",
            history_mode=frame.history,
            conversation_id=frame.conversation_id,
            attachment=frame.attached(),
            found=retrieval.model_text(),
        )
        return _Card(proposal, frame, spec.name, retrieval)

    async def _send_approved(self, card: _Card) -> bool:
        """Run the approved card. The first chunk is awaited before anything is stored."""
        if self._previous is not None and self._previous.thread is not None:
            await asyncio.wait({self._previous.thread})
        stream = self._cloud.send(card.proposal.pending)
        try:
            first = await asyncio.to_thread(next, stream, None)
        except (GatewayError, LLMError, CloudRefused) as error:
            # Nothing was stored. An approval that can't be consumed was never sent; a provider
            # failure was sent once and is recorded as cloud.transmitted. Either way the owner
            # chooses what to do next.
            detail = error.detail if isinstance(error, LLMError | CloudRefused) else ""
            await self._send({"type": "refused", "code": error.code, "detail": detail})
            await self._discard(card, "not sent")  # one that was never consumed
            return True
        except Exception as error:  # noqa: BLE001 - reported by type only
            await self._send(
                {"type": "refused", "code": "provider_error", "detail": type(error).__name__}
            )
            return True
        return await self._start(
            card.frame,
            _prepended(first, stream),
            card.frame.conversation_id,
            card.model,
            card.proposal.context_messages,
            card.retrieval,
        )

    async def _start(
        self,
        frame: SendFrame,
        stream: Iterator[Chunk],
        existing_id: str | None,
        model: str,
        context_messages: int,
        retrieval: Retrieval,
    ) -> bool:
        """Store the owner's message, say the reply started and follow it."""
        try:
            conversation_id, user_seq = await asyncio.to_thread(self._save_user, existing_id, frame)
        except ChatStoreError as error:
            close = getattr(stream, "close", None)
            if close is not None:
                close()
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        await self._send(
            {
                "type": "started",
                "conversation_id": conversation_id,
                "model": model,
                "seq": user_seq,
                "context_messages": context_messages,
                "sources": [_source(c).model_dump() for c in retrieval.citations],
                "search": retrieval.note,
            }
        )
        reply = _Reply()
        self._previous = reply
        with self._activity.replying():  # indexing waits while the owner is answered
            reply.thread = asyncio.get_running_loop().run_in_executor(
                None, self._pump, stream, reply, asyncio.get_running_loop()
            )
            return await self._follow(reply, conversation_id, model, retrieval.citations)

    def _search(self, frame: SendFrame, spec: ModelSpec) -> Retrieval:
        """What Chat search finds for this message, within the room the model has."""
        if not frame.search:
            return Retrieval(note="skipped")
        if self._retriever is None:
            return Retrieval(note="off")
        room = MAX_MESSAGE_CHARS - len(model_text(frame.content, frame.attached())) - 4096
        budget = min(search_budget_chars(spec), room)
        if budget <= 0:
            return Retrieval(note="none")
        with self._activity.replying():  # no index pass in the middle of a search
            return self._retriever.retrieve(
                frame.content,
                budget_chars=budget,
                remote=self._remote,
                conversation_id=frame.conversation_id,
            )

    def _prepare(self, frame: SendFrame) -> tuple[Iterator[Chunk], str | None, str, int, Retrieval]:
        """Check everything and open the stream before anything is stored. Runs in a thread."""
        # Auto picks once the history is read; a named model is checked at once.
        chosen = None if frame.model == auto.AUTO else self._ai.router.registry.get(frame.model)
        if self._stops.status() is not None:
            raise LLMError("stopped", "the emergency stop is on; resume it in the dashboard")
        history: list[Message] = []
        if frame.conversation_id is not None:
            _, history = self._store.get(frame.conversation_id)
        # The local model is told it is Syrion, with the owner's local time (ADR-0053). A cloud
        # card sends only the owner's own messages, so this stays on the PC.
        system = persona(datetime.now().astimezone())
        spec = chosen or self._auto(frame, history, system)
        retrieval = self._search(frame, spec)
        messages, context_messages = build_context(
            history, frame.content, spec, frame.attached(), retrieval.model_text(), system=system
        )
        request = ChatRequest(messages=messages, model=spec.name, max_tokens=REPLY_TOKENS)
        # Raises at once for an unknown model, a long context, an emergency stop or a model that
        # does not fit now; the guard's message names the models that do.
        stream = self._ai.router.stream(request)
        return stream, frame.conversation_id, spec.name, context_messages, retrieval

    def _auto(self, frame: SendFrame, history: list[Message], system: str) -> ModelSpec:
        """The model Auto picks for this message (ADR-0063)."""
        try:
            installed: set[str] | None = self._ai.ollama.installed()
        except LLMError:
            installed = None
        attachment = frame.attached()
        searching = (
            frame.search
            and self._retriever is not None
            and self._retriever.will_search(remote=self._remote)
        )

        def holds_all(spec: ModelSpec) -> bool:
            # Room is kept for the most search may add, so a reply with sources still fits.
            found = "x" * search_budget_chars(spec) if searching else ""
            messages, kept = build_context(
                history, frame.content, spec, attachment, found, system=system
            )
            unlimited = dataclasses.replace(spec, num_ctx=10**9)
            _, all_of_it = build_context(
                history, frame.content, unlimited, attachment, found, system=system
            )
            request = ChatRequest(messages=messages, model=spec.name, max_tokens=REPLY_TOKENS)
            fits = estimate_tokens(request) + REPLY_TOKENS <= spec.num_ctx
            return fits and kept == all_of_it

        return auto.choose(
            self._ai.router.registry,
            installed,
            lambda specs: self._ai.guard.assess_many(specs, fresh=True),
            holds_all,
        )

    def _save_user(self, conversation_id: str | None, frame: SendFrame) -> tuple[str, int]:
        if conversation_id is None:
            conversation_id = self._store.start(frame.content)
        return conversation_id, self._store.add_user(
            conversation_id, frame.content, frame.attached()
        )

    def _pump(
        self, stream: Iterator[Chunk], reply: _Reply, loop: asyncio.AbstractEventLoop
    ) -> None:
        """Worker thread: read the router's chunks and hand them to the event loop."""

        def put(event: Event) -> None:
            with contextlib.suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(self._events.put_nowait, event)

        try:
            for chunk in stream:
                if reply.cancel.is_set():
                    break
                put(("chunk", (reply, chunk)))
            else:
                put(("end", reply))
        except LLMError as error:
            put(("failed", (reply, error)))
        except Exception as error:  # noqa: BLE001 - reported by type only, like the monitor
            put(("failed", (reply, LLMError("provider_error", type(error).__name__))))
        finally:
            close = getattr(stream, "close", None)
            if close is not None:
                close()  # the router records the request as cancelled and closes the connection

    async def _follow(
        self,
        reply: _Reply,
        conversation_id: str,
        model: str,
        sources: tuple[Citation, ...] = (),
    ) -> bool:
        parts: list[str] = []
        calls: list[ToolCall] = []
        open_socket = True
        status, error_code, detail = "complete", None, ""
        while True:
            try:
                kind, value = await asyncio.wait_for(self._events.get(), STOP_POLL_S)
            except TimeoutError:
                # The router checks the stop between chunks; this also covers a model still loading.
                if await asyncio.to_thread(self._stops.status) is not None:
                    reply.cancel.set()
                    status, error_code = "stopped", None
                    break
                continue
            if kind == "closed":
                reply.cancel.set()
                status, open_socket = "stopped", False
                break
            if kind == "client":
                await self._on_client(value, replying=reply)
                if reply.cancel.is_set():
                    status = "stopped"
                    break
                continue
            if kind == "chunk":
                owner, chunk = value
                if owner is not reply:
                    continue
                if chunk.content:
                    parts.append(chunk.content)
                    await self._send({"type": "delta", "content": chunk.content})
                if chunk.tool_calls:
                    calls.extend(chunk.tool_calls)
                    await self._send(
                        {
                            "type": "tool_calls",
                            "calls": [c.model_dump() for c in chunk.tool_calls],
                        }
                    )
                continue
            if kind == "end" and value is reply:
                break
            if kind == "failed" and value[0] is reply:
                error = value[1]
                if error.code == "stopped":
                    status = "stopped"
                else:
                    status, error_code, detail = "error", error.code, error.detail
                break
        seq = await asyncio.to_thread(
            self._store.add_assistant,
            conversation_id,
            content="".join(parts),
            model=model,
            status=status,
            error_code=error_code,
            tool_calls=calls,
            sources=sources if status != "error" else (),
        )
        if open_socket:
            await self._send(
                {
                    "type": "done",
                    "status": status,
                    "seq": seq,
                    "error_code": error_code,
                    "detail": detail,
                }
            )
        return open_socket


@router.websocket("/ws")
async def chat_socket(websocket: WebSocket) -> None:
    app = websocket.app
    origin = websocket.headers.get("origin", "").lower().rstrip("/")
    if origin not in app.state.post_origins:
        await websocket.close(code=1008)  # before accept: the handshake is refused (403)
        return
    token = websocket.cookies.get(COOKIE) or ""
    auth: PasskeyAuth = app.state.auth
    if await asyncio.to_thread(auth.authenticate, token) is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    connection = ChatConnection(
        websocket,
        local_ai=app.state.local_ai,
        cloud=app.state.cloud_chat,
        store=app.state.chat,
        stops=app.state.stops,
        auth=auth,
        token=token,
        retriever=getattr(app.state, "retriever", None),
        activity=getattr(app.state, "search_activity", None),
        apps=getattr(app.state, "apps", None),
    )
    await connection.run()


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ChatStoreError)
    async def chat_error(_: Request, error: ChatStoreError) -> JSONResponse:
        status = 404 if error.code == "not_found" else 400
        return JSONResponse({"error": error.code}, status_code=status)
