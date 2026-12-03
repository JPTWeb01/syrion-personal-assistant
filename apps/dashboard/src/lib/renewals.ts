/**
 * The renewals note the morning brief reads for deadlines (ADR-0037): one line per deadline, the
 * date first. The brief shows only the date and the name; amounts and long numbers are cut out
 * on the PC before anything is shown or sent to a phone. Creating it is an ordinary create card.
 */

export const RENEWALS_PATH = "02_Areas/Renewals.md";

/** The first example line is a year from today, so it doesn't start as overdue. */
export function renewalsTemplate(today: string): string {
  const [year, month, day] = today.split("-");
  const example = `${Number(year) + 1}-${month}-${day}`;
  return [
    "# Renewals",
    "",
    "One line per deadline: the date (YYYY-MM-DD), then a short name. Tick a line when it's done.",
    "Syrion's morning brief shows only the date and the name; amounts and long numbers are left out.",
    "",
    `- ${example} Example renewal`,
    "",
  ].join("\n");
}
