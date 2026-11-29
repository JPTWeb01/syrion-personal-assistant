import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { DEMO_AGENTS } from "@/lib/demo-data";

export const metadata: Metadata = { title: "Agents" };

export default function AgentsPage() {
  return (
    <>
      <PageHeader
        title="Agents"
        description="Agents act only through allowlisted tools, and every risky step needs your approval."
        demo
      />
      <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {DEMO_AGENTS.map((agent) => (
          <li key={agent.id}>
            <Card className="flex h-full flex-col gap-3">
              <div className="flex items-start justify-between gap-2">
                <CardTitle>{agent.name}</CardTitle>
                <Badge tone={agent.status === "idle" ? "neutral" : "warning"}>{agent.status}</Badge>
              </div>
              <CardDescription className="flex-1">{agent.description}</CardDescription>
              <dl className="flex gap-4 text-xs text-muted-foreground">
                <div>
                  <dt className="sr-only">Model</dt>
                  <dd className="font-mono">{agent.model}</dd>
                </div>
                <div>
                  <dt className="sr-only">Tools</dt>
                  <dd>{agent.tools} tools</dd>
                </div>
              </dl>
            </Card>
          </li>
        ))}
      </ul>
    </>
  );
}
