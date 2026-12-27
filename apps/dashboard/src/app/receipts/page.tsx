import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { ReceiptsPage } from "@/components/receipts";

export const metadata: Metadata = { title: "Receipts" };

export default function ReceiptsRoute() {
  return (
    <>
      <PageHeader
        title="Receipts"
        description="Upload a photo of a receipt from this PC or your phone. Syrion reads it with a local model on the PC; you check it and confirm. Amounts are in Canadian dollars."
      />
      <ReceiptsPage />
    </>
  );
}
