# ADR-0036: The agent framework, the Agent center and the morning brief

**Status:** Accepted · **Date:** 2026-12-02 · **Supersedes:** the deferral in ADR-0007

## Context
ADR-0007 kept LangGraph out until Phase 7 and required the Permission Gateway to sit underneath
any orchestrator. By Phase 7 Syrion already runs three in-process agents (chat, notes, jobs). Each
proposes operations through the gateway with its own `agent_id`, but nothing says which tools an
agent may ask for: any agent could propose any registered tool, and the owner's approval was the
only check. Home and the Agents page still showed a labelled demo agent list. The first routine
the owner wants is a morning brief: new job matches, notes waiting in `00_Inbox/Mobile` and each
project's next step, on Home and on the phone.

## Decision
1. **An agent registry with a tool allowlist per agent.** `agents/registry.py` lists every agent
   (chat, notes, jobs, brief) and the only tools each may propose. The gateway refuses anything
   else (`not_allowed`), from an unknown agent too, both when it's proposed and again before an
   approved operation runs, so an allowlist narrowed after an approval still stops it. Refusals
   are audited as `operation.refused` with only the code and the tool. A subagent has an id of its
   own (`jobs.helper`), so it is unknown until registered with its own list, and it can never use
   its parent's approval (S-08, S-13). The allowlist only narrows: risk tiers and approvals still
   come from the tool and the owner.
2. **LangGraph is adopted, with the gateway underneath.** `langgraph==1.2.25` (pinned in
   `uv.lock`, 17 new packages including `langsmith`) runs agent workflows as graphs. Graph nodes
   get no tool handles; anything with an effect is still a gateway proposal. LangSmith tracing is
   forced off at start (`force_tracing_off()`: the tracing variables set to `false`, any LangSmith
   or LangChain API key removed from the process), so no run data leaves the PC, and a test checks
   a graph still runs when the LangSmith client can't be created.
3. **The morning brief reads under standing switches, not approvals.** Like Chat search
   (ADR-0033), the brief has switches that start off: Job Finder, Phone inbox, Project notes, and
   Also on my phone. Each is turned on only at the PC with a fresh passkey assertion over a
   challenge naming that switch, is refused during an emergency stop, lasts 90 days, and is off at
   once with the session alone. A section also needs its source on (Job Finder for jobs, the vault
   for inbox and projects); a source turned off later turns the section off. Every change is
   audited.
4. **The brief only reads, and proposes nothing.** Its allowlist is empty, so the gateway refuses
   any proposal from it. Reading through the gateway would mean an approval card every morning for
   the same read-only look, which is what ADR-0033's standing permission exists to avoid. So the
   brief reads directly under its switches, only:
   - **jobs:** Job Finder's last fetched results already on the PC (`JobsSource.latest`). It never
     fetches, so the brief causes no network traffic.
   - **inbox:** the names and count of `.md` notes directly in `00_Inbox/Mobile`.
   - **projects:** each `03_Projects` note's status and its first open "Next" item.
   Restricted, hidden and archived notes are left out, and text is cleaned like every untrusted
   field. No model sees any of it: the brief is deterministic. Deadlines are left for Part 7b.
5. **Built on the first open each day, kept until midnight.** There is no background timer. The
   first dashboard open of a local day (PC or phone) builds the brief, and it is kept until local
   midnight; Refresh builds it again. A switch change rebuilds it. During an emergency stop the
   kept brief is still shown but no new one is built (`stopped`, 423). Each build is audited as
   `brief.built` by actor `brief`, with each section's state only.
6. **On the phone through the relay.** A paired phone asks with a sealed `brief.get` message,
   answered only while the phone switch is on (`phone_off`). The answer is trimmed to fit the
   relay's message limit (projects first, then inbox, then jobs) and says so. Job links open only
   if they are `https`.
7. **The Agent center.** `/api/agents` and the Agents page list each agent, its allowlisted tools,
   what it reads under switches, whether it is waiting on approvals, when it was last active, its
   last 30 days of outcomes and errors, and its 10 most recent tasks. Only ids, tool names,
   statuses, times and reason codes are read, never parameters or content. It is PC-only; on a
   phone the page says so. The demo agent list is removed.

## Consequences
- An agent that is tricked into proposing a tool outside its role is refused before the owner sees
  a card, and the refusal shows in the Agent center.
- Every new agent or tool needs a registry change, which a test checks (each proposer must be
  registered and its tools must exist).
- LangGraph adds 17 packages to the supply chain. They are pinned and audited like every
  dependency, and tracing can't be turned on by an environment variable.
- The brief is useful without a single approval, at the cost of a standing read the owner must
  turn on, can see in Settings, and loses after 90 days.

## Alternatives
- **Keep plain state machines:** fewer dependencies, but each Phase 7 agent would re-invent graph
  state, branching and retries. Rejected; the gateway stays the only path to tools either way.
- **Brief through approval cards:** one card a day for the same read. Rejected as approval fatigue
  (ADR-0033).
- **A scheduled brief at a fixed hour:** needs a background worker on the PC or the host. Rejected;
  the first open each day is enough and keeps Syrion idle otherwise.
- **Let the brief fetch Job Finder:** fresher, but a network read without an approval. Rejected;
  the Jobs page fetches with approval.
