import type { Metadata } from "next";

import { Macros } from "@/components/apps-settings";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Macro settings" };

export default function MacrosPage() {
  return (
    <>
      <PageHeader
        title="Macro settings"
        description='What Chat opens when you say "open" and a name: apps, websites, files and folders. On this PC only.'
      />
      <Macros />
    </>
  );
}
