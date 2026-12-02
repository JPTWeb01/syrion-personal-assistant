"use client";

import { PendingApprovalsCount } from "@/components/approvals";
import { JobsBrief } from "@/components/jobs";
import { PcSummary } from "@/components/pc-summary";
import { RelaySiteWarning } from "@/components/relay-site";
import { RuntimeStatus } from "@/components/runtime-status";
import { RequireSession } from "@/components/session";
import { SystemStatusPanel } from "@/components/system-status";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { DEMO_AGENTS } from "@/lib/demo-data";
import { useMode } from "@/lib/mode";

/** Home on the PC, or a phone's short view of it through the relay (ADR-0026). */
export function Home() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <RequireSession what="your PC">
        <div className="grid gap-4 md:grid-cols-2">
          <Card className="space-y-3">
            <CardTitle>Your PC</CardTitle>
            <PcSummary />
            <CardDescription>
              Through the relay, end-to-end encrypted. The relay only sees sealed messages.
            </CardDescription>
          </Card>
          <Card className="space-y-3">
            <CardTitle>Pending approvals</CardTitle>
            <PendingApprovalsCount />
          </Card>
          <Card className="space-y-3">
            <CardTitle>Job matches</CardTitle>
            <JobsBrief />
          </Card>
        </div>
      </RequireSession>
    );
  return (
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      <div className="empty:hidden md:col-span-2 xl:col-span-3">
        <RelaySiteWarning />
      </div>
      <Card className="space-y-3">
        <CardTitle>Runtime</CardTitle>
        <RuntimeStatus />
        <CardDescription>
          The local runtime on this PC. It listens on 127.0.0.1 only.
        </CardDescription>
      </Card>

      <Card className="space-y-3">
        <CardTitle>Pending approvals</CardTitle>
        <PendingApprovalsCount />
      </Card>

      <Card className="space-y-3">
        <CardTitle>Job matches</CardTitle>
        <JobsBrief />
      </Card>

      <Card className="space-y-3">
        <div className="flex items-center justify-between gap-2">
          <CardTitle>Agents</CardTitle>
          <Badge tone="warning">Demo data</Badge>
        </div>
        <ul className="space-y-2 text-sm">
          {DEMO_AGENTS.map((agent) => (
            <li key={agent.id} className="flex items-center justify-between gap-2">
              <span>{agent.name}</span>
              <Badge tone={agent.status === "idle" ? "neutral" : "warning"}>{agent.status}</Badge>
            </li>
          ))}
        </ul>
      </Card>

      <Card className="space-y-3 md:col-span-2 xl:col-span-3">
        <CardTitle>System</CardTitle>
        <SystemStatusPanel />
        <CardDescription>
          Read from this PC and Ollama every 10 seconds. A reading that can&apos;t be taken shows as
          unavailable, never as a guess.
        </CardDescription>
      </Card>
    </div>
  );
}
