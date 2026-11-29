"""What this PC has free right now: CPU, RAM, disk and the NVIDIA GPU (ADR-0019).

Every reading is measured or reported as unavailable with a reason. Nothing is estimated or filled
in, so the dashboard never shows a number that was not read from the machine (ROADMAP Phase 3).
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

GIB = 1024**3


class HardwareReadError(Exception):
    """A reading could not be taken; the message says why, for the owner."""


@dataclass(frozen=True, slots=True)
class Unavailable:
    reason: str


@dataclass(frozen=True, slots=True)
class CpuStatus:
    percent: float
    cores: int


@dataclass(frozen=True, slots=True)
class MemoryStatus:
    total_bytes: int
    available_bytes: int


@dataclass(frozen=True, slots=True)
class DiskStatus:
    path: str
    total_bytes: int
    free_bytes: int


@dataclass(frozen=True, slots=True)
class GpuStatus:
    index: int
    name: str
    memory_total_bytes: int
    memory_used_bytes: int
    memory_free_bytes: int
    # Not every card or driver reports these; None means it did not.
    utilization_percent: int | None = None
    temperature_c: int | None = None


@dataclass(frozen=True, slots=True)
class GpusStatus:
    driver: str | None
    devices: tuple[GpuStatus, ...]


@dataclass(frozen=True, slots=True)
class SystemSnapshot:
    taken_at: float  # time.time()
    cpu: CpuStatus | Unavailable
    memory: MemoryStatus | Unavailable
    disk: DiskStatus | Unavailable
    gpus: GpusStatus | Unavailable


class HostReader(Protocol):
    def cpu(self) -> CpuStatus: ...

    def memory(self) -> MemoryStatus: ...

    def disk(self, path: Path) -> DiskStatus: ...


class GpuReader(Protocol):
    def gpus(self) -> GpusStatus: ...

    def close(self) -> None: ...


# -- psutil ---------------------------------------------------------------------------------------


class PsutilHost:
    """CPU, RAM and disk through psutil."""

    # psutil measures CPU use between two calls; a first call has nothing to compare with.
    _MIN_SAMPLE_S = 0.25

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        import psutil

        self._psutil = psutil
        self._clock = clock
        psutil.cpu_percent(interval=None)
        self._primed_at = clock()

    def cpu(self) -> CpuStatus:
        waited = self._clock() - self._primed_at
        interval = self._MIN_SAMPLE_S if waited < self._MIN_SAMPLE_S else None
        percent = float(self._psutil.cpu_percent(interval=interval))
        cores = self._psutil.cpu_count(logical=True)
        if not isinstance(cores, int):
            raise HardwareReadError("the number of CPU cores could not be read")
        return CpuStatus(percent=percent, cores=cores)

    def memory(self) -> MemoryStatus:
        memory = self._psutil.virtual_memory()
        return MemoryStatus(total_bytes=int(memory.total), available_bytes=int(memory.available))

    def disk(self, path: Path) -> DiskStatus:
        try:
            usage = self._psutil.disk_usage(str(path))
        except OSError as error:
            raise HardwareReadError(f"{path} could not be read ({error.strerror})") from None
        return DiskStatus(path=str(path), total_bytes=int(usage.total), free_bytes=int(usage.free))


# -- NVML ------------------------------------------------------------------------------------------


class NvmlGpus:
    """NVIDIA GPUs through NVML, the library that ships with the driver (nvidia-ml-py)."""

    def __init__(self) -> None:
        import pynvml

        self._nvml = pynvml
        self._ready = False
        self._lock = threading.Lock()

    def _start(self) -> None:
        if self._ready:
            return
        try:
            self._nvml.nvmlInit()
        except self._nvml.NVMLError as error:
            raise HardwareReadError(f"no NVIDIA driver could be used ({error})") from None
        self._ready = True

    def close(self) -> None:
        with self._lock:
            if self._ready:
                self._ready = False
                with contextlib.suppress(self._nvml.NVMLError):
                    self._nvml.nvmlShutdown()

    def _optional(self, read: Callable[..., object], *args: object, field: str = "") -> int | None:
        """A reading some cards or drivers do not support: None when it is not reported."""
        try:
            value = read(*args)
        except self._nvml.NVMLError:
            return None
        if field:
            value = getattr(value, field, None)
        return value if isinstance(value, int) and value >= 0 else None

    def gpus(self) -> GpusStatus:
        nvml = self._nvml
        sensor = nvml.NVML_TEMPERATURE_GPU
        with self._lock:
            self._start()
            try:
                driver = nvml.nvmlSystemGetDriverVersion()
                devices = []
                for index in range(nvml.nvmlDeviceGetCount()):
                    handle = nvml.nvmlDeviceGetHandleByIndex(index)
                    memory = nvml.nvmlDeviceGetMemoryInfo(handle)
                    devices.append(
                        GpuStatus(
                            index=index,
                            name=str(nvml.nvmlDeviceGetName(handle)),
                            memory_total_bytes=int(memory.total),
                            memory_used_bytes=int(memory.used),
                            memory_free_bytes=int(memory.free),
                            utilization_percent=self._optional(
                                nvml.nvmlDeviceGetUtilizationRates, handle, field="gpu"
                            ),
                            temperature_c=self._optional(
                                nvml.nvmlDeviceGetTemperature, handle, sensor
                            ),
                        )
                    )
            except nvml.NVMLError as error:
                raise HardwareReadError(f"the GPU could not be read ({error})") from None
        if not devices:
            raise HardwareReadError("no NVIDIA GPU was found")
        return GpusStatus(driver=str(driver) if driver else None, devices=tuple(devices))


# -- the monitor -----------------------------------------------------------------------------------


def _read[T](read: Callable[[], T]) -> T | Unavailable:
    try:
        return read()
    except HardwareReadError as error:
        return Unavailable(str(error))
    except Exception as error:  # noqa: BLE001 - a broken reading is shown as unavailable, never guessed
        return Unavailable(f"the reading failed ({type(error).__name__})")


def _default_gpu() -> GpuReader | Unavailable:
    try:
        return NvmlGpus()
    except ImportError:
        return Unavailable("nvidia-ml-py is not installed")


@dataclass
class HardwareMonitor:
    """Readings cached for ``ttl_s`` so a dashboard that polls costs almost nothing."""

    disk_path: Path
    host: HostReader | Unavailable = field(default_factory=PsutilHost)
    gpu: GpuReader | Unavailable = field(default_factory=_default_gpu)
    ttl_s: float = 2.0
    clock: Callable[[], float] = time.monotonic
    wall_clock: Callable[[], float] = time.time
    _cached: SystemSnapshot | None = field(default=None, init=False, repr=False)
    _cached_at: float = field(default=0.0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def snapshot(self, *, fresh: bool = False) -> SystemSnapshot:
        with self._lock:
            now = self.clock()
            if not fresh and self._cached is not None and now - self._cached_at < self.ttl_s:
                return self._cached
            host, gpu = self.host, self.gpu
            snapshot = SystemSnapshot(
                taken_at=self.wall_clock(),
                cpu=host if isinstance(host, Unavailable) else _read(host.cpu),
                memory=host if isinstance(host, Unavailable) else _read(host.memory),
                disk=host
                if isinstance(host, Unavailable)
                else _read(lambda: host.disk(self.disk_path)),
                gpus=gpu if isinstance(gpu, Unavailable) else _read(gpu.gpus),
            )
            self._cached, self._cached_at = snapshot, now
            return snapshot

    def close(self) -> None:
        if not isinstance(self.gpu, Unavailable):
            self.gpu.close()
