import type { Metadata } from "next";

import { Developer } from "@/components/developer";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Developer" };

export default function DeveloperPage() {
  return (
    <>
      <PageHeader
        title="Developer"
        description="The state of the repositories your project notes name: branch, changed and untracked files, unpushed commits, stashes and extra worktrees. Read offline through git after you approve with your passkey on this PC; nothing is changed."
      />
      <Developer />
    </>
  );
}
