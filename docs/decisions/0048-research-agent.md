# ADR-0048: The Research agent, answers from the owner's own notes first and the cloud only if asked

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0021, ADR-0033, ADR-0036

## Context
Chat can already search the owner's notes and chats (ADR-0033), but a research question there is
mixed into a conversation, is answered by whichever model the chat uses, and leaves nothing behind
unless the owner copies it out. The roadmap's Research agent should answer a question from what
the owner already wrote, show exactly where each fact came from, ask a cloud model only when the
owner chooses to, and keep the result as a note on request, without opening a new way to send
private data out or to write anywhere in the vault.

## Decision
1. **A Research agent with two tools.** It may propose `cloud.chat` (R2, the chat's own card) and
   `obsidian.create_note` (R1, never overwrites), and nothing else (S-08).
2. **Asking needs no card.** Like Chat, asking runs under the owner's standing Chat search switches
   for this PC (`remote=False`), with each passage checked again as it is read and RESTRICTED notes
   never used; the search is audited as `chat.searched` by `agent:research`, without the question.
   If every source is off the question is refused (`search_off`). When something is found, only the
   local model (`gemma3:4b`, the one project refresh drafts with) reads the passages, fenced as
   data, and writes an answer of at most 8 sentences that cites them as `[n]` and says so when the
   passages don't answer. When the model isn't running, can't load or answers with nothing, the
   page shows the start of each passage instead and says why. Syrion never picks another model.
3. **Ask the cloud too sends only the question.** The page sends a model name and whether the owner
   ticked "This question contains nothing private"; the agent builds the chat's ordinary cloud card
   for the last question alone, as a new conversation with no history, never the passages, the
   local answer or the source names. It is PRIVATE unless ticked, so the chat's rules apply: a
   model whose free tier trains on requests refuses a PRIVATE question, secrets are refused, and
   the daily limits and spend caps hold. The reply is collected whole and shown apart, labelled as
   the model's own knowledge and not a web search.
4. **Save as note.** The page sends only `save`. The agent writes the question, the local answer,
   the source headings (never the passages) and the cloud answer, if any, as a new note
   `04_Resources/Research/YYYY-MM-DD <question>.md`, through an `obsidian.create_note` card. The
   folder must already exist; Syrion never makes it. Link and embed brackets in the text are broken
   up so the note links nothing the owner didn't write.
5. **A Research page, on the PC only.** A WebSocket (session and Origin checked, frames of at most
   2048 characters, questions of at most 500) carries ask, cloud, save and cancel. The last answer
   is kept in memory until the runtime restarts. The relay has no message for it; from the phone,
   Chat's own search remains.

## Consequences
- The owner gets cited answers from their own notes without anything leaving the PC, and decides
  question by question whether a cloud model sees the question.
- The local answer is only as good as `gemma3:4b` and the passages found; the sources are always
  shown so it can be checked.
- No web search: the cloud model answers from its training. Fetching pages is left for later and
  would need its own ADR (S-16).
