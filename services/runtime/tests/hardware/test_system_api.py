"""GET /api/system/status: real readings for the dashboard, or "unavailable" with null numbers."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.credentials import ApiKey, MemoryKeyStore
from syrion_runtime.hardware import GIB, HardwareReadError
from syrion_runtime.llm import OllamaProvider
from syrion_runtime.llm.registry import INSTRUCT_4B
from syrion_runtime.settings import Settings
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_api import BASE, _enroll, _login
from tests.hardware.fakes import FakeHardware, gpus


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"up": True, "loaded": [], "chats": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if not state["up"]:
            raise httpx2.ConnectError("refused", request=request)
        if request.url.path == "/api/version":
            return httpx2.Response(200, json={"version": "0.40.16"})
        if request.url.path == "/api/tags":
            return httpx2.Response(200, json={"models": [{"name": INSTRUCT_4B}]})
        if request.url.path == "/api/ps":
            return httpx2.Response(200, json={"models": state["loaded"]})
        state["chats"] += 1
        return httpx2.Response(500)

    def fake(url: str, **kwargs: Any) -> OllamaProvider:
        return OllamaProvider(url, transport=httpx2.MockTransport(handler), **kwargs)

    monkeypatch.setattr("syrion_runtime.llm.factory.OllamaProvider", fake)
    return state


@pytest.fixture
def api(settings: Settings, ollama: dict[str, Any]) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def signed_in(api: TestClient) -> TestClient:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return api


def _status(api: TestClient) -> dict[str, Any]:
    response = api.get("/api/system/status")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_needs_a_session(api: TestClient, ollama: dict[str, Any]) -> None:
    response = api.get("/api/system/status")
    assert response.status_code == 401
    assert response.json() == {"error": "unauthenticated"}


def test_readings_ollama_and_fits(signed_in: TestClient, ollama: dict[str, Any]) -> None:
    ollama["loaded"] = [{"name": "gemma3:4b", "size": 3 * GIB, "size_vram": 3 * GIB}]
    body = _status(signed_in)
    assert body["cpu"] == {"available": True, "reason": None, "percent": 12.5, "cores": 16}
    assert body["memory"]["available_bytes"] == 16 * GIB
    assert body["disk"] == {
        "available": True,
        "reason": None,
        "total_bytes": 1000 * GIB,
        "free_bytes": 500 * GIB,
    }
    gpu = body["gpu"]
    assert (gpu["available"], gpu["driver"]) == (True, "610.88")
    assert gpu["devices"][0]["memory_free_bytes"] == 6 * GIB
    assert gpu["devices"][0]["temperature_c"] == 50
    assert body["ollama"] == {
        "reachable": True,
        "version": "0.40.16",
        "detail": None,
        "loaded": [{"name": "gemma3:4b", "vram_bytes": 3 * GIB}],
    }
    models = {m["name"]: m for m in body["models"]}
    assert models[INSTRUCT_4B]["default"] is True
    assert models[INSTRUCT_4B]["installed"] is True
    assert models["gemma3:4b"]["loaded"] is True
    assert all(m["fits"] for m in models.values())
    assert ollama["chats"] == 0  # looking never loads a model


def test_unavailable_readings_have_null_numbers(
    signed_in: TestClient, ollama: dict[str, Any], hardware: FakeHardware
) -> None:
    hardware.gpu.status = HardwareReadError("no NVIDIA GPU was found")
    hardware.host.memory_status = RuntimeError(r"C:\private\detail")
    ollama["up"] = False
    body = _status(signed_in)
    assert body["gpu"] == {
        "available": False,
        "reason": "no NVIDIA GPU was found",
        "driver": None,
        "devices": [],
    }
    assert body["memory"] == {
        "available": False,
        "reason": "the reading failed (RuntimeError)",
        "total_bytes": None,
        "available_bytes": None,
    }
    assert "private" not in str(body)
    assert body["ollama"]["reachable"] is False
    assert body["ollama"]["loaded"] is None
    models = {m["name"]: m for m in body["models"]}
    assert models[INSTRUCT_4B]["installed"] is None
    assert not models[INSTRUCT_4B]["fits"]
    assert models[INSTRUCT_4B]["reason"].startswith("GPU memory cannot be checked")


def test_a_busy_gpu_shows_which_models_fit(signed_in: TestClient, hardware: FakeHardware) -> None:
    hardware.gpu.status = gpus(free_gib=3.5)
    models = {m["name"]: m for m in _status(signed_in)["models"]}
    assert models["gemma3:4b"]["fits"]
    assert not models[INSTRUCT_4B]["fits"]
    assert "needs about 4.11 GiB of VRAM" in models[INSTRUCT_4B]["reason"]


def test_cloud_models_show_their_key_state_and_use_nothing_here(
    signed_in: TestClient, hardware: FakeHardware, key_store: MemoryKeyStore
) -> None:
    hardware.gpu.status = gpus(free_gib=0.5)  # a full GPU doesn't matter to a cloud model
    key_store.set("gemini", ApiKey("AIza" + "g" * 35))
    models = {m["name"]: m for m in _status(signed_in)["models"]}
    groq, gemini = models["openai/gpt-oss-120b"], models["gemini-3.8-flash"]
    assert (groq["provider"], groq["cloud"], groq["installed"]) == ("groq", True, False)
    assert (gemini["provider"], gemini["cloud"], gemini["installed"]) == ("gemini", True, True)
    assert groq["fits"]
    assert gemini["fits"]
    assert not groq["default"]
    local = models[INSTRUCT_4B]
    assert (local["provider"], local["cloud"]) == ("ollama", False)
    assert (groq["free_tier_trains"], gemini["free_tier_trains"]) == (False, True)
    assert local["free_tier_trains"] is False
    assert "AIza" not in signed_in.get("/api/system/status").text
