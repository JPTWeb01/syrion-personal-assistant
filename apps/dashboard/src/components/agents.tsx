"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { RequireSession, useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { AGENT_GUIDES, type AgentGuide } from "@/lib/agent-guides";
import { useMode } from "@/lib/mode";
import { ApiError, api, describeError, type Agent, type AgentTask } from "@/lib/runtime";

function when(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

const STATUS_TONE: Record<string, "success" | "warning" | "danger" | "neutral"> = {
  executed: "success",
  built: "success",
  approved: "success",
  pending: "warning",
  denied: "neutral",
  expired: "neutral",
  failed: "danger",
};

function taskLabel(task: AgentTask): string {
  if (task.kind === "brief") return "Built the brief";
  if (task.kind === "refused") return `Refused ${task.tool ?? "a tool"}`;
  return task.tool ?? "Operation";
}

function useAgents() {
  const { refresh } = useSession();
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .agents()
      .then(({ agents }) => {
        setAgents(agents);
        setProblem(null);
      })
      .catch(async (caught: unknown) => {
        if (caught instanceof ApiError && caught.status === 401) await refresh();
        setProblem(describeError(caught));
      });
  }, [refresh]);
  useEffect(load, [load]);
  return { agents, problem, load };
}

function StatusBadge({ agent }: { agent: Agent }) {
  return agent.status === "waiting" ? (
    <Badge tone="warning">
      waiting for {agent.pending} {agent.pending === 1 ? "approval" : "approvals"}
    </Badge>
  ) : (
    <Badge tone="neutral">idle</Badge>
  );
}

/** Home's short list: each agent and whether it's waiting on you. */
export function AgentsSummary() {
  const { agents, problem } = useAgents();
  if (problem) return <CardDescription>{problem}</CardDescription>;
  if (agents === null) return <CardDescription>Loading…</CardDescription>;
  return (
    <>
      <ul className="space-y-2 text-sm">
        {agents.map((agent) => (
          <li key={agent.id} className="flex items-center justify-between gap-2">
            <span>{agent.name}</span>
            <StatusBadge agent={agent} />
          </li>
        ))}
      </ul>
      <Link href="/agents/" className="text-sm text-primary underline-offset-4 hover:underline">
        Open the Agent center
      </Link>
    </>
  );
}

/** How to use the agent: closed until you open it, so the card stays short. */
function HowToUse({ agent, guide }: { agent: Agent; guide: AgentGuide }) {
  return (
    <details className="group rounded-md border bg-muted/40 text-sm">
      <summary className="cursor-pointer px-3 py-2 font-medium select-none">
        How to use {agent.name}
      </summary>
      <div className="space-y-2 px-3 pb-3">
        <p>
          Open{" "}
          <Link href={guide.href} className="text-primary underline underline-offset-4">
            {guide.page}
          </Link>{" "}
          in the menu, then:
        </p>
        <ol className="list-decimal space-y-1 pl-5">
          {guide.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
        {guide.tip && <p className="text-muted-foreground">{guide.tip}</p>}
      </div>
    </details>
  );
}

function AgentCard({ agent }: { agent: Agent }) {
  const done = Object.entries(agent.counts)
    .filter(([, n]) => n > 0)
    .map(([status, n]) => `${n} ${status}`)
    .join(", ");
  const guide = AGENT_GUIDES[agent.id];
  return (
    <Card className="flex h-full flex-col gap-3" aria-labelledby={`agent-${agent.id}`}>
      <div className="flex items-start justify-between gap-2">
        <CardTitle id={`agent-${agent.id}`}>{agent.name}</CardTitle>
        <StatusBadge agent={agent} />
      </div>
      <CardDescription>{agent.description}</CardDescription>
      {guide && <HowToUse agent={agent} guide={guide} />}
      <div className="space-y-1 text-sm">
        <h3 className="font-medium">Allowed tools</h3>
        {agent.tools.length === 0 ? (
          <p className="text-muted-foreground">None. It can&apos;t propose any operation.</p>
        ) : (
          <ul className="flex flex-wrap gap-1">
            {agent.tools.map((tool) => (
              <li key={tool}>
                <code className="rounded bg-muted px-1.5 py-0.5 text-xs">{tool}</code>
              </li>
            ))}
          </ul>
        )}
        {agent.reads.length > 0 && (
          <p className="text-muted-foreground">Also reads under: {agent.reads.join(", ")}.</p>
        )}
      </div>
      <dl className="grid grid-cols-2 gap-2 text-sm">
        <div>
          <dt className="text-muted-foreground">Last active</dt>
          <dd>{agent.last_active ? when(agent.last_active) : "Never"}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Errors (30 days)</dt>
          <dd>{agent.errors}</dd>
        </div>
        <div className="col-span-2">
          <dt className="text-muted-foreground">Last 30 days</dt>
          <dd>{done || "Nothing yet"}</dd>
        </div>
      </dl>
      <div className="space-y-1 text-sm">
        <h3 className="font-medium">Recent tasks</h3>
        {agent.recent.length === 0 ? (
          <p className="text-muted-foreground">No tasks yet.</p>
        ) : (
          <ol className="space-y-1">
            {agent.recent.map((task, index) => (
              <li key={`${task.at}-${index}`} className="flex flex-wrap items-baseline gap-2">
                <Badge
                  tone={
                    STATUS_TONE[task.status] ?? (task.kind === "refused" ? "danger" : "neutral")
                  }
                >
                  {task.status}
                </Badge>
                <span className="font-mono text-xs">{taskLabel(task)}</span>
                <span className="text-xs text-muted-foreground">{when(task.at)}</span>
                {task.reason && (
                  <span className="text-xs text-muted-foreground">({task.reason})</span>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>
    </Card>
  );
}

/**
 * The Agent center (ADR-0036): every registered agent, the only tools it may propose, and what it
 * has done. Read-only; approvals stay on the Approvals page. On a phone it says it's on the PC.
 */
export function AgentCenter() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          The Agent center is on your PC&apos;s own dashboard. Approvals waiting for you are on the
          Approvals page here.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your agents">
      <AgentList />
    </RequireSession>
  );
}

function AgentList() {
  const { agents, problem, load } = useAgents();
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          Each agent goes through the permission gateway, which refuses any tool outside its list.
        </p>
        <Button variant="outline" onClick={load}>
          Reload
        </Button>
      </div>
      {problem && (
        <p role="alert" className="text-sm text-danger-foreground">
          {problem}
        </p>
      )}
      {agents === null && !problem && <p className="text-sm text-muted-foreground">Loading…</p>}
      {agents && (
        <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {agents.map((agent) => (
            <li key={agent.id}>
              <AgentCard agent={agent} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
