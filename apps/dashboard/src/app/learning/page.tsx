import type { Metadata } from "next";

import { Learning } from "@/components/learning";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Learning" };

export default function LearningPage() {
  return (
    <>
      <PageHeader
        title="Learning"
        description="How far you are through each study plan in 02_Areas/Career/Study, and a short quiz from any note you pick. Read on this PC after you approve with your passkey; Tick marks a step done after another approval, with a backup first. Only your local model writes the quiz."
      />
      <Learning />
    </>
  );
}
