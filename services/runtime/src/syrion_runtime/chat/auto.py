"""Auto: Chat picks the best local model that fits now, for each message (ADR-0063).

The owner chooses Auto, so picking among these models is the owner's choice, not a fallback
(ADR-0009): nothing is retried with another model after a failure. Auto only picks a model that
runs on this PC; a cloud model always stays the owner's own pick, with its approval card.

Best first: qwen3:8b writes the best replies but holds the shortest conversation, the instruct
4B is the everyday model, and gemma3:4b holds the longest. The reasoning build (qwen3:4b) is
left out: it thinks before every reply, which is slow for a chat.
"""

from __future__ import annotations

from collections.abc import Callable

from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.registry import INSTRUCT_4B, ModelRegistry, ModelSpec

AUTO = "auto"
ORDER: tuple[str, ...] = ("qwen3:8b", INSTRUCT_4B, "gemma3:4b")


def choose(
    registry: ModelRegistry,
    installed: set[str] | None,
    assess: Callable[[list[ModelSpec]], dict[str, Fit]],
    holds_all: Callable[[ModelSpec], bool],
    order: tuple[str, ...] = ORDER,
) -> ModelSpec:
    """The model for this message.

    ``installed`` is what Ollama has (None: it could not be asked, so every model is tried and the
    router reports what is wrong). ``assess`` says which models fit in memory now. ``holds_all``
    says whether a model takes the whole conversation and the new message.

    The first model in ``order`` (Chat's ORDER unless an agent gives its own) that fits now and
    holds everything is chosen. When none holds it all, the one that fits with the longest context
    keeps the most. When none fits, the refusal says why for each, as the guard does for a single
    model.
    """
    names = {spec.name for spec in registry.all()}
    candidates = [
        registry.get(name)
        for name in order
        if name in names and (installed is None or name in installed)
    ]
    if not candidates:
        raise LLMError(
            "model_missing", f"none of the models Auto picks from is installed: {', '.join(order)}"
        )
    fits = assess(candidates)
    fitting = [spec for spec in candidates if fits[spec.name].ok]
    if not fitting:
        reasons = "; ".join(f"{spec.name} {fits[spec.name].reason}" for spec in candidates)
        raise LLMError(
            "insufficient_resources",
            f"no local model fits now ({reasons}). Close GPU-heavy apps and try again",
        )
    for spec in fitting:
        if holds_all(spec):
            return spec
    return max(fitting, key=lambda spec: spec.num_ctx)
