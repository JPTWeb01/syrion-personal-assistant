"""GET /api/usage/cloud (ADR-0023): real counts from the ledger, for a signed-in owner only."""

from __future__ import annotations

from fastapi.testclient import TestClient

from syrion_runtime.llm import ModelRegistry
from syrion_runtime.tools.cloud_usage import CloudUsageLedger
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_api import _enroll, _login

URL = "/api/usage/cloud"
GROQ = "openai/gpt-oss-120b"


def _signed_in(client: TestClient) -> None:
    device = SoftAuthenticator()
    _enroll(client, device)
    assert _login(client, device).status_code == 200


def test_usage_needs_a_session(client: TestClient) -> None:
    assert client.get(URL).status_code == 401


def test_usage_is_none_yet_then_real_counts(client: TestClient) -> None:
    _signed_in(client)
    empty = client.get(URL)
    assert empty.status_code == 200, empty.text
    body = empty.json()
    assert body["tier"] == "free"
    assert [m["model"] for m in body["models"]] == [
        GROQ,
        "openai/gpt-oss-20b",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
    ]
    groq = body["models"][0]
    assert groq["last_24h"]["requests"] == 0
    assert groq["requests_left"] == 900
    assert groq["tokens_left"] == 180_000
    assert groq["next_free_at"] is None
    assert groq["limits"]["free_requests_per_day"] == 1000
    assert groq["limits"]["changed"] is False
    assert body["models"][3]["limits"]["daily_requests"] == 18
    assert body["models"][3]["tokens_left"] is None

    ledger: CloudUsageLedger = client.app.state.cloud_usage  # type: ignore[attr-defined]
    estimate = {"prompt_tokens": 40, "max_reply_tokens": 10, "paid_cost_micro_usd": 9}
    ledger.reserve(ModelRegistry().get(GROQ), "a" * 64, estimate)
    groq = client.get(URL).json()["models"][0]
    assert groq["last_24h"] == {
        "requests": 1,
        "tokens": 50,
        "failed": 0,
        "rate_limited": 0,
        "paid_equivalent_micro_usd": 9,
        "charged_micro_usd": 0,
    }
    assert groq["requests_left"] == 899
    assert groq["tokens_left"] == 179_950
    assert groq["next_free_at"] is not None


def test_usage_is_read_only(client: TestClient) -> None:
    _signed_in(client)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)(URL).status_code in (403, 405)
