"""Against the real Ollama on this PC. Off unless SYRION_OLLAMA_TESTS=1 (never in CI): it needs
Ollama running with the registered models pulled, and loads them into VRAM."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine

from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    LLMError,
    LLMRouter,
    ModelRegistry,
    OllamaProvider,
    ToolDefinition,
    UsageLog,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("SYRION_OLLAMA_TESTS") != "1", reason="set SYRION_OLLAMA_TESTS=1 to run"
)


@pytest.fixture
def router(engine: Engine) -> Iterator[LLMRouter]:
    ollama = OllamaProvider(keep_alive="0")  # unload afterwards
    yield LLMRouter(ModelRegistry(), {"ollama": ollama}, usage=UsageLog(engine))
    ollama.close()


def _ask(text: str, **kwargs: object) -> ChatRequest:
    return ChatRequest(messages=(ChatMessage(role="user", content=text),), **kwargs)  # type: ignore[arg-type]


def test_registered_models_are_installed(router: LLMRouter) -> None:
    missing = [m.spec.name for m in router.models() if not m.installed]
    assert missing == [], f"ollama pull {' '.join(missing)}"


def test_default_model_answers_without_reasoning_in_the_reply(router: LLMRouter) -> None:
    result = router.chat(_ask("Reply with just the word ok.", max_tokens=20))
    assert "ok" in result.content.lower()
    assert "</think>" not in result.content
    assert result.usage.completion_tokens < 20


def test_always_thinking_model_keeps_reasoning_separate(router: LLMRouter) -> None:
    result = router.chat(_ask("What is 2 + 3? Reply with the number.", model="qwen3:4b"))
    assert result.thinking
    assert "</think>" not in result.content


def test_tool_call_comes_back_as_a_suggestion(router: LLMRouter) -> None:
    tool = ToolDefinition(
        name="get_weather",
        description="Get the weather for a city",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    )
    result = router.chat(_ask("What is the weather in Ottawa?", tools=(tool,)))
    assert [c.name for c in result.tool_calls] == ["get_weather"]
    assert "ottawa" in str(result.tool_calls[0].arguments).lower()


def test_unpulled_model_is_reported_not_replaced(engine: Engine) -> None:
    from syrion_runtime.llm import ModelSpec

    ghost = ModelSpec("syrion-not-a-model:1b", "ollama", "test", 2048, False, False, "no", 1.0)
    ollama = OllamaProvider()
    router = LLMRouter(ModelRegistry([ghost], ghost.name), {"ollama": ollama})
    with pytest.raises(LLMError) as caught:
        router.chat(_ask("hi"))
    ollama.close()
    assert caught.value.code == "model_missing"
