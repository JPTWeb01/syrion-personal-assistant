# ADR-0021: Cloud adapters for Groq and Gemini, keys in Credential Manager, refused until approved

**Status:** Accepted · **Date:** 2026-11-29

## Context
Phase 4 adds Groq and Gemini behind the LLM router (ADR-0018). SECURITY §5 says each cloud
transmission is a separate R2 approval that shows the exact payload, and ADR-0009 says a failure is
reported, never answered by another provider. The owner also wants no surprise bill: both providers
are used on their free tiers only.

Phase 4 is split in three:
- **4a (this ADR):** API keys, the two adapters and the cloud models in the registry. Nothing can be
  sent to the cloud yet.
- **4b:** cloud transmission cards and the escalation flow.
- **4c:** cost estimates, spending limits, the usage page and the S-04 exit check.

## Decision
- **Keys live in Windows Credential Manager** (SECURITY §11).
  - `syrion keys set|list|remove groq|gemini`, run by the owner at the PC. The key is read with a
    hidden prompt, never as an argument, so it isn't kept in shell history.
  - Generic credentials named `Syrion/groq` and `Syrion/gemini`, stored per machine for the
    Windows account that runs the command. They are read through `ctypes` (CredReadW, CredWriteW,
    CredDeleteW), with no new dependency.
  - In memory the key is an `ApiKey`: its `repr` and `str` say `<hidden>`, it can't be pickled,
    and it is revealed only when the SDK client is made. A key that doesn't look like a key is
    refused without echoing it.
  - Setting or removing a key writes `cloud.key_set` or `cloud.key_removed` to the audit log, with
    the provider only.
  - On other systems there is no store: no key can be set, so every cloud model reports no key.
- **The official SDKs, pinned exactly:** `groq==1.7.0` and `google-genai==3.6.1`.
  - Each request makes its own client and closes it. SDK retries are off (`max_retries=0`, one
    attempt), and the router doesn't retry a cloud model either, so one approved message is sent
    once at most.
  - Errors are mapped to router codes without the provider's message text, which can quote the
    request: `rate_limited`, `auth_failed`, `not_configured`, `timeout`, `unavailable`,
    `provider_error`, `bad_response`.
  - `rate_limited` says which free limit ran out and when it resets, and asks the owner to choose:
    the local model, the other provider (a new approval) or waiting. Nothing is chosen for them.
- **Cloud models in the registry:**
  - Groq: `openai/gpt-oss-120b` and `openai/gpt-oss-20b`, with tools and structured output off
    for now.
  - Gemini: `gemini-3.5-flash-lite` and `gemini-3.8-flash`, marked `free_tier_trains` because
    Google may use free-tier content to improve its products.
  - Paid-tier prices in micro-USD per million tokens, each with the source and date it was checked.
    They are used for estimates in 4c; on the free tier nothing is charged.
  - They use no memory here, so the resource guard doesn't check them, and its "models that fit
    now" hint lists local models only. A busy GPU is never a reason to suggest the cloud.
- **The router refuses every cloud model until approvals exist.**
  - The router takes an optional `cloud_gate`. With no gate, a cloud request is refused with
    `approval_required` after the stop check and before any key is read.
  - The runtime builds the router without a gate in 4a, so the chat, `syrion ask` and every API
    refuse cloud models even with keys set. 4b adds the gate that checks a consumed approval.
  - The dashboard chat offers only local models. The system panel shows cloud models with their
    key state, never a fit.
- **Billing safety is the owner's account setup**, shown when a key is set:
  - Groq: an account with no card on file (console.groq.com, Settings, Billing).
  - Gemini: a key from a Google Cloud project with no billing account. PRIVATE content must never
    be sent to Gemini's free tier; 4b enforces that on the card, and RESTRICTED content never goes
    to any cloud.

## Consequences
- Credential Manager entries belong to one Windows account. When the runtime moves to the
  `syrion-runtime` account (ADR-0017), the keys must be set again as that account.
- A free-tier limit stops work with the cloud until it resets or the owner chooses another way.
  That is the intended cost of never being billed.
- Prices and model names change. The registry records when each was checked, and a change is a
  reviewed edit.
- An opt-in live test (`SYRION_CLOUD_TESTS=1`, Windows, keys set) sends one fixed sentence to each
  provider directly, never the owner's content.
