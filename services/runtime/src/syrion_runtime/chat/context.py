"""Which earlier messages go to the model with a new one."""

from __future__ import annotations

from collections.abc import Sequence

from syrion_runtime.chat.store import Message
from syrion_runtime.llm.registry import CHARS_PER_TOKEN, TOKENS_PER_MESSAGE, ModelSpec
from syrion_runtime.llm.types import MAX_MESSAGES, ChatMessage

REPLY_TOKENS = 1024


def _tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + TOKENS_PER_MESSAGE


def build_context(
    history: Sequence[Message], new_message: str, spec: ModelSpec
) -> tuple[tuple[ChatMessage, ...], int]:
    """The messages to send, newest last, and how many earlier ones fit.

    The newest messages are kept until the model's context (less room for the reply) is full. A
    failed reply is left out, a stopped one is kept as far as it got. The new message is always
    sent; if it alone is too long, the registry refuses the request with ``context_too_long``.
    """
    budget = spec.num_ctx - REPLY_TOKENS - _tokens(new_message)
    usable = [
        m
        for m in history
        if m.status != "error" and m.content.strip() and m.role in ("user", "assistant")
    ]
    kept: list[ChatMessage] = []
    for message in reversed(usable):
        cost = _tokens(message.content)
        if cost > budget or len(kept) >= MAX_MESSAGES - 1:
            break
        budget -= cost
        kept.append(ChatMessage(role=message.role, content=message.content))
    kept.reverse()
    while kept and kept[0].role != "user":  # start on the owner's turn
        kept.pop(0)
    return (*kept, ChatMessage(role="user", content=new_message)), len(kept)
