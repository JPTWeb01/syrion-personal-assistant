import type { Metadata } from "next";

import { Applications } from "@/components/applications";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Applications" };

export default function ApplicationsPage() {
  return (
    <>
      <PageHeader
        title="Applications"
        description="One note per job you applied to, in your vault. Syrion tracks them and never applies for you; every change is approved with your passkey on this PC."
      />
      <Applications />
    </>
  );
}
