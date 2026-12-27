"""The model registry: only listed models, and refusals before anything is sent."""

from __future__ import annotations

import pytest

from syrion_runtime.llm import ChatMessage, ChatRequest, LLMError, ModelRegistry, ToolDefinition
from syrion_runtime.llm.registry import (
    DEFAULT_MODEL,
    INSTRUCT_4B,
    TOKENS_PER_IMAGE,
    estimate_tokens,
)


def _request(text: str = "hi", **kwargs: object) -> ChatRequest:
    return ChatRequest(messages=(ChatMessage(role="user", content=text),), **kwargs)  # type: ignore[arg-type]


TOOL = ToolDefinition(name="files.read", description="Read a file")


def test_default_is_the_instruct_build_that_does_not_think() -> None:
    registry = ModelRegistry()
    assert DEFAULT_MODEL == INSTRUCT_4B
    spec = registry.check(_request())
    assert spec.name == INSTRUCT_4B
    assert spec.thinking == "no"
    assert spec.tools


def test_registered_models_and_their_contexts() -> None:
    contexts = {m.name: m.num_ctx for m in ModelRegistry().all()}
    assert contexts == {
        INSTRUCT_4B: 8192,
        "qwen3:4b": 8192,
        "qwen3:8b": 4096,
        "gemma3:4b": 16384,
        "openai/gpt-oss-120b": 8000,
        "openai/gpt-oss-20b": 8000,
        "gemini-3.5-flash-lite": 32768,
        "gemini-3.8-flash": 32768,
    }


def test_cloud_models_are_marked_and_priced() -> None:
    models = {m.name: m for m in ModelRegistry().all()}
    cloud = {name for name, m in models.items() if m.cloud}
    assert cloud == {
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
    }
    for name in cloud:
        spec = models[name]
        assert spec.memory_gib == 0
        assert spec.price_in > 0
        assert spec.price_out > 0
        assert isinstance(spec.price_in, int)
        assert isinstance(spec.price_out, int)
        assert spec.checked.startswith("2026-")
    # Google may use free-tier requests; Groq's terms don't say so.
    assert {n for n in cloud if models[n].free_tier_trains} == {
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
    }
    for spec in models.values():
        if not spec.cloud:
            assert (spec.price_in, spec.price_out, spec.free_tier_trains) == (0, 0, False)


def test_default_model_is_local() -> None:
    assert not ModelRegistry().get(DEFAULT_MODEL).cloud


def test_unknown_model_is_refused() -> None:
    with pytest.raises(LLMError) as caught:
        ModelRegistry().check(_request(model="llama3.1:latest"))
    assert caught.value.code == "unknown_model"
    assert "known:" in caught.value.detail


def test_tools_refused_for_a_model_without_them() -> None:
    with pytest.raises(LLMError) as caught:
        ModelRegistry().check(_request(model="gemma3:4b", tools=(TOOL,)))
    assert caught.value.code == "capability_missing"
    assert ModelRegistry().check(_request(model="qwen3:8b", tools=(TOOL,))).name == "qwen3:8b"


def _with_picture(model: str) -> ChatRequest:
    message = ChatMessage(role="user", content="Read this receipt.", images=(b"\xff\xd8jpeg",))
    return ChatRequest(messages=(message,), model=model)


def test_pictures_only_go_to_a_local_model_that_reads_them() -> None:
    registry = ModelRegistry()
    assert [m.name for m in registry.all() if m.vision] == ["gemma3:4b"]
    assert registry.check(_with_picture("gemma3:4b")).name == "gemma3:4b"
    for name, detail in (
        ("qwen3:8b", "qwen3:8b can't read pictures"),
        ("openai/gpt-oss-120b", "pictures are only ever read by a local model"),
    ):
        with pytest.raises(LLMError) as caught:
            registry.check(_with_picture(name))
        assert (caught.value.code, caught.value.detail) == ("capability_missing", detail)
    bare = estimate_tokens(_request("Read this receipt."))
    assert estimate_tokens(_with_picture("gemma3:4b")) == bare + TOKENS_PER_IMAGE


def test_a_message_holds_few_small_pictures() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ChatMessage(role="user", content="x", images=(b"",))
    with pytest.raises(ValidationError):
        ChatMessage(role="user", content="x", images=(b"x" * (4 * 1024 * 1024 + 1),))
    with pytest.raises(ValidationError):
        ChatMessage(role="user", content="x", images=(b"x",) * 5)


def test_think_refused_for_a_model_that_cannot() -> None:
    for name in ("gemma3:4b", INSTRUCT_4B):
        with pytest.raises(LLMError) as caught:
            ModelRegistry().check(_request(model=name, think=True))
        assert caught.value.code == "capability_missing"
    assert ModelRegistry().check(_request(model="qwen3:4b", think=True)).thinking == "always"
    assert ModelRegistry().check(_request(model="qwen3:8b", think=True)).thinking == "optional"


def test_structured_output_refused_when_the_model_lacks_it() -> None:
    from syrion_runtime.llm import ModelSpec

    plain = ModelSpec("plain", "ollama", "test", 4096, False, False, "no", 1.0)
    with pytest.raises(LLMError) as caught:
        ModelRegistry([plain], "plain").check(_request(response_schema={"type": "object"}))
    assert caught.value.code == "capability_missing"


def test_context_too_long_counts_the_reply_budget() -> None:
    registry = ModelRegistry()
    # qwen3:8b is set to 4096: a 1024-token reply leaves about 3000 tokens of prompt.
    fits = _request("x" * 3 * 2900, model="qwen3:8b")
    assert estimate_tokens(fits) + fits.max_tokens <= 4096
    registry.check(fits)
    with pytest.raises(LLMError) as caught:
        registry.check(_request("x" * 3 * 3100, model="qwen3:8b"))
    assert caught.value.code == "context_too_long"
    assert "qwen3:8b" in caught.value.detail
    # The same text fits the long-context model.
    registry.check(_request("x" * 3 * 3100, model="gemma3:4b"))


def test_estimate_counts_tools_and_schema() -> None:
    bare = estimate_tokens(_request())
    assert estimate_tokens(_request(tools=(TOOL,))) > bare
    assert estimate_tokens(_request(response_schema={"type": "object", "x": "y" * 300})) > bare


def test_default_must_be_registered() -> None:
    with pytest.raises(ValueError, match="not registered"):
        ModelRegistry(default="nope")
