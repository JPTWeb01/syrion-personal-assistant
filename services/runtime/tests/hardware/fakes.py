"""Fake hardware readers, so no test depends on, or touches, the real GPU of this machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from syrion_runtime.hardware import (
    GIB,
    CpuStatus,
    DiskStatus,
    GpusStatus,
    GpuStatus,
    MemoryStatus,
)


def gpus(free_gib: float = 6.0, total_gib: float = 8.0) -> GpusStatus:
    free = int(free_gib * GIB)
    total = int(total_gib * GIB)
    card = GpuStatus(
        0, "Fake RTX", total, total - free, free, utilization_percent=3, temperature_c=50
    )
    return GpusStatus(driver="610.88", devices=(card,))


def _give[T](value: T | Exception) -> T:
    if isinstance(value, Exception):
        raise value
    return value


@dataclass
class FakeHost:
    cpu_status: CpuStatus | Exception = field(default_factory=lambda: CpuStatus(12.5, 16))
    memory_status: MemoryStatus | Exception = field(
        default_factory=lambda: MemoryStatus(48 * GIB, 16 * GIB)
    )
    disk_status: DiskStatus | Exception = field(
        default_factory=lambda: DiskStatus("D", 1000 * GIB, 500 * GIB)
    )
    reads: int = 0

    def cpu(self) -> CpuStatus:
        self.reads += 1
        return _give(self.cpu_status)

    def memory(self) -> MemoryStatus:
        return _give(self.memory_status)

    def disk(self, path: Path) -> DiskStatus:
        return _give(self.disk_status)


@dataclass
class FakeGpu:
    status: GpusStatus | Exception = field(default_factory=gpus)
    closed: int = 0

    def gpus(self) -> GpusStatus:
        return _give(self.status)

    def close(self) -> None:
        self.closed += 1


@dataclass
class FakeHardware:
    """What the autouse fixture installs in the factory; tests change it to shape the PC."""

    host: FakeHost = field(default_factory=FakeHost)
    gpu: FakeGpu = field(default_factory=FakeGpu)
