"""What a paired phone can do through the relay (ADR-0025): the same checks as the dashboard, and a
passkey of the phone's own for every approval and resume."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from syrion_runtime.audit import iter_events
from syrion_runtime.gateway import ApprovalError, ApprovalItem
from syrion_runtime.relay_client.dispatch import RelaySocket
from tests.gateway.support import make_proposal

from .conftest import LOCAL_ORIGIN, World
from .support import SimPhone


@pytest.fixture
def phone(world: World) -> SimPhone:
    phone = SimPhone()
    world.pair(phone)
    return phone


def _ask(world: World, phone: SimPhone, kind: str, **body: Any) -> dict[str, Any]:
    [answer] = world.send(phone, {"type": kind, "rid": "r", **body})
    return answer


def _propose(world: World, count: int = 2) -> list[dict[str, str]]:
    pending = [
        world.gateway.propose(make_proposal(target=f"C:\\Vault\\note{n}.md")) for n in range(count)
    ]
    return [{"approval_id": p.approval_id, "operation_hash": p.operation_hash} for p in pending]


def test_the_phone_lists_and_approves_with_its_own_passkey(world: World, phone: SimPhone) -> None:
    items = _propose(world)
    listed = _ask(world, phone, "approvals.list")
    assert listed["ok"] is True
    assert {a["approval_id"] for a in listed["approvals"]} == {i["approval_id"] for i in items}

    options = _ask(world, phone, "approvals.options", items=items)
    assert options["ok"] is True
    credential = phone.authenticator.login(options["options"])
    approved = _ask(world, phone, "approvals.approve", items=items, credential=credential)
    assert approved == {
        "type": "result",
        "rid": "r",
        "ok": True,
        "bundle": options["bundle"],
        "approved": 2,
    }
    assert world.gateway.list_pending() == []


def test_a_phone_signature_for_the_wrong_origin_approves_nothing(
    world: World, phone: SimPhone
) -> None:
    items = _propose(world, 1)
    options = _ask(world, phone, "approvals.options", items=items)
    credential = phone.authenticator.login(options["options"], origin=LOCAL_ORIGIN)
    answer = _ask(world, phone, "approvals.approve", items=items, credential=credential)
    assert answer["ok"] is False
    assert len(world.gateway.list_pending()) == 1


def test_an_approval_needs_a_signature_every_time(world: World, phone: SimPhone) -> None:
    items = _propose(world, 1)
    answer = _ask(world, phone, "approvals.approve", items=items, credential={})
    assert answer["ok"] is False
    assert len(world.gateway.list_pending()) == 1


def test_a_revoked_phones_passkey_signs_nothing(world: World, phone: SimPhone) -> None:
    """Revoking the device revokes its passkey, even for a signature made just before."""
    items = _propose(world, 1)
    options = _ask(world, phone, "approvals.options", items=items)
    credential = phone.authenticator.login(options["options"])
    world.devices.revoke(phone.device)
    with pytest.raises(ApprovalError):
        world.gateway.approve_bundle([ApprovalItem(**items[0])], credential)
    assert len(world.gateway.list_pending()) == 1


def test_the_phone_denies(world: World, phone: SimPhone) -> None:
    [item] = _propose(world, 1)
    assert _ask(world, phone, "approvals.deny", **item, reason="not now")["ok"] is True
    assert world.gateway.list_pending() == []


def test_the_phone_stops_and_resumes_with_its_passkey(world: World, phone: SimPhone) -> None:
    _propose(world, 1)
    engaged = _ask(world, phone, "stop.engage", reason="from my phone")
    assert engaged["ok"] is True
    assert engaged["already_stopped"] is False
    assert engaged["cancelled"] == 1
    stop = world.stops.status()
    assert stop is not None
    assert stop.reason == "from my phone"
    status = phone.read_status(world.relay.statuses[phone.device], now=world.now)
    assert status["stopped"] is True
    assert status["stop"]["stop_id"] == engaged["stop_id"]

    options = _ask(world, phone, "stop.resume.options")
    assert options["stop_id"] == engaged["stop_id"]
    credential = phone.authenticator.login(options["options"])
    resumed = _ask(world, phone, "stop.resume", stop_id=options["stop_id"], credential=credential)
    assert resumed["ok"] is True
    assert world.stops.status() is None
    assert phone.read_status(world.relay.statuses[phone.device], now=world.now)["stopped"] is False

    with world.engine.connect() as connection:
        engage = [e for e in iter_events(connection) if e.type == "stop.engaged"][-1]
    assert engage.actor == f"relay:{phone.device}"


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ({"type": "approvals.list"}, "bad_request"),
        ({"type": "approvals.list", "rid": ""}, "bad_request"),
        ({"type": "approvals.list", "rid": "x" * 65}, "bad_request"),
        ({"type": "files.delete", "rid": "r"}, "unknown_type"),
        ({"type": "approvals.options", "rid": "r", "items": []}, "bad_request"),
        ({"type": "approvals.deny", "rid": "r", "approval_id": "nope"}, "bad_request"),
        ({"type": "stop.resume", "rid": "r", "stop_id": "0" * 32}, "bad_request"),
    ],
)
def test_anything_else_is_refused(
    world: World, phone: SimPhone, message: dict[str, Any], error: str
) -> None:
    [answer] = world.send(phone, message)
    assert answer["ok"] is False
    assert answer["error"] == error


def test_chat_without_a_chat_service_says_so(world: World, phone: SimPhone) -> None:
    [answer] = world.send(phone, {"type": "chat", "frame": {"type": "message"}})
    assert answer == {"type": "chat", "frames": [{"type": "error", "code": "unavailable"}]}


def test_chat_frames_go_both_ways_with_deltas_merged(world: World) -> None:
    received: list[str] = []

    async def fake_chat(socket: RelaySocket, check: Any, device: str) -> None:
        assert check.authenticate(device) is True
        received.append(await socket.receive_text())
        for piece in ("Hel", "lo", "!"):
            await socket.send_json({"type": "delta", "content": piece})
        await socket.send_json({"type": "done"})

    world.chat_factory = lambda socket, check, device: fake_chat(socket, check, device)
    phone = SimPhone()
    world.pair(phone)

    async def scenario() -> list[dict[str, Any]]:
        world.relay.phone_sends(phone.seal({"type": "chat", "frame": {"type": "hi"}}, ts=world.now))
        before = len(world.relay.outbox)
        await world.client.poll()
        for _ in range(5):
            await asyncio.sleep(0)
        assert world.client._dispatcher.chat_active() is False
        await world.client.flush()
        return world.relay.outbox[before:]

    envelopes = asyncio.run(scenario())
    assert received == ['{"type": "hi"}']
    assert phone.read(envelopes, now=world.now) == [
        {"type": "chat", "frames": [{"type": "delta", "content": "Hello!"}, {"type": "done"}]}
    ]


def test_a_phones_attachment_reaches_the_chat_as_sent(world: World) -> None:
    """The dashboard on the phone trims an attachment to fit one sealed message (ADR-0032)."""
    received: list[str] = []

    async def fake_chat(socket: RelaySocket, check: Any, device: str) -> None:
        received.append(await socket.receive_text())
        await socket.send_json({"type": "done"})

    world.chat_factory = lambda socket, check, device: fake_chat(socket, check, device)
    phone = SimPhone()
    world.pair(phone)
    # The phone's budget: 24 KiB for the message and the attachment together, in UTF-8.
    attachment = {"kind": "guide", "title": "devquiz", "text": "é" * 8000, "trimmed": True}
    frame = {"type": "send", "content": "x" * 8000, "attachment": attachment}

    async def scenario() -> None:
        world.relay.phone_sends(phone.seal({"type": "chat", "frame": frame}, ts=world.now))
        await world.client.poll()
        for _ in range(5):
            await asyncio.sleep(0)

    asyncio.run(scenario())
    assert [json.loads(text) for text in received] == [frame]


def test_relay_socket_refuses_frames_once_closed() -> None:
    async def scenario() -> None:
        socket = RelaySocket()
        assert socket.feed("one") is True
        await socket.close()
        assert socket.feed("two") is False
        assert await socket.receive_text() == "one"

    asyncio.run(scenario())


# -- the PC's remote rules (ADR-0027) ------------------------------------------------------------


def _propose_r2(world: World) -> list[dict[str, str]]:
    pending = world.gateway.propose(make_proposal(tool="test.delete"))
    return [{"approval_id": pending.approval_id, "operation_hash": pending.operation_hash}]


def test_an_unverified_site_approves_nothing_but_can_still_deny_and_stop(
    world: World, phone: SimPhone
) -> None:
    world.policy.site = False
    items = _propose(world, 1)
    assert _ask(world, phone, "approvals.options", items=items)["error"] == "site_unverified"
    # Even a signature made while the site was verified is refused now.
    answer = _ask(world, phone, "approvals.approve", items=items, credential={"id": "x"})
    assert answer == {"type": "result", "rid": "r", "ok": False, "error": "site_unverified"}
    assert len(world.gateway.list_pending()) == 1
    assert [code for _, code, _ in world.policy.refusals] == ["site_unverified"] * 2
    assert world.policy.refusals[0] == (phone.device, "site_unverified", [items[0]["approval_id"]])

    assert _ask(world, phone, "approvals.list")["ok"] is True
    assert _ask(world, phone, "approvals.deny", **items[0])["ok"] is True
    assert _ask(world, phone, "stop.engage")["ok"] is True
    assert world.stops.status() is not None


def test_an_unverified_site_cant_resume(world: World, phone: SimPhone) -> None:
    assert _ask(world, phone, "stop.engage")["ok"] is True
    options = _ask(world, phone, "stop.resume.options")
    world.policy.site = False
    assert _ask(world, phone, "stop.resume.options")["error"] == "site_unverified"
    credential = phone.authenticator.login(options["options"])
    answer = _ask(world, phone, "stop.resume", stop_id=options["stop_id"], credential=credential)
    assert answer["error"] == "site_unverified"
    assert world.stops.status() is not None


def test_high_risk_approvals_stay_on_the_pc_by_default(world: World, phone: SimPhone) -> None:
    items = _propose_r2(world)
    assert _ask(world, phone, "approvals.options", items=items)["error"] == "local_only"
    answer = _ask(world, phone, "approvals.approve", items=items, credential={"id": "x"})
    assert answer["error"] == "local_only"
    assert len(world.gateway.list_pending()) == 1
    # R0 and R1 still work from the phone.
    low = _propose(world, 1)
    assert _ask(world, phone, "approvals.options", items=low)["ok"] is True


def test_the_owner_can_allow_high_risk_approvals_from_the_phone(
    world: World, phone: SimPhone
) -> None:
    world.policy.r2 = True
    items = _propose_r2(world)
    options = _ask(world, phone, "approvals.options", items=items)
    assert options["ok"] is True
    credential = phone.authenticator.login(options["options"])
    assert _ask(world, phone, "approvals.approve", items=items, credential=credential)["ok"]
    assert world.gateway.list_pending() == []


def test_pc_only_writes_are_never_approved_from_the_phone(  # ADR-0030
    world: World, phone: SimPhone
) -> None:
    world.policy.r2 = True  # even with high-risk approvals allowed from the phone
    pending = world.gateway.propose(make_proposal(tool="test.local_write"))
    items = [{"approval_id": pending.approval_id, "operation_hash": pending.operation_hash}]
    assert _ask(world, phone, "approvals.options", items=items)["error"] == "local_only"
    answer = _ask(world, phone, "approvals.approve", items=items, credential={"id": "x"})
    assert answer["error"] == "local_only"
    # Mixed with an ordinary read, the whole bundle is refused.
    mixed = [*_propose(world, 1), *items]
    assert _ask(world, phone, "approvals.options", items=mixed)["error"] == "local_only"
    # The phone can still deny it.
    assert _ask(world, phone, "approvals.deny", **items[0])["ok"] is True
    assert pending.approval_id not in {p.approval_id for p in world.gateway.list_pending()}


def test_the_status_says_what_the_phone_may_do(world: World, phone: SimPhone) -> None:
    world.policy.site = False
    _ask(world, phone, "status.get")
    status = phone.read_status(world.relay.statuses[phone.device], now=world.now)
    assert status["site_verified"] is False
    assert status["remote_r2"] is False
