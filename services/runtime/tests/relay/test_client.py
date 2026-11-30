"""The relay client against a fake relay (ADR-0025, S-12): only genuine, fresh, in-order envelopes
from an active device are acted on; everything else is dropped, counted and acknowledged."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.client import ACTIVE_INTERVAL, IDLE_INTERVAL
from syrion_runtime.relay_client.crypto import MAX_SKEW

from .conftest import World
from .support import SimPhone


@pytest.fixture
def phone(world: World) -> SimPhone:
    phone = SimPhone()
    world.pair(phone)
    return phone


def _status_get(rid: str = "r1") -> dict[str, Any]:
    return {"type": "status.get", "rid": rid}


def _refused(world: World, envelope: Any) -> list[dict[str, Any]]:
    """Send ``envelope`` and check it was dropped and acknowledged; returns what the phone got."""
    world.relay.phone_sends(envelope)
    before = len(world.relay.outbox)
    world.poll()
    assert world.relay.inbox == {}  # acknowledged, so it is never retried
    return world.relay.outbox[before:]


def test_a_genuine_request_is_answered(world: World, phone: SimPhone) -> None:
    [answer] = world.send(phone, _status_get("abc"))
    assert answer == {"type": "result", "rid": "abc", "ok": True}
    assert world.client.refused == {}


def test_answers_are_numbered_in_order(world: World, phone: SimPhone) -> None:
    for n in range(3):
        world.relay.phone_sends(phone.seal(_status_get(f"r{n}"), ts=world.now))
    world.poll()
    answers = phone.read(world.relay.outbox, now=world.now)
    assert [a["rid"] for a in answers] == ["r0", "r1", "r2"]
    assert [e["seq"] for e in world.relay.outbox] == [1, 2, 3]


def test_a_changed_ciphertext_is_dropped(world: World, phone: SimPhone) -> None:
    envelope = phone.seal(_status_get(), ts=world.now)
    ct = bytearray(crypto.b64url_decode(envelope["ct"]))
    ct[0] ^= 1
    assert _refused(world, {**envelope, "ct": crypto.b64url(bytes(ct))}) == []
    assert world.client.refused == {"forged": 1}


@pytest.mark.parametrize("field", ["seq", "ts", "kind_out", "v"])
def test_a_changed_header_is_dropped(world: World, phone: SimPhone, field: str) -> None:
    envelope = phone.seal(_status_get(), ts=world.now)
    if field == "seq":
        envelope["seq"] += 1
    elif field == "ts":
        envelope["ts"] -= 1
    elif field == "kind_out":
        envelope["kind"] = "out"
    else:
        envelope["v"] = 2
    assert _refused(world, envelope) == []
    assert sum(world.client.refused.values()) == 1
    assert world.devices.in_seq(phone.device) == 0


def test_an_envelope_moved_to_another_device_is_dropped(world: World, phone: SimPhone) -> None:
    other = SimPhone("Tablet")
    world.pair(other)
    envelope = phone.seal(_status_get(), ts=world.now)
    assert _refused(world, {**envelope, "device": other.device}) == []
    assert world.client.refused == {"forged": 1}


def test_a_replay_is_dropped(world: World, phone: SimPhone) -> None:
    envelope = phone.seal(_status_get(), ts=world.now)
    world.relay.phone_sends(envelope)
    world.poll()
    assert _refused(world, envelope) == []
    assert world.client.refused == {"replayed": 1}


def test_an_older_sequence_number_is_dropped(world: World, phone: SimPhone) -> None:
    world.relay.phone_sends(phone.seal(_status_get(), ts=world.now, seq=5))
    world.poll()
    assert _refused(world, phone.seal(_status_get(), ts=world.now, seq=4)) == []
    assert world.client.refused == {"replayed": 1}
    assert world.devices.in_seq(phone.device) == 5


def test_a_forgery_does_not_move_the_counter(world: World, phone: SimPhone) -> None:
    """A huge seq on a forged envelope must not lock the genuine phone out."""
    envelope = phone.seal(_status_get(), ts=world.now, seq=2**40)
    ct = bytearray(crypto.b64url_decode(envelope["ct"]))
    ct[-1] ^= 1
    _refused(world, {**envelope, "ct": crypto.b64url(bytes(ct))})
    assert world.devices.in_seq(phone.device) == 0
    assert world.send(phone, _status_get())[0]["ok"] is True


@pytest.mark.parametrize("skew", [-(MAX_SKEW + 1), MAX_SKEW + 1])
def test_a_stale_or_future_envelope_is_dropped(world: World, phone: SimPhone, skew: int) -> None:
    assert _refused(world, phone.seal(_status_get(), ts=world.now + skew)) == []
    assert world.client.refused == {"stale": 1}


def test_an_unpaired_device_is_dropped(world: World, phone: SimPhone) -> None:
    stranger = SimPhone("Stranger")
    stranger.keys = crypto.derive_keys(
        stranger.private, phone.public, secret=b"\0" * 16, device=stranger.device
    )
    assert _refused(world, stranger.seal(_status_get(), ts=world.now)) == []
    assert world.client.refused == {"unknown_device": 1}


def test_a_revoked_device_is_dropped(world: World, phone: SimPhone) -> None:
    world.devices.revoke(phone.device)
    assert _refused(world, phone.seal(_status_get(), ts=world.now)) == []
    assert world.client.refused == {"unknown_device": 1}


@pytest.mark.parametrize(
    "envelope",
    [None, "text", [], {}, {"device": "x"}, {"device": "0" * 32, "v": 1}],
)
def test_garbage_is_dropped(world: World, phone: SimPhone, envelope: Any) -> None:
    assert _refused(world, envelope) == []
    assert sum(world.client.refused.values()) == 1


def test_a_message_that_is_not_an_object_is_dropped(world: World, phone: SimPhone) -> None:
    assert phone.keys is not None
    envelope = crypto.seal(
        phone.keys, kind="in", device=phone.device, seq=1, ts=world.now, message={"no": "type"}
    )
    assert _refused(world, envelope) == []
    assert world.client.refused == {"bad_message": 1}


def test_the_relay_only_ever_sees_ciphertext(world: World, phone: SimPhone) -> None:
    world.send(phone, {"type": "status.get", "rid": "very-secret-rid"})
    for request in world.relay.requests:
        assert b"very-secret-rid" not in request.content
        assert "origin" not in request.headers
        assert request.headers["authorization"].startswith("Bearer ")


def test_the_status_is_sealed_for_each_device(world: World, phone: SimPhone) -> None:
    status = phone.read_status(world.relay.statuses[phone.device], now=world.now)
    assert status == {
        "type": "status",
        "stopped": False,
        "stop": None,
        "pending_approvals": 0,
        "site_verified": True,
        "remote_r2": False,
        "at": world.now,
    }


def test_more_than_25_answers_are_posted_in_batches(world: World, phone: SimPhone) -> None:
    for n in range(30):
        world.relay.phone_sends(phone.seal(_status_get(f"r{n}"), ts=world.now))
    world.poll()
    assert len(phone.read(world.relay.outbox, now=world.now)) == 30
    posts = [r for r in world.relay.requests if r.url.path == "/api/runtime/outbox"]
    assert [len(json.loads(r.content)["envelopes"]) for r in posts[-2:]] == [25, 5]


def test_the_registry_is_pushed_only_when_it_changes(world: World, phone: SimPhone) -> None:
    def pushes() -> int:
        return sum(r.url.path == "/api/runtime/credentials" for r in world.relay.requests)

    before = pushes()
    world.poll()
    world.poll()
    assert pushes() == before
    world.client.changed()
    world.poll()
    assert pushes() == before + 1


def test_disabled_means_no_requests(world: World) -> None:
    world.enabled[0] = False
    assert world.poll() == IDLE_INTERVAL
    assert world.relay.requests == []


def test_polling_is_fast_only_while_something_is_happening(world: World) -> None:
    assert world.poll() == IDLE_INTERVAL
    world.pairing.start()
    assert world.poll() == ACTIVE_INTERVAL
    world.pairing.cancel()
    world.pairing.cancel()
    assert world.poll() == IDLE_INTERVAL
    world.relay.remote_active = True
    assert world.poll() == ACTIVE_INTERVAL


def test_an_unreachable_relay_backs_off(world: World) -> None:
    world.relay.down = True
    assert world.poll() == IDLE_INTERVAL
    world.relay.down = False
    world.poll()
    assert world.relay.credentials == []


def test_a_wrong_token_is_refused_by_the_relay(world: World) -> None:
    world.relay.token_hash = hashlib.sha256(b"another token").digest()
    assert world.poll() == IDLE_INTERVAL
    assert world.relay.credentials is None
