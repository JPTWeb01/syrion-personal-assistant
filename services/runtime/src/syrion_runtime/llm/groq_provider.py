"""Groq through its official SDK (ADR-0021), free plan only.

The SDK's own retries are off: the router decides, and it never retries a cloud request. A client
is made per request with the key from Credential Manager, and closed when the reply ends or the
caller stops reading.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import groq

from syrion_runtime.llm.cloud import CloudProvider, rate_limited, retry_after, safe_code
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import ModelSpec
from syrion_runtime.llm.types import ChatMessage, ChatRequest, Chunk, ToolCall, Usage

GROQ_MODELS = frozenset({"openai/gpt-oss-120b", "openai/gpt-oss-20b"})

ClientFactory = Callable[[str, float], Any]


def _client(api_key: str, timeout_s: float) -> groq.Groq:
    return groq.Groq(api_key=api_key, max_retries=0, timeout=timeout_s)


def _message(message: ChatMessage) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for i, c in enumerate(message.tool_calls)
        ]
    if message.role == "tool":
        out["tool_call_id"] = message.tool_name or "call_0"
    return out


def request_body(spec: ModelSpec, request: ChatRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": spec.name,
        "messages": [_message(m) for m in request.messages],
        "stream": True,
        "max_completion_tokens": request.max_tokens,
    }
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if spec.thinking == "always":  # its reasoning comes separately, never inside the reply
        body["include_reasoning"] = True
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in request.tools
        ]
    return body


def _error(error: groq.GroqError) -> LLMError:
    if isinstance(error, groq.APITimeoutError):
        return LLMError("timeout", "Groq did not answer in time")
    if isinstance(error, groq.APIConnectionError):
        return LLMError("unavailable", "Groq could not be reached")
    if isinstance(error, groq.RateLimitError):
        seconds = retry_after(error.response.headers.get("retry-after"))
        return rate_limited("Groq", seconds, resets="the daily limit resets within a day")
    if isinstance(error, groq.AuthenticationError | groq.PermissionDeniedError):
        return LLMError(
            "auth_failed",
            "Groq refused the API key; set a new one with `syrion keys set groq`",
            retryable=False,
        )
    if isinstance(error, groq.APIStatusError):
        code = ""
        if isinstance(error.body, dict):
            inner = error.body.get("error", error.body)
            code = safe_code(inner.get("code") if isinstance(inner, dict) else None)
        suffix = f" ({code})" if code else ""
        return LLMError(
            "provider_error",
            f"Groq answered {error.status_code}{suffix}",
            retryable=error.status_code >= 500,
        )
    return LLMError("bad_response", "Groq's answer could not be understood")


class GroqProvider(CloudProvider):
    name = "groq"
    label = "Groq"
    models = GROQ_MODELS

    def __init__(self, keys: Any, *, client: ClientFactory = _client, **kwargs: Any) -> None:
        super().__init__(keys, **kwargs)
        self._make_client = client

    def stream(self, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]:
        key = self.require_key()
        client = self._make_client(key.reveal(), self._timeout)
        try:
            yield from self._stream(client, spec, request)
        finally:
            client.close()

    def _stream(self, client: Any, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]:
        try:
            stream = client.chat.completions.create(**request_body(spec, request))
        except groq.GroqError as error:
            raise _error(error) from None
        calls: dict[int, dict[str, str]] = {}
        finish: str | None = None
        usage: Usage | None = None
        try:
            for chunk in stream:
                totals = chunk.usage or (chunk.x_groq.usage if chunk.x_groq else None)
                if totals is not None:
                    usage = Usage(
                        prompt_tokens=totals.prompt_tokens or 0,
                        completion_tokens=totals.completion_tokens or 0,
                        total_ms=round((totals.total_time or 0) * 1000),
                    )
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                for part in delta.tool_calls or ():
                    call = calls.setdefault(part.index, {"name": "", "arguments": ""})
                    if part.function is not None:
                        call["name"] += part.function.name or ""
                        call["arguments"] += part.function.arguments or ""
                if delta.content or delta.reasoning:
                    yield Chunk(content=delta.content or "", thinking=delta.reasoning or "")
                if choice.finish_reason:
                    finish = choice.finish_reason
        except groq.GroqError as error:
            raise _error(error) from None
        finally:
            stream.close()
        yield Chunk(
            tool_calls=tuple(_tool_call(c) for _, c in sorted(calls.items())),
            done=True,
            done_reason=finish,
            usage=usage or Usage(),
        )


def _tool_call(call: dict[str, str]) -> ToolCall:
    try:
        arguments = json.loads(call["arguments"] or "{}")
    except json.JSONDecodeError:
        raise LLMError("bad_response", "Groq sent a tool call that is not valid JSON") from None
    if not isinstance(arguments, dict) or not call["name"]:
        raise LLMError("bad_response", "Groq sent a tool call without a name or arguments")
    try:
        return ToolCall(name=call["name"], arguments=arguments)
    except ValueError:
        raise LLMError("bad_response", "Groq sent a tool call Syrion can't accept") from None
