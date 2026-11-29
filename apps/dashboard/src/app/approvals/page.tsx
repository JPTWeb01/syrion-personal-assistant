import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DEMO_APPROVALS, RISK_TONE } from "@/lib/demo-data";

export const metadata: Metadata = { title: "Approvals" };

export default function ApprovalsPage() {
  return (
    <>
      <PageHeader
        title="Approvals"
        description="Requests waiting for your decision. Approving will need your passkey from Phase 5; the buttons are inactive in this demo."
        demo
      />
      <ul className="space-y-3">
        {DEMO_APPROVALS.map((approval) => (
          <li key={approval.id}>
            <Card className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={RISK_TONE[approval.risk]}>{approval.risk}</Badge>
                  <span className="text-xs text-muted-foreground">
                    {approval.agent} · expires {approval.expires}
                  </span>
                </div>
                <p className="font-medium break-words">{approval.summary}</p>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button variant="outline" disabled>
                  Deny
                </Button>
                <Button disabled>Review and approve</Button>
              </div>
            </Card>
          </li>
        ))}
      </ul>
    </>
  );
}
