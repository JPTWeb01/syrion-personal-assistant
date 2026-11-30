import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { PairPhone } from "@/components/pair-phone";

export const metadata: Metadata = { title: "Pair this phone" };

export default function PairPage() {
  return (
    <>
      <PageHeader
        title="Pair this phone"
        description="Connect this phone to Syrion on your PC, end-to-end encrypted through the relay."
      />
      <PairPhone />
    </>
  );
}
