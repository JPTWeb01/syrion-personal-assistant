import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { EnrollForm } from "@/components/passkey-forms";

export const metadata: Metadata = { title: "Add a passkey" };

export default function EnrollPage() {
  return (
    <>
      <PageHeader
        title="Add a passkey"
        description="New passkeys need a one-time code from this PC, so only someone at its keyboard can add one."
      />
      <EnrollForm />
    </>
  );
}
