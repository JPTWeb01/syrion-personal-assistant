import type { Metadata } from "next";

import { AuditLog } from "@/components/audit-log";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Audit" };

export default function AuditPage() {
  return (
    <>
      <PageHeader
        title="Audit log"
        description="Every sign-in, passkey change, request and approval, in a hash-chained log that can't be edited without it showing."
      />
      <RequireSession what="the audit log">
        <AuditLog />
      </RequireSession>
    </>
  );
}
