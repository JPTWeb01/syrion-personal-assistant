"""The resource guard: a model load is refused when the PC has no room, and nothing is swapped."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.hardware import GIB, HardwareMonitor, HardwareReadError, MemoryStatus
from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    Chunk,
    LLMError,
    LLMRouter,
    LoadedModel,
    ModelRegistry,
    ModelSpec,
    ProviderHealth,
    ResourceGuard,
)
from syrion_runtime.llm.registry import DEFAULT_MODELS, INSTRUCT_4B
from tests.hardware.fakes import FakeGpu, FakeHost, gpus

REGISTRY = ModelRegistry()
DEFAULT = REGISTRY.get(None)  # 3.61 GiB, so it needs 4.11 GiB with the margin


def _guard(
    *,
    free_gib: float = 6.0,
    loaded: list[LoadedModel] | Exception | None = None,
    host: FakeHost | None = None,
    gpu: FakeGpu | None = None,
    registry: ModelRegistry = REGISTRY,
) -> ResourceGuard:
    monitor = HardwareMonitor(
        disk_path=Path("data"),
        host=host or FakeHost(),
        gpu=gpu or FakeGpu(gpus(free_gib=free_gib)),
        ttl_s=0,
    )

    def ask_ollama() -> list[LoadedModel]:
        if isinstance(loaded, Exception):
            raise loaded
        return loaded or []

    return ResourceGuard(registry, monitor, ask_ollama)


def _loaded(name: str, vram_gib: float) -> LoadedModel:
    return LoadedModel(name, int(vram_gib * GIB), int(vram_gib * GIB))


def test_a_model_that_fits_passes() -> None:
    fit = _guard(free_gib=4.2).assess(DEFAULT)
    assert (fit.ok, fit.loaded, fit.reason) == (True, False, "fits")
    _guard(free_gib=4.2).check(DEFAULT)


def test_a_model_that_does_not_fit_is_refused_with_the_numbers() -> None:
    fit = _guard(free_gib=4.0).assess(DEFAULT)
    assert not fit.ok
    assert fit.reason == (
        "needs about 4.11 GiB of VRAM (3.61 GiB plus 0.50 GiB margin) but only 4.00 GiB is free"
    )
    assert fit.room_bytes == 4 * GIB


def test_an_already_loaded_model_needs_no_room() -> None:
    fit = _guard(free_gib=0.1, loaded=[_loaded(INSTRUCT_4B, 3.6)]).assess(DEFAULT)
    assert (fit.ok, fit.loaded) == (True, True)


def test_vram_of_loaded_models_counts_because_ollama_unloads_them() -> None:
    guard = _guard(free_gib=2.0, loaded=[_loaded("gemma3:4b", 2.7)])
    assert guard.assess(DEFAULT).ok  # 2.0 free + 2.7 unloadable >= 4.11
    fit = guard.assess(REGISTRY.get("qwen3:8b"))  # needs 5.70
    assert not fit.ok
    assert "4.70 GiB can be freed (2.00 GiB free now plus 2.70 GiB Ollama would unload)" in (
        fit.reason
    )


def test_when_ollama_cannot_be_asked_nothing_is_credited() -> None:
    guard = _guard(free_gib=2.0, loaded=LLMError("unavailable", "down"))
    assert guard.loaded_now() is None
    assert not guard.assess(DEFAULT).ok


def test_unreadable_gpu_refuses_a_load() -> None:
    guard = _guard(gpu=FakeGpu(HardwareReadError("no NVIDIA driver could be used")))
    fit = guard.assess(DEFAULT)
    assert not fit.ok
    assert fit.reason == "GPU memory cannot be checked: no NVIDIA driver could be used"


def test_unreadable_ram_refuses_a_load() -> None:
    guard = _guard(host=FakeHost(memory_status=HardwareReadError("no RAM figure")))
    assert guard.assess(DEFAULT).reason == "RAM cannot be checked: no RAM figure"


def test_low_ram_refuses_a_load() -> None:
    host = FakeHost(memory_status=MemoryStatus(48 * GIB, int(1.5 * GIB)))
    fit = _guard(host=host).assess(DEFAULT)
    assert not fit.ok
    assert fit.reason == "only 1.50 GiB of RAM is free; loading needs at least 2.00 GiB"


def test_a_model_that_does_not_run_here_needs_no_local_room() -> None:
    cloud = ModelSpec("cloud-model", "groq", "test", 8192, True, True, "no", 0.0)
    registry = ModelRegistry([*DEFAULT_MODELS, cloud], INSTRUCT_4B)
    guard = _guard(gpu=FakeGpu(HardwareReadError("none")), registry=registry)
    assert guard.assess(cloud).ok


def test_check_names_the_models_that_fit_but_uses_none_of_them() -> None:
    with pytest.raises(LLMError) as caught:
        _guard(free_gib=3.5).check(DEFAULT)
    error = caught.value
    assert error.code == "insufficient_resources"
    assert not error.retryable
    assert error.detail.endswith("Models that fit now: gemma3:4b")


def test_check_when_nothing_fits() -> None:
    with pytest.raises(LLMError) as caught:
        _guard(free_gib=1.0).check(DEFAULT)
    assert "No registered model fits now" in caught.value.detail


def test_check_reads_fresh_numbers() -> None:
    gpu = FakeGpu(gpus(free_gib=6.0))
    monitor = HardwareMonitor(disk_path=Path("data"), host=FakeHost(), gpu=gpu, ttl_s=60)
    guard = ResourceGuard(REGISTRY, monitor, list)
    monitor.snapshot()  # cached with room
    gpu.status = gpus(free_gib=1.0)  # then a game starts
    with pytest.raises(LLMError):
        guard.check(DEFAULT)


def test_assess_all_covers_every_model() -> None:
    fits = _guard(free_gib=4.5, loaded=[_loaded("gemma3:4b", 2.7)]).assess_all()
    assert fits["gemma3:4b"].loaded
    assert fits[INSTRUCT_4B].ok
    assert fits["qwen3:8b"].ok  # 4.5 free + 2.7 unloadable = 7.2 >= 5.7


# -- in the router ---------------------------------------------------------------------------------


class CountingProvider:
    name = "ollama"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True)

    def installed(self) -> set[str]:
        return {s.name for s in DEFAULT_MODELS}

    def stream(self, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]:
        self.calls.append(spec.name)
        return iter([Chunk(content="ok", done=True)])


def test_router_refuses_before_sending_and_never_swaps_the_model() -> None:
    provider = CountingProvider()
    router = LLMRouter(REGISTRY, {"ollama": provider}, guard=_guard(free_gib=3.5).check)
    request = ChatRequest(messages=(ChatMessage(role="user", content="hi"),))
    with pytest.raises(LLMError) as caught:
        router.stream(request)
    assert caught.value.code == "insufficient_resources"
    assert provider.calls == []  # not the default, and not gemma3:4b either (ADR-0009)
    assert router.breaker_state("ollama") == "closed"
    request = request.model_copy(update={"model": "gemma3:4b"})
    assert router.chat(request).content == "ok"  # the owner chooses; then it is sent
    assert provider.calls == ["gemma3:4b"]
