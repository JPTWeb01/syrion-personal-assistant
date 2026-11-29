"""The Ollama adapter against a fake Ollama (httpx2.MockTransport): nothing here needs Ollama."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    LLMError,
    ModelRegistry,
    OllamaProvider,
    ToolCall,
    ToolDefinition,
    check_loopback_url,
)
from syrion_runtime.llm.ollama import chat_body, parse_line
from syrion_runtime.llm.registry import INSTRUCT_4B

REGISTRY = ModelRegistry()
Handler = Callable[[httpx2.Request], httpx2.Response]


def _request(**kwargs: Any) -> ChatRequest:
    return ChatRequest(messages=(ChatMessage(role="user", content="hello"),), **kwargs)


def _ndjson(*lines: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(line).encode() + b"\n" for line in lines)


DONE = {
    "message": {"role": "assistant", "content": ""},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 11,
    "eval_count": 2,
    "load_duration": 5_000_000,
    "total_duration": 90_000_000,
}


def _provider(handler: Handler) -> OllamaProvider:
    return OllamaProvider(transport=httpx2.MockTransport(handler))


def _chat_reply(*lines: dict[str, Any], seen: list[dict[str, Any]] | None = None) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/chat"
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx2.Response(200, content=_ndjson(*lines))

    return handler


# -- URL -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434", "http://127.0.0.1:11434/", "http://[::1]:11434"]
)
def test_loopback_urls_accepted(url: str) -> None:
    assert check_loopback_url(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",  # a name could resolve anywhere
        "http://192.168.1.10:11434",
        "http://0.0.0.0:11434",
        "https://127.0.0.1:11434",
        "http://127.0.0.1",  # no port
        "http://127.0.0.1:11434/api",
        "http://127.0.0.1:11434?x=1",
        "http://user@127.0.0.1:11434",
        "ollama.example.com:11434",
    ],
)
def test_other_urls_refused(url: str) -> None:
    with pytest.raises(ValueError, match="Ollama URL"):
        check_loopback_url(url)
    with pytest.raises(ValueError, match="Ollama URL"):
        OllamaProvider(url)


# -- request body ----------------------------------------------------------------------------------


def test_body_carries_context_budget_and_keep_alive() -> None:
    body = chat_body(REGISTRY.get(None), _request(temperature=0.2, max_tokens=50), "2m")
    assert body["model"] == INSTRUCT_4B
    assert body["options"] == {"num_ctx": 8192, "num_predict": 50, "temperature": 0.2}
    assert body["keep_alive"] == "2m"
    assert body["stream"] is True
    assert "think" not in body  # a model without thinking would reject the field


def test_think_field_follows_the_thinking_mode() -> None:
    assert chat_body(REGISTRY.get("qwen3:8b"), _request(), "5m")["think"] is False
    assert chat_body(REGISTRY.get("qwen3:8b"), _request(think=True), "5m")["think"] is True
    # The Thinking-2507 build reasons anyway; asking for it keeps it out of the reply.
    assert chat_body(REGISTRY.get("qwen3:4b"), _request(), "5m")["think"] is True
    assert "think" not in chat_body(REGISTRY.get("gemma3:4b"), _request(), "5m")


def test_body_tools_schema_and_tool_messages() -> None:
    tool = ToolDefinition(name="files.read", description="Read", parameters={"type": "object"})
    request = ChatRequest(
        messages=(
            ChatMessage(role="user", content="read a"),
            ChatMessage(
                role="assistant", tool_calls=(ToolCall(name="files.read", arguments={"p": "a"}),)
            ),
            ChatMessage(role="tool", content="text", tool_name="files.read"),
        ),
        tools=(tool,),
        response_schema={"type": "object"},
    )
    body = chat_body(REGISTRY.get(None), request, "5m")
    function = {"name": "files.read", "description": "Read", "parameters": {"type": "object"}}
    assert body["tools"] == [{"type": "function", "function": function}]
    assert body["format"] == {"type": "object"}
    assert body["messages"][1]["tool_calls"] == [
        {"function": {"name": "files.read", "arguments": {"p": "a"}}}
    ]
    assert body["messages"][2]["tool_name"] == "files.read"


# -- parsing ---------------------------------------------------------------------------------------


def test_parse_done_line_carries_usage() -> None:
    chunk = parse_line(json.dumps(DONE))
    assert chunk.done
    assert chunk.done_reason == "stop"
    assert chunk.usage is not None
    assert (chunk.usage.prompt_tokens, chunk.usage.completion_tokens) == (11, 2)
    assert (chunk.usage.load_ms, chunk.usage.total_ms) == (5, 90)


@pytest.mark.parametrize("arguments", [{"path": "a"}, '{"path": "a"}'])
def test_parse_tool_call_arguments_as_object_or_json_text(arguments: object) -> None:
    line = {"message": {"tool_calls": [{"function": {"name": "t", "arguments": arguments}}]}}
    expected = (ToolCall(name="t", arguments={"path": "a"}),)
    assert parse_line(json.dumps(line)).tool_calls == expected


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[1]",
        '{"message": "x"}',
        '{"message": {"content": 5}}',
        '{"message": {"tool_calls": {}}}',
        '{"message": {"tool_calls": [{"function": {}}]}}',
        '{"message": {"tool_calls": [{"function": {"name": "t", "arguments": "{bad"}}]}}',
        '{"message": {"tool_calls": [{"function": {"name": "t", "arguments": [1]}}]}}',
    ],
)
def test_malformed_lines_are_bad_responses(line: str) -> None:
    with pytest.raises(LLMError) as caught:
        parse_line(line)
    assert caught.value.code == "bad_response"


def test_error_line_is_a_provider_error_not_retried() -> None:
    with pytest.raises(LLMError) as caught:
        parse_line('{"error": "model failed to load"}')
    assert caught.value.code == "provider_error"
    assert not caught.value.retryable
    assert caught.value.detail == "model failed to load"


# -- streaming -------------------------------------------------------------------------------------


def test_stream_yields_chunks_until_done() -> None:
    seen: list[dict[str, Any]] = []
    provider = _provider(
        _chat_reply(
            {"message": {"thinking": "hmm"}, "done": False},
            {"message": {"content": "Hel"}, "done": False},
            {"message": {"content": "lo"}, "done": False},
            DONE,
            {"message": {"content": "after done is ignored"}},
            seen=seen,
        )
    )
    chunks = list(provider.stream(REGISTRY.get("qwen3:8b"), _request()))
    assert [c.content for c in chunks] == ["", "Hel", "lo", ""]
    assert chunks[0].thinking == "hmm"
    assert chunks[-1].done
    assert seen[0]["model"] == "qwen3:8b"
    assert seen[0]["options"]["num_ctx"] == 4096


def test_stream_tool_call() -> None:
    call = {"message": {"tool_calls": [{"function": {"name": "files.read", "arguments": {}}}]}}
    provider = _provider(_chat_reply(call, DONE))
    chunks = list(provider.stream(REGISTRY.get(None), _request()))
    assert chunks[0].tool_calls == (ToolCall(name="files.read"),)


def test_stream_that_ends_early_is_a_bad_response() -> None:
    provider = _provider(_chat_reply({"message": {"content": "half"}, "done": False}))
    with pytest.raises(LLMError) as caught:
        list(provider.stream(REGISTRY.get(None), _request()))
    assert caught.value.code == "bad_response"


def test_overlong_line_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("syrion_runtime.llm.ollama.MAX_LINE_BYTES", 50)
    provider = _provider(_chat_reply({"message": {"content": "x" * 100}}, DONE))
    with pytest.raises(LLMError) as caught:
        list(provider.stream(REGISTRY.get(None), _request()))
    assert caught.value.code == "bad_response"


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [(404, "model_missing", False), (500, "provider_error", True), (400, "provider_error", False)],
)
def test_http_errors_are_normalized(status: int, code: str, retryable: bool) -> None:
    provider = _provider(lambda _: httpx2.Response(status, json={"error": "nope"}))
    with pytest.raises(LLMError) as caught:
        list(provider.stream(REGISTRY.get(None), _request()))
    error = caught.value
    assert (error.code, error.retryable, error.detail) == (code, retryable, "nope")


def test_timeout_and_connection_failure() -> None:
    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    for handler, code in ((slow, "timeout"), (down, "unavailable")):
        with pytest.raises(LLMError) as caught:
            list(_provider(handler).stream(REGISTRY.get(None), _request()))
        assert caught.value.code == code
        assert caught.value.retryable


def test_health_and_installed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={"version": "0.40.16"})
        assert request.url.path == "/api/tags"
        return httpx2.Response(200, json={"models": [{"name": "qwen3:8b"}, {"bad": 1}]})

    provider = _provider(handler)
    health = provider.health()
    assert health.ok
    assert health.version == "0.40.16"
    assert provider.installed() == {"qwen3:8b"}


def test_loaded_models_and_their_vram() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/ps"
        models = [
            {"name": INSTRUCT_4B, "size": 4_000, "size_vram": 3_500},
            {"name": "gemma3:4b", "size": "big", "size_vram": -1},  # nonsense counts as 0
            {"size": 1},  # no name: skipped
            "junk",
        ]
        return httpx2.Response(200, json={"models": models})

    assert [(m.name, m.vram_bytes, m.size_bytes) for m in _provider(handler).loaded()] == [
        (INSTRUCT_4B, 3_500, 4_000),
        ("gemma3:4b", 0, 0),
    ]


def test_loaded_with_nothing_or_nonsense() -> None:
    assert _provider(lambda _: httpx2.Response(200, json={})).loaded() == []
    with pytest.raises(LLMError) as caught:
        _provider(lambda _: httpx2.Response(200, json={"models": {"a": 1}})).loaded()
    assert caught.value.code == "bad_response"


def test_health_when_ollama_is_down() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    health = _provider(down).health()
    assert not health.ok
    assert "not running" in health.detail
    with pytest.raises(LLMError) as caught:
        _provider(down).installed()
    assert caught.value.code == "unavailable"


def test_no_proxy_from_the_environment() -> None:
    # A MockTransport bypasses proxies, so check the client setting itself.
    provider = OllamaProvider()
    try:
        assert provider._client.trust_env is False
    finally:
        provider.close()
