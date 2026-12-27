"use client";

import { ChevronLeft, ChevronRight, Download } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { RequireSession, useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import { cad, fromCents, toCents } from "@/lib/receipts";
import {
  ApiError,
  RUNTIME_URL,
  api,
  describeError,
  expensesQuery,
  type ExpensePeriod,
  type ExpenseSettings,
  type Expenses,
} from "@/lib/runtime";

const PERIODS: { value: ExpensePeriod; label: string; noun: string }[] = [
  { value: "day", label: "Day", noun: "day" },
  { value: "week", label: "Week", noun: "week" },
  { value: "payday", label: "Pay period", noun: "pay period" },
  { value: "month", label: "Month", noun: "month" },
];

const CATEGORIES: Record<string, string> = {
  groceries: "Groceries",
  dining: "Dining",
  fuel: "Fuel",
  transport: "Transport",
  shopping: "Shopping",
  household: "Household",
  health: "Health",
  bills: "Bills",
  entertainment: "Entertainment",
  travel: "Travel",
  other: "Other",
  uncategorised: "No category",
};

const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const SCHEDULES: { value: ExpenseSettings["schedule"]; label: string }[] = [
  { value: "biweekly", label: "Every two weeks" },
  { value: "weekly", label: "Every week" },
  { value: "semimonthly", label: "Twice a month" },
  { value: "monthly", label: "Once a month" },
];

const FIELD = "min-h-10 w-full rounded-md border bg-background px-2";

function day(iso: string): Date {
  const [year, month, date] = iso.split("-").map(Number);
  return new Date(year ?? 2000, (month ?? 1) - 1, date ?? 1);
}

function short(iso: string, withYear = false): string {
  return day(iso).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(withYear ? { year: "numeric" } : {}),
  });
}

function rangeLabel(report: Expenses): string {
  if (report.period === "day")
    return day(report.start).toLocaleDateString(undefined, {
      weekday: "long",
      month: "long",
      day: "numeric",
      year: "numeric",
    });
  if (report.period === "month")
    return day(report.start).toLocaleDateString(undefined, { month: "long", year: "numeric" });
  return `${short(report.start)} – ${short(report.end, true)}`;
}

