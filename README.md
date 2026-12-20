# Syrion

**Personal Digital Intelligence Assistant** — *Your Digital Intelligence. Your Command.*

Syrion is a local-first, cloud-assisted, human-controlled AI assistant. Its intelligence runs on
your own Windows PC (Ollama), it asks before using cloud models (Groq, Gemini), and an agent's
actions need your explicit, one-time approval. The few exceptions are switches and lists you set
yourself, such as Chat search and opening apps ([SECURITY.md](docs/SECURITY.md) §2).

> **Status:** Phases 0 to 10 are built, for one main PC plus paired phones. An installer script and
> a test on a second PC are postponed, so restoring a backup on another PC is untested.

## What it does

- **Chat** with a local model, or with Groq or Gemini after you approve the exact message. Chat
  search can answer from your notes, past chats, Job Finder and code projects.
- **Voice**: Talk, Read aloud and Hands-free, on the PC or a paired phone, and saying "Syrion" near
  the PC to open Chat. Speech is turned into text on the PC.
- **Agents** for notes, jobs, career, projects, tasks, research, learning and weekly insights, and a
  morning brief.
- **Phone access** through an end-to-end encrypted relay, with no port opened at home.
- **Control**: passkey approvals, a tamper-evident audit log, an emergency stop and daily backups.

## Repository

| Path | Contents |
|---|---|
| [`services/runtime`](services/runtime) | Python local runtime (FastAPI on 127.0.0.1, SQLite) |
| [`apps/dashboard`](apps/dashboard) | Next.js static-export dashboard |
| [`packages/contracts`](packages/contracts) | OpenAPI schema and generated TypeScript types |
| [`services/relay`](services/relay) | PHP relay that carries sealed messages between your phone and the PC |
| [`scripts`](scripts) | Benchmark, CI and Windows permission scripts |

## Start

On a Windows PC with [uv](https://docs.astral.sh/uv/), Git, Node.js 24 and
[Ollama](https://ollama.com/), in PowerShell:

```powershell
cd services\runtime
uv sync
uv run syrion setup      # database, dashboard, models, voice, backups, start at sign-in
```

Syrion then starts when you sign in. **Start > Syrion** opens Chat, and `uv run syrion doctor`
checks that everything works. Updating, backups and the relay: [DEPLOYMENT.md](docs/DEPLOYMENT.md).
Working on the code: [CONTRIBUTING.md](CONTRIBUTING.md).

## Documentation

| Document | Contents |
|---|---|
| [Commands](docs/COMMANDS.md) | Every `syrion` and `uv` command and what it does |
| [Architecture](docs/ARCHITECTURE.md) | Components, trust boundaries, data flows, technology choices |
| [Security](docs/SECURITY.md) | Permission Gateway, approvals, secrets, emergency stop |
| [Threat model](docs/THREAT_MODEL.md) | Assets, adversaries, threats, mitigations, residual risk |
| [Roadmap](docs/ROADMAP.md) | Phases, deliverables, exit criteria, releases |
| [Deployment](docs/DEPLOYMENT.md) | Local runtime, Hostinger relay, portability |
| [Decisions](docs/decisions/) | Architecture decision records |
