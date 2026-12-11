"""The chat history store: kept until deleted, and a deletion is audited without the text."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError

from syrion_runtime.audit.chain import iter_events, verify_chain
from syrion_runtime.chat import ChatStore, ChatStoreError, title_from
from syrion_runtime.chat.context import REPLY_TOKENS, build_context
from syrion_runtime.llm.registry import DEFAULT_MODELS, INSTRUCT_4B
from syrion_runtime.llm.types import MAX_MESSAGE_CHARS, ToolCall
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.storage.models import StoredMessage

PRIVATE_TEXT = "my bank PIN is 4921"
SPEC = next(m for m in DEFAULT_MODELS if m.name == INSTRUCT_4B)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "syrion.db"


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{db_path.as_posix()}"
    upgrade_to_head(url)
    db = create_db_engine(url)
    yield db
    db.dispose()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(engine: Engine, clock: Clock) -> ChatStore:
    return ChatStore(engine, clock=clock)


def _conversation(store: ChatStore, clock: Clock, first: str = "Hello there") -> str:
    conversation = store.start(first)
    store.add_user(conversation, first)
    clock.now += 1
    store.add_assistant(conversation, content="Hi!", model=INSTRUCT_4B, status="complete")
    return conversation


def test_title_from_the_first_message() -> None:
    assert title_from("  Plan my\n\nweek  ") == "Plan my week"
    assert title_from("   ") == "New chat"
    long = title_from("x" * 500)
    assert len(long) == 120
    assert long.endswith("…")


def test_a_conversation_round_trip(store: ChatStore, clock: Clock) -> None:
    conversation = store.start("What is the weather?")
    assert store.add_user(conversation, "What is the weather?") == 1
    clock.now += 5
    call = ToolCall(name="weather", arguments={"city": "Ottawa"})
    seq = store.add_assistant(
        conversation,
        content="Let me check.",
        model=INSTRUCT_4B,
        status="complete",
        tool_calls=[call],
    )
    assert seq == 2
    summary, messages = store.get(conversation)
    assert summary.title == "What is the weather?"
    assert summary.messages == 2
    assert summary.updated_at == summary.created_at + 5
    assert [(m.seq, m.role, m.content) for m in messages] == [
        (1, "user", "What is the weather?"),
        (2, "assistant", "Let me check."),
    ]
    assert messages[0].model is None
    assert messages[1].model == INSTRUCT_4B
    assert messages[1].tool_calls == (call,)


def test_newest_conversation_first(store: ChatStore, clock: Clock) -> None:
    first = _conversation(store, clock, "first")
    clock.now += 10
    second = _conversation(store, clock, "second")
    assert [c.id for c in store.conversations()] == [second, first]
    clock.now += 10
    store.add_user(first, "back to the first")
    listed = store.conversations()
    assert [c.id for c in listed] == [first, second]
    assert listed[0].messages == 3


def test_stopped_and_failed_replies_are_kept(store: ChatStore, clock: Clock) -> None:
    conversation = _conversation(store, clock)
    store.add_user(conversation, "tell me more")
    store.add_assistant(conversation, content="Well,", model=INSTRUCT_4B, status="stopped")
    store.add_assistant(
        conversation, content="", model=INSTRUCT_4B, status="error", error_code="timeout"
    )
    _, messages = store.get(conversation)
    assert [(m.status, m.error_code) for m in messages[-2:]] == [
        ("stopped", None),
        ("error", "timeout"),
    ]


def test_bad_messages_are_refused(store: ChatStore, clock: Clock) -> None:
    conversation = _conversation(store, clock)
    with pytest.raises(ChatStoreError) as caught:
        store.add_user(conversation, "   ")
    assert caught.value.code == "empty_message"
    with pytest.raises(ChatStoreError) as caught:
        store.add_user(conversation, "x" * (MAX_MESSAGE_CHARS + 1))
    assert caught.value.code == "message_too_long"
    with pytest.raises(ChatStoreError) as caught:
        store.add_user("0" * 32, "hello")
    assert caught.value.code == "not_found"
    with pytest.raises(ChatStoreError) as caught:
        store.get("0" * 32)
    assert caught.value.code == "not_found"


def test_the_schema_refuses_inconsistent_rows(store: ChatStore, clock: Clock) -> None:
    conversation = _conversation(store, clock)
    with pytest.raises(IntegrityError):  # an error needs its code
        store.add_assistant(conversation, content="", model=INSTRUCT_4B, status="error")
    with pytest.raises(IntegrityError):
        store.add_assistant(conversation, content="x", model=INSTRUCT_4B, status="lost")


def test_a_long_reply_is_cut_to_fit(store: ChatStore, clock: Clock) -> None:
    conversation = _conversation(store, clock)
    store.add_assistant(
        conversation, content="y" * (MAX_MESSAGE_CHARS + 50), model=INSTRUCT_4B, status="complete"
    )
    _, messages = store.get(conversation)
    assert len(messages[-1].content) == MAX_MESSAGE_CHARS


def test_delete_one_is_audited_without_the_text(
    store: ChatStore, clock: Clock, engine: Engine
) -> None:
    keep = _conversation(store, clock, "keep me")
    gone = _conversation(store, clock, PRIVATE_TEXT)
    assert store.delete(gone, actor="passkey:abc") == 2
    assert [c.id for c in store.conversations()] == [keep]
    with engine.connect() as connection:
        rows = connection.execute(select(StoredMessage.conversation_id).distinct()).scalars().all()
        assert rows == [keep]  # the messages went with the conversation
        [event] = [e for e in iter_events(connection) if e.type.startswith("chat.")]
        assert verify_chain(connection).ok
    assert event.type == "chat.conversation_deleted"
    assert event.actor == "passkey:abc"
    assert event.data == {"conversation": gone, "messages": 2}
    assert PRIVATE_TEXT not in json.dumps(event.data)
    with pytest.raises(ChatStoreError):
        store.delete(gone, actor="passkey:abc")


def test_delete_all(store: ChatStore, clock: Clock, engine: Engine) -> None:
    _conversation(store, clock, "one")
    _conversation(store, clock, "two")
    assert store.delete_all(actor="passkey:abc") == (2, 4)
    assert store.conversations() == []
    with engine.connect() as connection:
        [event] = [e for e in iter_events(connection) if e.type.startswith("chat.")]
    assert event.type == "chat.history_deleted"
    assert event.data == {"conversations": 2, "messages": 4}
    assert store.delete_all(actor="passkey:abc") == (0, 0)  # still audited, nothing to delete


def test_deleted_text_does_not_stay_in_the_database_files(
    store: ChatStore, clock: Clock, engine: Engine, db_path: Path
) -> None:
    conversation = _conversation(store, clock, PRIVATE_TEXT)
    store.add_user(conversation, PRIVATE_TEXT * 50)
    store.delete(conversation, actor="passkey:abc")
    engine.dispose()
    needle = PRIVATE_TEXT.encode()
    for path in db_path.parent.glob("syrion.db*"):
        assert needle not in path.read_bytes(), path.name


# -- the context sent to the model ----------------------------------------------------------------


def test_context_keeps_the_newest_messages(store: ChatStore, clock: Clock) -> None:
    conversation = _conversation(store, clock)
    store.add_user(conversation, "second question")
    store.add_assistant(conversation, content="cut off", model=INSTRUCT_4B, status="stopped")
    store.add_user(conversation, "third question")
    store.add_assistant(
        conversation, content="", model=INSTRUCT_4B, status="error", error_code="timeout"
    )
    _, history = store.get(conversation)
    messages, used = build_context(history, "fourth", SPEC)
    assert [(m.role, m.content) for m in messages] == [
        ("user", "Hello there"),
        ("assistant", "Hi!"),
        ("user", "second question"),
        ("assistant", "cut off"),
        ("user", "third question"),
        ("user", "fourth"),
    ]
    assert used == 5


def test_context_drops_the_oldest_when_full(store: ChatStore, clock: Clock) -> None:
    conversation = store.start("big")
    room = (SPEC.num_ctx - REPLY_TOKENS) * 3
    store.add_user(conversation, "a" * (room // 2))
    store.add_assistant(
        conversation, content="b" * (room // 2), model=INSTRUCT_4B, status="complete"
    )
    store.add_user(conversation, "short")
    store.add_assistant(conversation, content="reply", model=INSTRUCT_4B, status="complete")
    _, history = store.get(conversation)
    messages, used = build_context(history, "new", SPEC)
    # The big assistant message fits no longer; the context starts on a user turn.
    assert [m.content for m in messages] == ["short", "reply", "new"]
    assert used == 2


def test_a_system_message_goes_first_and_takes_room(store: ChatStore, clock: Clock) -> None:
    conversation = store.start("big")
    room = (SPEC.num_ctx - REPLY_TOKENS) * 3
    store.add_user(conversation, "a" * (room // 3))
    store.add_assistant(
        conversation, content="b" * (room // 3), model=INSTRUCT_4B, status="complete"
    )
    _, history = store.get(conversation)
    without, used = build_context(history, "new", SPEC)
    assert used == 2
    messages, used = build_context(history, "new", SPEC, system="c" * (room // 2))
    # The system message leaves too little room for the earlier pair, so only it and "new" go.
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[0].content == "c" * (room // 2)
    assert used == 0
    assert len(without) == 3
