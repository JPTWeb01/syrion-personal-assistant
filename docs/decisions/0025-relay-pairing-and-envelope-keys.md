# ADR-0025: Pairing a phone through the relay with a QR code, a code typed on the PC and a passkey of its own; envelope keys per direction

**Status:** Accepted · **Date:** 2026-11-30

## Context
ADR-0005 planned pairing on the local dashboard, with a short code shown on both sides. But the
local dashboard is `http://localhost:8765` and the phone never reaches it: the PC is not exposed
(ADR-0002), and a phone's browser that opens the remote dashboard has its own origin, keys and
passkey RP ID. Pairing has to cross the relay, which is untrusted (ADR-0024). Phase 5b builds the
runtime's half: the pairing, the envelope crypto, the polling client and what a paired device may
ask for. The browser's half is 5c.

## Decision
- **The PC starts a pairing** from the local dashboard (Settings → Paired devices) or nowhere else.
  It makes a one-time 128-bit secret and shows a QR code for
  `https://<relay>/pair#<secret>.<user handle>`. The fragment never reaches the relay. A pairing
  lasts 10 minutes, one at a time; starting another replaces it.
- **The phone answers through the relay.** It makes an X25519 key pair and registers a passkey for
  the relay's RP ID (user verification required) over a challenge bound to the secret and its
  public key. Its request (`v`, label, public key, registration) is MACed with a key derived from
  the secret and posted under an ID also derived from it. The relay can't read the secret, so it
  can't forge or alter a request. The runtime verifies the registration at home, as ADR-0024
  requires, and replies with its own public key, MACed the same way.
- **The owner types the phone's code on the PC.** Both sides derive a 6-digit code from an HMAC over
  both public keys. Someone who saw the QR code and raced the phone gets a different code. The PC
  takes one attempt: a wrong code refuses the pairing for good. The owner then confirms with a
  local passkey. Only then are the device, its keys and its passkey stored, and the relay told
  (`relay.device_paired`).
- **Envelope keys:** X25519, then HKDF-SHA256 with a salt from the pairing secret and a label naming
  the device and direction, giving two AES-256-GCM keys: `in` (phone to PC) and `out` (PC to phone,
  also used for status). The additional data covers `v`, `kind`, `device`, `seq` and `ts`. The keys
  live in Credential Manager (`Syrion/relay-device-<id>`), never in the database.
- **Replay and order:** each direction keeps its own last `seq`; status has a counter of its own. An
  envelope is accepted only with a higher `seq` and a `ts` within 5 minutes. A forgery never moves
  a counter.
- **A paired phone may ask for** chat (the same frames as the local WebSocket), the approvals list,
  approve and deny, stop, resume and status. Approving and resuming need a fresh assertion from
  the phone's own passkey every time, checked against the relay's RP ID and origin only. Actions
  are audited with actor `relay:<device>`. Anything else is refused.
- **Passkeys of two RP IDs** are kept apart: the local dashboard lists and revokes only `localhost`
  passkeys; a phone's passkey goes with its device. Revoking a device revokes its passkey, deletes
  its keys and removes it from the relay.
- **Polling, off by default.** `syrion relay setup` stores the 256-bit device token and prints only
  its SHA-256 for `php bin/relay token`. `syrion relay enable [--url]` and `disable` turn polling
  on and off (`relay.token_set`, `relay.enabled`, `relay.disabled`). It polls every 2 seconds while
  a browser is active on the relay and every 30 seconds otherwise. The address is read at startup
  and can't change while devices are paired.
- **`cryptography` is an explicit dependency**, not a transitive one.

## Alternatives
- **Code shown on both sides and compared by eye** (ADR-0005): a hurried owner taps "match"
  without reading. Typing the phone's code on the PC forces the comparison. Rejected.
- **Pairing on the local dashboard over the LAN**: needs the runtime to listen beyond loopback.
  Rejected (ADR-0002).
- **One key for both directions**: a reflected envelope could pass as the other side's. Rejected.
- **Registering the phone's passkey on the relay**: rejected in ADR-0024.

## Consequences
- Someone who controls the relay can delay, drop or refuse a pairing, but can't complete one or
  read anything. Someone who sees the QR code still needs the code on the phone and the owner's
  local passkey.
- The owner needs the PC and the phone together to pair, and a phone that loses its browser data
  must be paired again.
- A changed relay address needs a runtime restart, and unpairing every device first.
- The browser side (WebCrypto keys, the pair page, the transport) is 5c and must match
  `relay_client/crypto.py`; the shared vectors come with it.

Amends ADR-0005 (pairing and associated data).
