# Syrion relay

An untrusted courier between the owner's browser and the Syrion runtime on the home PC
([ADR-0002](../../docs/decisions/0002-untrusted-relay-outbound-polling.md),
[ADR-0003](../../docs/decisions/0003-plain-php-relay.md),
[ADR-0024](../../docs/decisions/0024-relay-design-and-webauthn-library.md)).

The relay holds end-to-end encrypted envelopes for a few minutes and nothing else. It can't read
them, can't authorize anything, and never connects to the PC: the runtime polls it.

Plain PHP 8.2+, PDO and MySQL 8.0+ or MariaDB 10.6+. One runtime dependency,
`report-uri/passkeys-php`, for passkey login.

## Layout

| Path | What |
|---|---|
| `public/api/index.php` | The only file in the web root: finds the relay root and hands over to `src/bootstrap.php` |
| `src/` | The application. `App.php` holds the routes; everything else is one class per concern |
| `migrations/` | Numbered SQL files, applied once each and recorded in `schema_migrations` |
| `bin/relay` | The CLI: migrations, the purge job, the device token hash, status |
| `config.example.php` | Copy to `config.php` (git-ignored) next to `src/`, outside the web root |
| `tests/` | PHPUnit tests against a real database |

## Who may call what

**The runtime** sends `Authorization: Bearer <token>`, where the token is 32 random bytes in
base64url. The relay keeps only its SHA-256. A request that carries an `Origin` header is refused,
so a browser can never use the runtime's routes.

**The owner's browser** signs in with a passkey and gets a `__Host-syrion` cookie (Secure,
HttpOnly, SameSite=Strict, Path=/). Every browser request must come from the configured origin:
`Origin` must match (it is required on anything but GET), and `Sec-Fetch-Site`, when sent, must be
`same-origin`. State-changing requests also need `X-CSRF-Token`, an HMAC of the session token
returned at login. Sessions end after 15 minutes idle or 8 hours.

The relay never registers a passkey. The runtime verifies registrations at home and pushes the
public keys with `PUT /api/runtime/credentials`. In the same way, only the runtime pairs devices.

**A phone that is pairing** has no session. It may post one pairing request and read the reply,
both opaque blobs MACed with a secret only the PC and phone know (ADR-0025). The relay only keeps
them for 10 minutes.

## Routes

All bodies are JSON (`Content-Type: application/json`). Responses are JSON with `no-store`.

| Route | Caller | Does |
|---|---|---|
| `GET /api/health` | anyone | `{"status":"ok"}` |
| `POST /api/auth/login/options` | browser | A WebAuthn challenge (2 minutes, single use) and its `challenge_id` |
| `POST /api/auth/login/verify` | browser | `{challenge_id, credential}`: checks the assertion (user verification required) and sets the cookie; returns `csrf_token` |
| `GET /api/auth/session` | browser | The current session, or 401 |
| `POST /api/auth/logout` | browser | Ends the session |
| `POST /api/inbox` | browser | `{envelope}` of kind `in`, for a paired device |
| `GET /api/outbox?device=&after=` | browser | Up to 50 `out` envelopes for the device after the given id |
| `POST /api/outbox/ack` | browser | `{device, ids}`: deletes delivered envelopes |
| `GET /api/status?device=` | browser | The latest status envelope for the device, or `null` |
| `POST /api/pair` | phone | `{id, request}`: a pairing request (10 minutes, at most 20 pending). 10 per 5 minutes per address, 60 in all |
| `GET /api/pair?id=` | phone | `{reply}`: the runtime's reply, or `null` |
| `GET /api/runtime/inbox?after=` | runtime | Up to 50 `in` envelopes, plus `remote_active` (a browser polled in the last 2 minutes) |
| `POST /api/runtime/inbox/ack` | runtime | `{ids}`: deletes delivered envelopes |
| `POST /api/runtime/outbox` | runtime | `{envelopes}`: up to 25 `out` envelopes, all or none |
| `PUT /api/runtime/status` | runtime | `{envelope}` of kind `status`; kept only if its `seq` is newer |
| `PUT /api/runtime/credentials` | runtime | `{credentials: [{passkey_id, credential_id, public_key}]}`: replaces the passkeys (ES256 or RS256, at most 20). Sessions of a removed or changed passkey end |
| `PUT /api/runtime/devices` | runtime | `{devices: [hex32]}`: replaces the paired devices (at most 20). A removed device's envelopes and status go with it |
| `GET /api/runtime/pair` | runtime | `{pairings: [{id, request}]}`: the pending requests |
| `PUT /api/runtime/pair` | runtime | `{id, reply}`: answers a request |
| `POST /api/runtime/pair/delete` | runtime | `{id}`: deletes a pairing; returns `{deleted}` |
| `PUT /api/runtime/token` | runtime | `{token_hash}`: rotates the device token. The old one stops working at once |

The envelope format is `packages/contracts/relay/envelope.schema.json`, with test vectors beside
it. An envelope's `ts` must be within 5 minutes of the relay's clock, and `seq` must be new for
its queue and device.

## Limits

| What | Limit |
|---|---|
| Body | 64 KiB from a browser, 256 KiB from the runtime |
| Envelope lifetime | 15 minutes (status: 10 minutes) |
| Queue depth per device | 100 inbox, 500 outbox |
| Browser requests | 600 a minute per address |
| Login challenges | 30 a minute per address |
| Failed logins | 10 per 5 minutes per address, 50 per 5 minutes in all |
| Inbox posts | 120 a minute per session |
| Runtime requests | 1,200 a minute; 20 bad tokens per 5 minutes |

Addresses come from `REMOTE_ADDR` only, and are stored as a keyed hash. A refusal sends
`Retry-After`.

## Errors

Every error is `{"error": "<code>"}`.

| Status | Codes |
|---|---|
| 400 | `bad_request`, `bad_envelope`, `wrong_kind`, `clock_skew`, `bad_credential` |
| 401 | `unauthenticated`, `login_failed` (every login failure looks the same) |
| 403 | `origin`, `csrf`, `unknown_device` |
| 404, 405 | `not_found`, `method_not_allowed` (with `Allow`) |
| 409 | `duplicate` (a `seq` already queued) |
| 413, 415 | `too_large`, `unsupported_media_type` |
| 429 | `rate_limited`, `queue_full` |
| 500 | `internal`. The log gets the exception's class and location, never its message |

## CLI

```sh
php bin/relay status          # pending migrations and row counts
php bin/relay migrate         # apply pending migrations
php bin/relay purge           # delete expired envelopes, pairings, sessions, challenges, old counters (cron)
php bin/relay token HASH      # set the device token's SHA-256 (64 hex), e.g. on first setup
```

## Tests

Docker runs everything against a throwaway database, the same way CI does:

```sh
docker compose -f compose.test.yaml run --rm --build test   # composer install, audit, PHPStan, PHPUnit
docker compose -f compose.test.yaml down -v
```

`PHP_VERSION` (8.2, 8.4) and `DB_IMAGE` (`mysql:8.4`, `mariadb:11.4`) pick the CI matrix cell.
