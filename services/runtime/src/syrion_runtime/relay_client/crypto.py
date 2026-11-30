"""Envelope and pairing cryptography (ADR-0005 as amended, ADR-0025).

Envelopes: X25519 between the runtime and one paired device, then HKDF-SHA256 to two AES-256-GCM
keys, one per direction (``in``: device to runtime; ``out``: runtime to device, which also seals
status). The additional data binds v, kind, device, seq and ts, so the relay can't change them.
The message type is inside the plaintext.

Pairing: a one-time 128-bit secret, shown only in the QR code, keys an HMAC over the phone's
request and the runtime's replies, names the pairing on the relay and goes into the envelope keys'
salt. The six-digit code is an HMAC over both public keys, so someone who saw the QR code and raced
the phone with their own key shows a different code on the PC.

Every byte string that is hashed or MACed starts with a label, so no value can be taken for another.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 1
SECRET_BYTES = 16
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
MAC_BYTES = 32
MAX_PLAINTEXT = 32 * 1024  # the envelope schema's ct allows 32 KiB of ciphertext plus the tag
MAX_SKEW = 300  # seconds, the same as the relay

Kind = Literal["in", "out", "status"]
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_B64URL = re.compile(r"^[A-Za-z0-9_-]*$")


class CryptoError(Exception):
    """Anything that fails to verify or decode. The code names the check, never the data."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: object, *, max_chars: int = 65536) -> bytes:
    if not isinstance(text, str) or len(text) > max_chars or not _B64URL.fullmatch(text):
        raise CryptoError("bad_encoding")
    if len(text) % 4 == 1:
        raise CryptoError("bad_encoding")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf(ikm: bytes, *, salt: bytes | None, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


# -- keys -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EnvelopeKeys:
    """The two AES-256-GCM keys of one paired device. Never logged or stored outside the vault."""

    inbound: bytes  # device to runtime
    outbound: bytes  # runtime to device, and status

    def __repr__(self) -> str:
        return "EnvelopeKeys(<hidden>)"

    def to_bytes(self) -> bytes:
        return self.inbound + self.outbound

    @classmethod
    def from_bytes(cls, raw: bytes) -> EnvelopeKeys:
        if len(raw) != 2 * KEY_BYTES:
            raise CryptoError("bad_keys")
        return cls(raw[:KEY_BYTES], raw[KEY_BYTES:])


def new_key_pair() -> tuple[X25519PrivateKey, bytes]:
    private = X25519PrivateKey.generate()
    return private, private.public_key().public_bytes_raw()


def device_id(device_public: bytes) -> str:
    """A device is named by its public key, so neither side chooses the name."""
    return hashlib.sha256(b"syrion.device.v1\n" + device_public).hexdigest()[:32]


def derive_keys(
    private: X25519PrivateKey, peer_public: bytes, *, secret: bytes, device: str
) -> EnvelopeKeys:
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(peer_public))
    except ValueError as error:  # a wrong length or a low-order point
        raise CryptoError("bad_public_key") from error
    salt = hashlib.sha256(b"syrion.relay.v1 salt\n" + secret).digest()
    prefix = b"syrion.relay.v1 key\n" + device.encode("ascii") + b"\n"
    return EnvelopeKeys(
        inbound=_hkdf(shared, salt=salt, info=prefix + b"in", length=KEY_BYTES),
        outbound=_hkdf(shared, salt=salt, info=prefix + b"out", length=KEY_BYTES),
    )


# -- envelopes ------------------------------------------------------------------------------------


def additional_data(kind: str, device: str, seq: int, ts: int) -> bytes:
    return f"syrion.relay.v{VERSION}\n{kind}\n{device}\n{seq}\n{ts}".encode("ascii")


def _key_for(keys: EnvelopeKeys, kind: Kind) -> bytes:
    return keys.inbound if kind == "in" else keys.outbound


def seal(
    keys: EnvelopeKeys, *, kind: Kind, device: str, seq: int, ts: int, message: dict[str, Any]
) -> dict[str, Any]:
    plaintext = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(plaintext) > MAX_PLAINTEXT:
        raise CryptoError("too_large")
    nonce = os.urandom(NONCE_BYTES)
    ct = AESGCM(_key_for(keys, kind)).encrypt(
        nonce, plaintext, additional_data(kind, device, seq, ts)
    )
    return {
        "v": VERSION,
        "kind": kind,
        "device": device,
        "seq": seq,
        "ts": ts,
        "nonce": b64url(nonce),
        "ct": b64url(ct),
    }


@dataclass(frozen=True, slots=True)
class Opened:
    device: str
    seq: int
    ts: int
    message: dict[str, Any]


