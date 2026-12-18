# ADR-0053: Chat speaks as Syrion, and "Syrion" alone gets a spoken greeting

**Status:** Accepted · **Date:** 2026-12-11 · **Builds on:** ADR-0020, ADR-0022, ADR-0051

## Context
The owner asked for Chat to feel like talking to Syrion: when they say "Syrion", she greets them,
differently each time and to suit the morning or the night, and she is polite and obedient.
Until now Chat sent the model no system message, so it answered as a generic model, and
"Syrion" alone in Hands-free (ADR-0051 amendment) only played a chime.

## Decision
1. **A persona for the local model.** Every Chat request to a local model starts with one system
   message (`chat/persona.py`): it is Syrion, the owner's assistant on their own PC; polite, warm,
   respectful and willing to do what the owner asks; short answers with no emoji, because they are
   often heard. It talks to the owner as "you", and it is told what Syrion can and can't do
   (it can't open apps or files or set reminders), because a small model otherwise offers them.
   It holds the owner's local date and time and the part of the day (morning 5 to 11, afternoon
   12 to 17, evening 18 to 21, night 22 to 4), so a greeting can suit the time. It holds nothing
   from the owner's notes. It takes room from the context like any message, and the count of
   earlier messages shown in Chat is unchanged.
2. **Willing, not pretending.** "Obedient" never outranks the rules: the persona says that if
   Syrion doesn't know she says so, that she never claims to have done something she hasn't,
   and that anything changing the owner's data or leaving the PC needs the owner's approval. It
   grants nothing: tools, cards, passkeys and the gateway are unchanged, and a model's words
   still can't run anything from Chat.
3. **Not sent to the cloud, for now.** `cloud.chat` (SECURITY §5, ADR-0022) accepts only user and
   assistant messages, and its card shows everything that leaves the PC. That check is unchanged,
   so a cloud reply still comes without the persona. Allowing a fixed system message there is a
   separate decision.
4. **A greeting for "Syrion" alone.** In Hands-free, "Syrion" with nothing after it is answered
   aloud with a short polite greeting (`lib/greetings.ts`): "Good morning. How may I help you
   today?", "Good evening. I'm here.", "Yes? I'm listening." and others, picked at random from
   those for the time of day and those for any time, and never the same twice in a row. "Good
   night" is a goodbye, so it is never used. Hands-free waits while she speaks (as for any reading
   aloud), then listens for the message for 8 s without the wake word. When spoken replies are off
   in Settings → Voice, the chime plays as before. The greeting is made in the browser, not by a
   model, so it is instant and costs nothing; it is read by Piper like any reply.

## Consequences
- Local replies sound like Syrion, and a greeting gets one that suits the time of day.
- Cloud replies may still sound generic until decision 3 is revisited.
- A system message is now the first of the messages a local model gets; tests check its place
  and that it leaves room for the history (`tests/chat/test_persona.py`, `test_store.py`).

## Amendment (2026-12-18): greet once, then a word or two
Greeting at every "Syrion" made the owner wait through a full sentence each time. She now greets
once each time Chat opens; after that "Syrion" alone gets a short acknowledgement ("Yes?", "Go
ahead.", "I'm listening.", "Yes, go on.", "Listening."), never the same one twice in a row.
Opening Chat again, by hand or by the wake word (ADR-0058), greets again.
