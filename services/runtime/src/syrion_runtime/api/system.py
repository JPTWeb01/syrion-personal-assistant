"""System status over HTTP for the dashboard panel (ADR-0019). Needs a dashboard session.

Every value is a reading from this PC or Ollama. When a reading could not be taken, its section says
``available: false`` with the reason and its numbers are null, so the dashboard can only show
"Unavailable", never a made-up figure (ROADMAP Phase 3 exit).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, CurrentSession
from syrion_runtime.hardware import Unavailable
from syrion_runtime.llm.factory import LocalAI
from syrion_runtime.sources import SOURCES, Sources


class CpuReading(BaseModel):
    available: bool
    reason: str | None = None
    percent: float | None = None
    cores: int | None = None


class MemoryReading(BaseModel):
    available: bool
    reason: str | None = None
    total_bytes: int | None = None
    available_bytes: int | None = None


class DiskReading(BaseModel):
    available: bool
    reason: str | None = None
    total_bytes: int | None = None
    free_bytes: int | None = None


class GpuDevice(BaseModel):
    index: int
    name: str
    memory_total_bytes: int
    memory_used_bytes: int
    memory_free_bytes: int
    utilization_percent: int | None
    temperature_c: int | None


class GpuReading(BaseModel):
    available: bool
    reason: str | None = None
    driver: str | None = None
    devices: list[GpuDevice] = []


class LoadedModelResponse(BaseModel):
    name: str
    vram_bytes: int


class OllamaStatus(BaseModel):
    reachable: bool
    version: str | None
    detail: str | None
    # None when Ollama could not be asked what it has loaded.
    loaded: list[LoadedModelResponse] | None


class ModelFit(BaseModel):
    name: str
    role: str
    provider: str
    # A cloud model (ADR-0021) runs elsewhere: ``installed`` means its API key is set, and it
    # always fits. Every request to one needs the owner's approval (ADR-0022), and a free tier
    # that may train on requests only gets content the owner marks as containing nothing private.
    cloud: bool
    free_tier_trains: bool
    default: bool
    installed: bool | None
    loaded: bool
    fits: bool
    reason: str
    # A cloud provider switched off in Settings -> Sources (ADR-0029); the chat hides its models.
    switched_off: bool = False


class SystemStatusResponse(BaseModel):
    taken_at: int
    cpu: CpuReading
    memory: MemoryReading
    disk: DiskReading
    gpu: GpuReading
    ollama: OllamaStatus
    models: list[ModelFit]


def _provider_on(request: Request, provider: str) -> bool:
    sources: Sources | None = getattr(request.app.state, "sources", None)
    return sources is not None and provider in SOURCES and sources.enabled(provider)


def _local_ai(request: Request) -> LocalAI:
    local: LocalAI = request.app.state.local_ai
    return local


Local = Annotated[LocalAI, Depends(_local_ai)]

router = APIRouter(prefix="/api/system", responses=ERRORS)


@router.get("/status", operation_id="getSystemStatus", response_model=SystemStatusResponse)
def system_status(request: Request, _: CurrentSession, local: Local) -> SystemStatusResponse:
    snapshot = local.monitor.snapshot()
    cpu, memory, disk, gpus = snapshot.cpu, snapshot.memory, snapshot.disk, snapshot.gpus
    health = local.router.health()["ollama"]
    loaded = local.guard.loaded_now() if health.ok else None
    fits = local.guard.assess_all()
    return SystemStatusResponse(
        taken_at=int(snapshot.taken_at),
        cpu=CpuReading(available=False, reason=cpu.reason)
        if isinstance(cpu, Unavailable)
        else CpuReading(available=True, percent=cpu.percent, cores=cpu.cores),
        memory=MemoryReading(available=False, reason=memory.reason)
        if isinstance(memory, Unavailable)
        else MemoryReading(
            available=True,
            total_bytes=memory.total_bytes,
            available_bytes=memory.available_bytes,
        ),
        disk=DiskReading(available=False, reason=disk.reason)
        if isinstance(disk, Unavailable)
        else DiskReading(available=True, total_bytes=disk.total_bytes, free_bytes=disk.free_bytes),
        gpu=GpuReading(available=False, reason=gpus.reason)
        if isinstance(gpus, Unavailable)
        else GpuReading(
            available=True,
            driver=gpus.driver,
            devices=[
                GpuDevice(
                    index=d.index,
                    name=d.name,
                    memory_total_bytes=d.memory_total_bytes,
                    memory_used_bytes=d.memory_used_bytes,
                    memory_free_bytes=d.memory_free_bytes,
                    utilization_percent=d.utilization_percent,
                    temperature_c=d.temperature_c,
                )
                for d in gpus.devices
            ],
        ),
        ollama=OllamaStatus(
            reachable=health.ok,
            version=health.version,
            detail=health.detail or None,
            loaded=None
            if loaded is None
            else [LoadedModelResponse(name=m.name, vram_bytes=m.vram_bytes) for m in loaded],
        ),
        models=[
            ModelFit(
                name=m.spec.name,
                role=m.spec.role,
                provider=m.spec.provider,
                cloud=m.spec.cloud,
                free_tier_trains=m.spec.free_tier_trains,
                default=m.default,
                installed=m.installed,
                loaded=fits[m.spec.name].loaded,
                fits=fits[m.spec.name].ok,
                reason=fits[m.spec.name].reason,
                switched_off=m.spec.cloud and not _provider_on(request, m.spec.provider),
            )
            for m in local.router.models()
        ],
    )


def install(app: FastAPI) -> None:
    app.include_router(router)
