"use client";

import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardDescription } from "@/components/ui/card";
import {
  api,
  describeError,
  type CloudUsage,
  type ModelUsage,
  type UsageTotals,
} from "@/lib/runtime";

const POLL_MS = 30_000;
const PROVIDERS = [
  { id: "groq", label: "Groq" },
  { id: "gemini", label: "Gemini" },
] as const;

type State =
  { kind: "loading" } | { kind: "ready"; usage: CloudUsage } | { kind: "error"; message: string };

const count = (n: number) => n.toLocaleString("en-US");

/** Micro-dollars as dollars: "$0", "$1.50", "$0.000009" for a tiny paid-equivalent. */
export function dollars(micro: number): string {
  if (micro === 0) return "$0";
  return `$${(micro / 1_000_000).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  })}`;
}

function time(unix: number): string {
  return new Date(unix * 1000).toLocaleString(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const ROWS: { label: string; value: (t: UsageTotals) => string }[] = [
  { label: "Requests", value: (t) => count(t.requests) },
  { label: "Tokens", value: (t) => count(t.tokens) },
  { label: "Failed", value: (t) => count(t.failed) },
  { label: "Rate limited", value: (t) => count(t.rate_limited) },
  { label: "Paid-equivalent cost", value: (t) => dollars(t.paid_equivalent_micro_usd) },
  { label: "Charged", value: (t) => dollars(t.charged_micro_usd) },
];

function Totals({ model }: { model: ModelUsage }) {
  return (
    <table className="w-full text-sm">
      <caption className="sr-only">{model.model}: use in the last 24 hours and this month</caption>
      <thead>
        <tr className="text-left text-xs text-muted-foreground">
          <th scope="col" className="py-1 font-medium">
            <span className="sr-only">Measure</span>
          </th>
          <th scope="col" className="py-1 text-right font-medium">
            Last 24 hours
          </th>
          <th scope="col" className="py-1 text-right font-medium">
            This month
          </th>
        </tr>
      </thead>
      <tbody>
        {ROWS.map(({ label, value }) => (
          <tr key={label} className="border-t">
            <th scope="row" className="py-1 text-left font-normal text-muted-foreground">
              {label}
            </th>
            <td className="py-1 text-right tabular-nums">{value(model.last_24h)}</td>
            <td className="py-1 text-right tabular-nums">{value(model.this_month)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Left({ model }: { model: ModelUsage }) {
  const { limits } = model;
  const out = model.requests_left === 0 || model.tokens_left === 0;
  return (
    <div className="space-y-1 text-sm">
      <p>
        {out ? <Badge tone="warning">Limit reached</Badge> : null}{" "}
        <span>
          {count(model.requests_left)} of {count(limits.daily_requests)} requests left
          {model.tokens_left != null && limits.daily_tokens != null
            ? `, ${count(model.tokens_left)} of ${count(limits.daily_tokens)} tokens`
            : ""}
        </span>
      </p>
      {model.next_free_at != null && (
        <p className="text-muted-foreground">
          The oldest request stops counting {time(model.next_free_at)}.
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Free tier allows {count(limits.free_requests_per_day)} requests
        {limits.free_tokens_per_day != null
          ? ` and ${count(limits.free_tokens_per_day)} tokens`
          : ""}{" "}
        a day (checked {limits.checked}). Spending cap {dollars(limits.spend_cap_micro_usd)} a
        month.
      </p>
    </div>
  );
}

function ModelCard({ model }: { model: ModelUsage }) {
  const used = model.this_month.requests > 0 || model.last_24h.requests > 0;
  return (
    <Card className="flex h-full flex-col gap-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-0.5">
          <h3 className="font-mono text-sm font-semibold break-all">{model.model}</h3>
          <CardDescription>{model.role}</CardDescription>
        </div>
        <Badge>{model.limits.changed ? "Limits set by you" : "Syrion's limits"}</Badge>
      </div>
      {used ? <Totals model={model} /> : <p className="text-sm text-muted-foreground">None yet.</p>}
      <Left model={model} />
    </Card>
  );
}

function Report({ usage }: { usage: CloudUsage }) {
  return (
    <div className="space-y-8">
      {PROVIDERS.map(({ id, label }) => {
        const models = usage.models.filter((m) => m.provider === id);
        if (models.length === 0) return null;
        return (
          <section key={id} aria-labelledby={`usage-${id}`} className="space-y-3">
            <h2 id={`usage-${id}`} className="text-lg font-semibold tracking-tight">
              {label}
            </h2>
            <ul className="grid gap-4 md:grid-cols-2">
              {models.map((m) => (
                <li key={m.model}>
                  <ModelCard model={m} />
                </li>
              ))}
            </ul>
          </section>
        );
      })}
      <p className="max-w-prose text-xs text-muted-foreground">
        Counted on this PC as each approved message is sent; the text is never stored here. Free
        tier only, so every request is charged $0. The paid-equivalent cost is what the provider
        would bill at its published prices. Limits are changed only at the PC, with{" "}
        <code>syrion cloud limits</code>.
      </p>
    </div>
  );
}

/** Real counts from the runtime's ledger, or "None yet". Signed-in only. */
export function CloudUsagePanel() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    let cancelled = false;
    const load = () => {
      api
        .cloudUsage()
        .then((usage) => !cancelled && setState({ kind: "ready", usage }))
        .catch(
          (error: unknown) =>
            !cancelled && setState({ kind: "error", message: describeError(error) }),
        );
    };
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  return (
    <div role="status" aria-live="polite">
      {state.kind === "loading" && <p className="text-sm text-muted-foreground">Counting…</p>}
      {state.kind === "error" && (
        <p className="text-sm">
          <Badge tone="danger">Unavailable</Badge>
          <span className="ml-2 text-muted-foreground">{state.message}</span>
        </p>
      )}
      {state.kind === "ready" && <Report usage={state.usage} />}
    </div>
  );
}
