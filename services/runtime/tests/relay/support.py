"""A fake relay and a simulated phone for the relay client tests (ADR-0025, S-12).

``FakeRelay`` keeps the runtime routes of services/relay in memory, with the checks that matter to
the runtime: the Bearer token's hash, no Origin header, the 25-envelope limit. It never sees a key.

``SimPhone`` is everything the phone does, written from the outside: it reads only the QR code's
URL and the relay's blobs, never the runtime's objects.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

import httpx2

from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import EnvelopeKeys, PairingSecret
from tests.auth.authenticator import SoftAuthenticator

RELAY = "https://relay.example.com"
RP_ID = "relay.example.com"
TOKEN = bytes(range(32))


@dataclass
class FakeRelay:
    token_hash: bytes = field(default_factory=lambda: hashlib.sha256(TOKEN).digest())
    inbox: dict[int, Any] = field(default_factory=dict)
    next_id: int = 1
    page_size: int = 50
    outbox: list[dict[str, Any]] = field(default_factory=list)
    statuses: dict[str, dict[str, Any]] = field(default_factory=dict)
    credentials: list[dict[str, str]] | None = None
    devices: list[str] | None = None
    pairings: dict[str, dict[str, Any]] = field(default_factory=dict)
    remote_active: bool = False
    down: bool = False
    requests: list[httpx2.Request] = field(default_factory=list)

    # -- what the phone does through the relay's public side ---------------------------------

    def phone_sends(self, envelope: Any) -> int:
        envelope_id = self.next_id
        self.next_id += 1
        self.inbox[envelope_id] = envelope
        return envelope_id

    def phone_pairs(self, pair_id: str, request: str) -> None:
        self.pairings[pair_id] = {"request": request, "reply": None, "created_at": 0}

    # -- the runtime routes ------------------------------------------------------------------

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.down:
            raise httpx2.ConnectError("refused", request=request)
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ")
        if (
            not header.startswith("Bearer ")
            or hashlib.sha256(crypto.b64url_decode(token)).digest() != self.token_hash
        ):
            return httpx2.Response(401, json={"error": "unauthenticated"})
        if "origin" in request.headers:
            return httpx2.Response(403, json={"error": "origin"})
        body = json.loads(request.content) if request.content else {}
        route = (request.method, request.url.path)
        if route == ("GET", "/api/runtime/inbox"):
            ids = sorted(self.inbox)[: self.page_size]
            return httpx2.Response(
                200,
                json={
                    "envelopes": [{"id": i, "envelope": self.inbox[i]} for i in ids],
                    "more": len(self.inbox) > len(ids),
                    "remote_active": self.remote_active,
                },
            )
        if route == ("POST", "/api/runtime/inbox/ack"):
            for i in body["ids"]:
                self.inbox.pop(i, None)
            return httpx2.Response(204)
        if route == ("POST", "/api/runtime/outbox"):
            if len(body["envelopes"]) > 25:
                return httpx2.Response(400, json={"error": "too_many"})
            self.outbox.extend(body["envelopes"])
            return httpx2.Response(204)
        if route == ("PUT", "/api/runtime/status"):
            envelope = body["envelope"]
            self.statuses[envelope["device"]] = envelope
            return httpx2.Response(204)
        if route == ("PUT", "/api/runtime/credentials"):
            self.credentials = body["credentials"]
            return httpx2.Response(204)
        if route == ("PUT", "/api/runtime/devices"):
            self.devices = body["devices"]
            return httpx2.Response(204)
        if route == ("GET", "/api/runtime/pair"):
            return httpx2.Response(
                200,
                json={
                    "pairings": [
                        {
                            "id": pid,
                            "request": p["request"],
                            "answered": p["reply"] is not None,
                            "created_at": p["created_at"],
                        }
                        for pid, p in self.pairings.items()
                    ]
                },
            )
        if route == ("PUT", "/api/runtime/pair"):
            if body["id"] not in self.pairings:
                return httpx2.Response(404, json={"error": "not_found"})
            self.pairings[body["id"]]["reply"] = body["reply"]
            return httpx2.Response(204)
        if route == ("POST", "/api/runtime/pair/delete"):
            self.pairings.pop(body["id"], None)
            return httpx2.Response(204)
        return httpx2.Response(404, json={"error": "not_found"})

    def transport(self) -> httpx2.MockTransport:
        return httpx2.MockTransport(self.handler)


class SimPhone:
    def __init__(self, label: str = "Pixel") -> None:
        self.label = label
        self.private, self.public = crypto.new_key_pair()
        self.authenticator = SoftAuthenticator(rp_id=RP_ID, origin=RELAY)
        self.secret: PairingSecret | None = None
        self.runtime_public: bytes | None = None
        self.device = crypto.device_id(self.public)
        self.keys: EnvelopeKeys | None = None
        self.seq = 0
        self.out_seq = 0
        self.status_seq = 0

    def scan(self, url: str, *, device_public: bytes | None = None) -> tuple[str, str]:
        """Read the QR code's URL and make the sealed pairing request: (pair id, blob)."""
        assert url.startswith(f"{RELAY}/pair#")
        secret_part, handle = url.split("#", 1)[1].split(".")
        self.secret = PairingSecret(crypto.b64url_decode(secret_part))
        challenge = self.secret.registration_challenge(self.public)
        credential = self.authenticator.register(
            {"user": {"id": handle}, "challenge": crypto.b64url(challenge)}
        )
        request = {
            "v": 1,
            "device_pub": crypto.b64url(device_public or self.public),
            "credential": credential,
            "label": self.label,
        }
        return self.secret.pair_id, self.secret.seal("request", request)

    def read_reply(self, blob: str) -> dict[str, Any]:
        assert self.secret is not None
        reply = self.secret.open("reply", blob)
        if reply["stage"] == "key":
            assert reply["device"] == self.device
            self.runtime_public = crypto.b64url_decode(reply["runtime_pub"])
            self.keys = crypto.derive_keys(
                self.private, self.runtime_public, secret=self.secret.raw, device=self.device
            )
        return reply

    def code(self) -> str:
        assert self.secret is not None
        assert self.runtime_public is not None
        return self.secret.code(self.public, self.runtime_public)

    def seal(self, message: dict[str, Any], *, ts: int, seq: int | None = None) -> dict[str, Any]:
        assert self.keys is not None
        if seq is None:
            self.seq += 1
            seq = self.seq
        return crypto.seal(
            self.keys, kind="in", device=self.device, seq=seq, ts=ts, message=message
        )

    def read(self, envelopes: list[dict[str, Any]], *, now: int) -> list[dict[str, Any]]:
        """Open every envelope for this phone, in order, as the phone would."""
        assert self.keys is not None
        messages = []
        for envelope in envelopes:
            if envelope.get("device") != self.device:
                continue
            opened = crypto.open_envelope(
                self.keys, envelope, kind="out", after_seq=self.out_seq, now=now
            )
            self.out_seq = opened.seq
            messages.append(opened.message)
        return messages

    def read_status(self, envelope: dict[str, Any], *, now: int) -> dict[str, Any]:
        assert self.keys is not None
        opened = crypto.open_envelope(
            self.keys, envelope, kind="status", after_seq=self.status_seq, now=now
        )
        self.status_seq = opened.seq
        return opened.message
