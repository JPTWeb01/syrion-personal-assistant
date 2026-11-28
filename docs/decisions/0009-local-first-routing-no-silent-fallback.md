# ADR-0009: Local-first routing with no silent provider fallback

**Status:** Accepted · **Date:** 2026-11-28

## Context
The owner's other projects (pamangan.com, Job Finder) fall back between providers automatically.
Syrion handles private data, so silent fallback would send data to the cloud without consent.

## Decision
- Ollama is the default for every request.
- When local inference can't do a task, the router stops and explains why. Sending to Groq or
  Gemini is a separate R2 approval showing provider, model, payload, files, purpose and cost.
- If a provider fails, the failure is reported. Trying another provider is a new request with a new
  approval.
- Paid usage is off by default, with spending caps per provider.

## Consequences
- More prompts than an automatic fallback, in exchange for full control over data leaving the PC.
- Groq's free quota is shared with the owner's other projects, so usage tracking shows remaining
  quota where the API exposes it.
