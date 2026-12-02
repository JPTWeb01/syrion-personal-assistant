# ADR-0031: Job Finder's matches are read from GitHub's main through git, without touching the clone's files

**Status:** Accepted · **Date:** 2026-12-01

## Context
Job Finder is a separate application. GitHub Actions runs it every morning and commits
`data/matches.json` to its repository's `main`: each match has a score, eligibility, why it fits,
gaps and, for the best ones, research on the company, a cover letter draft and interview
questions. The owner keeps a clone on the PC but rarely pulls, and may have local changes there.
Phase 8a (ROADMAP, built right after 6b) brings these matches into Syrion: a morning brief on Home
and on the phone, every match on a Jobs page, then asking about matches in Chat.

Constraints: Syrion never writes in Job Finder and never applies to a job (master prompt). Job
data is PRIVATE and never goes to Gemini's free tier (ADR-0022). Text from job postings is
untrusted: it must not create, approve or widen an operation (S-10). No HTTP route proposes or
executes; agents call the gateway in-process (SECURITY §4). Job Finder's `data/profile.json` and
`data/seen.json` hold the owner's details and are not Syrion's to read.

## Decision

### Where the data comes from: git, not the working tree
- `syrion jobs set PATH` (at the PC, like `vault set`) records the clone in `runtime_meta`. It
  must be the top of a git working tree, its `origin` must be an `https://` URL, and it must not be
  inside Syrion's data folder. `syrion jobs show` and `syrion jobs clear` print or forget it. Each
  change is audited (`jobfinder.set`, `jobfinder.cleared`). No HTTP route or tool changes it.
- Each read runs `git fetch` of `main` only into `refs/remotes/origin/main`, with the owner's
  saved Git sign-in, then reads `data/matches.json` from that commit with `git cat-file`. Nothing
  is checked out, merged or pulled, so the owner's files and branches are left as they are.
- git runs without a shell, with a timeout (60 s for the fetch, 20 s for the rest), no prompts
  (`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`), no hooks, no fsmonitor, no submodules, no
  optional locks, the inherited `GIT_*` variables removed, and only the `https` protocol allowed.
- If the fetch fails, Syrion reads the copy fetched last time and says why, as one of `sign_in`,
  `offline`, `timeout` or `fetch_failed`. If nothing was ever fetched, the read is refused
  (`not_fetched`).
- Only `data/matches.json` is read, at most 4 MiB and 1,000 matches, and since 8a-2a the newest
  report and the study guides (below). `profile.json` and `seen.json` are never read.

### The tool: `jobfinder.read` (R0, reversible, no parameters)
- The target is the clone set at the PC. It is checked when proposed and again before it runs:
  refused if no clone is set (`no_repo`), the Job Finder source is off (`source_off`) or the clone
  changed since the card was made (`moved`).
- Every known field is cleaned before it leaves the tool: control, format and private-use
  characters and deceptive Unicode are removed, each field is cut to a fixed length, links must be
  `https://`, and unknown fields are dropped. Entries that can't be read are skipped and counted.
- It returns the commit, its date, whether the fetch worked, every match sorted by score, and a
  brief: the newest day Job Finder found matches, how many eligible matches it found that day,
  and the five best.

### Who proposes: the jobs agent, for the Jobs page
- A **jobs agent** (`agent_id: jobs`) runs in-process, like the notes agent. The dashboard's
  **Jobs** page asks over `/api/jobs/ws`, with the same session and same-origin checks as Notes.
  The card names the clone and says plainly that profile.json and seen.json aren't read and no
  file is changed. Once approved with a passkey, the result goes only to the page that asked.
- Job text is shown as plain text only: no Markdown or HTML is rendered, and a posting opens in a
  new tab with `rel="noopener noreferrer nofollow"`. The cover letter has a Copy button and says
  it is a draft for the owner to send themselves.
- The page keeps the last result in memory only, so Home can show the brief without another
  approval. Nothing is saved in the browser, and a reload starts empty.
- **Job Finder** is a source in Settings → Sources (ADR-0029), on by default. Off refuses at once;
  on needs a PC passkey.

### On the phone (8a-1b, added 2026-12-02)
- The phone's Jobs page and Home brief work through the relay (ADR-0025, ADR-0026). The phone sends
  sealed requests: `jobs.status`, `jobs.read` (the jobs agent proposes the same card, destination
  "Only the paired phone that asked"), `jobs.cancel`, `jobs.state`, `jobs.page {page}` and
  `jobs.done`. The card is approved with the phone's own passkey through `approvals.options` and
  `approvals.approve`, with the same site-integrity check as any remote approval (ADR-0027).
- The read can take a minute (the git fetch), and the relay client handles one message at a time.
  So the PC runs the read on a thread of its own and the phone asks `jobs.state` every 2 seconds;
  an emergency stop sent meanwhile is still handled at once.
