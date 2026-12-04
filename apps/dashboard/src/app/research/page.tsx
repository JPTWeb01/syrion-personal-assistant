import type { Metadata } from "next";

import { PageHeader } from "@/components/page-header";
import { Research } from "@/components/research";

export const metadata: Metadata = { title: "Research" };

export default function ResearchPage() {
  return (
    <>
      <PageHeader
        title="Research"
        description="Ask a question and get an answer from your own notes and chats, written by the local model with its sources. Ask the cloud too sends only the question, after you approve it; Save as note writes to 04_Resources/Research after another approval."
      />
      <Research />
    </>
  );
}
