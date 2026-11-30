# ADR-0023: Cloud usage and limits: every send counted before it goes, limits per model below the free tier's, and a refusal never reroutes

**Status:** Accepted · **Date:** 2026-11-30

## Context
After 4b (ADR-0022) each cloud message is a passkey-approved card, sent once. Nothing yet counts
what was sent, so the owner can't see how close a model is to its free limit, and a provider's
"rate limited" is the first warning. The owner uses free tiers only (Option B) and wants no
surprise billing. ADR-0009 says a failure is reported, never answered by another provider.

The free-tier limits are per model and differ widely. On 2026-11-30 the provider pages showed:
1,000 requests and 200,000 tokens a day for each Groq `gpt-oss` model
(console.groq.com/docs/rate-limits), 500 requests a day for Gemini 3.5 Flash Lite and 20 for
Gemini 3.8 Flash (the owner's AI Studio rate-limit page). Neither provider's API says which tier a
key is on.

## Decision
- **A ledger, `cloud_usage` (migration 0009).**
  - One row per send, keyed by the approved operation's hash (unique), with the provider, model,
    tier, outcome (`reserved`, `ok`, `error`, `cancelled`), error code, token counts, the
    paid-equivalent cost and the charge, all in integer micro-USD. It never holds the text.
  - The row is reserved in the same `BEGIN IMMEDIATE` transaction that checks the limits, after the
    gateway consumes the approval and before the provider is called. Two sends at once can't both
    take the last slot, and one operation can't be counted twice.
  - A reserved row counts at its estimate (prompt tokens plus the reply limit). When the send ends
    it is updated with the provider's counts. Counts the provider didn't give are estimated (the
    prompt estimate, and the reply at three characters a token), never left at zero.
- **Limits per model, `cloud_limits`.**
  - Requests and tokens over a rolling 24 hours, and a spending cap per calendar month (local time).
  - Syrion's defaults are a tenth below the free tier's published limits: 900 requests and 180,000
    tokens for each Groq model, 450 requests for Gemini 3.5 Flash Lite and 18 for Gemini 3.8 Flash.
    Gemini publishes no daily token limit, so none is set. Every spending cap is $0.
  - The registry records each model's free-tier figures and the date and page they were checked.
  - The owner changes the limits only at the PC: `syrion cloud limits` shows them with the last 24
    hours' use, `syrion cloud limits set MODEL --requests N --tokens N | --no-token-limit
    --spend-cap USD` changes them, and `reset` restores the defaults. Each change writes
    `cloud.limits_changed` with the old and new values. The dashboard can read the limits but never
    change them.
- **Checked twice.** Once before the card is made, so the owner never approves a card that can't be
  sent, and again at send, inside the reservation, because other cards may have used the room in
  between.
- **Over a limit: refused, never rerouted.**
  - The refusal is `daily_limit` or `spend_cap`. It says which limit, what was used, the free tier's
    figure, and how to change it. Before a card, no card is made. At send, the approval has been
    consumed and is marked failed, nothing is sent and nothing is counted.
  - The dashboard offers other usable models, as after any failure (ADR-0022). Syrion never picks
    one.
- **Free tier only.** `tier` allows only `free`, and a database check makes a free-tier row's charge
  $0. The spending cap is enforced on every send, and `refusal()` is tested with real charges, but
  with nothing charged it refuses nothing until a paid tier is added (see Consequences).
- **The Usage page and `GET /api/usage/cloud`** (signed-in, read-only) show, for each model grouped
  by provider: requests, tokens, failed, rate-limited, paid-equivalent cost and charged, for the
  last 24 hours and this month; what is left of today's limits; and when the oldest request stops
  counting. A model with nothing sent says "None yet".

## Consequences
- S-04 is now proved (`gateway/test_cloud.py`, `test_s04_*`): an approved card can't be sent to
  another model or provider, a provider failure never calls another provider, and a limit refusal,
  before or after approval, sends nothing anywhere.
- SECURITY §5 said a spending cap per provider, set in settings. It is per model, because the free
  limits are, and it is set at the PC, not in the dashboard, so a stolen dashboard session can't
  raise it.
- If billing is turned on at a provider, Syrion can't tell, records $0, and the cap doesn't see the
  real charges. The daily limits and the passkey per message still bound them. Adding a paid tier
  needs, in order: a migration that allows `paid` in `cloud_usage.tier`, a per-model tier setting
  that only the owner can change at the PC, a spending cap above $0 that refuses any request that
  would take the month past it, and an ADR for any change to the PRIVATE rule (SECURITY §5).
- The provider's own counters are the truth. Requests sent from elsewhere with the same key, or a
  provider that counts differently, can still produce `rate_limited` below Syrion's limit. That is
  reported as before and never retried.
- The free-tier figures go out of date when providers change them. They are dated in the registry
  and on the Usage page, and the owner can change Syrion's limits without a release.
