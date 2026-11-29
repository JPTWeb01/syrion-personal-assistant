import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { DEMO_AUDIT, RISK_TONE } from "@/lib/demo-data";

export const metadata: Metadata = { title: "Audit" };

export default function AuditPage() {
  return (
    <>
      <PageHeader
        title="Audit log"
        description="Every request, approval and action, in an append-only log that can't be edited."
        demo
      />
      <Card className="p-0 sm:p-0">
        <div
          className="overflow-x-auto"
          role="region"
          aria-label="Audit events, scrollable"
          tabIndex={0}
        >
          <table className="w-full min-w-[36rem] text-left text-sm">
            <caption className="sr-only">Recent audit events</caption>
            <thead className="border-b text-xs text-muted-foreground uppercase">
              <tr>
                <th scope="col" className="px-4 py-3 font-medium">
                  Time
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Actor
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Action
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Target
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Risk
                </th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {DEMO_AUDIT.map((event) => (
                <tr key={`${event.at}-${event.action}`}>
                  <td className="px-4 py-3 tabular-nums">{event.at}</td>
                  <td className="px-4 py-3">{event.actor}</td>
                  <td className="px-4 py-3 font-mono text-xs">{event.action}</td>
                  <td className="px-4 py-3">{event.target}</td>
                  <td className="px-4 py-3">
                    <Badge tone={RISK_TONE[event.risk]}>{event.risk}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
