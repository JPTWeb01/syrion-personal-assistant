"""Build the AI pieces the runtime and the CLI use: Ollama with the hardware monitor and the
resource guard in front of it (ADR-0019), and the cloud providers (ADR-0021). Without a cloud gate
the router refuses every cloud model; the runtime passes the gate that checks the owner's approval
of each request (ADR-0022), the CLI passes none."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine

from syrion_runtime import credentials
from syrion_runtime.gateway.stop import active_stop_id
from syrion_runtime.hardware import HardwareMonitor
from syrion_runtime.llm.gemini_provider import GeminiProvider
from syrion_runtime.llm.groq_provider import GroqProvider
from syrion_runtime.llm.guard import ResourceGuard
from syrion_runtime.llm.ollama import OllamaProvider
from syrion_runtime.llm.registry import ModelRegistry
from syrion_runtime.llm.router import CloudGate, LLMRouter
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


def create_local_ai(
    settings: Settings, engine: Engine, *, cloud_gate: CloudGate | None = None
) -> LocalAI:
    """The router, its Ollama provider, the monitor and the guard; call ``close`` when done."""
    ollama = OllamaProvider(settings.ollama_url, keep_alive=settings.ollama_keep_alive)
    monitor = HardwareMonitor(disk_path=settings.data_dir)
    registry = ModelRegistry()
    guard = ResourceGuard(registry, monitor, ollama.loaded)

    def stopped() -> bool:
        with engine.connect() as connection:
            return active_stop_id(connection) is not None

    keys = credentials.default_key_store()  # through the module, so tests can replace it
    groq, gemini = GroqProvider(keys), GeminiProvider(keys)
    router = LLMRouter(
        registry,
        {ollama.name: ollama, groq.name: groq, gemini.name: gemini},
        usage=UsageLog(engine),
        stopped=stopped,
        guard=guard.check,
        cloud_gate=cloud_gate,
    )
    return LocalAI(router=router, ollama=ollama, monitor=monitor, guard=guard)
