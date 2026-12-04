import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { Tasks } from "@/components/tasks";

export const metadata: Metadata = { title: "Tasks" };

export default function TasksPage() {
  return (
    <>
      <PageHeader
        title="Tasks"
        description="The open items under the Next heading of each project note, dated ones first. Read on this PC after you approve with your passkey; Mark done moves an item to the note's Done list after another approval, with a backup first."
      />
      <Tasks />
    </>
  );
}
