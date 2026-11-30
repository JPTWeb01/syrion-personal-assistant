"""``syrion models`` and ``syrion ask`` against a fake Ollama, through the real router factory."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.hardware import GIB, HardwareReadError
from syrion_runtime.llm import OllamaProvider
from syrion_runtime.llm.registry import INSTRUCT_4B
from syrion_runtime.settings import Settings
from tests.hardware.fakes import FakeHardware, gpus

DONE = {"done": True, "done_reason": "stop", "prompt_eval_count": 9, "eval_count": 2}


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fake Ollama; tests change ``state`` to make it misbehave."""
    state: dict[str, Any] = {
        "up": True,
        "bodies": [],
        "lines": [{"message": {"content": "hi!"}}],
        "loaded": [],
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        if not state["up"]:
            raise httpx2.ConnectError("refused", request=request)
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={"version": "0.40.16"})
        if request.url.path == "/api/tags":
            return httpx2.Response(200, json={"models": [{"name": INSTRUCT_4B}]})
        if request.url.path == "/api/ps":
            return httpx2.Response(200, json={"models": state["loaded"]})
        state["bodies"].append(json.loads(request.content))
        lines = [*state["lines"], DONE]
        return httpx2.Response(200, content=b"".join(json.dumps(x).encode() + b"\n" for x in lines))

    def fake(url: str, **kwargs: Any) -> OllamaProvider:
        return OllamaProvider(url, transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr("syrion_runtime.llm.factory.OllamaProvider", fake)
    return state


def _usage(data_dir: Path) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(data_dir / "syrion.db")) as db:
        query = "SELECT model, outcome, error_code, prompt_tokens FROM llm_usage"
        return db.execute(query).fetchall()


