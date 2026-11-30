"""Gemini through Google's official SDK (ADR-0021), free tier only.

Google may use free-tier requests to improve its products and have people read them, so PRIVATE
content is never sent here (the approval card, Phase 4b, enforces it). The SDK's retries and its
automatic function calling are off: a retry would send the data again, and a tool call is only a
model's suggestion that Syrion never runs on its own.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
from google import genai
from google.genai import errors, types

from syrion_runtime.llm.cloud import CloudProvider, rate_limited
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import ModelSpec
from syrion_runtime.llm.types import ChatMessage, ChatRequest, Chunk, ToolCall, Usage

GEMINI_MODELS = frozenset({"gemini-3.5-flash-lite", "gemini-3.8-flash"})

ClientFactory = Callable[[str, float], Any]


def _client(api_key: str, timeout_s: float) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=round(timeout_s * 1000),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def _content(message: ChatMessage) -> types.Content:
    if message.role == "tool":
        part = types.Part.from_function_response(
            name=message.tool_name or "tool", response={"result": message.content}
        )
        return types.Content(role="user", parts=[part])
    parts: list[types.Part] = []
    if message.content:
        parts.append(types.Part(text=message.content))
    for call in message.tool_calls:
        parts.append(
            types.Part(function_call=types.FunctionCall(name=call.name, args=call.arguments))
        )
    role = "model" if message.role == "assistant" else "user"
    return types.Content(role=role, parts=parts or [types.Part(text="")])


def request_body(spec: ModelSpec, request: ChatRequest) -> dict[str, Any]:
    system = "\n\n".join(m.content for m in request.messages if m.role == "system")
    config = types.GenerateContentConfig(
        system_instruction=system or None,
        temperature=request.temperature,
        max_output_tokens=request.max_tokens,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=types.ThinkingConfig(include_thoughts=False),
    )
    if request.response_schema is not None:
        config.response_mime_type = "application/json"
        config.response_json_schema = request.response_schema
    if request.tools:
        config.tools = [
            types.Tool(
                function_declarations=[
                    types.FunctionDeclaration(
                        name=t.name,
                        description=t.description,
                        parameters_json_schema=t.parameters,
                    )
                    for t in request.tools
                ]
            )
        ]
    return {
        "model": spec.name,
        "contents": [_content(m) for m in request.messages if m.role != "system"],
        "config": config,
    }


def _error(error: Exception) -> LLMError:
    if isinstance(error, httpx.TimeoutException):
        return LLMError("timeout", "Gemini did not answer in time")
    if isinstance(error, httpx.TransportError):
        return LLMError("unavailable", "Gemini could not be reached")
    if isinstance(error, errors.APIError):
        # Never str(error): it carries Google's message, which can quote the request.
        if error.code == 429:
            return rate_limited(
                "Gemini", None, resets="the daily limit resets at midnight Pacific time"
            )
        if error.code in (401, 403) or error.status == "PERMISSION_DENIED":
            return LLMError(
                "auth_failed",
                "Gemini refused the API key; set a new one with `syrion keys set gemini`",
                retryable=False,
            )
        status = error.status if isinstance(error.status, str) and error.status.isupper() else ""
        suffix = f" ({status})" if status else ""
        return LLMError(
            "provider_error",
            f"Gemini answered {error.code}{suffix}",
            retryable=isinstance(error, errors.ServerError),
        )
    return LLMError("bad_response", "Gemini's answer could not be understood")


_FAULTS = (httpx.HTTPError, errors.APIError)


class GeminiProvider(CloudProvider):
    name = "gemini"
    label = "Gemini"
    models = GEMINI_MODELS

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
        calls: list[ToolCall] = []
        finish: str | None = None
        usage = Usage()
        try:
            stream = client.models.generate_content_stream(**request_body(spec, request))
            try:
                for response in stream:
                    meta = response.usage_metadata
                    if meta is not None:
                        usage = Usage(
                            prompt_tokens=meta.prompt_token_count or 0,
                            completion_tokens=(meta.candidates_token_count or 0)
                            + (meta.thoughts_token_count or 0),
                        )
                    if not response.candidates:
                        continue
                    candidate = response.candidates[0]
                    text = ""
                    for part in (candidate.content.parts if candidate.content else None) or ():
                        if part.thought:
                            continue
                        if part.function_call is not None:
                            calls.append(_tool_call(part.function_call))
                        elif part.text:
                            text += part.text
                    if text:
                        yield Chunk(content=text)
                    if candidate.finish_reason is not None:
                        finish = str(candidate.finish_reason.value).lower()
            finally:
                close = getattr(stream, "close", None)
                if close is not None:
                    close()
        except _FAULTS as error:
            raise _error(error) from None
        yield Chunk(tool_calls=tuple(calls), done=True, done_reason=finish, usage=usage)


def _tool_call(call: types.FunctionCall) -> ToolCall:
    if not call.name:
        raise LLMError("bad_response", "Gemini sent a tool call without a name")
    try:
        arguments = json.loads(json.dumps(call.args or {}))
        return ToolCall(name=call.name, arguments=arguments)
    except (TypeError, ValueError):
        raise LLMError("bad_response", "Gemini sent a tool call Syrion can't accept") from None
