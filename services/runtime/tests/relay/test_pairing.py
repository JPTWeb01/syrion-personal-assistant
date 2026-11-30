"""Pairing through the relay (ADR-0025): a sealed request, a code typed on the PC and a local
passkey."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from syrion_runtime.audit import iter_events
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import PairingSecret
from syrion_runtime.relay_client.pairing import PAIRING_TTL, PairingError, device_secret_name
from syrion_runtime.storage.models import Passkey, RelayDevice

from .conftest import World
from .support import RELAY, SimPhone


def _events(world: World) -> list[Any]:
    with world.engine.connect() as connection:
        return list(iter_events(connection))


def _types(world: World) -> list[str]:
    return [event.type for event in _events(world)]


def _device_rows(world: World) -> list[Any]:
    with world.engine.connect() as connection:
        return list(connection.execute(select(RelayDevice)).all())


def test_a_phone_pairs_and_both_sides_get_the_same_keys(world: World) -> None:
    phone = SimPhone("Pixel 9")
    status = world.pairing.start()
    assert status.state == "waiting"
    assert status.url is not None
    assert status.url.startswith(f"{RELAY}/pair#")
    assert status.expires_at == world.now + PAIRING_TTL

    world.relay.phone_pairs(*phone.scan(status.url))
    world.poll()
    reply = world.reply_for(phone)
    assert reply["stage"] == "key"
    status = world.pairing.status()
    assert status.state == "confirm"
    assert status.url is None  # the secret is not shown again
    assert status.label == "Pixel 9"
    assert status.device == phone.device

    paired = world.confirm(phone.code())
    assert paired.device == phone.device
    assert paired.label == "Pixel 9"
    world.poll()
    assert world.reply_for(phone)["stage"] == "paired"

    keys = world.devices.keys(phone.device)
    assert keys is not None
    assert keys == phone.keys
    [row] = _device_rows(world)
    assert row.public_key == phone.public
    assert row.passkey_id == paired.passkey_id
    # The relay learns the phone's device id and passkey, and nothing else.
    assert world.relay.devices == [phone.device]
    assert world.relay.credentials is not None
    assert len(world.relay.credentials) == 1
    event = _events(world)[-1]
    assert event.type == "relay.device_paired"
    assert event.data == {"device": phone.device, "passkey": paired.passkey_id, "label": "Pixel 9"}


def test_a_wrong_code_refuses_the_pairing_for_good(world: World) -> None:
    phone = SimPhone()
    world.request_pairing(phone)
    world.reply_for(phone)
    wrong = "000000" if phone.code() != "000000" else "111111"
    with pytest.raises(PairingError) as caught:
        world.confirm(wrong)
    assert caught.value.code == "code_mismatch"
    assert world.pairing.status().state == "refused"
    assert world.pairing.status().reason == "code_mismatch"
    # One attempt only: the right code is no use now.
    with pytest.raises(PairingError) as caught:
        world.pairing.confirm(phone.code(), {})
    assert caught.value.code == "wrong_state"
    world.poll()
    assert world.reply_for(phone)["stage"] == "refused"
    assert _device_rows(world) == []
    assert world.secrets.get(device_secret_name(phone.device)) is None
    assert "relay.pair_refused" in _types(world)


def test_a_failed_passkey_check_stores_nothing_and_can_be_retried(world: World) -> None:
    phone = SimPhone()
    world.request_pairing(phone)
    world.reply_for(phone)
    options = world.pairing.confirm_options()
    bad = world.laptop.login(options, challenge=crypto.b64url(b"\0" * 32))
    with pytest.raises(PairingError) as caught:
        world.pairing.confirm(phone.code(), bad)
    assert caught.value.code == "verification_failed"
    assert _device_rows(world) == []
    assert world.secrets.get(device_secret_name(phone.device)) is None
    assert world.pairing.status().state == "confirm"
    world.confirm(phone.code())
    assert len(_device_rows(world)) == 1


def test_a_request_sealed_with_another_secret_is_refused(world: World) -> None:
    status = world.pairing.start()
    assert status.url is not None
    phone = SimPhone()
    pair_id, _ = phone.scan(status.url)
    # A relay that forges the request can't make the MAC without the secret.
    forged = PairingSecret.new().seal("request", {"v": 1})
    world.relay.phone_pairs(pair_id, forged)
    world.poll()
    assert world.pairing.status().state == "refused"
    assert world.pairing.status().reason == "bad_request:forged"
    assert world.reply_for(phone)["stage"] == "refused"


def test_a_key_swapped_after_registration_is_refused(world: World) -> None:
    """The passkey is registered over a challenge bound to the phone's key, so another key fails."""
    status = world.pairing.start()
    assert status.url is not None
    _, other = crypto.new_key_pair()
    world.relay.phone_pairs(*SimPhone().scan(status.url, device_public=other))
    world.poll()
    assert world.pairing.status().state == "refused"
    assert (world.pairing.status().reason or "").startswith("bad_request:")


