# ADR-0002: Hostinger relay is an untrusted courier; runtime polls outbound

**Status:** Accepted · **Date:** 2026-11-28

## Context
The remote dashboard must work away from home without exposing the home PC. Hostinger Premium is
shared hosting (PHP + MySQL only, no persistent sockets, 40 shared entry processes) and hosts five
other live sites, including two WordPress installs, under one OS account. A compromise of any of
those sites gives access to everything on the account.

## Decision
- The runtime makes only **outbound** HTTPS requests to a PHP relay. No inbound ports, tunnels or
  port forwarding on the home network.
- **Adaptive short polling:** about 2 s while a remote session is active, backing off to about 30 s
  when idle. No long-polling, because held requests consume shared entry processes.
- The relay is treated as **untrusted**: it stores only encrypted envelopes
  ([ADR-0005](0005-end-to-end-relay-encryption.md)) and cannot authorize anything
  ([ADR-0004](0004-passkey-signed-approvals.md)).
- The runtime also serves the dashboard on `127.0.0.1` for full-featured use at home.

## Consequences
- Remote replies are chunked rather than token-streamed. Latency is about 2 s.
- Remote use needs the PC to be on.
- The relay can move to any PHP host, or be re-implemented elsewhere, without touching the runtime.

## Alternatives rejected
- **Opening an inbound port or using a reverse tunnel to the PC:** exposes the home network.
- **Hosting the runtime on Hostinger:** not supported, and it would put private data on shared
  hosting.
