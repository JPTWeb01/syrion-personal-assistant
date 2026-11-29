"""The router: same-provider retries only, the breaker, the stop, cancelling and usage rows."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest
from sqlalchemy import Engine, inspect, select

from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    Chunk,
    CircuitBreaker,
    LLMError,
    LLMRouter,
    ModelRegistry,
    ModelSpec,
    ProviderHealth,
    ToolCall,
    Usage,
    UsageLog,
)
from syrion_runtime.llm.registry import INSTRUCT_4B
from syrion_runtime.storage.models import LlmUsage

DONE = Chunk(done=True, done_reason="stop", usage=Usage(5, 3, 7, 40))
Script = Callable[[], Iterator[Chunk]]


def _reply(*parts: str) -> Script:
    def run() -> Iterator[Chunk]:
        for part in parts:
            yield Chunk(content=part)
        yield DONE

    return run


def _fail(code: str, *, after: tuple[str, ...] = (), retryable: bool | None = None) -> Script:
    def run() -> Iterator[Chunk]:
        for part in after:
            yield Chunk(content=part)
        raise LLMError(code, "boom", retryable=retryable)  # type: ignore[arg-type]

    return run


@dataclass
class FakeProvider:
    name: str
    scripts: list[Script] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    closed: int = 0

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, version="fake")

    def installed(self) -> set[str]:
        return {INSTRUCT_4B}

    def stream(self, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]:
        self.calls.append(spec.name)
        script = self.scripts.pop(0)

        def run() -> Iterator[Chunk]:
            try:
                yield from script()
            finally:
                self.closed += 1

        return run()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _request(text: str = "hi", **kwargs: object) -> ChatRequest:
    return ChatRequest(messages=(ChatMessage(role="user", content=text),), **kwargs)  # type: ignore[arg-type]


def _router(
    provider: FakeProvider,
    engine: Engine | None = None,
    *,
    others: tuple[FakeProvider, ...] = (),
    stopped: Callable[[], bool] = lambda: False,
    clock: Clock | None = None,
    sleeps: list[float] | None = None,
) -> LLMRouter:
    clock = clock or Clock()
    return LLMRouter(
        ModelRegistry(),
        {p.name: p for p in (provider, *others)},
        usage=UsageLog(engine, clock=lambda: 1_700_000_000) if engine is not None else None,
        stopped=stopped,
        breaker=lambda: CircuitBreaker(threshold=3, cooldown_s=30, clock=clock),
        sleep=(sleeps.append if sleeps is not None else lambda _: None),
        clock=clock,
    )


def _rows(engine: Engine) -> list[LlmUsage]:
    with engine.connect() as connection:
        return list(connection.execute(select(LlmUsage).order_by(LlmUsage.id)).all())  # type: ignore[arg-type]


def _collect(
    stream: Iterator[Chunk], seen: list[str], hook: Callable[[Chunk], None] = lambda _: None
) -> None:
    for chunk in stream:
        seen.append(chunk.content)
        hook(chunk)


def test_chat_collects_the_reply_and_records_usage(engine: Engine) -> None:
    provider = FakeProvider("ollama", [_reply("Hel", "lo")])
    result = _router(provider, engine).chat(_request())
    assert result.content == "Hello"
    assert (result.model, result.provider, result.done_reason) == (INSTRUCT_4B, "ollama", "stop")
    assert result.usage == Usage(5, 3, 7, 40)
    [row] = _rows(engine)
    assert (row.provider, row.model, row.outcome, row.error_code) == (
        "ollama",
        INSTRUCT_4B,
        "ok",
        None,
    )
    assert (row.prompt_tokens, row.completion_tokens, row.load_ms) == (5, 3, 7)
    assert row.at == 1_700_000_000


def test_usage_table_has_no_place_for_content(engine: Engine) -> None:
    columns = {c["name"] for c in inspect(engine).get_columns("llm_usage")}
    assert columns == {
        "id",
        "at",
        "provider",
        "model",
        "outcome",
        "error_code",
        "prompt_tokens",
        "completion_tokens",
        "load_ms",
        "duration_ms",
    }
    provider = FakeProvider("ollama", [_reply("a secret reply")])
    _router(provider, engine).chat(_request("a secret prompt"))
    dumped = repr([tuple(r) for r in _rows(engine)])
    assert "secret" not in dumped


def test_tool_calls_are_collected_not_run() -> None:
    def script() -> Iterator[Chunk]:
        yield Chunk(tool_calls=(ToolCall(name="files.read", arguments={"path": "a"}),))
        yield DONE

    result = _router(FakeProvider("ollama", [script])).chat(_request())
    assert result.tool_calls == (ToolCall(name="files.read", arguments={"path": "a"}),)


def test_retries_on_the_same_provider_and_model_only(engine: Engine) -> None:
    provider = FakeProvider("ollama", [_fail("unavailable"), _fail("timeout"), _reply("ok")])
    other = FakeProvider("groq", [_reply("never")])
    sleeps: list[float] = []
    result = _router(provider, engine, others=(other,), sleeps=sleeps).chat(_request())
    assert result.content == "ok"
    assert provider.calls == [INSTRUCT_4B] * 3
    assert other.calls == []  # ADR-0009: never another provider
    assert sleeps == [0.5, 1.0]
    assert [r.outcome for r in _rows(engine)] == ["ok"]


def test_gives_up_after_the_retries(engine: Engine) -> None:
    provider = FakeProvider("ollama", [_fail("unavailable")] * 3)
    other = FakeProvider("groq", [_reply("never")])
    with pytest.raises(LLMError) as caught:
        _router(provider, engine, others=(other,)).chat(_request())
    assert caught.value.code == "unavailable"
    assert len(provider.calls) == 3
    assert other.calls == []
    [row] = _rows(engine)
    assert (row.outcome, row.error_code) == ("error", "unavailable")


def test_no_retry_once_output_was_produced() -> None:
    provider = FakeProvider("ollama", [_fail("unavailable", after=("partial",)), _reply("x")])
    seen: list[str] = []
    with pytest.raises(LLMError) as caught:
        _collect(_router(provider).stream(_request()), seen)
    assert caught.value.code == "unavailable"
    assert seen == ["partial"]
    assert len(provider.calls) == 1


@pytest.mark.parametrize("code", ["model_missing", "bad_response"])
def test_no_retry_for_errors_that_would_repeat(code: str) -> None:
    provider = FakeProvider("ollama", [_fail(code), _reply("x")])
    with pytest.raises(LLMError) as caught:
        _router(provider).chat(_request())
    assert caught.value.code == code
    assert len(provider.calls) == 1


def test_provider_error_line_is_not_retried() -> None:
    provider = FakeProvider("ollama", [_fail("provider_error", retryable=False), _reply("x")])
    with pytest.raises(LLMError):
        _router(provider).chat(_request())
    assert len(provider.calls) == 1


def test_breaker_opens_and_refuses_without_calling_the_provider(engine: Engine) -> None:
    clock = Clock()
    provider = FakeProvider("ollama", [_fail("unavailable")] * 3 + [_reply("back")])
    router = _router(provider, engine, clock=clock)
    with pytest.raises(LLMError):
        router.chat(_request())  # three attempts, three failures
    assert router.breaker_state("ollama") == "open"
    with pytest.raises(LLMError) as caught:
        router.chat(_request())
    assert caught.value.code == "circuit_open"
    assert len(provider.calls) == 3
    assert [r.error_code for r in _rows(engine)] == ["unavailable", "circuit_open"]
    clock.now += 30
    assert router.chat(_request()).content == "back"
    assert router.breaker_state("ollama") == "closed"


def test_refusals_do_not_count_against_the_provider() -> None:
    provider = FakeProvider("ollama", [_fail("model_missing")] * 5)
    router = _router(provider)
    for _ in range(5):
        with pytest.raises(LLMError):
            router.chat(_request())
    assert router.breaker_state("ollama") == "closed"


def test_capability_refusal_happens_before_sending(engine: Engine) -> None:
    provider = FakeProvider("ollama", [_reply("x")])
    with pytest.raises(LLMError) as caught:
        _router(provider, engine).stream(_request(model="gemma3:4b", think=True))
    assert caught.value.code == "capability_missing"
    assert provider.calls == []
    assert _rows(engine) == []


def test_unconfigured_provider_is_refused() -> None:
    other = FakeProvider("groq", [_reply("x")])
    router = LLMRouter(ModelRegistry(), {"groq": other})
    with pytest.raises(LLMError) as caught:
        router.stream(_request())
    assert caught.value.code == "unavailable"
    assert other.calls == []


def test_emergency_stop_refuses_before_sending() -> None:
    provider = FakeProvider("ollama", [_reply("x")])
    with pytest.raises(LLMError) as caught:
        _router(provider, stopped=lambda: True).stream(_request())
    assert caught.value.code == "stopped"
    assert provider.calls == []


def test_emergency_stop_cuts_off_a_reply_in_progress(engine: Engine) -> None:
    clock = Clock()
    state = {"stopped": False}
    provider = FakeProvider("ollama", [_reply("one", "two", "three", "four")])
    router = _router(provider, engine, stopped=lambda: state["stopped"], clock=clock)
    seen: list[str] = []

    def engage_after_two(chunk: Chunk) -> None:
        if chunk.content == "two":
            state["stopped"] = True
            clock.now += 1  # past the next stop check

    with pytest.raises(LLMError) as caught:
        _collect(router.stream(_request()), seen, engage_after_two)
    assert caught.value.code == "stopped"
    assert seen == ["one", "two"]
    assert provider.closed == 1  # the connection to the provider was closed
    [row] = _rows(engine)
    assert (row.outcome, row.error_code) == ("error", "stopped")
    assert router.breaker_state("ollama") == "closed"


def test_closing_the_stream_cancels_and_records_it(engine: Engine) -> None:
    provider = FakeProvider("ollama", [_reply("one", "two", "three")])
    router = _router(provider, engine)
    stream = router.stream(_request())
    assert next(stream).content == "one"
    stream.close()  # type: ignore[attr-defined]
    assert provider.closed == 1
    [row] = _rows(engine)
    assert (row.outcome, row.error_code) == ("cancelled", None)
    assert router.breaker_state("ollama") == "closed"


def test_models_reports_installed_and_unreachable() -> None:
    provider = FakeProvider("ollama")
    listed = {m.spec.name: m for m in _router(provider).models()}
    assert listed[INSTRUCT_4B].installed is True
    assert listed[INSTRUCT_4B].default is True
    assert listed["qwen3:8b"].installed is False

    class Down(FakeProvider):
        def installed(self) -> set[str]:
            raise LLMError("unavailable", "down")

    assert all(m.installed is None for m in _router(Down("ollama")).models())


def test_usage_totals(engine: Engine) -> None:
    log = UsageLog(engine, clock=lambda: 100)
    log.record(at=100, provider="ollama", model="a", outcome="ok", usage=Usage(10, 5, 0, 0))
    log.record(at=100, provider="ollama", model="a", outcome="error", error_code="timeout")
    log.record(at=50, provider="ollama", model="b", outcome="ok", usage=Usage(1, 1, 0, 0))
    totals = {t.model: t for t in log.totals()}
    assert (totals["a"].requests, totals["a"].errors, totals["a"].prompt_tokens) == (2, 1, 10)
    assert [t.model for t in log.totals(since=60)] == ["a"]
    assert [r.model for r in log.recent(2)] == ["b", "a"]
