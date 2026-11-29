import type { Metadata } from "next";

import { ApprovalQueue } from "@/components/approvals";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Approvals" };

export default function ApprovalsPage() {
  return (
    <>
      <PageHeader
        title="Approvals"
        description="Requests waiting for your decision. Approving needs your passkey, which signs exactly the requests you leave selected. Nothing runs until you approve it."
      />
      <RequireSession what="pending approvals">
        <ApprovalQueue />
      </RequireSession>
    </>
  );
}
