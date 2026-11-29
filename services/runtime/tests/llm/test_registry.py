"""The model registry: only listed models, and refusals before anything is sent."""

from __future__ import annotations

import pytest

from syrion_runtime.llm import ChatMessage, ChatRequest, LLMError, ModelRegistry, ToolDefinition
from syrion_runtime.llm.registry import DEFAULT_MODEL, INSTRUCT_4B, estimate_tokens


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
    assert contexts == {INSTRUCT_4B: 8192, "qwen3:4b": 8192, "qwen3:8b": 4096, "gemma3:4b": 16384}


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
