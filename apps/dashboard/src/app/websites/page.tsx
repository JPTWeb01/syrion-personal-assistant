import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { WebsiteList } from "@/components/websites";

export const metadata: Metadata = { title: "Websites" };

export default function WebsitesPage() {
  return (
    <>
      <PageHeader
        title="Websites"
        description="Syrion checks that your sites load and how long their padlock has left. It only reads each home page, from this PC."
      />
      <WebsiteList />
    </>
  );
}
