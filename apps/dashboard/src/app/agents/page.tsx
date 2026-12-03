import type { Metadata } from "next";

import { AgentCenter } from "@/components/agents";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Agents" };

export default function AgentsPage() {
  return (
    <>
      <PageHeader
        title="Agents"
        description="Agents act only through allowlisted tools, and every risky step needs your approval."
      />
      <AgentCenter />
    </>
  );
}
