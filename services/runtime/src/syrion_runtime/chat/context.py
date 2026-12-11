"""Which earlier messages go to the model with a new one."""

from __future__ import annotations

from collections.abc import Sequence

from syrion_runtime.chat.attachments import Attachment, model_text
from syrion_runtime.chat.store import Message
from syrion_runtime.llm.registry import CHARS_PER_TOKEN, TOKENS_PER_MESSAGE, ModelSpec
from syrion_runtime.llm.types import MAX_MESSAGES, ChatMessage

REPLY_TOKENS = 1024
SEARCH_SHARE = 0.35  # of the room left after the reply, for Chat search's passages


def _tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + TOKENS_PER_MESSAGE


def build_context(
    history: Sequence[Message],
    new_message: str,
    spec: ModelSpec,
    attachment: Attachment | None = None,
    found: str = "",
    system: str = "",
) -> tuple[tuple[ChatMessage, ...], int]:
    """The messages to send, newest last, and how many earlier ones fit.

    The newest messages are kept until the model's context (less room for the reply) is full. A
    failed reply is left out, a stopped one is kept as far as it got. The new message is always
    sent; if it alone is too long, the registry refuses the request with ``context_too_long``.

    An owner's message goes with its attachment, fenced as data (ADR-0032), new or earlier.
    ``found`` is what Chat search found for the new message, already fenced (ADR-0033); it goes
    first, with the new message only. An earlier answer goes without the passages it was given.

    ``system``, when given, goes before them all as the system message (ADR-0053: the local model
    is told it is Syrion). The count returned is of earlier messages only.
    """
    head = (ChatMessage(role="system", content=system),) if system else ()
    new_text = found + model_text(new_message, attachment)
    budget = spec.num_ctx - REPLY_TOKENS - _tokens(new_text) - sum(_tokens(m.content) for m in head)
    usable = [
        m
        for m in history
        if m.status != "error" and m.content.strip() and m.role in ("user", "assistant")
    ]
    kept: list[ChatMessage] = []
    for message in reversed(usable):
        text = model_text(message.content, message.attachment)
        cost = _tokens(text)
        if cost > budget or len(kept) >= MAX_MESSAGES - 1 - len(head):
            break
        budget -= cost
        kept.append(ChatMessage(role=message.role, content=text))
    kept.reverse()
    while kept and kept[0].role != "user":  # start on the owner's turn
        kept.pop(0)
    return (*head, *kept, ChatMessage(role="user", content=new_text)), len(kept)


def search_budget_chars(spec: ModelSpec) -> int:
    """How much passage text Chat search may add for this model."""
    return int((spec.num_ctx - REPLY_TOKENS) * SEARCH_SHARE) * CHARS_PER_TOKEN
