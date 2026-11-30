"""The Groq and Gemini adapters against fake SDK clients (ADR-0021): what is sent, how replies and
errors come back, and that neither the key nor the provider's error text leaks."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import groq
import httpx
import pytest
from google.genai import errors, types

from syrion_runtime.credentials import ApiKey, MemoryKeyStore
from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    Chunk,
    GeminiProvider,
    GroqProvider,
    LLMError,
    ModelRegistry,
    ToolCall,
    ToolDefinition,
)

GROQ_KEY = "gsk_" + "k" * 40
GEMINI_KEY = "AIza" + "g" * 35
QUOTED = "my bank PIN is 4321"  # stands for content a provider error might quote back
REGISTRY = ModelRegistry()


def _keys() -> MemoryKeyStore:
    return MemoryKeyStore({"groq": ApiKey(GROQ_KEY), "gemini": ApiKey(GEMINI_KEY)})


def _request(**kwargs: Any) -> ChatRequest:
    messages = (
        ChatMessage(role="system", content="Be brief."),
        ChatMessage(role="user", content="hi"),
    )
    return ChatRequest(messages=messages, **kwargs)


class Stream:
    def __init__(self, items: list[Any], error: Exception | None = None) -> None:
        self.items, self.error, self.closed = items, error, False

    def __iter__(self) -> Iterator[Any]:
        yield from self.items
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.closed = True


class FakeGroq:
    def __init__(self, stream: Stream | None = None, error: Exception | None = None) -> None:
        self.stream, self.error = stream, error
        self.bodies: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.timeouts: list[float] = []
        self.closed = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def factory(self, key: str, timeout_s: float) -> FakeGroq:
        self.keys.append(key)
        self.timeouts.append(timeout_s)
        return self

    def _create(self, **body: Any) -> Stream:
        self.bodies.append(body)
        if self.error is not None:
            raise self.error
        assert self.stream is not None
        return self.stream

    def close(self) -> None:
        self.closed += 1


def _groq_chunk(
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls: list[Any] | None = None,
    finish: str | None = None,
    usage: Any = None,
) -> Any:
    delta = SimpleNamespace(content=content, reasoning=reasoning, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish)],
        usage=None,
        x_groq=SimpleNamespace(usage=usage) if usage is not None else None,
    )


def _groq_provider(fake: FakeGroq, keys: MemoryKeyStore | None = None) -> GroqProvider:
    return GroqProvider(keys or _keys(), client=fake.factory, timeout_s=12.0)


def _collect(chunks: Iterator[Chunk]) -> list[Chunk]:
    return list(chunks)


def _drain(chunks: Iterator[Chunk], seen: list[str]) -> None:
    for chunk in chunks:
        seen.append(chunk.content)


GROQ_SPEC = REGISTRY.get("openai/gpt-oss-120b")
GEMINI_SPEC = REGISTRY.get("gemini-3.8-flash")


def _http(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status, headers=headers or {}, request=request)


# --- Groq -----------------------------------------------------------------------------------


def test_groq_streams_reply_reasoning_and_usage() -> None:
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=4, total_time=0.25)
    stream = Stream(
        [
            _groq_chunk(reasoning="thinking"),
            _groq_chunk(content="Hel"),
            _groq_chunk(content="lo", finish="stop", usage=usage),
        ]
    )
    fake = FakeGroq(stream)
    chunks = _collect(_groq_provider(fake).stream(GROQ_SPEC, _request(max_tokens=200)))
    assert [(c.content, c.thinking) for c in chunks[:-1]] == [
        ("", "thinking"),
        ("Hel", ""),
        ("lo", ""),
    ]
    last = chunks[-1]
    assert (last.done, last.done_reason) == (True, "stop")
    assert (last.usage.prompt_tokens, last.usage.completion_tokens, last.usage.total_ms) == (
        11,
        4,
        250,
    )
    [body] = fake.bodies
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["stream"] is True
    assert body["max_completion_tokens"] == 200
    assert body["include_reasoning"] is True
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hi"},
    ]
    assert fake.keys == [GROQ_KEY]
    assert fake.timeouts == [12.0]
    assert stream.closed
    assert fake.closed == 1


def test_groq_assembles_streamed_tool_calls() -> None:
    def part(index: int, name: str | None, args: str) -> Any:
        return SimpleNamespace(index=index, function=SimpleNamespace(name=name, arguments=args))

    stream = Stream(
        [
            _groq_chunk(tool_calls=[part(0, "files.read", '{"pa')]),
            _groq_chunk(tool_calls=[part(0, None, 'th": "a.txt"}')]),
            _groq_chunk(finish="tool_calls"),
        ]
    )
    chunks = _collect(_groq_provider(FakeGroq(stream)).stream(GROQ_SPEC, _request()))
    assert chunks[-1].tool_calls == (ToolCall(name="files.read", arguments={"path": "a.txt"}),)


def test_groq_bad_tool_call_json_is_a_bad_response() -> None:
    part = SimpleNamespace(
        index=0, function=SimpleNamespace(name="files.read", arguments="{not json")
    )
    stream = Stream([_groq_chunk(tool_calls=[part])])
    with pytest.raises(LLMError) as caught:
        _collect(_groq_provider(FakeGroq(stream)).stream(GROQ_SPEC, _request()))
    assert caught.value.code == "bad_response"


def test_groq_sends_tools_in_its_format() -> None:
    fake = FakeGroq(Stream([_groq_chunk(finish="stop")]))
    tool = ToolDefinition(name="files.read", description="Read", parameters={"type": "object"})
    _collect(_groq_provider(fake).stream(GROQ_SPEC, _request(tools=(tool,), temperature=0.2)))
    [body] = fake.bodies
    assert body["temperature"] == 0.2
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "files.read",
                "description": "Read",
                "parameters": {"type": "object"},
            },
        }
    ]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (
            groq.RateLimitError(QUOTED, response=_http(429, {"retry-after": "17"}), body=None),
            "rate_limited",
        ),
        (groq.AuthenticationError(QUOTED, response=_http(401), body=None), "auth_failed"),
        (groq.PermissionDeniedError(QUOTED, response=_http(403), body=None), "auth_failed"),
        (groq.APITimeoutError(request=_http(200).request), "timeout"),
        (groq.APIConnectionError(message=QUOTED, request=_http(200).request), "unavailable"),
        (
            groq.BadRequestError(
                QUOTED,
                response=_http(400),
                body={"error": {"code": "context_length_exceeded", "message": QUOTED}},
            ),
            "provider_error",
        ),
        (
            groq.InternalServerError(QUOTED, response=_http(503), body={"error": {"code": QUOTED}}),
            "provider_error",
        ),
    ],
)
def test_groq_errors_are_mapped_without_their_text(error: Exception, code: str) -> None:
    fake = FakeGroq(error=error)
    with pytest.raises(LLMError) as caught:
        _collect(_groq_provider(fake).stream(GROQ_SPEC, _request()))
    assert caught.value.code == code
    for leak in (QUOTED, GROQ_KEY):
        assert leak not in caught.value.detail
        assert leak not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert fake.closed == 1


def test_groq_rate_limit_says_when_to_try_again() -> None:
    error = groq.RateLimitError("x", response=_http(429, {"retry-after": "17"}), body=None)
    with pytest.raises(LLMError) as caught:
        _collect(_groq_provider(FakeGroq(error=error)).stream(GROQ_SPEC, _request()))
    assert "about 17 s" in caught.value.detail
    assert "local model" in caught.value.detail


def test_groq_safe_error_code_is_kept() -> None:
    body = {"error": {"code": "context_length_exceeded"}}
    error = groq.BadRequestError("x", response=_http(400), body=body)
    with pytest.raises(LLMError) as caught:
        _collect(_groq_provider(FakeGroq(error=error)).stream(GROQ_SPEC, _request()))
    assert caught.value.detail == "Groq answered 400 (context_length_exceeded)"


def test_groq_error_mid_stream_closes_everything() -> None:
    stream = Stream(
        [_groq_chunk(content="Hel")], error=groq.APIConnectionError(request=_http(200).request)
    )
    fake = FakeGroq(stream)
    seen: list[str] = []
    with pytest.raises(LLMError) as caught:
        _drain(_groq_provider(fake).stream(GROQ_SPEC, _request()), seen)
    assert caught.value.code == "unavailable"
    assert seen == ["Hel"]
    assert stream.closed
    assert fake.closed == 1


def test_closing_the_reply_closes_the_groq_stream_and_client() -> None:
    stream = Stream([_groq_chunk(content="a"), _groq_chunk(content="b")])
    fake = FakeGroq(stream)
    chunks = _groq_provider(fake).stream(GROQ_SPEC, _request())
    assert next(chunks).content == "a"
    chunks.close()  # type: ignore[attr-defined]
    assert stream.closed
    assert fake.closed == 1


# --- Keys and health, both providers ---------------------------------------------------------


@pytest.mark.parametrize("cls", [GroqProvider, GeminiProvider])
def test_without_a_key_nothing_is_made_or_sent(
    cls: type[GroqProvider] | type[GeminiProvider],
) -> None:
    made: list[str] = []

    def factory(key: str, timeout_s: float) -> Any:
        made.append(key)
        raise AssertionError("no client without a key")

    provider = cls(MemoryKeyStore(), client=factory)
    spec = GROQ_SPEC if cls is GroqProvider else GEMINI_SPEC
    with pytest.raises(LLMError) as caught:
        _collect(provider.stream(spec, _request()))
    assert caught.value.code == "not_configured"
    assert f"syrion keys set {provider.name}" in caught.value.detail
    assert made == []
    assert not provider.health().ok
    assert provider.installed() == set()


@pytest.mark.parametrize("cls", [GroqProvider, GeminiProvider])
def test_health_and_installed_need_only_a_key(
    cls: type[GroqProvider] | type[GeminiProvider],
) -> None:
    def factory(key: str, timeout_s: float) -> Any:
        raise AssertionError("health must not contact the provider")

    provider = cls(_keys(), client=factory)
    health = provider.health()
    assert health.ok
    assert health.detail == "API key set"
    assert provider.installed() == {m.name for m in REGISTRY.all() if m.provider == provider.name}
    assert GROQ_KEY not in repr(health)
    assert GEMINI_KEY not in repr(health)


# --- Gemini -----------------------------------------------------------------------------------


class FakeGemini:
    def __init__(self, stream: Stream | None = None, error: Exception | None = None) -> None:
        self.stream, self.error = stream, error
        self.calls: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.closed = 0
        self.models = SimpleNamespace(generate_content_stream=self._generate)

    def factory(self, key: str, timeout_s: float) -> FakeGemini:
        self.keys.append(key)
        return self

    def _generate(self, **kwargs: Any) -> Stream:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        assert self.stream is not None
        return self.stream

    def close(self) -> None:
        self.closed += 1


def _gemini_response(
    parts: list[types.Part] | None = None,
    finish: types.FinishReason | None = None,
    usage: Any = None,
) -> types.GenerateContentResponse:
    candidate = types.Candidate(
        content=types.Content(role="model", parts=parts or []), finish_reason=finish
    )
    return types.GenerateContentResponse(candidates=[candidate], usage_metadata=usage)


def _gemini_provider(fake: FakeGemini) -> GeminiProvider:
    return GeminiProvider(_keys(), client=fake.factory)


def test_gemini_streams_text_skips_thoughts_and_counts_them() -> None:
    usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=9, candidates_token_count=3, thoughts_token_count=5
    )
    stream = Stream(
        [
            _gemini_response([types.Part(text="hidden", thought=True)]),
            _gemini_response([types.Part(text="Hel")]),
            _gemini_response([types.Part(text="lo")], types.FinishReason.STOP, usage),
        ]
    )
    fake = FakeGemini(stream)
    chunks = _collect(_gemini_provider(fake).stream(GEMINI_SPEC, _request(max_tokens=300)))
    assert [c.content for c in chunks[:-1]] == ["Hel", "lo"]
    last = chunks[-1]
    assert (last.done, last.done_reason) == (True, "stop")
    assert (last.usage.prompt_tokens, last.usage.completion_tokens) == (9, 8)
    [call] = fake.calls
    assert call["model"] == "gemini-3.8-flash"
    config: types.GenerateContentConfig = call["config"]
    assert config.system_instruction == "Be brief."
    assert config.max_output_tokens == 300
    assert config.automatic_function_calling is not None
    assert config.automatic_function_calling.disable is True
    assert [c.role for c in call["contents"]] == ["user"]
    assert fake.keys == [GEMINI_KEY]
    assert stream.closed
    assert fake.closed == 1


def test_gemini_maps_history_tools_and_schema() -> None:
    fake = FakeGemini(Stream([_gemini_response(finish=types.FinishReason.STOP)]))
    messages = (
        ChatMessage(role="user", content="read a.txt"),
        ChatMessage(
            role="assistant", tool_calls=(ToolCall(name="files.read", arguments={"path": "a.txt"}),)
        ),
        ChatMessage(role="tool", tool_name="files.read", content="hello"),
    )
    tool = ToolDefinition(name="files.read", description="Read", parameters={"type": "object"})
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    request = ChatRequest(
        messages=messages, model="gemini-3.8-flash", tools=(tool,), response_schema=schema
    )
    _collect(_gemini_provider(fake).stream(GEMINI_SPEC, request))
    [call] = fake.calls
    contents: list[types.Content] = call["contents"]
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[1].parts is not None
    assert contents[1].parts[0].function_call is not None
    assert contents[1].parts[0].function_call.args == {"path": "a.txt"}
    assert contents[2].parts is not None
    assert contents[2].parts[0].function_response is not None
    assert contents[2].parts[0].function_response.response == {"result": "hello"}
    config: types.GenerateContentConfig = call["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == schema
    assert config.tools is not None
    declarations = config.tools[0].function_declarations  # type: ignore[union-attr]
    assert declarations is not None
    assert declarations[0].name == "files.read"


def test_gemini_tool_calls_come_back_as_suggestions() -> None:
    part = types.Part(function_call=types.FunctionCall(name="files.read", args={"path": "a.txt"}))
    stream = Stream([_gemini_response([part], types.FinishReason.STOP)])
    chunks = _collect(_gemini_provider(FakeGemini(stream)).stream(GEMINI_SPEC, _request()))
    assert chunks[-1].tool_calls == (ToolCall(name="files.read", arguments={"path": "a.txt"}),)


def _api_error(cls: type[errors.APIError], code: int, status: str) -> errors.APIError:
    return cls(code, {"error": {"code": code, "status": status, "message": QUOTED}})


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (_api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED"), "rate_limited"),
        (_api_error(errors.ClientError, 403, "PERMISSION_DENIED"), "auth_failed"),
        (_api_error(errors.ClientError, 400, "INVALID_ARGUMENT"), "provider_error"),
        (_api_error(errors.ServerError, 503, "UNAVAILABLE"), "provider_error"),
        (httpx.ReadTimeout(QUOTED), "timeout"),
        (httpx.ConnectError(QUOTED), "unavailable"),
    ],
)
def test_gemini_errors_are_mapped_without_their_text(error: Exception, code: str) -> None:
    fake = FakeGemini(error=error)
    with pytest.raises(LLMError) as caught:
        _collect(_gemini_provider(fake).stream(GEMINI_SPEC, _request()))
    assert caught.value.code == code
    for leak in (QUOTED, GEMINI_KEY):
        assert leak not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert fake.closed == 1


def test_gemini_rate_limit_names_the_reset() -> None:
    fake = FakeGemini(error=_api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED"))
    with pytest.raises(LLMError) as caught:
        _collect(_gemini_provider(fake).stream(GEMINI_SPEC, _request()))
    assert "midnight Pacific" in caught.value.detail
    assert "local model" in caught.value.detail


def test_gemini_error_mid_stream_closes_everything() -> None:
    stream = Stream([_gemini_response([types.Part(text="Hel")])], error=httpx.ReadError("x"))
    fake = FakeGemini(stream)
    seen: list[str] = []
    with pytest.raises(LLMError) as caught:
        _drain(_gemini_provider(fake).stream(GEMINI_SPEC, _request()), seen)
    assert caught.value.code == "unavailable"
    assert seen == ["Hel"]
    assert stream.closed
    assert fake.closed == 1


def test_real_clients_have_sdk_retries_off() -> None:
    """The SDKs retry on their own by default; each retry would send the data again."""
    from syrion_runtime.llm import gemini_provider, groq_provider

    client = groq_provider._client(GROQ_KEY, 5.0)
    try:
        assert client.max_retries == 0
    finally:
        client.close()
    gemini = gemini_provider._client(GEMINI_KEY, 5.0)
    try:
        options = gemini._api_client._http_options
        assert options.retry_options is not None
        assert options.retry_options.attempts == 1
        assert options.timeout == 5000
    finally:
        gemini.close()
