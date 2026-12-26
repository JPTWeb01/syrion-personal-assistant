import type { Metadata } from "next";

import { MailPage } from "@/components/mail";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Mail" };

export default function MailRoute() {
  return (
    <>
      <PageHeader
        title="Mail"
        description="Syrion reads your decoy Gmail, flags suspicious mail and sorts the rest. It can't send, delete or open links, and it works on this PC only."
      />
      <MailPage />
    </>
  );
}
