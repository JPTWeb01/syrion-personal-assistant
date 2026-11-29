"use client";

import { ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ApiError, api, describeError, type AuditEvent, type AuditVerify } from "@/lib/runtime";

const TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

function tone(type: string): BadgeTone {
  if (/(failed|refused|rejected|revoked)/.test(type)) return "danger";
  if (/(login|registered|approved|executed)/.test(type)) return "success";
  return "neutral";
}

function details(data: AuditEvent["data"]): string {
  return Object.entries(data)
    .map(([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`)
    .join(", ");
}

export function AuditLog() {
  const { refresh } = useSession();
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [nextBefore, setNextBefore] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [check, setCheck] = useState<AuditVerify | "checking" | null>(null);

  const load = useCallback(
    async (before?: number) => {
      setLoading(true);
      setError(null);
      try {
        const page = await api.audit(before);
        setEvents((current) => (before ? [...current, ...page.events] : page.events));
        setNextBefore(page.next_before ?? null);
      } catch (caught) {
        if (caught instanceof ApiError && caught.status === 401) await refresh();
        setError(describeError(caught));
      } finally {
        setLoading(false);
      }
    },
    [refresh],
  );

  useEffect(() => {
    // Loading the first page is the external system this effect syncs with.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function verify() {
    setCheck("checking");
    try {
      setCheck(await api.verifyAudit());
    } catch (caught) {
      setCheck(null);
      setError(describeError(caught));
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div role="status" aria-live="polite" className="text-sm">
          {check === "checking" && "Checking every event's hash…"}
          {check && check !== "checking" && check.status === "ok" && (
            <span className="flex flex-wrap items-center gap-2">
              <Badge tone="success">Chain intact</Badge>
              {check.count} events. Newest #{check.head_seq}, hash{" "}
              <code className="font-mono text-xs break-all">{check.head_hash.slice(0, 16)}…</code>
            </span>
          )}
          {check && check !== "checking" && check.status === "broken" && (
            <span className="flex flex-wrap items-center gap-2">
              <Badge tone="danger">Chain broken</Badge>
              At event #{check.problem_seq}: {check.problem}
            </span>
          )}
        </div>
        <Button variant="outline" onClick={() => void verify()} disabled={check === "checking"}>
          <ShieldCheck aria-hidden="true" />
          Verify chain
        </Button>
      </div>

      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}

      <Card className="p-0 sm:p-0">
        <div
          className="overflow-x-auto"
          role="region"
          aria-label="Audit events, scrollable"
          tabIndex={0}
        >
          <table className="w-full min-w-[40rem] text-left text-sm">
            <caption className="sr-only">Audit events, newest first</caption>
            <thead className="border-b text-xs text-muted-foreground uppercase">
              <tr>
                <th scope="col" className="px-4 py-3 font-medium">
                  #
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Time
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Event
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Actor
                </th>
                <th scope="col" className="px-4 py-3 font-medium">
                  Details
                </th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {events.map((event) => (
                <tr key={event.seq}>
                  <td className="px-4 py-3 tabular-nums">{event.seq}</td>
                  <td className="px-4 py-3 whitespace-nowrap tabular-nums">
                    {TIME.format(new Date(event.ts * 1000))}
                  </td>
                  <td className="px-4 py-3">
                    <Badge tone={tone(event.type)} className="font-mono">
                      {event.type}
                    </Badge>
                  </td>
                  <td className="px-4 py-3">{event.actor}</td>
                  <td className="px-4 py-3 font-mono text-xs break-all text-muted-foreground">
                    {details(event.data)}
                  </td>
                </tr>
              ))}
              {!loading && events.length === 0 && !error && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-muted-foreground">
                    No events yet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {nextBefore !== null && (
        <Button variant="outline" onClick={() => void load(nextBefore)} disabled={loading}>
          {loading ? "Loading…" : "Load older events"}
        </Button>
      )}
    </div>
  );
}
