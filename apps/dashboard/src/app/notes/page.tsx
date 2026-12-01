import type { Metadata } from "next";

import { Notes } from "@/components/notes";
import { PageHeader } from "@/components/page-header";
import { RequireSession } from "@/components/session";

export const metadata: Metadata = { title: "Notes" };

export default function NotesPage() {
  return (
    <>
      <PageHeader
        title="Notes"
        description="Search and read your Obsidian vault. Each search or note you open is approved with your passkey first. RESTRICTED notes are never read or shown, and nothing here leaves this PC."
      />
      <RequireSession what="your notes">
        <Notes />
      </RequireSession>
    </>
  );
}
