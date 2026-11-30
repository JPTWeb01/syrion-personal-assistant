import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { PasskeyList } from "@/components/passkey-list";
import { RelayDevices } from "@/components/relay-devices";
import { RequireSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";

export const metadata: Metadata = { title: "Settings" };

const SECTIONS = [
  {
    title: "Models",
    description:
      "Default local model qwen3:4b at 8k context. Cloud providers need approval per request.",
    phase: "Phase 2",
  },
  {
    title: "Integrations",
    description: "Obsidian vault, allowed folders and Job Finder access.",
    phase: "Phase 4",
  },
] as const;

export default function SettingsPage() {
  return (
    <>
      <PageHeader
        title="Settings"
        description="Settings arrive with the features they control. Passkeys and paired phones can be managed now."
      />
      <div className="space-y-6">
        <RequireSession what="your passkeys">
          <PasskeyList />
        </RequireSession>
        <RequireSession what="your paired phones">
          <RelayDevices />
        </RequireSession>
        <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {SECTIONS.map((section) => (
            <li key={section.title}>
              <Card className="h-full space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <CardTitle>{section.title}</CardTitle>
                  <Badge>{section.phase}</Badge>
                </div>
                <CardDescription>{section.description}</CardDescription>
              </Card>
            </li>
          ))}
        </ul>
      </div>
    </>
  );
}
