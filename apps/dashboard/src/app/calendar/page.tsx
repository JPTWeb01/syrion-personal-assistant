import type { Metadata } from "next";

import { CalendarPage } from "@/components/calendar";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Calendar" };

export default function CalendarRoute() {
  return (
    <>
      <PageHeader
        title="Calendar"
        description="Appointments and deadlines Syrion suggests for the Syrion calendar in the decoy account. Each one goes on Google Calendar only after you approve its card."
      />
      <CalendarPage />
    </>
  );
}
