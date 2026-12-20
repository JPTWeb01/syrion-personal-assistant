# Syrion

**Personal Digital Intelligence Assistant** — *Your Digital Intelligence. Your Command.*

Syrion is a local-first, cloud-assisted, human-controlled AI assistant. Its intelligence runs on
your own Windows PC (Ollama), it asks before using cloud models (Groq, Gemini), and every action an
agent takes on your behalf needs your explicit, one-time approval.

> **Status:** Phase 3 — local AI (v0.3). Passkey login, the Permission Gateway, the audit log and
> the emergency stop are in place. You can chat with a local Ollama model from the dashboard, with
> real hardware readings and a resource guard. No agents, cloud models or remote access yet.

## Repository

| Path | Contents |
|---|---|
| [`services/runtime`](services/runtime) | Python local runtime (FastAPI on 127.0.0.1, SQLite) |
| [`apps/dashboard`](apps/dashboard) | Next.js static-export dashboard |
| [`packages/contracts`](packages/contracts) | OpenAPI schema and generated TypeScript types |
| [`scripts`](scripts) | Benchmark and dev scripts |

Setup, commands and CI: [CONTRIBUTING.md](CONTRIBUTING.md).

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
