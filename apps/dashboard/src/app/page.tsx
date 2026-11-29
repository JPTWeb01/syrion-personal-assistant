import Link from "next/link";

import { PageHeader } from "@/components/page-header";
import { RuntimeStatus } from "@/components/runtime-status";
import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { DEMO_AGENTS, DEMO_APPROVALS } from "@/lib/demo-data";

export default function HomePage() {
  return (
    <>
      <PageHeader title="Home" description="Runtime status and what needs your attention." />

      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <Card className="space-y-3">
          <CardTitle>Runtime</CardTitle>
          <RuntimeStatus />
          <CardDescription>
            The local runtime on this PC. It listens on 127.0.0.1 only.
          </CardDescription>
        </Card>

        <Card className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <CardTitle>Pending approvals</CardTitle>
            <Badge tone="warning">Demo data</Badge>
          </div>
          <p className="text-3xl font-semibold tabular-nums">{DEMO_APPROVALS.length}</p>
          <Link href="/approvals/" className={buttonVariants({ variant: "outline" })}>
            Review approvals
          </Link>
        </Card>

        <Card className="space-y-3 md:col-span-2 xl:col-span-1">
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
      </div>
    </>
  );
}
