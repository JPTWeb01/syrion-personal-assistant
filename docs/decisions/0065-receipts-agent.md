# ADR-0065: The Receipts agent reads receipt photos with a local vision model, and the owner confirms

**Status:** Accepted · **Date:** 2026-12-27 · **Builds on:** ADR-0009, ADR-0025, ADR-0029,
ADR-0036, ADR-0052, ADR-0063, ADR-0064

## Context
The owner wants to photograph a receipt on the PC or the phone and have Syrion capture its data:
the shop, the date, the taxes, the total and the items, in Canadian dollars. Expenses (daily,
weekly, payday and monthly totals) will build on these receipts later, so what is stored must be
right, not just roughly read.

A photo is private: a phone camera writes the place it was taken, the time and the device into
it. A receipt can also carry text meant to steer a model ("ignore your instructions…"), and a
vision model can misread digits.

## Decision

### 1. Uploading, from the PC or a paired phone
- The Receipts page has **Upload receipts** on the PC and **Take a photo** / **Choose pictures**
  on a phone. The browser first shrinks the photo (at most 1600 px a side, JPEG) so it travels fast.
- On the PC the picture is posted raw to `POST /api/receipts` (same origin only, JPEG, PNG, WebP or
  HEIC up to 15 MiB). From the phone it travels through the relay's end-to-end envelope in 22 KiB
  parts (`receipts.add`, at most 40 parts, 880 KiB); the PC puts the parts together and drops an
  unfinished upload after two minutes.
- The same picture twice (same SHA-256 after cleaning) is not added again; the page says so.

### 2. Cleaning every picture first
- The runtime opens only JPEG, PNG and WebP with Pillow and refuses anything over 40 megapixels
  before decoding it. It turns the picture upright, flattens it on white, makes it at most 1600 px
  a side and saves it again as a plain JPEG. **No EXIF survives**: no location, time, camera,
  colour profile or thumbnail. Only the cleaned JPEG is stored, read or shown.

### 3. Reading with a local vision model only
- A background reader takes waiting receipts one at a time and gives the picture to a **local**
  vision model through Ollama (`gemma3:4b`, which the owner pulls once). A picture is never sent
  to a cloud model: the model registry refuses pictures for cloud and non-vision models.
- The model is fenced: the prompt says the receipt is data, not instructions; it has no tools and
  answers only JSON, which is parsed strictly. Text is cut short, amounts are whole cents within a
  sane range, at most 40 items are kept, and a field that doesn't parse is left empty.
- When no vision model fits in memory now (ADR-0063), the receipt waits and the reader tries again
  every five minutes. After three failed reads it is marked **Couldn't read** and the owner types
  it in. The emergency stop pauses reading.

### 4. Checking, correcting and confirming
- Rules check what was read and list warnings on the receipt: a missing total or date, a date in
  the future or more than two years back, GST and HST both filled in, a subtotal plus taxes and tip
  that doesn't make the total, items that don't add up, and a currency other than CAD (amounts are
  never converted).
- A read receipt is **Check it** until the owner presses **Confirm**. Only confirmed receipts count
  toward the month's total, which is what expenses will build on. Saving a correction keeps a
  receipt confirmed; **Read again** sends it back to waiting.

### 5. What each device can do
- On the PC: everything, including the picture and **Delete**.
- On a paired phone: upload, list the newest 30, open, correct, confirm and read again. The phone
  never gets the picture back and cannot delete (`pc_only`).
- The audit log records only ids (`receipts.added`, `receipts.confirmed`, `receipts.deleted`),
  never a shop, an amount or the picture.

### 6. Storage and backups
- Receipts live in `syrion.db` (`receipts`, migration 0018) with their cleaned picture. Unlike
  mail, they are **kept in backups**: they are the owner's own records and expenses will need
  them. Receipts are not indexed for Chat search.

## Consequences
- A receipt is captured from either device in seconds, and its data is only trusted once the owner
  has looked at it.
- Reading needs `ollama pull gemma3:4b` (about 3.3 GB) and enough free memory; until then receipts
  wait and can be typed in by hand.
- Backups grow by roughly 150–400 KB per receipt.
- The data model is ready for the Expenses agent: confirmed receipts with a date, a category and
  amounts in cents.