- One sealed message holds at most 32 KiB, so the matches come in pages of at most 20 KiB, four
  requests at a time. A match too long for a page is shortened (interview questions, then facts,
  then the company summary and so on) and marked `trimmed`; the phone says the whole match is on
  the PC.
- The PC takes a phone's envelope only if its seq is above the last one it took, and drops it
  as a replay otherwise (ADR-0025). Posts sent at the same time can reach the relay in any order,
  so the phone numbers, seals and posts one message only once the one before it is in the relay;
  the four page requests still wait for their answers together. (Fixed 2026-12-02: the first
  phone build posted in parallel, so the state check every 2 seconds could overtake an approval
  or a page request, which was then dropped and the card stayed on "Waiting for your passkey…".)
- Once approved, the card gives way to "Approved. Loading your matches…" and, on the phone, how
  many pages have arrived; Load is disabled until the read ends, so it can't replace itself.
- Each phone has at most one card or read at a time. The PC keeps a finished read in memory only,
  until the phone says it has every page (`jobs.done`), asks again, or 5 minutes pass.
- A PC whose runtime predates this answers `unknown_type`, and the page says to restart Syrion.
  On the PC, a 404 from `/api/jobs` means the same and says so too.

### The newest report and the study guides (8a-2a, added 2026-12-02)
- The same read, from the same commit and with the same passkey, also lists `reports/` and
  `guides/` with `git ls-tree` and reads with `git cat-file`:
  - the newest `reports/YYYY-MM-DD.md` (by the date in its name), keeping only its "Today's
    lesson" and "How the search agent searched today" sections; the matches part repeats
    `matches.json` and is skipped;
  - each `guides/<project>.md` except the folder's README, at most 30, each at most 15 sections.
  Files with other names, and any file over 256 KiB, are skipped. A missing or unreadable report
  or guide never fails the read: the page simply doesn't show it.
- Job Finder's models write both from job postings and code, so they are untrusted like the
  matches. Markdown is never rendered: link targets, emphasis and table rules are removed, table
  rows become "a · b", and the text goes through the same cleaning as every match field, cut to
  4,000 characters a lesson or guide section and 6,000 for the search summary.
- The Jobs page shows "Today's lesson" under the brief, with "How the search went" folded below
  it, and "Study guides" after the matches, one folded card per project. Both say they were
  written by Job Finder's AI and can be wrong.
- On the phone, the report travels with the `jobs.state` answer, shortened to 8 KiB (the search
  summary goes first, then the lesson's end) and marked `trimmed`. The guides come in pages of
  their own with `jobs.guide {page}` after the matches' pages; a guide too long for one page keeps
  its first sections and is marked `trimmed`. A PC that predates this sends no `guide_pages`, and
  the phone takes none.

### The parts
| Part | Adds |
|---|---|
| **8a-1** | `jobs set/show/clear`, `jobfinder.read`, the jobs agent, the Jobs page with the brief, filters and full match cards, the brief on Home, the Job Finder switch |
| **8a-1b** | The Jobs page and Home brief on the phone through the relay, in pages under its 32 KiB message limit |
| **8a-2a** | The newest report's lesson and search summary and the study guides, on the Jobs page on the PC and the phone |
| **8a-2b** | Chat attachments: a match, today's top 20, a study guide or a vault note (local model first, Groq only if the owner picks it and always PRIVATE, never Gemini's free tier; ADR-0032, done 2026-12-02) |

## Alternatives
- **Read the working tree's `data/matches.json`:** stale unless the owner pulls, and pulling
  would change their files. Rejected.
- **`git pull` before reading:** changes the owner's branch and files, and can stop on a conflict.
  Rejected.
- **GitHub's API with a token:** another secret to store and rotate, and it skips the sign-in the
  owner already has. Rejected.
- **Copy matches into Syrion's database:** a second copy of PRIVATE data that drifts and must be
  cleaned up. Rejected; each read is fresh and lives only in the page.
- **On the phone, run the read inside the relay's inbox loop and answer when it ends:** simpler,
  but a minute-long fetch would hold up every message behind it, the emergency stop included.
  Rejected for a thread of its own and `jobs.state`.
- **On the phone, send only titles and fetch each match when opened:** smaller, but every opened
  card would be another round trip of seconds, and the filters search the full text. Rejected;
  the whole read comes in pages once.
- **Render letters and research as Markdown:** more readable, but job text is untrusted. Rejected
  for now; plain text with line breaks kept.

## Consequences
- Each load needs an approval: one passkey a morning.
- The git fetch writes inside the clone's `.git` folder (its copy of `origin/main`); that is
  git's own bookkeeping, and it is named on the card.
- Without a working Git sign-in, Syrion shows the last copy fetched and says how to sign in again.
- `jobfinder.read` appears in the audit log with the clone as its target.
