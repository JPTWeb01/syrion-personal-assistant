# ADR-0007: Defer LangGraph to Phase 7

**Status:** Superseded by [ADR-0036](0036-agent-framework-and-morning-brief.md) (LangGraph adopted in Phase 7, gateway underneath) · **Date:** 2026-11-28

## Context
The brief prefers LangGraph for stateful agent workflows. Phases 1–6 need a chat loop, a router and
single-step tool proposals, not multi-agent graphs. Adding a large dependency early increases
supply-chain surface and couples the gateway design to a framework.

## Decision
Use plain, typed state machines until Phase 7. At Phase 7, evaluate LangGraph against real
workflows and adopt it only if it gives a concrete benefit. Either way, the Permission Gateway sits
**underneath** the orchestrator: graph nodes can only reach tools through the gateway.

## Consequences
- A smaller dependency footprint early on, and a gateway designed independently of any framework.
- Some orchestration code may be replaced if LangGraph is adopted later.