function nowLabel(report: Expenses): string {
  const noun = PERIODS.find((p) => p.value === report.period)?.noun ?? "period";
  if (report.offset === 0) return report.period === "day" ? "Today" : `This ${noun}`;
  if (report.offset === -1) return report.period === "day" ? "Yesterday" : `Last ${noun}`;
  if (report.offset === 1) return report.period === "day" ? "Tomorrow" : `Next ${noun}`;
  return `${-report.offset} ${noun}s ago`;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Every day of the period, with what was spent on it (nothing on most days). */
function everyDay(report: Expenses): { date: string; total: number }[] {
  const spent = new Map(report.days.map((d) => [d.date, d.total]));
  const days: { date: string; total: number }[] = [];
  const end = day(report.end);
  for (let at = day(report.start); at <= end; at.setDate(at.getDate() + 1)) {
    const iso = `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, "0")}-${String(at.getDate()).padStart(2, "0")}`;
    days.push({ date: iso, total: spent.get(iso) ?? 0 });
  }
  return days;
}

function Summary({ report }: { report: Expenses }) {
  const change = report.total - report.previous_total;
  const { budget, left } = report;
  const share = budget ? Math.min(report.total / budget, 1) : 0;
  const over = left !== null && left < 0;
  return (
    <Card className="space-y-3" aria-labelledby="expenses-total-heading">
      <p className="text-sm text-muted-foreground">{nowLabel(report)}</p>
      <CardTitle id="expenses-total-heading" className="text-3xl tabular-nums">
        {cad(report.total)}
      </CardTitle>
      <CardDescription>
        {plural(report.count, "confirmed receipt", "confirmed receipts")}.{" "}
        {report.previous_total === 0 && report.total === 0
          ? "Nothing in the period before either."
          : change === 0
            ? "The same as the period before."
            : `${cad(Math.abs(change))} ${change > 0 ? "more" : "less"} than the period before (${cad(report.previous_total)}).`}
      </CardDescription>
      {budget !== null && left !== null && (
        <div className="space-y-1">
          <div className="flex justify-between text-sm">
            <span>Budget {cad(budget)}</span>
            <span className={over ? "font-medium text-danger-foreground" : ""}>
              {over ? `Over by ${cad(-left)}` : `${cad(left)} left`}
            </span>
          </div>
          <div
            role="meter"
            aria-label="Spent of the budget"
            aria-valuemin={0}
            aria-valuemax={budget}
            aria-valuenow={Math.min(report.total, budget)}
            aria-valuetext={over ? `Over by ${cad(-left)}` : `${cad(left)} left`}
            className="h-2 overflow-hidden rounded-full bg-muted"
          >
            <div
              className={`h-full rounded-full ${over ? "bg-danger-foreground" : "bg-primary"}`}
              style={{ width: `${share * 100}%` }}
            />
          </div>
        </div>
      )}
      <LeftOut report={report} />
    </Card>
  );
}

function LeftOut({ report }: { report: Expenses }) {
  const notes: string[] = [];
  if (report.unchecked > 0)
    notes.push(
      `${plural(report.unchecked, "receipt", "receipts")} dated in this period ${report.unchecked === 1 ? "isn't" : "aren't"} confirmed yet, so ${report.unchecked === 1 ? "it isn't" : "they aren't"} counted.`,
    );
  if (report.other_currency > 0)
    notes.push(
      `${plural(report.other_currency, "receipt is", "receipts are")} in another currency and not counted: amounts are never converted.`,
    );
  if (report.undated > 0)
    notes.push(
      `${plural(report.undated, "confirmed receipt has", "confirmed receipts have")} no date, so ${report.undated === 1 ? "it's" : "they're"} in no period.`,
    );
  if (notes.length === 0) return null;
  return (
    <div className="space-y-1 rounded-md border border-warning bg-warning/20 p-3 text-sm">
      <ul className="list-disc space-y-1 pl-5">
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
      <Link href="/receipts/" className="font-medium underline underline-offset-4">
        Open Receipts
      </Link>
    </div>
  );
}

function ByCategory({ report }: { report: Expenses }) {
  const top = report.categories[0]?.total ?? 0;
  return (
    <Card className="space-y-3" aria-labelledby="expenses-categories-heading">
      <CardTitle id="expenses-categories-heading">By category</CardTitle>
      {report.categories.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing confirmed in this period.</p>
      ) : (
        <ul className="space-y-3">
          {report.categories.map((c) => (
            <li key={c.category} className="space-y-1">
              <div className="flex justify-between gap-3 text-sm">
                <span>
                  {CATEGORIES[c.category] ?? c.category}{" "}
                  <span className="text-muted-foreground">
                    · {plural(c.count, "receipt", "receipts")}
                  </span>
                </span>
                <span className="font-medium tabular-nums">
                  {cad(c.total)}{" "}
                  <span className="font-normal text-muted-foreground">
                    {Math.round((c.total / Math.max(report.total, 1)) * 100)}%
                  </span>
                </span>
              </div>
              <div className="h-2" aria-hidden="true">
                <div
                  className="h-full rounded-r bg-primary"
                  style={{ width: `${top ? (c.total / top) * 100 : 0}%` }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function ByDay({ report }: { report: Expenses }) {
  const days = everyDay(report);
  const top = Math.max(...days.map((d) => d.total), 0);
  if (report.period === "day" || days.length > 62) return null;
  return (
    <Card className="space-y-3" aria-labelledby="expenses-days-heading">
      <CardTitle id="expenses-days-heading">By day</CardTitle>
      {top === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing confirmed in this period.</p>
      ) : (
        <>
          <div className="flex h-32 items-end gap-0.5 border-b" aria-hidden="true">
            {days.map((d) => (
              <div
                key={d.date}
                title={`${short(d.date)}: ${cad(d.total)}`}
                className="flex h-full min-w-1 flex-1 items-end hover:bg-muted"
              >
                <div
                  className="w-full rounded-t bg-primary"
                  style={{ height: d.total ? `${Math.max((d.total / top) * 100, 2)}%` : 0 }}
                />
              </div>
            ))}
          </div>
          <div className="flex justify-between text-xs text-muted-foreground" aria-hidden="true">
            <span>{short(report.start)}</span>
            <span>Most in a day: {cad(top)}</span>
            <span>{short(report.end)}</span>
          </div>
          <table className="sr-only">
            <caption>Spent each day</caption>
            <thead>
              <tr>
                <th scope="col">Day</th>
                <th scope="col">Spent</th>
              </tr>
            </thead>
            <tbody>
              {report.days.map((d) => (
                <tr key={d.date}>
                  <td>{short(d.date, true)}</td>
                  <td>{cad(d.total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </Card>
  );
}

function ReceiptList({ report, remote }: { report: Expenses; remote: boolean }) {
  return (
    <Card className="space-y-3" aria-labelledby="expenses-receipts-heading">
      <div className="flex flex-wrap items-center gap-3">
        <CardTitle id="expenses-receipts-heading" className="flex-1">
          Receipts counted
        </CardTitle>
        {!remote && report.count > 0 && (
          <a
            href={`${RUNTIME_URL}/api/expenses/export?${expensesQuery(report.period, report.offset)}`}
            download
            className="inline-flex min-h-10 items-center gap-2 rounded-md border px-3 text-sm font-medium hover:bg-muted"
          >
            <Download aria-hidden="true" className="size-4" />
            Download CSV
          </a>
        )}
      </div>
      {report.receipts.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          None yet. Confirm receipts on the Receipts page and they&apos;re counted here.
        </p>
      ) : (
        <ul className="divide-y">
          {report.receipts.map((r) => (
            <li key={r.id} className="flex flex-wrap gap-x-3 py-2 text-sm">
              <span className="min-w-0 flex-1 break-words">
                <span className="font-medium">{r.merchant || "Unknown shop"}</span>{" "}
                <span className="text-muted-foreground">
                  · {short(r.date)} · {CATEGORIES[r.category ?? "uncategorised"]}
                </span>
              </span>
              <span className="tabular-nums">{cad(r.total)}</span>
            </li>
          ))}
        </ul>
      )}
      {report.receipts.length < report.count && (
        <p className="text-sm text-muted-foreground">
          The newest {report.receipts.length} are shown
          {remote ? "; the PC shows them all." : "; the CSV has them all."}
        </p>
      )}
    </Card>
  );
}

type Draft = {
  period: ExpensePeriod;
  week_start: number;
  schedule: ExpenseSettings["schedule"];
  payday: string;
  first: string;
  second: string;
  budgets: Record<ExpensePeriod, string>;
};

function draftOf(settings: ExpenseSettings): Draft {
  const budgets = settings.budgets ?? {};
  return {
    period: settings.period ?? "month",
    week_start: settings.week_start ?? 0,
    schedule: settings.schedule ?? "biweekly",
    payday: settings.payday ?? "",
    first: String(settings.pay_days?.[0] ?? 15),
    second: String(settings.pay_days?.[1] ?? 31),
    budgets: {
      day: fromCents(budgets.day ?? null),
      week: fromCents(budgets.week ?? null),
      payday: fromCents(budgets.payday ?? null),
      month: fromCents(budgets.month ?? null),
    },
  };
}

function settingsOf(draft: Draft): ExpenseSettings | string {
  const budgets: Record<string, number | null> = {};
  for (const { value, label } of PERIODS) {
    const cents = toCents(draft.budgets[value]);
    if (cents === undefined || (cents !== null && cents <= 0))
      return `The ${label.toLowerCase()} budget isn't an amount. Type it like 500 or leave it empty.`;
    budgets[value] = cents;
  }
  const first = Number(draft.first);
  const second = draft.schedule === "monthly" ? 31 : Number(draft.second);
  if (!Number.isInteger(first) || !Number.isInteger(second))
    return "Type paydays as days of the month, like 15 and 31.";
  const needsPayday = draft.schedule === "weekly" || draft.schedule === "biweekly";
  if (needsPayday && !draft.payday) return "Pick one of your paydays, so Syrion knows the cycle.";
  return {
    period: draft.period,
    week_start: draft.week_start,
    schedule: draft.schedule,
    payday: needsPayday ? draft.payday : draft.payday || null,
    pay_days: [first, second],
    budgets: budgets as NonNullable<ExpenseSettings["budgets"]>,
  };
}

function SettingsCard({
  settings,
  onSaved,
  onError,
}: {
  settings: ExpenseSettings;
  onSaved: () => void;
  onError: (caught: unknown) => void;
}) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(settings));
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const set = (patch: Partial<Draft>) => {
    setSaved(false);
    setDraft((current) => ({ ...current, ...patch }));
  };

  async function save(event: FormEvent) {
    event.preventDefault();
    const wanted = settingsOf(draft);
    if (typeof wanted === "string") {
      setProblem(wanted);
      return;
    }
    setProblem(null);
    setBusy(true);
    try {
      await api.saveExpenseSettings(wanted);
      setSaved(true);
      onSaved();
    } catch (caught) {
      onError(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="space-y-3" aria-labelledby="expenses-settings-heading">
      <CardTitle id="expenses-settings-heading">Settings</CardTitle>
      <CardDescription>
        How your periods run, and a budget for any of them. Amounts are in Canadian dollars.
      </CardDescription>
      <form className="space-y-4" onSubmit={(event) => void save(event)}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Open Expenses on</span>
            <select
              value={draft.period}
              onChange={(event) => set({ period: event.target.value as ExpensePeriod })}
              className={FIELD}
            >
              {PERIODS.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-sm">
            <span className="block font-medium">A week starts on</span>
            <select
              value={draft.week_start}
              onChange={(event) => set({ week_start: Number(event.target.value) })}
              className={FIELD}
            >
              {WEEKDAYS.map((name, index) => (
                <option key={name} value={index}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1 text-sm">
            <span className="block font-medium">You get paid</span>
            <select
              value={draft.schedule}
              onChange={(event) =>
                set({ schedule: event.target.value as ExpenseSettings["schedule"] })
              }
              className={FIELD}
            >
              {SCHEDULES.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
          {draft.schedule === "weekly" || draft.schedule === "biweekly" ? (
            <label className="space-y-1 text-sm">
              <span className="block font-medium">One of your paydays</span>
              <input
                type="date"
                value={draft.payday}
                onChange={(event) => set({ payday: event.target.value })}
                className={FIELD}
              />
            </label>
          ) : (
            <div className="flex gap-2">
              <label className="flex-1 space-y-1 text-sm">
                <span className="block font-medium">
                  {draft.schedule === "monthly" ? "Payday" : "First payday"}
                </span>
                <input
                  inputMode="numeric"
                  value={draft.first}
                  onChange={(event) => set({ first: event.target.value })}
                  className={FIELD}
                />
              </label>
              {draft.schedule === "semimonthly" && (
                <label className="flex-1 space-y-1 text-sm">
                  <span className="block font-medium">Second payday</span>
                  <input
                    inputMode="numeric"
                    value={draft.second}
                    onChange={(event) => set({ second: event.target.value })}
                    className={FIELD}
                  />
                </label>
              )}
            </div>
          )}
        </div>
        {draft.schedule !== "weekly" && draft.schedule !== "biweekly" && (
          <p className="text-sm text-muted-foreground">
            Days of the month. 31 always means the last day; a day a month doesn&apos;t have moves
            to its last day.
          </p>
        )}
        <fieldset className="grid gap-3 sm:grid-cols-4">
          <legend className="mb-1 text-sm font-medium">Budgets (optional)</legend>
          {PERIODS.map((p) => (
            <label key={p.value} className="space-y-1 text-sm">
              <span className="block">{p.label}</span>
              <input
                inputMode="decimal"
                placeholder="None"
                value={draft.budgets[p.value]}
                onChange={(event) =>
                  set({ budgets: { ...draft.budgets, [p.value]: event.target.value } })
                }
                className={FIELD}
              />
            </label>
          ))}
        </fieldset>
        {problem && (
          <p role="alert" className="text-sm text-danger-foreground">
            {problem}
          </p>
        )}
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={busy}>
            Save settings
          </Button>
          {saved && (
            <span role="status" className="text-sm">
              Saved.
            </span>
          )}
        </div>
      </form>
    </Card>
  );
}

function ExpensesView({ remote }: { remote: boolean }) {
  const { refresh } = useSession();
  const [period, setPeriod] = useState<ExpensePeriod | undefined>(undefined);
  const [offset, setOffset] = useState(0);
  const [report, setReport] = useState<Expenses | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "expenses"));
    },
    [refresh],
  );

  const load = useCallback(() => {
    api
      .expenses(period, offset)
      .then((found) => {
        setReport(found);
        setNotice(null);
      })
      .catch(fail);
  }, [period, offset, fail]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const shown = period ?? report?.period;
  const pick = (value: ExpensePeriod) => {
    setPeriod(value);
    setOffset(0);
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Period" className="flex flex-wrap gap-1">
          {PERIODS.map((p) => (
            <Button
              key={p.value}
              variant={shown === p.value ? "primary" : "outline"}
              aria-pressed={shown === p.value}
              onClick={() => pick(p.value)}
            >
              {p.label}
            </Button>
          ))}
        </div>
        <div className="flex items-center gap-1 sm:ml-auto">
          <Button
            variant="outline"
            size="icon"
            aria-label="The period before"
            disabled={offset <= -520}
            onClick={() => setOffset((at) => at - 1)}
          >
            <ChevronLeft aria-hidden="true" />
          </Button>
          <span className="min-w-40 text-center text-sm font-medium" aria-live="polite">
            {report ? rangeLabel(report) : "…"}
          </span>
          <Button
            variant="outline"
            size="icon"
            aria-label="The period after"
            disabled={offset >= 1}
            onClick={() => setOffset((at) => at + 1)}
          >
            <ChevronRight aria-hidden="true" />
          </Button>
          {offset !== 0 && (
            <Button variant="ghost" onClick={() => setOffset(0)}>
              Now
            </Button>
          )}
        </div>
      </div>
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
      {report === null ? (
        !notice && <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <>
          <Summary report={report} />
          <div className="grid gap-4 lg:grid-cols-2">
            <ByCategory report={report} />
            <ByDay report={report} />
          </div>
          <ReceiptList report={report} remote={remote} />
          {remote ? (
            <p className="text-sm text-muted-foreground">
              Periods, paydays and budgets are set on the PC&apos;s Expenses page.
            </p>
          ) : (
            <SettingsCard
              key={JSON.stringify(report.settings)}
              settings={report.settings}
              onSaved={load}
              onError={(caught) => void fail(caught)}
            />
          )}
        </>
      )}
    </div>
  );
}

export function ExpensesPage() {
  const mode = useMode();
  if (mode === null) return null;
  return (
    <RequireSession what="your expenses">
      <ExpensesView remote={mode === "remote"} />
    </RequireSession>
  );
}
