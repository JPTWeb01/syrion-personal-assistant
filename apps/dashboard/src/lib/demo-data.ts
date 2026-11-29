/**
 * Sample data for the Phase 1 shell. Nothing here is real: agents are built in a later phase
 * (docs/ROADMAP.md). Pages that use it show a "Demo data" notice.
 */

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
