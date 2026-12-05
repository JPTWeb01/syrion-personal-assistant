/**
 * Every agent the runtime registers has a How to use guide on its Agent center card, and each guide
 * points at a page in the menu, so a new agent can't arrive without one.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

import { AGENT_GUIDES } from "../src/lib/agent-guides";
import { NAV_ITEMS } from "../src/lib/nav";

const REGISTRY = join(__dirname, "../../../services/runtime/src/syrion_runtime/agents/registry.py");

function registeredIds(): string[] {
  const source = readFileSync(REGISTRY, "utf-8");
  return [...source.matchAll(/AgentSpec\(\s*"([a-z_]+)"/g)].map((match) => match[1] ?? "");
}

test("every registered agent has a guide, and no guide is for a missing agent", () => {
  const ids = registeredIds();
  expect(ids.length).toBeGreaterThan(5);
  expect(Object.keys(AGENT_GUIDES).sort()).toEqual([...ids].sort());
});

test("each guide opens a page in the menu, under the menu's own name", () => {
  for (const [id, guide] of Object.entries(AGENT_GUIDES)) {
    const item = NAV_ITEMS.find((nav) => nav.href === guide.href);
    expect(item, id).toBeDefined();
    expect(guide.page, id).toBe(item?.label);
    expect(guide.steps.length, id).toBeGreaterThan(0);
  }
});
