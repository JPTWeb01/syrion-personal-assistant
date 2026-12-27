# ADR-0066: The Expenses agent totals confirmed receipts by day, week, pay period or month

**Status:** Accepted · **Date:** 2026-12-27 · **Builds on:** ADR-0026, ADR-0029, ADR-0052,
ADR-0065

## Context
The owner wants to see what they spent, in Canadian dollars, by day, week, pay period or month,
chosen in a settings section. The Receipts agent (ADR-0065) already captures receipts, with
amounts in cents, a date and a category, and nothing counts until the owner confirms it.

Paydays differ between people: every week, every two weeks, twice a month (the 15th and the last
day, for example) or once a month. A spreadsheet export is useful, but a cell that starts with
`=` is run as a formula when the file is opened.

## Decision

### 1. Only confirmed receipts in CAD count
- A period's total is the sum of **confirmed** receipts in **CAD** that have a total and a date in
  the period. Nothing is converted or guessed.
- The page says what was left out: receipts dated in the period that aren't confirmed yet,
  receipts in another currency, and confirmed receipts with no date.
- Expenses reads receipts only. It writes nothing but its own settings, has no tools and no
  model: every number is plain arithmetic in the runtime.

### 2. Periods
- **Day**, **Week** (starting on the weekday the owner picks), **Pay period** and **Month**.
- A pay period runs from one payday to the day before the next:
  - every week or every two weeks: counted from one payday the owner picks;
  - twice a month: two days of the month, the first before the 28th; 31 means the last day, and
    a day a month doesn't have moves to its last day;
  - once a month: one day of the month, the same way.
- The page steps back up to 520 periods and forward one. Each report also gives the period
  before's total, the total by category, the total by day and the newest receipts counted.

### 3. Budgets
- An optional budget per kind of period (day, week, pay period, month), in cents. The page shows
  what is left, or how much over.

### 4. Settings
- Stored as one JSON value in `runtime_meta` (`expenses.settings`), so they are in backups like
  the rest of `syrion.db`. A bad stored value falls back to the defaults (month, Monday, every two
  weeks, no budgets).
- Saved with `POST /api/expenses/settings` (same origin only), checked strictly (unknown fields
  refused). The audit log records `expenses.settings_changed` with the period and the schedule
  only, never a payday or a budget.

### 5. What each device can do
- On the PC: the report, the settings and **Download CSV** (`GET /api/expenses/export`, at most
  5,000 receipts, UTF-8 with a byte-order mark so Excel reads it). Every cell that starts with
  `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'`, so a spreadsheet never runs
  it.
- On a paired phone: the report only, through the relay's end-to-end envelope
  (`expenses.report`, the newest 30 receipts). The phone cannot change settings (`pc_only`) and
  has no CSV.

## Consequences
- The owner sees spending for the period that matches how they are paid, without typing anything
  twice: confirming a receipt is enough.
- A receipt in another currency is never counted; the owner sees that it was left out.
- A misread amount the owner confirmed is counted as confirmed (the residual of ADR-0065).
- Calendar deadlines and appointments (Google Calendar, with approval) are a later decision.
