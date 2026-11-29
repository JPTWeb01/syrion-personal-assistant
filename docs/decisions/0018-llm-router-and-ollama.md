# ADR-0018: The LLM router and the Ollama adapter

**Status:** Accepted · **Date:** 2026-11-29

## Context
Phase 3 brings local AI. ARCHITECTURE §7 puts every model call behind one router. ADR-0009 says a
failed provider is never quietly swapped for another. The 2026-11-28 benchmark
(`docs/benchmarks/2026-11-28-ollama.md`) chose the models and the context sizes that fit the RTX 2070
Super's 8 GB.

While building this, the live check found that the `qwen3:4b` tag in Ollama is now the
**Qwen3-4B-Thinking-2507** build. It reasons before every reply and ignores `think: false`: the
reasoning then lands inside the reply text, ending with `</think>`. A one-sentence answer cost 434
tokens and 10 seconds. `qwen3:8b` is the original hybrid model and does honour `think: false`.

## Decision
- **One router, in `syrion_runtime.llm`.** It is the only code that calls a model provider. Phase 3
  has one provider, Ollama. Groq and Gemini join in Phase 4 behind the same `Provider` protocol.
- **A registry of allowed models.** A model that is not listed can't be used:

  | Model | Context | Tools | Thinking | Role |
  |---|---|---|---|---|
  | `qwen3:4b-instruct-2507-q4_K_M` | 8192 | yes | no | Default |
  | `qwen3:4b` (Thinking-2507) | 8192 | yes | always | Reasoning |
  | `qwen3:8b` | 4096 | yes | optional | Higher quality, short context |
  | `gemma3:4b` | 16384 | no | no | Long documents |

  The default is the instruct build of the same 4B model, so a plain question gets a plain answer.
  For a model that always thinks, the router asks Ollama for the reasoning separately
  (`think: true`), so it never mixes into the reply. `syrion ask` shows the reasoning only with
  `--think`.
- **Refuse before sending.** Each refusal explains itself:
  - an unknown model;
  - a capability the model lacks (tools, structured output, thinking);
  - a request that will not fit the context window.
  The estimate is about 3 characters per token plus 8 tokens per message, and it includes the
  reply budget (`max_tokens`, default 1024). It is cautious on purpose, so it may refuse a request
  that would just have fitted.
- **No fallback, ever (ADR-0009).**
  - Retries stay on the same provider and model: at most 2, with 0.5 s and then 1 s backoff.
  - They happen only before any output, and only for `unavailable`, `timeout` and 5xx
    `provider_error`.
  - A missing model, an error message inside the stream or a malformed reply is not retried.
  - A failure is reported with a normalized code; the caller decides what to do next.
- **A circuit breaker per provider.**
  - Three provider faults in a row open it for 30 seconds.
  - After that, one trial request decides whether it closes or reopens.
  - Refusals, cancellations and the stop don't count as faults.
- **Ollama on loopback only.**
  - `SYRION_OLLAMA_URL` must be `http://` with a loopback IP and a port. A host name is refused,
    because it could resolve anywhere.
  - The HTTP client ignores proxy environment variables (`trust_env=False`), so prompts can't
    leave the PC through this adapter.
  - `SYRION_OLLAMA_KEEP_ALIVE` (default `5m`) controls how long Ollama keeps a model in VRAM
    after a reply.
- **The emergency stop.**
  - A request is refused while a stop is on.
  - During a reply the router checks the stop about every 0.5 s. If a stop is on, it closes the
    connection, which makes Ollama stop generating, and the reply ends with `stopped`.
  - Closing the stream from the caller's side cancels the reply the same way.
- **Usage, never content.** Migration 0007 adds `llm_usage`, with one row per request:
  - time, provider and model;
  - outcome (`ok`, `error` or `cancelled`) and the error code;
  - token counts, load time and duration.
  The table has no column for prompts or replies, and a test checks that.
- **Model output is untrusted (SECURITY §2).** A tool call in a reply is only a suggestion.
  `syrion ask` prints it and runs nothing. From 3c, a suggested call becomes a gateway proposal.
- **New runtime dependency:** `httpx2`, already used by the tests.

## Consequences
- The owner must pull the default model once: `ollama pull qwen3:4b-instruct-2507-q4_K_M`.
  `syrion models` shows any model that is missing, with the command to pull it.
- The stop is noticed between streamed lines. If Ollama is still loading a model and has sent
  nothing, the stop is noticed when the first line arrives, or when the read times out after
  120 s. Phase 3c adds cancellation from the chat connection.
- The context check is an estimate, not the model's tokenizer. A real overflow still shows up as
  a truncated reply (`done_reason: length`).
- If an Ollama tag changes what it points to, as `qwen3:4b` did, the registry can be wrong
  without notice. The optional live tests (`SYRION_OLLAMA_TESTS=1`) check the behaviour that
  matters: no reasoning in the default reply, separate reasoning for `qwen3:4b`, and tool calls.
