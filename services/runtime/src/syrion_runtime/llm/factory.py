"""Build the local AI pieces the runtime and the CLI use: Ollama only until Phase 4 adds cloud
providers, with the hardware monitor and the resource guard in front of it (ADR-0019)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine

from syrion_runtime.gateway.stop import active_stop_id
from syrion_runtime.hardware import HardwareMonitor
from syrion_runtime.llm.guard import ResourceGuard
from syrion_runtime.llm.ollama import OllamaProvider
from syrion_runtime.llm.registry import ModelRegistry
from syrion_runtime.llm.router import LLMRouter
from syrion_runtime.llm.usage import UsageLog
from syrion_runtime.settings import Settings


@dataclass
class LocalAI:
    router: LLMRouter
    ollama: OllamaProvider
    monitor: HardwareMonitor
    guard: ResourceGuard

    def close(self) -> None:
        self.ollama.close()
        self.monitor.close()


def create_local_ai(settings: Settings, engine: Engine) -> LocalAI:
    """The router, its Ollama provider, the monitor and the guard; call ``close`` when done."""
    ollama = OllamaProvider(settings.ollama_url, keep_alive=settings.ollama_keep_alive)
    monitor = HardwareMonitor(disk_path=settings.data_dir)
    registry = ModelRegistry()
    guard = ResourceGuard(registry, monitor, ollama.loaded)

    def stopped() -> bool:
        with engine.connect() as connection:
            return active_stop_id(connection) is not None

    router = LLMRouter(
        registry,
        {ollama.name: ollama},
        usage=UsageLog(engine),
        stopped=stopped,
        guard=guard.check,
    )
    return LocalAI(router=router, ollama=ollama, monitor=monitor, guard=guard)
