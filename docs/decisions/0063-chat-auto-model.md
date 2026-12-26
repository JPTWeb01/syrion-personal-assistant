# ADR-0063: Auto, the best local model that fits now, for each Chat message

**Status:** Accepted · **Date:** 2026-12-25 · **Builds on:** ADR-0009, ADR-0019, ADR-0020

## Context
Chat kept the model picked last for as long as the page stayed open. How much video memory is free
changes all the time: a game, a video or many browser tabs take some, and closing them gives it
back. On the owner's RTX 2070 Super (8 GB), `qwen3:8b` needs about 5.7 GiB and fits only when the
desktop holds little; on a busy day about 4.3 GiB is free. A model picked when it fitted is then
refused with "doesn't fit now" (ADR-0019) until the owner picks another by hand, message after
message.

ADR-0009 says the router never swaps the chosen model for another, so that nothing is sent where
the owner didn't choose.

## Decision
1. **An Auto choice, first in the list and the default**, on the PC and on a paired phone. The
   page sends the model `auto`; a named model works as before, and no model (`null`) still means
   the default.
2. **For each message the runtime picks among the local models, best first:** `qwen3:8b` (the best
   replies, the shortest context: 4,096 tokens), the default `qwen3:4b-instruct-2507-q4_K_M`, then
   `gemma3:4b` (the longest context). A model must be installed, fit in memory now (the resource
   guard's own check, read fresh), and hold the whole conversation and the new message with room
   for the reply. When Chat search will run, room is also kept for the most it may add. The first
   that does is chosen. When none holds everything, the one that fits with the longest context
   keeps the most. When none fits, the refusal gives each model's reason.
3. **The reasoning build (`qwen3:4b`) is left out:** it thinks before every reply, which is slow
   for a chat. The owner can still pick it.
4. **Auto never picks a cloud model.** A cloud request sends the owner's words off the PC and may
   cost money, so it stays the owner's own choice with its approval card (ADR-0022).
5. **Choosing Auto is the owner's choice, so this is not a fallback.** The pick happens once,
   before anything is sent. A failure after that is reported as before, never retried with another
   model, and the refusal offers other models as buttons (ADR-0009).
6. **Each reply shows the model that wrote it,** as before, and the picker stays on Auto for the
   next message.

## Consequences
- The owner no longer meets "doesn't fit now" while the PC has room for any local model.
- `qwen3:8b` is used for short conversations when it fits; a longer conversation moves to the 4B,
  which keeps all of it, instead of qwen3:8b leaving older messages out.
- With search on, Auto keeps room for passages it may not need, so it moves to the 4B a little
  sooner than strictly necessary. That trade keeps a reply with sources from running out of room.
- Each message asks Ollama which models are installed and loaded and reads the GPU once more,
  which takes milliseconds.
- The memory can change between the check and the load; then the guard refuses as before, and the
  next message picks again.
