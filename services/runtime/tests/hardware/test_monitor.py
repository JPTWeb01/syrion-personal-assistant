"""The hardware monitor: real readings or "unavailable" with a reason, never a guessed number."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from syrion_runtime.hardware import (
    GIB,
    CpuStatus,
    HardwareMonitor,
    HardwareReadError,
    NvmlGpus,
    PsutilHost,
    Unavailable,
)
from tests.hardware.fakes import FakeGpu, FakeHost, gpus


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _monitor(host: Any = None, gpu: Any = None, clock: Clock | None = None) -> HardwareMonitor:
    return HardwareMonitor(
        disk_path=Path("data"),
        host=host if host is not None else FakeHost(),
        gpu=gpu if gpu is not None else FakeGpu(),
        clock=clock or Clock(),
        wall_clock=lambda: 1_700_000_000.0,
    )


def test_snapshot_carries_every_reading() -> None:
    snapshot = _monitor().snapshot()
    assert snapshot.taken_at == 1_700_000_000.0
    assert snapshot.cpu == CpuStatus(12.5, 16)
    assert not isinstance(snapshot.memory, Unavailable)
    assert snapshot.memory.available_bytes == 16 * GIB
    assert snapshot.gpus == gpus()


def test_a_failed_reading_is_unavailable_and_the_rest_still_read() -> None:
    host = FakeHost(memory_status=HardwareReadError("RAM said no"))
    snapshot = _monitor(host, FakeGpu(HardwareReadError("no NVIDIA GPU was found"))).snapshot()
    assert snapshot.memory == Unavailable("RAM said no")
    assert snapshot.gpus == Unavailable("no NVIDIA GPU was found")
    assert snapshot.cpu == CpuStatus(12.5, 16)


def test_an_unexpected_error_is_unavailable_without_its_message() -> None:
    host = FakeHost(cpu_status=RuntimeError("C:\\secret\\path"))
    snapshot = _monitor(host).snapshot()
    assert snapshot.cpu == Unavailable("the reading failed (RuntimeError)")


def test_a_reader_that_could_not_start_makes_its_readings_unavailable() -> None:
    gone = Unavailable("nvidia-ml-py is not installed")
    snapshot = _monitor(gpu=gone).snapshot()
    assert snapshot.gpus == gone
    host_gone = Unavailable("psutil failed")
    snapshot = _monitor(host=host_gone).snapshot()
    assert snapshot.cpu == snapshot.memory == snapshot.disk == host_gone


def test_snapshots_are_cached_briefly() -> None:
    clock, host = Clock(), FakeHost()
    monitor = _monitor(host, clock=clock)
    first = monitor.snapshot()
    assert monitor.snapshot() is first
    assert host.reads == 1
    assert monitor.snapshot(fresh=True) is not first  # the guard asks for a fresh one
    clock.now += 2.0
    monitor.snapshot()
    assert host.reads == 3


def test_close_closes_the_gpu_reader() -> None:
    gpu = FakeGpu()
    _monitor(gpu=gpu).close()
    assert gpu.closed == 1
    _monitor(gpu=Unavailable("none")).close()  # nothing to close


# -- psutil, for real: it works on every OS the tests run on ---------------------------------------


def test_psutil_reads_this_machine(tmp_path: Path) -> None:
    host = PsutilHost()
    cpu = host.cpu()
    assert 0.0 <= cpu.percent <= 100.0
    assert cpu.cores >= 1
    memory = host.memory()
    assert 0 < memory.available_bytes <= memory.total_bytes
    disk = host.disk(tmp_path)
    assert 0 < disk.free_bytes <= disk.total_bytes


def test_psutil_disk_of_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(HardwareReadError, match="could not be read"):
        PsutilHost().disk(tmp_path / "missing")


# -- NVML, through a fake pynvml module -----------------------------------------------------------


class NVMLError(Exception):
    pass


def _fake_pynvml(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> dict[str, int]:
    calls = {"init": 0, "shutdown": 0}
    memory = types.SimpleNamespace(total=8 * GIB, used=2 * GIB, free=6 * GIB)

    def init() -> None:
        calls["init"] += 1

    def shutdown() -> None:
        calls["shutdown"] += 1

    def not_supported(*_: object) -> None:
        raise NVMLError("Not Supported")

    module = types.ModuleType("pynvml")
    values: dict[str, Any] = {
        "NVMLError": NVMLError,
        "NVML_TEMPERATURE_GPU": 0,
        "nvmlInit": init,
        "nvmlShutdown": shutdown,
        "nvmlSystemGetDriverVersion": lambda: "610.88",
        "nvmlDeviceGetCount": lambda: 1,
        "nvmlDeviceGetHandleByIndex": lambda index: f"handle{index}",
        "nvmlDeviceGetName": lambda _: "NVIDIA GeForce RTX 2070 SUPER",
        "nvmlDeviceGetMemoryInfo": lambda _: memory,
        "nvmlDeviceGetUtilizationRates": lambda _: types.SimpleNamespace(gpu=7),
        "nvmlDeviceGetTemperature": not_supported,
    }
    values.update(overrides)
    for name, value in values.items():
        setattr(module, name, value)
    monkeypatch.setitem(sys.modules, "pynvml", module)
    return calls


def test_nvml_reads_the_card_and_tolerates_unsupported_extras(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake_pynvml(monkeypatch)
    reader = NvmlGpus()
    status = reader.gpus()
    reader.gpus()
    assert calls["init"] == 1  # started once
    assert status.driver == "610.88"
    [card] = status.devices
    assert card.name == "NVIDIA GeForce RTX 2070 SUPER"
    assert (card.memory_free_bytes, card.memory_used_bytes) == (6 * GIB, 2 * GIB)
    assert card.utilization_percent == 7
    assert card.temperature_c is None  # not supported: not reported, not invented
    reader.close()
    reader.close()
    assert calls["shutdown"] == 1


def test_nvml_without_a_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise NVMLError("Driver Not Loaded")

    _fake_pynvml(monkeypatch, nvmlInit=fail)
    with pytest.raises(HardwareReadError, match="no NVIDIA driver could be used"):
        NvmlGpus().gpus()


def test_nvml_with_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_pynvml(monkeypatch, nvmlDeviceGetCount=lambda: 0)
    with pytest.raises(HardwareReadError, match="no NVIDIA GPU was found"):
        NvmlGpus().gpus()


def test_nvml_memory_failure_makes_the_gpu_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: object) -> None:
        raise NVMLError("GPU is lost")

    _fake_pynvml(monkeypatch, nvmlDeviceGetMemoryInfo=fail)
    with pytest.raises(HardwareReadError, match="GPU is lost"):
        NvmlGpus().gpus()


# -- the real GPU, only when asked: SYRION_HARDWARE_TESTS=1 on a PC with an NVIDIA card ------------


@pytest.mark.skipif(
    os.environ.get("SYRION_HARDWARE_TESTS") != "1",
    reason="set SYRION_HARDWARE_TESTS=1 to read the GPU",
)
def test_nvml_reads_the_real_card() -> None:
    reader = NvmlGpus()
    try:
        status = reader.gpus()
    finally:
        reader.close()
    assert status.devices
    for card in status.devices:
        assert card.memory_total_bytes > 0
        assert 0 <= card.memory_free_bytes <= card.memory_total_bytes
