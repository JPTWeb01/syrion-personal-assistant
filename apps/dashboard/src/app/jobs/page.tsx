import type { Metadata } from "next";

import { Jobs } from "@/components/jobs";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Jobs" };

export default function JobsPage() {
  return (
    <>
      <PageHeader
        title="Jobs"
        description="Job Finder's matches, read from its GitHub repository after you approve with your passkey. Syrion only reads them: it never changes Job Finder's files and never applies to a job."
      />
      <RequireSession what="your job matches">
        <Jobs />
      </RequireSession>
    </>
  );
}
