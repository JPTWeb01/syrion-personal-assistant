"""The resource guard: before a request makes Ollama load a model, check the PC has room (ADR-0019).

The RTX 2070 Super has 8 GB, and desktop apps often hold several of them (ARCHITECTURE §2). A load
that does not fit spills onto the CPU and makes the whole PC crawl, so it is refused instead, with
the numbers and the models that would fit. The guard never picks another model itself (ADR-0009).

Deny by default: if the GPU or RAM cannot be read, a load is refused. A model that is already in
memory needs nothing new, so it always passes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from syrion_runtime.hardware import GIB, HardwareMonitor, SystemSnapshot, Unavailable
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.ollama import LoadedModel
from syrion_runtime.llm.registry import ModelRegistry, ModelSpec

# Headroom on top of a model's measured size, for the driver and the desktop growing a little.
MARGIN_GIB = 0.5
# Loading reads the model through system RAM; below this the PC starts paging.
MIN_RAM_GIB = 2.0
# Providers whose models run on this PC; cloud providers (Phase 4) need no local room.
LOCAL_PROVIDERS = frozenset({"ollama"})


@dataclass(frozen=True, slots=True)
class Fit:
    ok: bool
    loaded: bool  # already in memory, so nothing new is loaded
    reason: str  # why it does not fit, or a short note when it does
    room_bytes: int | None = None  # VRAM that free plus unloadable models would give


def _gib(value: int | float) -> str:
    return f"{value / GIB:.2f} GiB"


class ResourceGuard:
    def __init__(
        self,
        registry: ModelRegistry,
        monitor: HardwareMonitor,
        loaded: Callable[[], list[LoadedModel]],
        *,
        margin_gib: float = MARGIN_GIB,
        min_ram_gib: float = MIN_RAM_GIB,
    ) -> None:
        self._registry = registry
        self._monitor = monitor
        self._loaded = loaded
        self._margin = int(margin_gib * GIB)
        self._min_ram = int(min_ram_gib * GIB)

    def loaded_now(self) -> list[LoadedModel] | None:
        """What Ollama has in memory, or None when it could not be asked."""
        try:
            return self._loaded()
        except LLMError:
            return None

    def assess(
        self,
        spec: ModelSpec,
        *,
        snapshot: SystemSnapshot | None = None,
        loaded: list[LoadedModel] | None = None,
        loaded_known: bool = True,
    ) -> Fit:
        if spec.provider not in LOCAL_PROVIDERS:
            return Fit(ok=True, loaded=False, reason="does not run on this PC")
        if loaded is None and loaded_known:
            loaded = self.loaded_now()
        # Unknown is treated as nothing loaded: no pass-through and no room credited for unloading.
        in_memory = loaded or []
        if any(m.name == spec.name for m in in_memory):
            return Fit(ok=True, loaded=True, reason="already loaded")
        snapshot = snapshot or self._monitor.snapshot()
        gpus = snapshot.gpus
        if isinstance(gpus, Unavailable):
            return Fit(
                ok=False, loaded=False, reason=f"GPU memory cannot be checked: {gpus.reason}"
            )
        memory = snapshot.memory
        if isinstance(memory, Unavailable):
            return Fit(ok=False, loaded=False, reason=f"RAM cannot be checked: {memory.reason}")
        free = max(d.memory_free_bytes for d in gpus.devices)
        # Ollama unloads what it holds before loading another model, so that VRAM counts too.
        room = free + sum(m.vram_bytes for m in in_memory)
        needed = int(spec.memory_gib * GIB) + self._margin
        if room < needed:
            available = (
                f"{_gib(room)} can be freed ({_gib(free)} free now plus {_gib(room - free)} "
                "Ollama would unload)"
                if in_memory
                else f"{_gib(room)} is free"
            )
            return Fit(
                ok=False,
                loaded=False,
                reason=f"needs about {_gib(needed)} of VRAM ({spec.memory_gib:.2f} GiB plus "
                f"{_gib(self._margin)} margin) but only {available}",
                room_bytes=room,
            )
        if memory.available_bytes < self._min_ram:
            return Fit(
                ok=False,
                loaded=False,
                reason=f"only {_gib(memory.available_bytes)} of RAM is free; loading needs at "
                f"least {_gib(self._min_ram)}",
                room_bytes=room,
            )
        return Fit(ok=True, loaded=False, reason="fits", room_bytes=room)

    def assess_all(self) -> dict[str, Fit]:
        """Every registered model against one snapshot and one question to Ollama."""
        return self.assess_many(self._registry.all())

    def assess_many(self, specs: Iterable[ModelSpec], *, fresh: bool = False) -> dict[str, Fit]:
        """These models against one snapshot and one question to Ollama; ``fresh`` reads the PC
        now, as ``check`` does, instead of a reading a moment old."""
        snapshot = self._monitor.snapshot(fresh=fresh)
        loaded = self.loaded_now()
        return {
            spec.name: self.assess(
                spec, snapshot=snapshot, loaded=loaded, loaded_known=loaded is not None
            )
            for spec in specs
        }

    def check(self, spec: ModelSpec) -> None:
        """Raise ``insufficient_resources`` if loading ``spec`` now would not fit."""
        snapshot = self._monitor.snapshot(fresh=True)
        loaded = self.loaded_now()
        known = loaded is not None
        fit = self.assess(spec, snapshot=snapshot, loaded=loaded, loaded_known=known)
        if fit.ok:
            return
        # Only local models: a full PC is never a reason to suggest sending data to the cloud.
        others = [
            s.name
            for s in self._registry.all()
            if s.name != spec.name
            and s.provider in LOCAL_PROVIDERS
            and self.assess(s, snapshot=snapshot, loaded=loaded, loaded_known=known).ok
        ]
        hint = (
            f"Models that fit now: {', '.join(others)}"
            if others
            else "No local model fits now; close GPU-heavy apps and try again"
        )
        raise LLMError("insufficient_resources", f"{spec.name} {fit.reason}. {hint}")
