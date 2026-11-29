/**
 * Sample data for the Phase 1 shell. Nothing here is real: agents, approvals and the audit log are
 * built in later phases (docs/ROADMAP.md). Pages that use it show a "Demo data" notice.
 */

import type { BadgeTone } from "@/components/ui/badge";

export type RiskTier = "R0" | "R1" | "R2" | "R3";

type RiskRow = { readonly risk: RiskTier; readonly [field: string]: string };

export const RISK_TONE: Record<RiskTier, BadgeTone> = {
  R0: "neutral",
  R1: "accent",
  R2: "warning",
  R3: "danger",
};

export const DEMO_AGENTS = [
  {
    id: "notes",
    name: "Notes assistant",
    description: "Searches and summarizes the Obsidian vault.",
    model: "qwen3:4b",
    status: "idle",
    tools: 3,
  },
  {
    id: "jobs",
    name: "Job finder",
    description: "Reviews new job matches and drafts cover letters for approval.",
    model: "qwen3:4b",
    status: "idle",
    tools: 4,
  },
  {
    id: "files",
    name: "File organizer",
    description: "Proposes moves inside approved folders.",
    model: "qwen3:4b",
    status: "paused",
    tools: 2,
  },
] as const;

export const DEMO_APPROVALS = [
  {
    id: "apr-104",
    summary: "Move 12 PDFs from Downloads to Documents/Invoices",
    agent: "File organizer",
    risk: "R2",
    expires: "in 9 minutes",
  },
  {
    id: "apr-103",
    summary: "Send cover-letter draft for 'Junior Developer' to Groq (llama-3.3-70b)",
    agent: "Job finder",
    risk: "R2",
    expires: "in 4 minutes",
  },
] as const satisfies readonly RiskRow[];

export const DEMO_AUDIT = [
  { at: "20:41", actor: "owner", action: "approval.granted", target: "apr-102", risk: "R2" },
  {
    at: "20:40",
    actor: "File organizer",
    action: "approval.requested",
    target: "apr-102",
    risk: "R2",
  },
  {
    at: "20:12",
    actor: "Notes assistant",
    action: "tool.obsidian.search",
    target: "vault",
    risk: "R0",
  },
  { at: "19:58", actor: "owner", action: "emergency_stop.released", target: "runtime", risk: "R1" },
] as const satisfies readonly RiskRow[];
