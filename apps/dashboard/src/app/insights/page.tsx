import type { Metadata } from "next";

import { Insights } from "@/components/insights";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Insights" };

export default function InsightsPage() {
  return (
    <>
      <PageHeader
        title="Insights"
        description="The last 7 days counted from Syrion's own records: website uptime, applications by status, tasks done, commits per project, cards by agent and model use. Save as note writes them to 04_Reviews after you approve it."
      />
      <Insights />
    </>
  );
}
