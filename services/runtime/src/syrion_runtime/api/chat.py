"""Dashboard chat (ADR-0020): a streaming WebSocket and the history routes.

The WebSocket at /api/chat/ws needs a dashboard session and an Origin header naming the runtime's
own origin (or a configured dashboard origin). Browsers send cookies with cross-site WebSocket
handshakes and there is no CORS preflight, so a missing Origin is refused here even though the
LocalOnly middleware allows it for plain requests.

Each reply goes through the LLM router: the emergency stop, the resource guard and the circuit
breaker all apply, and the chosen model is never swapped for another (ADR-0009). The router runs in
a worker thread. The Stop button, an emergency stop and closing the chat all end the reply at once
and keep what had arrived, marked "stopped"; the worker then closes the connection to Ollama as soon
as its read returns, which may be after Ollama has finished loading the model.

Protocol, one JSON object per text frame:
  client  {"type": "send", "content": str, "model": str | null, "conversation_id": str | null}
          {"type": "stop"}
  server  {"type": "refused", "code", "detail"}            nothing was stored or sent to a model
          {"type": "started", "conversation_id", "model", "seq", "context_messages"}
          {"type": "delta", "content"}
          {"type": "tool_calls", "calls": [{"name", "arguments"}]}   shown only, never run
          {"type": "done", "status", "seq", "error_code", "detail"}
          {"type": "error", "code"}                         a malformed or untimely client frame
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import Iterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from syrion_runtime.api.auth import COOKIE, ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.auth import PasskeyAuth
from syrion_runtime.chat.context import REPLY_TOKENS, build_context
from syrion_runtime.chat.store import ChatStore, ChatStoreError, ConversationSummary, Message
from syrion_runtime.gateway import EmergencyStops
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.factory import LocalAI
from syrion_runtime.llm.types import MAX_MESSAGE_CHARS, ChatRequest, Chunk, ToolCall

STOP_POLL_S = 0.5
MAX_FRAME_CHARS = MAX_MESSAGE_CHARS + 4096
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


class MessageResponse(BaseModel):
    seq: int
    role: Literal["user", "assistant"]
    content: str
    tool_calls: list[ToolCallResponse]
    model: str | None
    status: Literal["complete", "stopped", "error"]
    error_code: str | None
    created_at: int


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


class SendFrame(BaseModel):
    type: Literal["send"]
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    model: str | None = Field(default=None, max_length=128)
    conversation_id: ConversationId | None = None


class StopFrame(BaseModel):
    type: Literal["stop"]


Event = tuple[str, Any]


class _Reply:
    """One reply being streamed: the worker thread and how it reports back."""

    def __init__(self) -> None:
        self.cancel = threading.Event()
        self.thread: asyncio.Future[None] | None = None


class ChatConnection:
    def __init__(
        self,
        websocket: WebSocket,
        *,
        local_ai: LocalAI,
        store: ChatStore,
        stops: EmergencyStops,
        auth: PasskeyAuth,
        token: str,
    ) -> None:
        self._ws = websocket
        self._ai = local_ai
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
        if kind != "send":
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        if replying is not None:
            await self._send({"type": "error", "code": "busy"})
            return True
        try:
            frame = SendFrame.model_validate(data)
        except ValidationError:
            await self._send({"type": "error", "code": "invalid_frame"})
            return True
        # The socket can outlive the session: check it again for every message.
        if await asyncio.to_thread(self._auth.authenticate, self._token) is None:
            await self._send({"type": "error", "code": "unauthenticated"})
            await self._ws.close(code=1008)
            return False
        return await self._reply(frame)

    async def _reply(self, frame: SendFrame) -> bool:
        if self._previous is not None and self._previous.thread is not None:
            await asyncio.wait({self._previous.thread})  # one reply from this chat at a time
        try:
            prepared = await asyncio.to_thread(self._prepare, frame)
        except LLMError as error:
            await self._send({"type": "refused", "code": error.code, "detail": error.detail})
            return True
        except ChatStoreError as error:
            await self._send({"type": "refused", "code": error.code, "detail": ""})
            return True
        stream, existing_id, model, context_messages = prepared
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
            }
        )
        reply = _Reply()
        self._previous = reply
        reply.thread = asyncio.get_running_loop().run_in_executor(
            None, self._pump, stream, reply, asyncio.get_running_loop()
        )
        return await self._follow(reply, conversation_id, model)

    def _prepare(self, frame: SendFrame) -> tuple[Iterator[Chunk], str | None, str, int]:
        """Check everything and open the stream before anything is stored. Runs in a thread."""
        spec = self._ai.router.registry.get(frame.model)
        history: list[Message] = []
        if frame.conversation_id is not None:
            _, history = self._store.get(frame.conversation_id)
        messages, context_messages = build_context(history, frame.content, spec)
        request = ChatRequest(messages=messages, model=spec.name, max_tokens=REPLY_TOKENS)
        # Raises at once for an unknown model, a long context, an emergency stop or a model that
        # does not fit now; the guard's message names the models that do.
        stream = self._ai.router.stream(request)
        return stream, frame.conversation_id, spec.name, context_messages

    def _save_user(self, conversation_id: str | None, frame: SendFrame) -> tuple[str, int]:
        if conversation_id is None:
            conversation_id = self._store.start(frame.content)
        return conversation_id, self._store.add_user(conversation_id, frame.content)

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

    async def _follow(self, reply: _Reply, conversation_id: str, model: str) -> bool:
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
        store=app.state.chat,
        stops=app.state.stops,
        auth=auth,
        token=token,
    )
    await connection.run()


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ChatStoreError)
    async def chat_error(_: Request, error: ChatStoreError) -> JSONResponse:
        status = 404 if error.code == "not_found" else 400
        return JSONResponse({"error": error.code}, status_code=status)
