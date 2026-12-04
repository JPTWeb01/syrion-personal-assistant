"""The chat as an agent that asks before using the cloud (ADR-0022).

When the owner sends a message to a cloud model, the chat proposes one ``cloud.chat`` operation to
the Permission Gateway with every message that would leave the PC, and waits. The owner reads the
card and approves it with a passkey, or discards it. Only then does the chat run the operation
through the gateway, which consumes the approval once and sends the request once.

A message with an attachment, or one sent with earlier messages that had one, is always PRIVATE
whatever the owner ticked (ADR-0032), so a provider whose free tier trains on requests refuses it.

Each attempt that reached the gateway's execution is written to the audit log as
``cloud.transmitted``: the provider, the model, the classification, token counts and how it ended,
never the text.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes
from syrion_runtime.chat.attachments import Attachment
from syrion_runtime.chat.context import REPLY_TOKENS, build_context
from syrion_runtime.chat.store import Message
from syrion_runtime.gateway import (
    ApprovalError,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.gateway.operation import MAX_OPERATION_BYTES, Provenance
from syrion_runtime.llm.registry import ModelSpec
from syrion_runtime.llm.types import ChatMessage, ChatRequest, Chunk
from syrion_runtime.tools.cloud import (
    TOOL,
    Classification,
    CloudRefused,
    HistoryMode,
    check_content,
    estimate,
)
from syrion_runtime.tools.cloud_usage import CloudUsageLedger, money

AGENT = "chat"
# Earlier messages sent to a cloud model are capped, so one operation stays well inside the
# gateway's 64 KiB limit with room for the card's text.
CLOUD_CONTEXT_TOKENS = 8000
MESSAGES_BUDGET_BYTES = MAX_OPERATION_BYTES - 12 * 1024


@dataclass(frozen=True, slots=True)
class CloudProposal:
    pending: PendingApproval
    context_messages: int  # earlier messages included


def _messages_bytes(messages: Sequence[ChatMessage]) -> int:
    return len(canonical_bytes([{"role": m.role, "content": m.content} for m in messages]))


class CloudChat:
    def __init__(
        self,
        gateway: PermissionGateway,
        engine: Engine,
        usage: CloudUsageLedger,
        clock: Callable[[], float] = time.time,
        enabled: Callable[[str], bool] | None = None,
        *,
        agent: str = AGENT,
    ) -> None:
        self._gateway = gateway
        self._agent = agent  # the agent that proposes and runs the card: chat, or research
        self._engine = engine
        self._usage = usage
        self._clock = clock
        self._enabled = enabled  # the provider's source switch (ADR-0029)

    def propose(
        self,
        *,
        spec: ModelSpec,
        history: Sequence[Message],
        new_message: str,
        classification: Classification,
        history_mode: HistoryMode,
        conversation_id: str | None,
        attachment: Attachment | None = None,
        found: str = "",
    ) -> CloudProposal:
        """Make the approval card. Raises CloudRefused, or ProposalError from the gateway."""
        if not spec.cloud:
            raise CloudRefused("invalid_params", f"{spec.name} is not a cloud model")
        if self._enabled is not None and not self._enabled(spec.provider):
            raise CloudRefused(
                "source_off", f"{spec.provider} is switched off in Settings → Sources"
            )
        capped = dataclasses.replace(spec, num_ctx=min(spec.num_ctx, CLOUD_CONTEXT_TOKENS))
        earlier = history if history_mode == "full" else ()
        attached = attachment is not None or any(m.attachment is not None for m in earlier)
        # What Chat search found, now or for an earlier answer, came from the owner's data too.
        searched = bool(found) or any(m.sources for m in earlier)
        if attached or searched:
            classification = "PRIVATE"  # the owner's data is never theirs to call public here
        messages, context_messages = build_context(earlier, new_message, capped, attachment, found)
        while context_messages and _messages_bytes(messages) > MESSAGES_BUDGET_BYTES:
            messages = messages[1:]
            context_messages -= 1
            while context_messages and messages[0].role != "user":
                messages = messages[1:]
                context_messages -= 1
        if _messages_bytes(messages) > MESSAGES_BUDGET_BYTES:
            raise CloudRefused(
                "context_too_long", "this message is too long to show on one approval card"
            )
        check_content(spec, [m.content for m in messages], classification)
        request = ChatRequest(messages=messages, model=spec.name, max_tokens=REPLY_TOKENS)
        cost = estimate(spec, request)
        self._usage.check(spec, cost)  # a card that would be refused at send is never shown
        params: dict[str, Any] = {
            "provider": spec.provider,
            "model": spec.name,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": REPLY_TOKENS,
            "classification": classification,
            "history": history_mode,
            "estimate": cost,
        }
        earlier_text = (
            f"your new message and {context_messages} earlier "
            f"{'message' if context_messages == 1 else 'messages'} from this conversation"
            if context_messages
            else "your new message only"
        )
        risks = (
            f"The text leaves this PC and can't be taken back. {spec.provider} keeps it under its "
            "own terms."
        )
        if spec.free_tier_trains:
            risks += " On the free tier it may be read and used to improve the provider's products."
        if found:
            risks += (
                " It includes passages Chat search found in your own data (shown in the first "
                "message), so it is PRIVATE."
            )
        elif searched:
            risks += " It includes answers given from your own data, so it is PRIVATE."
        if attached:
            risks += " It includes attached data (from Job Finder or your vault), so it is PRIVATE."
        if not (attached or searched) and classification == "PRIVATE":
            risks += " You have not marked it as containing nothing private."
        proposal = OperationProposal(
            agent_id=self._agent,
            tool=TOOL,
            target=f"{spec.provider}/{spec.name}",
            params=params,
            scope=f"One chat request to {spec.name}, sent once, never retried.",
            data_read=f"The chat history on this PC: {earlier_text}."
            + (" And passages Chat search found in your own data." if found else ""),
            data_written_or_sent=(
                f"{len(messages)} {'message' if len(messages) == 1 else 'messages'} "
                f"(about {cost['prompt_tokens']} tokens), shown in full under Parameters, "
                f"classified {classification}."
            ),
            destination=f"{spec.role}: the {spec.provider} API.",
            expected_result=(
                f"A reply of up to {REPLY_TOKENS} tokens in this chat. Free tier: $0. "
                f"On the paid tier it would cost at most {money(cost['paid_cost_micro_usd'])}."
            ),
            risks=risks,
            provenance=Provenance(conversation_id=conversation_id),
        )
        return CloudProposal(self._gateway.propose(proposal), context_messages)

    def send(self, pending: PendingApproval) -> Generator[Chunk, None, dict[str, Any]]:
        """Run the approved operation; yields the reply's chunks and records the transmission.

        Raises ApprovalError when the approval can't be consumed (nothing was sent then, and
        nothing is recorded here: the gateway has audited the refusal), or the error that ended
        the request after consumption, usually the router's LLMError.
        """
        run = self._gateway.execute_stream(pending.approval_id, pending.operation_hash, self._agent)
        consumed = False
        outcome, code = "stopped", None
        usage: dict[str, Any] = {}
        try:
            try:
                first = next(run)
            except StopIteration as stop:  # the reply ended before its first chunk
                consumed = True
                usage, outcome = dict(stop.value or {}), "complete"
                return usage
            consumed = True
            yield first
            result = yield from run
            usage, outcome = result, "complete"
            return result
        except ApprovalError:
            raise
        except GeneratorExit:  # the owner stopped the reply; what was sent stays sent
            raise
        except Exception as error:
            consumed = True
            code = str(getattr(error, "code", "") or "tool_error")[:64]
            outcome = "stopped" if code == "stopped" else "error"
            raise
        finally:
            if consumed:
                self._record(pending, outcome, None if outcome != "error" else code, usage)

    def discard(self, approval_id: str, reason: str, *, actor: str = "owner") -> None:
        """Cancel a card that was never approved, or approved but not used."""
        self._gateway.cancel(approval_id, reason, actor=actor)

    def _record(
        self, pending: PendingApproval, outcome: str, code: str | None, usage: dict[str, Any]
    ) -> None:
        params = pending.operation.params
        data: dict[str, Any] = {
            "provider": params["provider"],
            "model": params["model"],
            "classification": params["classification"],
            "outcome": outcome,
            "prompt_tokens": int(usage.get("prompt_tokens", 0)),
            "completion_tokens": int(usage.get("completion_tokens", 0)),
        }
        if code is not None:
            data["code"] = code
        with self._engine.begin() as connection:
            append_event(
                connection,
                ts=int(self._clock()),
                type="cloud.transmitted",
                actor=f"agent:{self._agent}",
                approval_id=pending.approval_id,
                operation_hash=pending.operation_hash,
                data=data,
            )
