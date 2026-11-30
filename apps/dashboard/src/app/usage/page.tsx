import type { Metadata } from "next";

import { CloudUsagePanel } from "@/components/cloud-usage";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Usage" };

export default function UsagePage() {
  return (
    <>
      <PageHeader
        title="Usage"
        description="Cloud requests, tokens and cost for each model, against the daily limits Syrion keeps below the free tier's."
      />
      <RequireSession what="cloud usage">
        <CloudUsagePanel />
      </RequireSession>
    </>
  );
}
