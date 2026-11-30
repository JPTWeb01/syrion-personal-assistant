"""Envelope and pairing cryptography (ADR-0025)."""

from __future__ import annotations

import pytest

from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import CryptoError, PairingSecret

NOW = 1_800_000_000


def _pair() -> tuple[str, crypto.EnvelopeKeys, crypto.EnvelopeKeys]:
    secret = PairingSecret.new()
    phone, phone_pub = crypto.new_key_pair()
    runtime, runtime_pub = crypto.new_key_pair()
    device = crypto.device_id(phone_pub)
    ours = crypto.derive_keys(runtime, phone_pub, secret=secret.raw, device=device)
    theirs = crypto.derive_keys(phone, runtime_pub, secret=secret.raw, device=device)
    return device, ours, theirs


def test_both_sides_derive_the_same_keys_and_directions_differ() -> None:
    _, ours, theirs = _pair()
    assert ours == theirs
    assert ours.inbound != ours.outbound
    assert crypto.EnvelopeKeys.from_bytes(ours.to_bytes()) == ours
    assert "hidden" in repr(ours)


def test_an_envelope_round_trips() -> None:
    device, keys, _ = _pair()
    sealed = crypto.seal(keys, kind="in", device=device, seq=1, ts=NOW, message={"type": "x"})
    opened = crypto.open_envelope(keys, sealed, kind="in", after_seq=0, now=NOW)
    assert opened.message == {"type": "x"}
    assert opened.seq == 1
    assert len(sealed["nonce"]) == 16


@pytest.mark.parametrize("field", ["kind", "device", "seq", "ts", "nonce", "ct"])
def test_any_changed_field_is_refused(field: str) -> None:
    device, keys, _ = _pair()
    sealed = crypto.seal(keys, kind="in", device=device, seq=5, ts=NOW, message={"type": "x"})
    changed = {
        "kind": "out",
        "device": "0" * 32,
        "seq": 6,
        "ts": NOW + 1,
        "nonce": crypto.b64url(b"\x00" * 12),
        "ct": sealed["ct"][:-2] + ("AA" if sealed["ct"][-2:] != "AA" else "BA"),
    }[field]
    with pytest.raises(CryptoError) as error:
        crypto.open_envelope(keys, {**sealed, field: changed}, kind="in", after_seq=0, now=NOW)
    assert error.value.code in {"forged", "wrong_kind"}


def test_a_key_from_another_pairing_is_refused() -> None:
    device, keys, _ = _pair()
    _, other, _ = _pair()
    sealed = crypto.seal(other, kind="in", device=device, seq=1, ts=NOW, message={"type": "x"})
    with pytest.raises(CryptoError, match="forged"):
        crypto.open_envelope(keys, sealed, kind="in", after_seq=0, now=NOW)


def test_replays_and_stale_envelopes_are_refused() -> None:
    device, keys, _ = _pair()
    sealed = crypto.seal(keys, kind="in", device=device, seq=3, ts=NOW, message={"type": "x"})
    for after in (3, 4):
        with pytest.raises(CryptoError, match="replayed"):
            crypto.open_envelope(keys, sealed, kind="in", after_seq=after, now=NOW)
    with pytest.raises(CryptoError, match="stale"):
        crypto.open_envelope(keys, sealed, kind="in", after_seq=0, now=NOW + 301)


def test_malformed_envelopes_are_refused() -> None:
    device, keys, _ = _pair()
    sealed = crypto.seal(keys, kind="in", device=device, seq=1, ts=NOW, message={"type": "x"})
    for bad in (
        None,
        [],
        {**sealed, "extra": 1},
        {**sealed, "v": 2},
        {**sealed, "seq": 0},
        {**sealed, "seq": True},
        {**sealed, "seq": "1"},
        {**sealed, "device": "ABC"},
        {**sealed, "nonce": "not base64!"},
        {**sealed, "ct": "AAAA"},
    ):
        with pytest.raises(CryptoError):
            crypto.open_envelope(keys, bad, kind="in", after_seq=0, now=NOW)
    no_type = crypto.seal(keys, kind="in", device=device, seq=1, ts=NOW, message={"rid": 1})
    with pytest.raises(CryptoError, match="bad_message"):
        crypto.open_envelope(keys, no_type, kind="in", after_seq=0, now=NOW)


def test_a_low_order_public_key_is_refused() -> None:
    private, _ = crypto.new_key_pair()
    with pytest.raises(CryptoError, match="bad_public_key"):
        crypto.derive_keys(private, b"\x00" * 32, secret=b"s" * 16, device="0" * 32)


def test_pairing_blobs_are_bound_to_their_secret_and_direction() -> None:
    secret = PairingSecret.new()
    blob = secret.seal("request", {"v": 1, "label": "phone"})
    assert secret.open("request", blob) == {"v": 1, "label": "phone"}
    with pytest.raises(CryptoError, match="forged"):
        secret.open("reply", blob)
    with pytest.raises(CryptoError, match="forged"):
        PairingSecret.new().open("request", blob)
    raw = crypto.b64url_decode(blob)
    tampered = crypto.b64url(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(CryptoError, match="forged"):
        secret.open("request", tampered)
    with pytest.raises(CryptoError, match="bad_message"):
        secret.open("request", secret.seal("request", {"v": 2}))
    assert "hidden" in repr(secret)


def test_the_code_depends_on_both_keys_and_the_secret() -> None:
    secret = PairingSecret.new()
    _, phone = crypto.new_key_pair()
    _, runtime = crypto.new_key_pair()
    _, attacker = crypto.new_key_pair()
    code = secret.code(phone, runtime)
    assert len(code) == 6
    assert code.isdigit()
    assert secret.code(phone, runtime) == code
    # An attacker's key gives another code, except with odds of one in a million.
    assert secret.code(attacker, runtime) != code or secret.code(phone, attacker) != code
    assert len(secret.pair_id) == 32
    assert secret.registration_challenge(phone) != secret.registration_challenge(attacker)
    assert len(secret.confirm_challenge(phone, runtime)) == 64
