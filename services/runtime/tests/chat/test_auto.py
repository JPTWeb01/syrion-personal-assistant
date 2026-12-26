"""Auto's choice among the local models (ADR-0063), without a runtime."""

from __future__ import annotations

import pytest

from syrion_runtime.chat.auto import ORDER, choose
from syrion_runtime.llm import LLMError, ModelRegistry, ModelSpec
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.registry import INSTRUCT_4B

REGISTRY = ModelRegistry()
YES = Fit(ok=True, loaded=False, reason="fits")


def _no(reason: str = "needs more VRAM") -> Fit:
    return Fit(ok=False, loaded=False, reason=reason)


def _assess(fits: dict[str, Fit]):  # type: ignore[no-untyped-def]
    asked: list[list[str]] = []

    def assess(specs: list[ModelSpec]) -> dict[str, Fit]:
        asked.append([s.name for s in specs])
        return {s.name: fits.get(s.name, YES) for s in specs}

    assess.asked = asked  # type: ignore[attr-defined]
    return assess


def _holds(*names: str):  # type: ignore[no-untyped-def]
    return lambda spec: spec.name in names


def test_the_best_model_that_fits_and_holds_everything() -> None:
    spec = choose(REGISTRY, None, _assess({}), _holds(*ORDER))
    assert spec.name == "qwen3:8b"


def test_a_model_that_does_not_fit_is_passed_over() -> None:
    spec = choose(REGISTRY, None, _assess({"qwen3:8b": _no()}), _holds(*ORDER))
    assert spec.name == INSTRUCT_4B


def test_a_model_too_short_for_the_conversation_is_passed_over() -> None:
    spec = choose(REGISTRY, None, _assess({}), _holds(INSTRUCT_4B, "gemma3:4b"))
    assert spec.name == INSTRUCT_4B


def test_when_none_holds_it_all_the_longest_context_keeps_the_most() -> None:
    spec = choose(REGISTRY, None, _assess({}), _holds())
    assert spec.name == "gemma3:4b"


def test_only_installed_models_are_asked_about() -> None:
    assess = _assess({})
    spec = choose(REGISTRY, {INSTRUCT_4B, "gemma3:4b"}, assess, _holds(*ORDER))
    assert spec.name == INSTRUCT_4B
    assert assess.asked == [[INSTRUCT_4B, "gemma3:4b"]]  # type: ignore[attr-defined]


def test_the_reasoning_build_and_cloud_models_are_never_candidates() -> None:
    assess = _assess({})
    choose(REGISTRY, None, assess, _holds(*ORDER))
    [asked] = assess.asked  # type: ignore[attr-defined]
    assert asked == list(ORDER)
    assert "qwen3:4b" not in asked
    assert not any(REGISTRY.get(name).cloud for name in asked)


def test_nothing_installed_is_refused() -> None:
    with pytest.raises(LLMError) as raised:
        choose(REGISTRY, {"qwen3:4b"}, _assess({}), _holds(*ORDER))
    assert raised.value.code == "model_missing"


def test_nothing_fits_is_refused_with_each_reason() -> None:
    fits = {name: _no(f"short for {name}") for name in ORDER}
    with pytest.raises(LLMError) as raised:
        choose(REGISTRY, None, _assess(fits), _holds(*ORDER))
    assert raised.value.code == "insufficient_resources"
    for name in ORDER:
        assert f"{name} short for {name}" in raised.value.detail
