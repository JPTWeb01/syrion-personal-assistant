import type { Metadata } from "next";

import { ExpensesPage } from "@/components/expenses";
import { PageHeader } from "@/components/page-header";

export const metadata: Metadata = { title: "Expenses" };

export default function ExpensesRoute() {
  return (
    <>
      <PageHeader
        title="Expenses"
        description="What you spent by day, week, pay period or month, from the receipts you've confirmed. Amounts are in Canadian dollars."
      />
      <ExpensesPage />
    </>
  );
}