def test_models_lists_registry_and_install_state(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["models"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Ollama 0.40.16 at http://127.0.0.1:11434" in out
    rows = [line for line in out.splitlines() if line.startswith(("qwen", "gemma"))]
    lines = {line.split()[0]: line for line in rows}
    assert "(default)" in lines[INSTRUCT_4B]
    assert " yes " in lines[INSTRUCT_4B]
    assert " NO " in lines["qwen3:8b"]
    assert "ollama pull qwen3:4b qwen3:8b gemma3:4b" in out
    assert "FITS NOW" in out
    assert "Does not fit now" not in out  # 6 GiB free: every model fits


def test_models_shows_which_models_do_not_fit(
    data_dir: Path,
    ollama: dict[str, Any],
    hardware: FakeHardware,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hardware.gpu.status = gpus(free_gib=4.5)
    assert main(["models"]) == EXIT_OK
    out = capsys.readouterr().out
    lines = {line.split()[0]: line for line in out.splitlines() if line.startswith("qwen3:")}
    fits_column = 6  # model, "this PC", context, tools, installed, fits now
    assert lines[INSTRUCT_4B].split()[fits_column] == "yes"
    assert lines["qwen3:8b"].split()[fits_column] == "NO"
    assert "qwen3:8b: needs about 5.70 GiB of VRAM" in out
    assert "only 4.50 GiB is free" in out


def test_models_when_ollama_is_down(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ollama["up"] = False
    assert main(["models"]) == EXIT_UNAVAILABLE
    out = capsys.readouterr().out
    assert "not reachable" in out
    assert " ? " in out


def test_ask_streams_the_reply_and_records_usage(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ask", "hello there"]) == EXIT_OK
    captured = capsys.readouterr()
    assert captured.out.strip() == "hi!"
    assert f"[{INSTRUCT_4B} on ollama]" in captured.err
    assert "[9 + 2 tokens" in captured.err
    assert ollama["bodies"][0]["messages"] == [{"role": "user", "content": "hello there"}]
    assert _usage(data_dir) == [(INSTRUCT_4B, "ok", None, 9)]


def test_ask_hides_reasoning_unless_think(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ollama["lines"] = [{"message": {"thinking": "secret steps"}}, {"message": {"content": "42"}}]
    assert main(["ask", "q", "--model", "qwen3:4b"]) == EXIT_OK
    captured = capsys.readouterr()
    assert captured.out.strip() == "42"
    assert "secret steps" not in captured.err
    assert "(thinking...)" in captured.err
    assert ollama["bodies"][0]["think"] is True
    assert main(["ask", "q", "--model", "qwen3:4b", "--think"]) == EXIT_OK
    assert "Thinking: secret steps" in capsys.readouterr().err


def test_ask_refuses_a_capability_the_model_lacks(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ask", "q", "--model", "gemma3:4b", "--think"]) == EXIT_UNAVAILABLE
    assert "capability_missing" in capsys.readouterr().err
    assert ollama["bodies"] == []


def test_ask_unknown_model(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ask", "q", "--model", "llama3.1:latest"]) == EXIT_UNAVAILABLE
    assert "unknown_model" in capsys.readouterr().err


def test_ask_refuses_while_the_emergency_stop_is_on(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["stop", "--reason", "testing"]) == EXIT_OK
    capsys.readouterr()
    assert main(["ask", "q"]) == EXIT_UNAVAILABLE
    assert "stopped" in capsys.readouterr().err
    assert ollama["bodies"] == []


def test_ask_when_ollama_is_down_after_retries(
    data_dir: Path,
    ollama: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("syrion_runtime.llm.router.time.sleep", lambda _: None)
    ollama["up"] = False
    assert main(["ask", "q"]) == EXIT_UNAVAILABLE
    assert "unavailable" in capsys.readouterr().err
    assert _usage(data_dir) == [(INSTRUCT_4B, "error", "unavailable", 0)]


def test_ask_overlong_text_is_not_sent(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ask", "x" * 200_001]) == EXIT_BROKEN
    assert "Not sent" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url", ["http://localhost:11434", "http://10.0.0.5:11434", "https://127.0.0.1:11434"]
)
def test_settings_refuse_a_non_loopback_ollama(tmp_path: Path, url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        Settings(data_dir=tmp_path, ollama_url=url)


def test_settings_keep_alive_format(tmp_path: Path) -> None:
    assert Settings(data_dir=tmp_path, ollama_keep_alive="0").ollama_keep_alive == "0"
    with pytest.raises(ValueError, match="ollama_keep_alive"):
        Settings(data_dir=tmp_path, ollama_keep_alive="-1")


# -- the resource guard and syrion system (ADR-0019) ----------------------------------------------


def test_ask_is_refused_when_the_model_does_not_fit(
    data_dir: Path,
    ollama: dict[str, Any],
    hardware: FakeHardware,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hardware.gpu.status = gpus(free_gib=3.5)  # gemma3:4b needs 3.2 GiB, the default 4.11 GiB
    assert main(["ask", "q"]) == EXIT_UNAVAILABLE
    err = capsys.readouterr().err
    assert "insufficient_resources" in err
    assert "gemma3:4b" in err  # named as fitting, never used instead (ADR-0009)
    assert ollama["bodies"] == []
    assert _usage(data_dir) == []


def test_ask_is_refused_when_the_gpu_cannot_be_read(
    data_dir: Path,
    ollama: dict[str, Any],
    hardware: FakeHardware,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hardware.gpu.status = HardwareReadError("no NVIDIA driver could be used")
    assert main(["ask", "q"]) == EXIT_UNAVAILABLE
    err = capsys.readouterr().err
    assert "GPU memory cannot be checked: no NVIDIA driver could be used" in err
    assert ollama["bodies"] == []


def test_ask_to_a_loaded_model_needs_no_room(
    data_dir: Path,
    ollama: dict[str, Any],
    hardware: FakeHardware,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hardware.gpu.status = gpus(free_gib=0.5)
    ollama["loaded"] = [{"name": INSTRUCT_4B, "size": 4 * GIB, "size_vram": 4 * GIB}]
    assert main(["ask", "q"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "hi!"


def test_system_prints_real_readings_and_fits(
    data_dir: Path, ollama: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ollama["loaded"] = [{"name": "gemma3:4b", "size": 3 * GIB, "size_vram": 3 * GIB}]
    assert main(["system"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "CPU      12% in use, 16 logical cores" in out
    assert "RAM      16.0 GiB free of 48.0 GiB" in out
    assert "Disk     500.0 GiB free of 1000.0 GiB" in out
    assert "GPU 0    Fake RTX, driver 610.88" in out
    assert "VRAM 6.0 GiB free of 8.0 GiB (2.0 GiB used), load 3%, 50 C" in out
    assert "Ollama   0.40.16, loaded: gemma3:4b (3.0 GiB VRAM)" in out
    assert "loaded" in next(line for line in out.splitlines() if line.startswith("gemma3:4b"))


def test_system_says_unavailable_instead_of_numbers(
    data_dir: Path,
    ollama: dict[str, Any],
    hardware: FakeHardware,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hardware.gpu.status = HardwareReadError("no NVIDIA GPU was found")
    hardware.host.cpu_status = RuntimeError("boom")
    ollama["up"] = False
    assert main(["system"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "GPU      unavailable: no NVIDIA GPU was found" in out
    assert "CPU      unavailable: the reading failed (RuntimeError)" in out
    assert "RAM      16.0 GiB free" in out  # the other readings are still shown
    assert "Ollama   not reachable" in out
