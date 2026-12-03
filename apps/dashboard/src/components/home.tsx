"use client";

import { AgentsSummary } from "@/components/agents";
import { PendingApprovalsCount } from "@/components/approvals";
import { MorningBrief } from "@/components/brief";
import { JobsBrief } from "@/components/jobs";
import { PcSummary } from "@/components/pc-summary";
import { RelaySiteWarning } from "@/components/relay-site";
import { RuntimeStatus } from "@/components/runtime-status";
import { RequireSession } from "@/components/session";
import { SystemStatusPanel } from "@/components/system-status";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";

/** Home on the PC, or a phone's short view of it through the relay (ADR-0026). */
export function Home() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <RequireSession what="your PC">
        <div className="grid gap-4 md:grid-cols-2">
          <div className="md:col-span-2">
            <MorningBrief />
          </div>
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
      <div className="md:col-span-2 xl:col-span-3">
        <RequireSession what="today's brief">
          <MorningBrief />
        </RequireSession>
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

      <Card className="space-y-3" aria-labelledby="home-agents">
        <CardTitle id="home-agents">Agents</CardTitle>
        <RequireSession what="your agents">
          <AgentsSummary />
        </RequireSession>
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