@pytest.mark.parametrize(
    "change",
    [
        {"v": 2},
        {"label": ""},
        {"label": "x" * 65},
        {"label": "bad\nlabel"},
        {"extra": True},
        {"device_pub": "AAAA"},
    ],
)
def test_a_malformed_request_is_refused(world: World, change: dict[str, Any]) -> None:
    status = world.pairing.start()
    assert status.url is not None
    phone = SimPhone()
    pair_id, blob = phone.scan(status.url)
    assert phone.secret is not None
    request = phone.secret.open("request", blob)
    request.update(change)
    world.relay.phone_pairs(pair_id, phone.secret.seal("request", request))
    world.poll()
    status = world.pairing.status()
    assert status.state == "refused"
    assert (status.reason or "").startswith("bad_request:")


def test_a_pairing_expires_after_ten_minutes(world: World) -> None:
    phone = SimPhone()
    world.request_pairing(phone)
    world.clock.advance(seconds=PAIRING_TTL)
    assert world.pairing.status().state is None
    with pytest.raises(PairingError) as caught:
        world.pairing.confirm_options()
    assert caught.value.code == "no_pairing"
    world.poll()
    assert world.relay.pairings == {}  # an expired pairing is deleted from the relay


def test_cancel_tells_the_phone_and_pairs_nothing(world: World) -> None:
    phone = SimPhone()
    world.request_pairing(phone)
    world.pairing.cancel()
    assert world.pairing.status().reason == "cancelled"
    world.poll()
    assert world.reply_for(phone)["stage"] == "refused"
    world.pairing.cancel()  # a second cancel clears it
    assert world.pairing.status().state is None
    assert _device_rows(world) == []


def test_pairings_that_are_not_ours_are_deleted(world: World) -> None:
    world.relay.phone_pairs("ab" * 16, "junk")
    world.poll()
    assert world.relay.pairings == {}
    world.pairing.start()
    world.relay.phone_pairs("cd" * 16, "junk")
    world.poll()
    assert world.relay.pairings == {}
    assert world.pairing.status().state == "waiting"


def test_a_new_pairing_replaces_the_pending_one(world: World) -> None:
    first = world.pairing.start()
    second = world.pairing.start()
    assert first.url != second.url
    assert first.url is not None
    world.relay.phone_pairs(*SimPhone().scan(first.url))
    world.poll()
    assert world.relay.pairings == {}
    assert world.pairing.status().state == "waiting"


def test_revoking_a_device_revokes_its_passkey_and_keys(world: World) -> None:
    phone = SimPhone()
    paired = world.pair(phone)
    world.devices.revoke(phone.device)
    assert world.devices.keys(phone.device) is None
    assert world.secrets.get(device_secret_name(phone.device)) is None
    with world.engine.connect() as connection:
        revoked = connection.execute(
            select(Passkey.revoked_at).where(Passkey.id == paired.passkey_id)
        ).scalar_one()
    assert revoked is not None
    world.client.changed()
    world.poll()
    assert world.relay.devices == []
    assert world.relay.credentials == []
    assert _types(world)[-1] == "relay.device_revoked"
