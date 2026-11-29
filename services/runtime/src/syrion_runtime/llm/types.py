"""What the router accepts and returns, the same for every provider (ARCHITECTURE §7).

Model output is untrusted data (SECURITY §2): a tool call here is only a model's suggestion. Turning
it into an operation is the gateway's job, after an approval.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["system", "user", "assistant", "tool"]

MAX_MESSAGES = 500
MAX_MESSAGE_CHARS = 200_000
MAX_TOOLS = 64


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolCall(_Frozen):
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ChatMessage(_Frozen):
    role: Role
    content: str = Field(default="", max_length=MAX_MESSAGE_CHARS)
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = Field(default=None, max_length=128)  # for role "tool"


class ToolDefinition(_Frozen):
    """A tool the model may suggest calling, described by a JSON schema for its arguments."""

    name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
    description: str = Field(max_length=2000)
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})


class ChatRequest(_Frozen):
    messages: tuple[ChatMessage, ...] = Field(min_length=1, max_length=MAX_MESSAGES)
    model: str | None = None  # None: the registry's default
    tools: tuple[ToolDefinition, ...] = Field(default=(), max_length=MAX_TOOLS)
    response_schema: dict[str, Any] | None = None  # structured output: a JSON schema
    think: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int = Field(default=1024, ge=1, le=32_768)


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    load_ms: int = 0
    total_ms: int = 0


@dataclass(frozen=True, slots=True)
class Chunk:
    """One piece of a streamed reply. The last chunk has done=True and carries the usage."""

    content: str = ""
    thinking: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    done: bool = False
    done_reason: str | None = None
    usage: Usage | None = None


@dataclass(frozen=True, slots=True)
class ChatResult:
    model: str
    provider: str
    content: str
    thinking: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    done_reason: str | None = None
    usage: Usage = field(default_factory=Usage)
