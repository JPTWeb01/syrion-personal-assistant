# ADR-0022: Cloud transmission cards: one passkey approval per cloud message, and the owner chooses after a failure

**Status:** Accepted · **Date:** 2026-11-29

## Context
After 4a (ADR-0021) the router refuses every cloud model with `approval_required`. SECURITY §5 says
each cloud transmission is its own R2 approval that shows the exact payload. ADR-0009 says a failure
is reported, never answered by another provider. The owner uses free tiers only (Option B):
Gemini's free tier may train on requests, so PRIVATE content never goes there, and RESTRICTED
content never goes to any cloud.

## Decision
- **The chat is the first agent.**
  - A message to a cloud model makes one `cloud.chat` operation, proposed to the Permission Gateway
    by agent `chat`. It is R2, so it gets a card of its own and is never batched.
  - Its parameters are everything that leaves the PC: the provider, the model, every message in
    full, the reply limit, the classification, whether earlier messages are included, and the
    paid-tier cost estimate in integer micro-USD.
  - The card waits for the default approval TTL (5 minutes). It also shows in the Approvals queue.
- **Nothing goes out until the gateway consumes the approval.**
  - The owner approves the card with a passkey through the approvals API. The passkey signs the
    runtime's own hash of the operation. Then the dashboard sends `approved` on the chat socket.
  - The chat runs the operation through `execute_stream`, which consumes the approval once.
  - The router checks again, through the cloud gate (`CloudLink.gate`): the request must match an
    operation that was consumed and hasn't finished, field for field, and each operation can be sent
    once. A forged or replayed request is refused before any key is read.
  - The owner's message is stored only after the provider starts answering. A refusal or failure
    stores nothing and gives the text back.
  - Discarding the card, closing the chat or an emergency stop cancels it.
- **Content checks before a card is made.** Refusals never repeat the owner's text.
  - RESTRICTED: text that looks like a secret (API keys from Groq, Google, OpenAI, GitHub, AWS or
    Slack; private keys; `password=`) is refused for every provider with `restricted`. The refusal
    names the kind of secret, not where it was.
  - Everything is PRIVATE unless the owner ticks "This contains nothing private" (PUBLIC). Gemini,
    marked `free_tier_trains`, refuses PRIVATE with `private_to_trainer`. Groq takes either, and
    the card shows PRIVATE highlighted.
- **What is sent.**
  - By default the same earlier messages the local model would get, capped at 8,000 tokens and at
    the size of one operation (64 KiB). Every message is shown in full on the card.
  - The owner can tick "Send only this message".
  - Both ticks sit on the composer, not the card, because each changes the operation and so its
    hash. Changing one after the card is shown would need a new card anyway.
- **No retries, no switching.**
  - The cloud adapters make one attempt (ADR-0021) and the router doesn't retry a cloud model.
  - A failure (rate limit, timeout, provider error, missing key and so on) comes back as `refused`
    with the reason. The dashboard offers up to three other usable models: local first after a
    cloud failure, cloud first after "not enough memory". Picking one sends the message again, and
    a cloud model makes a new card. Syrion never picks one by itself.
  - A missing key or an emergency stop is reported before a card is made, so the owner never
    approves a card that can't be sent.
- **Audit.** Each attempt that reached the gateway's execution writes `cloud.transmitted`: provider,
  model, classification, outcome (`complete`, `stopped`, `error`), the error code, and token counts.
  It never includes the text. The gateway's own approval events record the proposal, the decision
  and the consumption as before.
- **The system status API** adds `free_tier_trains` to each model, so the dashboard can require the
  tick before Gemini.

## Consequences
- Every cloud message costs a passkey touch. That is the intended price of per-request consent.
- The secret patterns are a backstop, not a classifier. A secret in an unusual shape can still pass,
  which is why the card shows the full payload and the owner reads it before approving.
- A cloud card takes the chat's one reply slot: the owner must approve or discard it before the next
  message.
- S-08 now covers a real agent: the chat proposes and executes only through the gateway
  (`gateway/test_boundary.py`, `gateway/test_cloud.py`).
- Cost limits, the usage page and the S-04 exit check followed in 4c (ADR-0023).
