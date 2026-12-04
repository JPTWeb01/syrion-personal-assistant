"use client";

import { RefreshCw, Save } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

import { NoteCard } from "@/components/notes";
import { RequireSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  api,
  describeError,
  insightsSocketUrl,
  SOCKET_OPEN,
  type Approval,
  type InsightsReport,
  type InsightsStatus,
} from "@/lib/runtime";

/** What the runtime sends on the insights socket (see api/insights.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: string; result: unknown }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `uv run syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  no_reviews_folder:
    "Your vault has no 04_Reviews folder. Create it in Obsidian, then save again. Syrion never makes folders.",
  exists: "This week's insights note is already in 04_Reviews. Nothing was overwritten.",
  invalid_path: "The note's name isn't usable.",
  restricted: "The note looks like it holds a secret, so Syrion won't save it.",
  too_large: "The note is too long to save.",
  stopped: "Syrion is stopped. Resume it in Settings first.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was saved.",
  expired: "The request expired. Nothing was saved.",
  cancelled: "The request was discarded. Nothing was saved.",
};

const STATE_TONES: Record<string, BadgeTone> = {
  up: "success",
  soon: "warning",
  expiring: "danger",
  down: "danger",
};

const STATUS_LABELS: Record<string, string> = {
  applied: "Applied",
  interview: "Interview",
  offer: "Offer",
  rejected: "Rejected",
  withdrawn: "Withdrawn",
  other: "Other",
};

const AGENT_LABELS: Record<string, string> = {
  chat: "Chat",
  notes: "Notes",
  jobs: "Jobs",
  career: "Career",
  developer: "Developer",
  productivity: "Productivity",
  research: "Research",
  insights: "Business Intelligence",
  learning: "Learning",
  brief: "Morning brief",
};

function refusal(code: string, detail = ""): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function percent(part: number, whole: number): string {
  return whole === 0 ? "-" : `${Math.round((part / whole) * 100)}%`;
}

/** The insights socket and its one waiting card. */
function useInsightsSocket() {
  const [card, setCard] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        setNotice("Saved. This week's note is in 04_Reviews.");
        return;
      case "ended":
        setCard(null);
        setNotice(ENDED[frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        setCard(null);
        setNotice(refusal(frame.code, frame.detail));
        return;
      case "error":
        setNotice(refusal(frame.code));
        return;
    }
  }, []);

  const connect = useCallback((): Promise<WebSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(insightsSocketUrl());
      socket.current = ws;
      ws.onopen = () => resolve(ws);
      ws.onmessage = (event) => {
        try {
          onFrame(JSON.parse(String(event.data)) as ServerFrame);
        } catch {
          setNotice("The runtime sent something this page can't read.");
        }
      };
      ws.onclose = () => {
        if (socket.current === ws) socket.current = null;
        // The runtime cancels the waiting card when the socket closes.
        setCard(null);
        reject(new Error("closed"));
      };
    });
  }, [onFrame]);

  useEffect(() => () => socket.current?.close(), []);

  const send = useCallback(
    async (frame: Record<string, unknown>) => {
      setNotice(null);
      try {
        (await connect()).send(JSON.stringify(frame));
      } catch {
        setNotice("Couldn't reach the runtime. Is it running, and are you signed in?");
      }
    },
    [connect],
  );

  const discard = useCallback(() => void send({ type: "cancel" }), [send]);

  return { card, notice, setNotice, send, discard };
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="space-y-2 rounded-lg border p-3">
      <h2 id={id} className="text-sm font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

