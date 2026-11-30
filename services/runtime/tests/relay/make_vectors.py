"""Test only: the shared crypto vectors in packages/contracts/relay/crypto.vectors.json.

    uv run python -m tests.relay.make_vectors

Everything here is fixed (keys, secret, nonces), so the file is the same on every run. The runtime's
own crypto module computes every value and every error code; the dashboard's WebCrypto module must
reproduce them byte for byte (apps/dashboard/e2e/relay-crypto.spec.ts). test_vectors.py fails when
the file is out of date.

None of these keys is used anywhere else. They are public test values, not secrets.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import CryptoError, EnvelopeKeys, Kind, PairingSecret

OUT = (
    Path(__file__).resolve().parents[4] / "packages" / "contracts" / "relay" / "crypto.vectors.json"
)
NOW = 1_800_000_000


def _private(fill: int) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(bytes((fill + i) % 256 for i in range(32)))


def _seal(
    keys: EnvelopeKeys, kind: Kind, device: str, seq: int, ts: int, nonce: bytes, plaintext: bytes
) -> dict[str, Any]:
    """crypto.seal with a fixed nonce and any plaintext bytes."""
    key = keys.inbound if kind == "in" else keys.outbound
    ct = AESGCM(key).encrypt(nonce, plaintext, crypto.additional_data(kind, device, seq, ts))
    return {
        "v": 1,
        "kind": kind,
        "device": device,
        "seq": seq,
        "ts": ts,
        "nonce": crypto.b64url(nonce),
        "ct": crypto.b64url(ct),
    }


def _compact(message: dict[str, Any]) -> bytes:
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _open_error(keys: EnvelopeKeys, envelope: object, kind: Kind, after_seq: int, now: int) -> str:
    try:
        crypto.open_envelope(keys, envelope, kind=kind, after_seq=after_seq, now=now)
    except CryptoError as error:
        return error.code
    raise AssertionError("expected a refusal")


def _blob_error(secret: PairingSecret, label: str, blob: object) -> str:
    try:
        secret.open(label, blob)  # type: ignore[arg-type]
    except CryptoError as error:
        return error.code
    raise AssertionError("expected a refusal")


def generate() -> dict[str, Any]:
    device_private, runtime_private = _private(1), _private(101)
    device_public = device_private.public_key().public_bytes_raw()
    runtime_public = runtime_private.public_key().public_bytes_raw()
    device = crypto.device_id(device_public)
    secret = PairingSecret(bytes(range(200, 216)))
    handle = bytes(range(64, 96))
    keys = crypto.derive_keys(runtime_private, device_public, secret=secret.raw, device=device)
    # The phone's side of the exchange gives the same keys.
    assert keys == crypto.derive_keys(
        device_private, runtime_public, secret=secret.raw, device=device
    )

    request = {
        "v": 1,
        "device_pub": crypto.b64url(device_public),
        "credential": {"id": "AAAA", "type": "public-key"},
        "label": "Pixel",
    }
    key_reply = {
        "v": 1,
        "stage": "key",
        "runtime_pub": crypto.b64url(runtime_public),
        "device": device,
    }
    replies = {
        "key": secret.seal("reply", key_reply),
        "paired": secret.seal("reply", {"v": 1, "stage": "paired"}),
        "refused": secret.seal("reply", {"v": 1, "stage": "refused"}),
    }
    request_blob = secret.seal("request", request)
    assert secret.open("request", request_blob) == request

    envelopes = []
    cases: list[tuple[str, Kind, int, dict[str, Any]]] = [
        ("chat from the phone", "in", 1, {"type": "chat", "frame": {"type": "stop"}}),
        (
            "request from the phone",
            "in",
            2,
            {"type": "approvals.list", "rid": "r1"},
        ),
        (
            "reply to the phone",
            "out",
            9,
            {"type": "chat", "frames": [{"type": "delta", "content": "Grüße, 世界 ✓"}]},
        ),
        (
            "status snapshot",
            "status",
            3,
            {"type": "status", "stopped": False, "stop": None, "pending_approvals": 2},
        ),
    ]
    for index, (name, kind, seq, message) in enumerate(cases):
        nonce = bytes([index + 1] * 12)
        envelope = _seal(keys, kind, device, seq, NOW, nonce, _compact(message))
        opened = crypto.open_envelope(keys, envelope, kind=kind, after_seq=seq - 1, now=NOW)
        assert opened.message == message
        envelopes.append(
            {
                "name": name,
                "kind": kind,
                "message": message,
                "plaintext": _compact(message).decode("utf-8"),
                "nonce": crypto.b64url(nonce),
                "envelope": envelope,
            }
        )

    base = envelopes[0]["envelope"]
    nonce = bytes([42] * 12)

    def tampered(**changes: Any) -> dict[str, Any]:
        envelope = copy.deepcopy(base)
        envelope.update(changes)
        return envelope

    flipped = bytearray(crypto.b64url_decode(base["ct"]))
    flipped[0] ^= 1
    extra = tampered()
    extra["x"] = 1
    missing = tampered()
    del missing["ts"]
    rejects: list[tuple[str, object, Kind, int, int]] = [
        ("not an object", [base], "in", 0, NOW),
        ("an extra key", extra, "in", 0, NOW),
        ("a missing key", missing, "in", 0, NOW),
        ("an uppercase device", tampered(device=base["device"].upper()), "in", 0, NOW),
        ("version 2", tampered(v=2), "in", 0, NOW),
        ("seq zero", tampered(seq=0), "in", 0, NOW),
        ("seq past 2^53 - 1", tampered(seq=2**53), "in", 0, NOW),
        ("a fractional seq", tampered(seq=1.5), "in", 0, NOW),
        ("a boolean ts", tampered(ts=True), "in", 0, NOW),
        ("a negative ts", tampered(ts=-1), "in", 0, NOW),
        ("the wrong kind", tampered(kind="out"), "in", 0, NOW),
        ("a nonce with padding", tampered(nonce=base["nonce"] + "=="), "in", 0, NOW),
        ("a short nonce", tampered(nonce=crypto.b64url(bytes(8))), "in", 0, NOW),
        ("a ciphertext shorter than the tag", tampered(ct=crypto.b64url(bytes(15))), "in", 0, NOW),
        ("a ciphertext of impossible length", tampered(ct="A"), "in", 0, NOW),
        ("a flipped ciphertext bit", tampered(ct=crypto.b64url(bytes(flipped))), "in", 0, NOW),
        ("another seq than sealed", tampered(seq=5), "in", 0, NOW),
        ("an old seq", base, "in", 1, NOW),
        ("a seq already seen", base, "in", 7, NOW),
        ("sealed too long ago", base, "in", 0, NOW + 301),
        ("sealed in the future", base, "in", 0, NOW - 301),
        (
            "a list, not an object, inside",
            _seal(keys, "in", device, 1, NOW, nonce, b"[1,2]"),
            "in",
            0,
            NOW,
        ),
        (
            "no type inside",
            _seal(keys, "in", device, 1, NOW, nonce, b'{"rid":"r1"}'),
            "in",
            0,
            NOW,
        ),
        (
            "not JSON inside",
            _seal(keys, "in", device, 1, NOW, nonce, b"\xff{"),
            "in",
            0,
            NOW,
        ),
        (
            "sealed with the other direction's key",
            _seal(
                EnvelopeKeys(keys.outbound, keys.inbound),
                "in",
                device,
                1,
                NOW,
                nonce,
                b'{"type":"x"}',
            ),
            "in",
            0,
            NOW,
        ),
    ]
    still_open = {"a skew of exactly 300 seconds": (base, "in", 0, NOW + 300)}
    for envelope, kind, after, now in still_open.values():
        crypto.open_envelope(keys, envelope, kind=kind, after_seq=after, now=now)  # type: ignore[arg-type]

    def raw_reply(payload: bytes) -> str:
        return crypto.b64url(secret._mac(b"reply", payload) + payload)

    raw_request = crypto.b64url_decode(request_blob)
    blob_rejects = [
        (
            "a flipped MAC bit",
            "request",
            crypto.b64url(bytes([raw_request[0] ^ 1]) + raw_request[1:]),
        ),
        ("a request opened as a reply", "reply", request_blob),
        ("too short for a MAC", "request", crypto.b64url(raw_request[:31])),
        ("version 2", "reply", secret.seal("reply", {"v": 2, "stage": "key"})),
        ("a list, not an object", "reply", raw_reply(b"[1]")),
        ("not JSON", "reply", raw_reply(b"\xff{")),
        ("not base64url", "reply", "a+b/"),
        ("too long", "reply", "A" * 6145),
    ]

    return {
        "description": (
            "Shared crypto vectors for the relay (ADR-0025). Generated by "
            "services/runtime/tests/relay/make_vectors.py from the runtime's own crypto module; "
            "the dashboard must reproduce every value and every error code. Test values only."
        ),
        "now": NOW,
        "max_skew": crypto.MAX_SKEW,
        "keys": {
            "device_private": crypto.b64url(device_private.private_bytes_raw()),
            "device_public": crypto.b64url(device_public),
            "runtime_private": crypto.b64url(runtime_private.private_bytes_raw()),
            "runtime_public": crypto.b64url(runtime_public),
            "device": device,
            "inbound": crypto.b64url(keys.inbound),
            "outbound": crypto.b64url(keys.outbound),
        },
        "pairing": {
            "raw": crypto.b64url(secret.raw),
            "user_handle": crypto.b64url(handle),
            "fragment": f"{crypto.b64url(secret.raw)}.{crypto.b64url(handle)}",
            "pair_id": secret.pair_id,
            "registration_challenge": crypto.b64url(secret.registration_challenge(device_public)),
            "code": secret.code(device_public, runtime_public),
            "request": request,
            "request_blob": request_blob,
            "replies": {
                stage: {"message": secret.open("reply", blob), "blob": blob}
                for stage, blob in replies.items()
            },
            "rejects": [
                {
                    "name": name,
                    "label": label,
                    "blob": blob,
                    "error": _blob_error(secret, label, blob),
                }
                for name, label, blob in blob_rejects
            ],
        },
        "envelopes": envelopes,
        "rejects": [
            {
                "name": name,
                "kind": kind,
                "after_seq": after,
                "now": now,
                "envelope": envelope,
                "error": _open_error(keys, envelope, kind, after, now),
            }
            for name, envelope, kind, after, now in rejects
        ],
        "accepts": [
            {"name": name, "kind": kind, "after_seq": after, "now": now, "envelope": envelope}
            for name, (envelope, kind, after, now) in still_open.items()
        ],
    }


def render() -> str:
    return json.dumps(generate(), indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    OUT.write_text(render(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