def envelope_device(envelope: object) -> str:
    """The device an envelope claims to be for, checked only for shape."""
    device = envelope.get("device") if isinstance(envelope, dict) else None
    if not isinstance(device, str) or not _HEX32.fullmatch(device):
        raise CryptoError("bad_envelope")
    return device


def open_envelope(
    keys: EnvelopeKeys, envelope: object, *, kind: Kind, after_seq: int, now: int
) -> Opened:
    """Check and decrypt one envelope of ``kind``. ``after_seq`` is the last seq accepted."""
    if not isinstance(envelope, dict) or set(envelope) != {
        "v",
        "kind",
        "device",
        "seq",
        "ts",
        "nonce",
        "ct",
    }:
        raise CryptoError("bad_envelope")
    device = envelope_device(envelope)
    seq, ts = envelope["seq"], envelope["ts"]
    if (
        envelope["v"] != VERSION
        or type(seq) is not int
        or type(ts) is not int
        or not 1 <= seq <= 2**53 - 1
        or ts < 0
    ):
        raise CryptoError("bad_envelope")
    if envelope["kind"] != kind:
        raise CryptoError("wrong_kind")
    nonce = b64url_decode(envelope["nonce"], max_chars=16)
    ct = b64url_decode(envelope["ct"], max_chars=43692)
    if len(nonce) != NONCE_BYTES or len(ct) < TAG_BYTES:
        raise CryptoError("bad_envelope")
    try:
        plaintext = AESGCM(_key_for(keys, kind)).decrypt(
            nonce, ct, additional_data(kind, device, seq, ts)
        )
    except InvalidTag:
        raise CryptoError("forged") from None
    # Only checked once the envelope is known to be genuine, so a forgery can't move the counter.
    if seq <= after_seq:
        raise CryptoError("replayed")
    if abs(now - ts) > MAX_SKEW:
        raise CryptoError("stale")
    try:
        message = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise CryptoError("bad_message") from None
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise CryptoError("bad_message")
    return Opened(device, seq, ts, message)


# -- pairing --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PairingSecret:
    """The one-time secret behind a QR code."""

    raw: bytes

    def __repr__(self) -> str:
        return "PairingSecret(<hidden>)"

    @classmethod
    def new(cls) -> PairingSecret:
        return cls(os.urandom(SECRET_BYTES))

    @property
    def pair_id(self) -> str:
        """The pairing's name on the relay; only someone with the secret can find it."""
        return _hkdf(self.raw, salt=None, info=b"syrion.pair.v1 id", length=16).hex()

    @property
    def _mac_key(self) -> bytes:
        return _hkdf(self.raw, salt=None, info=b"syrion.pair.v1 mac", length=32)

    def _mac(self, label: bytes, payload: bytes) -> bytes:
        message = b"syrion.pair.v1 " + label + b"\n" + self.pair_id.encode("ascii") + b"\n"
        return hmac.digest(self._mac_key, message + payload, "sha256")

    def seal(self, label: Literal["request", "reply"], message: dict[str, Any]) -> str:
        payload = json.dumps(message, separators=(",", ":")).encode("utf-8")
        return b64url(self._mac(label.encode(), payload) + payload)

    def open(self, label: Literal["request", "reply"], blob: object) -> dict[str, Any]:
        raw = b64url_decode(blob, max_chars=6144)
        tag, payload = raw[:MAC_BYTES], raw[MAC_BYTES:]
        if len(tag) != MAC_BYTES or not hmac.compare_digest(
            tag, self._mac(label.encode(), payload)
        ):
            raise CryptoError("forged")
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise CryptoError("bad_message") from None
        if not isinstance(message, dict) or message.get("v") != VERSION:
            raise CryptoError("bad_message")
        return message

    def registration_challenge(self, device_public: bytes) -> bytes:
        """The phone's passkey registration signs over this, binding the passkey to its key."""
        return hashlib.sha256(b"syrion.pair.v1 register\n" + self.raw + device_public).digest()

    def code(self, device_public: bytes, runtime_public: bytes) -> str:
        """The six digits the phone shows and the owner types on the PC."""
        digest = hmac.digest(
            self._mac_key, b"syrion.pair.v1 code\n" + device_public + runtime_public, "sha256"
        )
        return f"{int.from_bytes(digest[:4], 'big') % 1_000_000:06d}"

    def confirm_challenge(self, device_public: bytes, runtime_public: bytes) -> str:
        """What the owner's local passkey signs to confirm the pairing, as hex."""
        return hashlib.sha256(
            b"syrion.pair.v1 confirm\n"
            + self.pair_id.encode("ascii")
            + device_public
            + runtime_public
        ).hexdigest()
