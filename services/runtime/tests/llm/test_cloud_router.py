"""Cloud models in the router (ADR-0021): nothing is sent without an approval, a cloud request is
never retried, and a failure never moves the request to another provider or model."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import Engine

from syrion_runtime.credentials import ApiKey, MemoryKeyStore
from syrion_runtime.llm import (
    ChatRequest,
    CircuitBreaker,
    LLMError,
    LLMRouter,
    ModelRegistry,
    ModelSpec,
    UsageLog,
)
from syrion_runtime.llm.factory import create_local_ai
from syrion_runtime.settings import Settings
from tests.llm.test_router import FakeProvider, _fail, _reply, _request

GROQ = "openai/gpt-oss-120b"
GEMINI = "gemini-3.8-flash"


def _router(
    *providers: FakeProvider,
    gate: Callable[[ModelSpec, ChatRequest, str | None], None] | None = None,
    stopped: Callable[[], bool] = lambda: False,
    engine: Engine | None = None,
) -> LLMRouter:
    return LLMRouter(
        ModelRegistry(),
        {p.name: p for p in providers},
        usage=UsageLog(engine) if engine is not None else None,
        stopped=stopped,
        cloud_gate=gate,
        breaker=lambda: CircuitBreaker(threshold=3, cooldown_s=30),
        sleep=lambda _: None,
    )


def _allow(
    seen: list[tuple[str, str | None]],
) -> Callable[[ModelSpec, ChatRequest, str | None], None]:
    def gate(spec: ModelSpec, request: ChatRequest, approval: str | None) -> None:
        seen.append((spec.name, approval))

    return gate


@pytest.mark.parametrize("model", [GROQ, "openai/gpt-oss-20b", "gemini-3.5-flash-lite", GEMINI])
def test_every_cloud_model_is_refused_without_a_gate(model: str) -> None:
    cloud = FakeProvider(ModelRegistry().get(model).provider, [_reply("never")])
    with pytest.raises(LLMError) as caught:
        list(_router(cloud).stream(_request(model=model), approval="anything"))
    assert caught.value.code == "approval_required"
    assert not caught.value.retryable
    assert cloud.calls == []


def test_the_runtime_has_no_cloud_gate_yet(
    settings: Settings, engine: Engine, key_store: MemoryKeyStore
) -> None:
    """Phase 4a can't send anything to the cloud, even with both keys set."""
    key_store.set("groq", ApiKey("gsk_" + "a" * 40))
    key_store.set("gemini", ApiKey("AIza" + "b" * 35))
    local = create_local_ai(settings, engine)
    try:
        for model in (GROQ, GEMINI):
            with pytest.raises(LLMError) as caught:
                local.router.chat(_request(model=model), approval="anything")
            assert caught.value.code == "approval_required"
    finally:
        local.close()


def test_a_gate_refusal_stops_the_request_before_the_provider() -> None:
    cloud = FakeProvider("groq", [_reply("never")])

    def refuse(spec: ModelSpec, request: ChatRequest, approval: str | None) -> None:
        raise LLMError("approval_required", "no such approval")

    with pytest.raises(LLMError) as caught:
        list(_router(cloud, gate=refuse).stream(_request(model=GROQ)))
    assert caught.value.code == "approval_required"
    assert cloud.calls == []


def test_the_gate_gets_the_named_approval_and_the_request_runs_once() -> None:
    cloud = FakeProvider("groq", [_reply("Hi")])
    seen: list[tuple[str, str | None]] = []
    result = _router(cloud, gate=_allow(seen)).chat(_request(model=GROQ), approval="ap-1")
    assert result.content == "Hi"
    assert seen == [(GROQ, "ap-1")]
    assert cloud.calls == [GROQ]


def test_local_models_never_ask_the_gate() -> None:
    local = FakeProvider("ollama", [_reply("Hi")])
    seen: list[tuple[str, str | None]] = []
    assert _router(local, gate=_allow(seen)).chat(_request()).content == "Hi"
    assert seen == []


def test_the_emergency_stop_wins_before_the_gate() -> None:
    cloud = FakeProvider("groq", [_reply("never")])
    seen: list[tuple[str, str | None]] = []
    with pytest.raises(LLMError) as caught:
        list(_router(cloud, gate=_allow(seen), stopped=lambda: True).stream(_request(model=GROQ)))
    assert caught.value.code == "stopped"
    assert seen == []
    assert cloud.calls == []


@pytest.mark.parametrize("code", ["unavailable", "timeout", "provider_error"])
def test_a_cloud_request_is_never_retried(code: str) -> None:
    """A retry would send the data a second time, so the first failure goes to the owner."""
    cloud = FakeProvider("groq", [_fail(code), _reply("never")])
    with pytest.raises(LLMError) as caught:
        list(_router(cloud, gate=_allow([])).stream(_request(model=GROQ)))
    assert caught.value.code == code
    assert cloud.calls == [GROQ]


@pytest.mark.parametrize("code", ["rate_limited", "auth_failed", "not_configured", "timeout"])
def test_a_cloud_failure_never_moves_to_another_provider(code: str) -> None:
    groq = FakeProvider("groq", [_fail(code)])
    gemini = FakeProvider("gemini", [_reply("never")])
    ollama = FakeProvider("ollama", [_reply("never")])
    router = _router(groq, gemini, ollama, gate=_allow([]))
    with pytest.raises(LLMError) as caught:
        list(router.stream(_request(model=GROQ)))
    assert caught.value.code == code
    assert (groq.calls, gemini.calls, ollama.calls) == ([GROQ], [], [])


def test_new_codes_are_not_retryable() -> None:
    for code in ("approval_required", "not_configured", "auth_failed", "rate_limited"):
        assert not LLMError(code, "x").retryable  # type: ignore[arg-type]