function Table({ caption, head, rows }: { caption: string; head: string[]; rows: ReactNode[][] }) {
  return (
    // Focusable so a keyboard can scroll a wide table on a phone.
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={caption}>
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="text-xs text-muted-foreground">
            {head.map((cell) => (
              <th key={cell} scope="col" className="py-1 pr-3 font-medium">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index} className="border-t">
              {row.map((cell, i) => (
                <td key={i} className="py-1 pr-3 break-words">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Websites({ report }: { report: InsightsReport }) {
  return (
    <Section id="insights-websites" title="Websites">
      {report.sites.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No sites are watched. Add one on the <Link href="/websites/">Websites</Link> page.
        </p>
      ) : (
        <Table
          caption="Uptime and response time of each site over its last checks"
          head={["Site", "Up", "Average", "Now", "Padlock"]}
          rows={report.sites.map((site) => [
            site.url.replace(/^https:\/\//, ""),
            `${percent(site.up, site.checks)} (${site.up} of ${site.checks})`,
            site.avg_ms === null ? "-" : `${site.avg_ms} ms`,
            site.state ? (
              <Badge tone={STATE_TONES[site.state] ?? "neutral"}>{site.state}</Badge>
            ) : (
              "-"
            ),
            site.cert_days === null ? "-" : `${site.cert_days} days`,
          ])}
        />
      )}
      <p className="text-xs text-muted-foreground">Over each site&apos;s last 24 checks.</p>
    </Section>
  );
}

function Applications({ report }: { report: InsightsReport }) {
  const counts = report.applications;
  return (
    <Section id="insights-applications" title="Applications">
      {counts === null ? (
        <p className="text-sm text-muted-foreground">
          Load them on the <Link href="/applications/">Applications</Link> page first; Insights
          counts what that page last read.
        </p>
      ) : (
        <>
          <ul className="flex flex-wrap gap-2">
            {Object.entries(counts).map(([status, n]) => (
              <li key={status} className="rounded-md border px-2 py-1 text-sm">
                {STATUS_LABELS[status] ?? status}: <span className="font-semibold">{n}</span>
              </li>
            ))}
          </ul>
          {report.follow_ups > 0 && (
            <p className="text-sm">{count(report.follow_ups, "to follow up", "to follow up")}.</p>
          )}
        </>
      )}
    </Section>
  );
}

function Work({ report }: { report: InsightsReport }) {
  return (
    <Section id="insights-work" title="Work">
      <p className="text-sm">
        Tasks marked done in Syrion: <span className="font-semibold">{report.tasks_done}</span>
      </p>
      {report.projects === null ? (
        <p className="text-sm text-muted-foreground">
          Commits per project come from this week&apos;s project review. Make one on the{" "}
          <Link href="/notes/">Notes</Link> page.
        </p>
      ) : (
        <Table
          caption="Commits per project this week"
          head={["Project", "Commits"]}
          rows={report.projects.map((p) => [
            p.name,
            p.read ? `${p.commits}${p.more ? "+" : ""}` : "not read",
          ])}
        />
      )}
    </Section>
  );
}

function Agents({ report }: { report: InsightsReport }) {
  return (
    <Section id="insights-agents" title="Cards by agent">
      {report.agents.length === 0 ? (
        <p className="text-sm text-muted-foreground">No cards in the last 7 days.</p>
      ) : (
        <Table
          caption="Approval cards each agent made in the last 7 days"
          head={["Agent", "Cards", "Ran", "Denied", "Failed"]}
          rows={report.agents.map((a) => [
            AGENT_LABELS[a.agent] ?? a.agent,
            a.proposed,
            a.executed,
            a.denied,
            a.failed,
          ])}
        />
      )}
    </Section>
  );
}

function Models({ report }: { report: InsightsReport }) {
  return (
    <Section id="insights-models" title="Models">
      {report.models.length === 0 ? (
        <p className="text-sm text-muted-foreground">No model requests in the last 7 days.</p>
      ) : (
        <Table
          caption="Requests and tokens per model in the last 7 days"
          head={["Model", "Where", "Requests", "Errors", "Tokens", "Charged"]}
          rows={report.models.map((m) => [
            m.model,
            m.cloud ? `Cloud, ${m.provider}` : "This PC",
            m.requests,
            m.errors,
            m.tokens.toLocaleString(),
            m.cloud ? `$${(m.charged_micro_usd / 1_000_000).toFixed(2)}` : "-",
          ])}
        />
      )}
    </Section>
  );
}

function InsightsPanel() {
  const [status, setStatus] = useState<InsightsStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const { card, notice, send, setNotice, discard } = useInsightsSocket();

  const load = useCallback(() => {
    setLoadError(null);
    api
      .insights()
      .then(setStatus)
      .catch((error: unknown) => setLoadError(describeError(error)));
  }, []);

  useEffect(() => {
    let live = true;
    api
      .insights()
      .then((loaded) => live && setStatus(loaded))
      .catch((error: unknown) => live && setLoadError(describeError(error)));
    return () => {
      live = false;
    };
  }, []);

  if (loadError)
    return (
      <p role="alert" className="text-sm">
        {loadError}
      </p>
    );
  if (!status) return <p className="text-sm text-muted-foreground">Loading…</p>;

  const report = status.insights;
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <CardTitle>The last 7 days, {report.week}</CardTitle>
        <CardDescription>
          Counted now from Syrion&apos;s own records, with no model and no card. Nothing new is
          stored. Save as note writes these numbers to 04_Reviews after you approve it.
        </CardDescription>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={load} disabled={card !== null}>
            <RefreshCw className="size-4" aria-hidden="true" />
            Count again
          </Button>
          <Button
            variant="outline"
            onClick={() => void send({ type: "save" })}
            disabled={card !== null || !status.vault}
          >
            <Save className="size-4" aria-hidden="true" />
            Save as note
          </Button>
        </div>
        {!status.vault && (
          <p className="text-xs text-muted-foreground">
            Saving needs the vault: set it on this PC or turn it on in{" "}
            <Link href="/settings/">Settings → Sources</Link>.
          </p>
        )}
      </Card>
      {notice && (
        <p role="alert" className="text-sm">
          {notice}
        </p>
      )}
      {card && (
        <NoteCard
          approval={card}
          heading="Save this week's insights?"
          onDiscard={discard}
          onError={setNotice}
        />
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <Websites report={report} />
        <Applications report={report} />
        <Work report={report} />
        <Agents report={report} />
      </div>
      <Models report={report} />
    </div>
  );
}

/** The Insights page (ADR-0049): on this PC only, since its numbers and card are approved here. */
export function Insights() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>Insights are on your PC&apos;s own dashboard.</CardDescription>
      </Card>
    );
  return (
    <RequireSession what="Insights">
      <InsightsPanel />
    </RequireSession>
  );
}
