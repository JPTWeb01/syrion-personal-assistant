# ADR-0026: One dashboard build for the PC and the phone, a relay transport in WebCrypto, and only derived keys kept in the browser

**Status:** Accepted · **Date:** 2026-11-30

## Context
Phase 5b built the runtime's half of the relay (ADR-0025): pairing, envelopes and remote dispatch,
tested against a simulated phone. Phase 5c is the browser's half. The phone opens the dashboard on
the relay's origin, never the PC's, so it has its own RP ID, its own keys and no WebSocket to the
runtime. It must pair, sign in, chat, approve, stop and resume, and show when the PC isn't there.
Deploying the relay is 5d.

## Decision
- **One static export, two modes.** The mode comes from the page's hostname: `localhost`,
  `127.0.0.1` and `[::1]` are local, anything else is remote. Local mode is unchanged. In remote
  mode `api` goes through the relay; calls with no remote form (audit, passkeys, usage, history,
  pairing, cloud keys, system status) are refused with `pc_only` instead of half-working, and the
  phone's navigation shows only Home, Chat, Approvals and Settings.
- **The relay transport** (`src/lib/relay/`) mirrors `relay_client/crypto.py`: X25519, HKDF-SHA256
  and AES-256-GCM in WebCrypto, the same associated data, sequence and clock rules, 32 KiB limit.
  Requests carry a random 128-bit `rid`; the PC's sealed `result` resolves it. A request the PC
  doesn't answer in 60 seconds fails with `pc_offline` and says what is sent still runs if the PC
  comes back within 5 minutes. Chat uses a WebSocket-like adapter over the same envelopes, so the
  chat page keeps one code path.
- **Polling:** the outbox every 2 seconds while the page is visible or a request is pending,
  otherwise every 15; status every 10. Every outbox id read is acknowledged, so the relay deletes
  it. The PC counts as online if its last sealed status is at most 90 seconds old; a status from
  the future means the phone's clock is wrong, and the page says so.
- **What the browser keeps:** IndexedDB holds the device id, its label, when it was paired, the
  three sequence counters, and the two derived AES-GCM keys as non-extractable `CryptoKey`s. The
  X25519 private key is generated non-extractable, lives only in the pair page's memory, and is
  never stored. The pairing secret is read from the URL fragment once, then removed from the
  address bar and the history. Nothing goes in `localStorage`; the relay's CSRF token stays in
  memory.
- **The pair page** (`/pair`) checks for a secure context, WebAuthn and X25519, registers the
  phone's passkey for the relay's RP ID over the challenge bound to its public key, posts the
  sealed request, shows the 6-digit code, and saves the keys only after the PC's sealed `paired`.
- **The phone's states are explicit:** not paired, unpaired by the PC (`unknown_device`, with
  Forget this phone in Settings), signed out, relay unreachable, PC offline (last seen), and phone
  clock wrong. Chat messages are capped at 8,000 characters remotely so a message fits an envelope.
- **Shared vectors:** `services/runtime/tests/relay/make_vectors.py` writes
  `packages/contracts/relay/crypto.vectors.json` (keys, HKDF output, sealed envelopes, pairing MACs
  and codes); Python checks it in `test_vectors.py` and the dashboard reproduces every value in
  `e2e/relay-crypto.unit.spec.ts`.
- **Phone tests on a fake origin.** Playwright serves `out/` at `https://syrion.test` with
  `page.route`, plus an in-memory relay and a simulated PC written with the dashboard's own crypto
  module, at 360×780 with a CDP virtual authenticator, and checks every page with axe.

## Alternatives
- **A second build for the phone:** two artifacts to deploy and keep in step. Rejected.
- **Choosing the mode from a build-time variable:** a wrong build silently talks to the wrong
  place. The hostname can't lie about where the page runs. Rejected.
- **Storing the X25519 private key** to re-derive keys later: one more secret at rest for no gain,
  since the derived keys are all the phone needs. Rejected.
- **An end-to-end test with the real PHP relay and runtime over `http://`:** the relay accepts
  plain HTTP only on `localhost`, which is also the local dashboard's RP ID, and `relay.localhost`
  doesn't resolve in Python on Windows. Replaced by the shared vectors, which prove both crypto
  sides agree, and the fake-origin tests, which prove the browser flow. Each real side keeps its
  own tests (ADR-0024, ADR-0025).

## Consequences
- A phone that loses its browser data must be paired again; the PC still lists it until revoked.
- The phone can't see audit, passkeys, usage or saved chats; those stay on the PC's dashboard.
- The full path through the deployed relay is first exercised in 5d.

Builds on ADR-0024 and ADR-0025.
