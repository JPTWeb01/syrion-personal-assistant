"""The relay's address, its HTTP client, and the line between local and phone passkeys."""

from __future__ import annotations

import httpx2
import pytest
from sqlalchemy import Engine

from syrion_runtime.auth.service import AuthError
from syrion_runtime.credentials import Secret
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.config import RelayConfigError
from syrion_runtime.relay_client.http import RelayError, RelayHttp

from .conftest import World
from .support import RELAY, TOKEN, SimPhone

# -- config ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://Relay.Example.com", "https://relay.example.com"),
        ("https://relay.example.com/", "https://relay.example.com"),
        ("https://relay.example.com:443", "https://relay.example.com"),
        ("https://relay.example.com:8443", "https://relay.example.com:8443"),
    ],
)
def test_good_relay_addresses(url: str, expected: str) -> None:
    assert relay_config.check_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://relay.example.com",
        "https://localhost",
        "https://192.168.1.10",
        "https://user:pw@relay.example.com",
        "https://relay.example.com/api",
        "https://relay.example.com/?x=1",
        "https://relay.example.com/#x",
        "relay.example.com",
        "https://relay.example.com:99999",
    ],
)
def test_bad_relay_addresses(url: str) -> None:
    with pytest.raises(RelayConfigError):
        relay_config.check_url(url)


def test_off_until_enabled_and_off_again(engine: Engine) -> None:
    assert relay_config.load(engine) is None
    config = relay_config.enable(engine, None)
    assert config.url == relay_config.DEFAULT_URL
    assert relay_config.disable(engine) is True
    loaded = relay_config.load(engine)
    assert loaded is not None
    assert loaded.enabled is False
    assert relay_config.disable(engine) is False
    config = relay_config.enable(engine, None)  # keeps the address it had
    assert config.url == relay_config.DEFAULT_URL
    loaded = relay_config.load(engine)
    assert loaded is not None
    assert loaded.rp_id == "syrion.josepaulotimbang.com"
    assert loaded.origin == relay_config.DEFAULT_URL


def test_the_address_is_fixed_while_devices_are_paired(world: World) -> None:
    relay_config.enable(world.engine, RELAY)
    phone = SimPhone()
    world.pair(phone)
    with pytest.raises(RelayConfigError) as caught:
        relay_config.enable(world.engine, "https://other.example.com")
    assert caught.value.code == "devices_paired"
    relay_config.enable(world.engine, RELAY)  # the same address is fine
    world.devices.revoke(phone.device)
    assert relay_config.enable(world.engine, "https://other.example.com").enabled


# -- http -----------------------------------------------------------------------------------------


def _http(handler: object) -> RelayHttp:
    return RelayHttp(RELAY, Secret(TOKEN), transport=httpx2.MockTransport(handler))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("response", "code", "status"),
    [
        (httpx2.Response(401, json={"error": "unauthenticated"}), "unauthenticated", 401),
        (httpx2.Response(500, text="<html>oops</html>"), "http_error", 500),
        (httpx2.Response(302, headers={"location": "https://evil.example"}), "http_error", 302),
        (httpx2.Response(200, text="not json"), "bad_response", 200),
        (httpx2.Response(200, json=["a list"]), "bad_response", None),
        (httpx2.Response(200, json={"envelopes": "x"}), "bad_response", None),
        (httpx2.Response(429, json={"error": "x" * 100}), "x" * 64, 429),
    ],
)
def test_relay_refusals_become_codes(
    response: httpx2.Response, code: str, status: int | None
) -> None:
    http = _http(lambda request: response)
    with pytest.raises(RelayError) as caught:
        http.read_inbox()
    assert caught.value.code == code
    assert caught.value.status == status
    http.close()


@pytest.mark.parametrize(
    ("error", "code"),
    [(httpx2.ConnectTimeout, "timeout"), (httpx2.ConnectError, "unreachable")],
)
def test_network_failures_become_codes(error: type[Exception], code: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error("no", request=request)  # type: ignore[call-arg]

    http = _http(handler)
    with pytest.raises(RelayError) as caught:
        http.put_devices([])
    assert caught.value.code == code
    http.close()


def test_the_token_is_never_in_an_error() -> None:
    http = _http(lambda request: httpx2.Response(401, json={"error": "unauthenticated"}))
    with pytest.raises(RelayError) as caught:
        http.read_pairings()
    assert "AAECAwQ" not in str(caught.value)  # the start of TOKEN in base64url
    assert "AAECAwQ" not in repr(Secret(TOKEN))
    http.close()


# -- passkeys of two RP IDs -----------------------------------------------------------------------


def test_the_dashboard_lists_and_revokes_only_local_passkeys(world: World) -> None:
    paired = world.pair(SimPhone())
    [local] = world.local.list_passkeys()
    assert local.label == "Laptop"
    assert [p.id for p in world.remote.list_passkeys()] == [paired.passkey_id]
    # The phone's passkey does not count as a second local one, and can't be revoked from here.
    with pytest.raises(AuthError) as caught:
        world.local.revoke_passkey(local.id, keep_one=True)
    assert caught.value.code == "last_passkey"
    with pytest.raises(AuthError) as caught:
        world.local.revoke_passkey(paired.passkey_id, keep_one=False)
    assert caught.value.code == "not_found"
