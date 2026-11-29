# ADR-0020: Dashboard chat over a local WebSocket, with history kept until the owner deletes it

**Status:** Accepted · **Date:** 2026-11-29

## Context
Phase 3 ends with a command interface: streaming chat, history and a model indicator (ROADMAP). By
now the router (ADR-0018) and the resource guard (ADR-0019) exist. The chat has to:
- go through them, so the emergency stop, the guard and the circuit breaker all apply;
- never switch the model the owner chose (ADR-0009);
- stop a reply right away, from the dashboard, the hotkey, the tray, `syrion stop`, or by closing
  the chat. That includes a reply whose model is still loading.

Chatting with a local model needs no approval (SECURITY §2). Models can still answer with tool
calls, but no agent exists yet to run them.

## Decision
- **A WebSocket at `/api/chat/ws`, served on loopback by the runtime.**
  - The handshake needs a dashboard session cookie.
  - It also needs an `Origin` header naming the runtime or a configured dashboard origin. Browsers
    send cookies on cross-site WebSocket handshakes, and there is no CORS preflight, so a missing
    Origin is refused. A plain HTTP request without an Origin is still allowed.
  - A refused handshake is closed with 1008 before it is accepted.
  - The session is checked again for every message, so a socket can't outlive a logout or a
    revoked passkey.
- **The protocol is one JSON object per frame.**
  - The client sends `send` (text, optional model, optional conversation id) or `stop`.
  - The server answers with:
    - `refused`: nothing was stored or sent to a model;
    - `started`: names the model and how many earlier messages went with it;
    - `delta`;
    - `tool_calls`;
    - `done`: `complete`, `stopped` or `error`, with the error code;
    - `error`: a malformed frame, or a second message while a reply is running.
- **The checks run before anything is stored.**
  - The router checks the request before it starts: the model is registered, the context fits,
    no emergency stop is on, and the guard finds room.
  - If any check fails, the dashboard shows the reason and gives the text back.
  - The guard's message names the models that fit now. The owner picks one; Syrion never does.
- **The context is the newest history that fits.**
  - It is filled with earlier messages, newest first, until the model's context (less 1024 tokens
    for the reply) is full. The registry's token estimate is used.
  - A failed reply is left out. A stopped reply is kept as far as it got.
  - The context always starts on the owner's turn.
- **Stopping a reply.**
  - The router runs in a worker thread, and the event loop stays free.
  - Each of these ends the reply at once:
    - the Stop reply button;
    - an emergency stop from any source, which the socket checks every 0.5 s;
    - closing the chat.
  - What had arrived is saved with status `stopped`.
  - A cancel flag tells the worker to close the router's generator. That closes the connection to
    Ollama, which stops generating.
  - **Windows finding:** a blocked read on the Ollama connection isn't interrupted by closing the
    socket from another thread (on Linux it is). So while a model is still loading, the connection
    is closed when Ollama sends its first line. The reply is already over for the owner, and the
    chat waits for that worker before starting the next reply.
- **Tool calls are displayed only.**
  - The chat offers the model no tools.
  - A tool call the model produces anyway is shown and saved, and nothing runs it.
  - Running tools waits for agents and the gateway (Phase 7).
- **History is stored in SQLite (migration 0008).**
  - `conversations` and `chat_messages` hold the text, the model of each reply, its status and its
    error code.
  - History is kept until the owner deletes it. There is no expiry.
  - The owner can delete one conversation or all of them (`POST …/delete` and `POST
    …/delete-all` with `{"confirm": true}`, session and same origin). The dashboard asks before
    deleting everything.
  - A deletion is audited in the same transaction: `chat.conversation_deleted` (conversation id,
    message count) or `chat.history_deleted` (counts). The text is never logged.
  - Deletes run with `secure_delete`, then a write-ahead log checkpoint. Deleted text is overwritten
    rather than left in free pages or the log. A test searches the database files for it.
- **Model indicator.**
  - The dashboard lists the registered models from `/api/system/status`, marked when one doesn't
    fit now or isn't installed.
  - "Replying with <model>" shows while a reply streams, and every reply keeps its model's name.

## Consequences
- Chat history is personal data on the PC's disk, protected like the rest of the database: the
  runtime account and the ACLs (ADR-0017). It is not encrypted at rest, beyond what BitLocker gives.
- One reply per chat at a time. Two dashboard tabs can still each run one, and the guard and
  Ollama handle the load.
- While a model loads, the Windows worker thread can stay blocked until Ollama sends its first
  line or the request times out. The owner already sees the reply stopped. The thread only holds a
  connection Ollama is about to answer.
- The remote dashboard (Phase 5) will carry the same frames through the relay as encrypted
  envelopes. The protocol has no browser-only parts.
