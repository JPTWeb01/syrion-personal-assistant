"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { KeyRound, Monitor, RefreshCw, ShieldAlert, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardDescription } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { useMode } from "@/lib/mode";
import { useLinkView } from "@/lib/relay/link";
import { ApiError, api, describeError, type Approval, type ApprovalItem } from "@/lib/runtime";

/** The runtime refuses bigger cards (ADR-0006); grouping here only keeps the screen honest. */
const MAX_CARD_ITEMS = 10;

const RISK_TONE: Record<Approval["risk_tier"], BadgeTone> = {
  R0: "neutral",
  R1: "accent",
  R2: "danger",
};

type ApprovalCardGroup = { key: string; agent: string; highRisk: boolean; items: Approval[] };

/**
 * One agent per card; R2 always alone; at most ten per card. The list arrives soonest-expiring
 * first, so each card keeps that order.
 */
export function groupIntoCards(approvals: Approval[]): ApprovalCardGroup[] {
  const cards: ApprovalCardGroup[] = [];
  const open = new Map<string, ApprovalCardGroup>();
  for (const approval of approvals) {
    if (approval.risk_tier === "R2") {
      cards.push({
        key: approval.approval_id,
        agent: approval.agent_id,
        highRisk: true,
        items: [approval],
      });
      continue;
    }
    let card = open.get(approval.agent_id);
    if (!card || card.items.length >= MAX_CARD_ITEMS) {
      card = { key: approval.approval_id, agent: approval.agent_id, highRisk: false, items: [] };
      open.set(approval.agent_id, card);
      cards.push(card);
    }
    card.items.push(approval);
  }
  return cards;
}

function itemOf(approval: Approval): ApprovalItem {
  return { approval_id: approval.approval_id, operation_hash: approval.operation_hash };
}

/** Seconds since the epoch, ticking once a second. */
export function useNow(): number {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function remaining(expiresAt: number, now: number): string {
  const left = expiresAt - now;
  if (left <= 0) return "Expired";
  const minutes = Math.floor(left / 60);
  const seconds = String(left % 60).padStart(2, "0");
  return `${minutes}:${seconds} left`;
}

export function Countdown({ expiresAt, now }: { expiresAt: number; now: number }) {
  const left = expiresAt - now;
  return (
    <Badge tone={left <= 0 ? "danger" : left < 60 ? "warning" : "neutral"} className="tabular-nums">
      {/* Read once by screen readers, not every second. */}
      <span aria-hidden="true">{remaining(expiresAt, now)}</span>
      <span className="sr-only">
        {left <= 0 ? "Expired" : `Expires at ${new Date(expiresAt * 1000).toLocaleTimeString()}`}
      </span>
    </Badge>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid gap-1 sm:grid-cols-[11rem_1fr] sm:gap-3">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

function textParam(params: Approval["params"], key: string): string | null {
  const value = (params as Record<string, unknown>)[key];
  return typeof value === "string" ? value : null;
}

function editsParam(params: Approval["params"]): { old: string; new: string }[] {
  const value = (params as Record<string, unknown>).edits;
  if (!Array.isArray(value)) return [];
  return value.filter(
    (edit): edit is { old: string; new: string } =>
      typeof edit === "object" &&
      edit !== null &&
      typeof (edit as Record<string, unknown>).old === "string" &&
      typeof (edit as Record<string, unknown>).new === "string",
  );
}

const PREVIEW_TEXT =
  "max-h-64 overflow-auto rounded-sm bg-muted p-2 font-mono text-xs break-words whitespace-pre-wrap";

/**
 * What a note write puts in the vault, shown from the hashed parameters before anyone approves
 * (ADR-0030). Plain text only: a note's words are data, never markup (S-10).
 */
export function NoteWritePreview({ approval }: { approval: Approval }) {
  const { tool, params } = approval;
  if (tool === "obsidian.create_note") {
    const text = textParam(params, "text");
    if (text === null) return null;
    return (
      <div className="space-y-1 text-sm">
        <p className="font-medium">The new note will contain:</p>
        <pre className={PREVIEW_TEXT}>{text || "(empty)"}</pre>
      </div>
    );
  }
  if (tool === "obsidian.move_note") {
    const to = textParam(params, "to");
    if (to === null) return null;
    return (
      <p className="text-sm">
        Moves to <code className="font-mono break-all">{to}</code>
      </p>
    );
  }
  if (tool !== "obsidian.edit_note") return null;
  const edits = editsParam(params);
  return (
    <div className="space-y-2 text-sm">
      <p className="font-medium">
        {edits.length === 1 ? "1 change" : `${edits.length} changes`}, applied together:
      </p>
      <ol className="space-y-2">
        {edits.map((edit, index) => (
          <li key={index} className="space-y-1">
            {edit.old && (
              <div className="border-l-4 border-danger pl-2">
                <span className="text-xs font-medium text-muted-foreground">Remove</span>
                <pre className={PREVIEW_TEXT}>{edit.old}</pre>
              </div>
            )}
            <div className="border-l-4 border-success pl-2">
              <span className="text-xs font-medium text-muted-foreground">
                {edit.old ? "Put instead" : "Add"}
              </span>
              <pre className={PREVIEW_TEXT}>{edit.new || "(nothing)"}</pre>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** Every field the runtime hashed, so what is approved is what was read (SECURITY §3.2). */
export function ApprovalDetails({ approval }: { approval: Approval }) {
  return (
    <details className="group text-sm">
      <summary className="cursor-pointer font-medium underline-offset-4 hover:underline">
        All details
      </summary>
      <dl className="mt-3 space-y-2">
        <Field label="Agent">{approval.agent_id}</Field>
        <Field label="Tool">
          <code className="font-mono">{approval.tool}</code>
        </Field>
        <Field label="Target">
          <code className="font-mono break-all">{approval.target}</code>
        </Field>
        <Field label="Parameters">
          <pre className="overflow-x-auto rounded-sm bg-muted p-2 font-mono text-xs break-all whitespace-pre-wrap">
            {JSON.stringify(approval.params, null, 2)}
          </pre>
        </Field>
        <Field label="Scope">{approval.scope}</Field>
        <Field label="Data read">{approval.data_read}</Field>
        <Field label="Data written or sent">{approval.data_written_or_sent}</Field>
        <Field label="Destination">{approval.destination}</Field>
        <Field label="Expected result">{approval.expected_result}</Field>
        <Field label="Risks">{approval.risks}</Field>
        <Field label="Risk tier">{approval.risk_tier}</Field>
        <Field label="Reversible">{approval.reversible ? "Yes" : "No"}</Field>
        <Field label="Requested">{new Date(approval.created_at * 1000).toLocaleString()}</Field>
        <Field label="Expires">{new Date(approval.expires_at * 1000).toLocaleString()}</Field>
        <Field label="Conversation">{approval.provenance.conversation_id ?? "None"}</Field>
        <Field label="Sources read">
          {approval.provenance.sources_read.length === 0 ? (
            "None"
          ) : (
            <ul className="list-disc pl-5">
              {approval.provenance.sources_read.map((source) => (
                <li key={source} className="break-all">
                  {source}
                </li>
              ))}
            </ul>
          )}
        </Field>
        <Field label="Operation hash">
          <code className="font-mono text-xs break-all">{approval.operation_hash}</code>
        </Field>
      </dl>
    </details>
  );
}

function DenyForm({
  approval,
  onDone,
  onCancel,
}: {
  approval: Approval;
  onDone: (message: string) => void;
  onCancel: () => void;
}) {
  const { refresh } = useSession();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = `deny-${approval.approval_id}`;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.deny(itemOf(approval), reason.trim() || "denied by owner");
      onDone(`Denied ${approval.tool} on ${approval.target}.`);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setError(describeError(caught, "approval"));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="space-y-2">
      <label htmlFor={id} className="block text-sm font-medium">
        Reason (optional)
      </label>
      <input
        id={id}
        value={reason}
        onChange={(event) => setReason(event.target.value)}
        maxLength={256}
        className="block min-h-10 w-full rounded-md border bg-background px-3 text-sm"
      />
      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="danger" disabled={busy}>
          {busy ? "Denying…" : "Deny request"}
        </Button>
        <Button variant="outline" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function ApprovalCard({
  card,
  now,
  onDone,
}: {
  card: ApprovalCardGroup;
  now: number;
  onDone: (message: string) => void;
}) {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const remote = useMode() === "remote";
  const view = useLinkView();
  // Deny by default: a phone approves high-risk requests only if the PC says so (ADR-0027).
  const pcOnly = remote && card.highRisk && view?.status?.remote_r2 !== true;
  const [deselected, setDeselected] = useState<ReadonlySet<string>>(new Set());
  const [denying, setDenying] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const live = card.items.filter((approval) => approval.expires_at > now);
  const selected = live.filter((approval) => !deselected.has(approval.approval_id));
  const several = card.items.length > 1;
  const headingId = `card-${card.key}`;

  function toggle(approvalId: string, checked: boolean) {
    setDeselected((current) => {
      const next = new Set(current);
      if (checked) next.delete(approvalId);
      else next.add(approvalId);
      return next;
    });
  }

  async function approve() {
    const items = selected.map(itemOf);
    setBusy(true);
    setError(null);
    try {
      // The runtime rebuilds the bundle hash from its own records; the passkey signs exactly that.
      const { options } = await api.approvalOptions(items);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      const { approved } = await api.approve(items, credential);
      onDone(`Approved ${approved} ${approved === 1 ? "request" : "requests"} from ${card.agent}.`);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setError(describeError(caught, "approval"));
      setBusy(false);
    }
  }

  return (
    <Card
      aria-labelledby={headingId}
      className={cn("space-y-4", card.highRisk && "border-2 border-danger-foreground")}
    >
      <div className="flex flex-wrap items-center gap-2">
        <h2 id={headingId} className="text-base font-semibold">
          {card.agent}
        </h2>
        <span className="text-sm text-muted-foreground">
          {card.items.length} {card.items.length === 1 ? "request" : "requests"}
        </span>
      </div>

      {card.highRisk && (
        <p className="flex items-start gap-2 rounded-md bg-danger p-3 text-sm text-danger-foreground">
          <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>
            High risk{card.items[0]?.reversible ? "" : ", and it can't be undone"}. Read every
            detail before you approve. High-risk requests are always approved one at a time.
          </span>
        </p>
      )}

      <ul className="divide-y rounded-md border">
        {card.items.map((approval) => {
          const expired = approval.expires_at <= now;
          const checkboxId = `select-${approval.approval_id}`;
          return (
            <li key={approval.approval_id} className="space-y-3 p-3">
              <div className="flex items-start gap-3">
                {several && (
                  <input
                    id={checkboxId}
                    type="checkbox"
                    className="mt-1 size-4 shrink-0"
                    checked={!expired && !deselected.has(approval.approval_id)}
                    disabled={expired || busy}
                    onChange={(event) => toggle(approval.approval_id, event.target.checked)}
                  />
                )}
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={RISK_TONE[approval.risk_tier]}>{approval.risk_tier}</Badge>
                    <code className="font-mono text-xs">{approval.tool}</code>
                    <Countdown expiresAt={approval.expires_at} now={now} />
                  </div>
                  <label
                    htmlFor={several ? checkboxId : undefined}
                    className="block font-medium break-all"
                  >
                    {approval.target}
                  </label>
                  <p className="text-sm text-muted-foreground">{approval.expected_result}</p>
                </div>
              </div>
              <NoteWritePreview approval={approval} />
              <ApprovalDetails approval={approval} />
              {denying === approval.approval_id ? (
                <DenyForm approval={approval} onDone={onDone} onCancel={() => setDenying(null)} />
              ) : (
                !expired && (
                  <Button
                    variant="outline"
                    onClick={() => setDenying(approval.approval_id)}
                    disabled={busy}
                  >
                    Deny…
                  </Button>
                )
              )}
            </li>
          );
        })}
      </ul>

      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      {pcOnly ? (
        <p className="flex items-start gap-2 rounded-md border p-3 text-sm">
          <Monitor aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>
            Approve this on your PC. High-risk requests can only be approved from your PC&apos;s
            dashboard. You can still deny it here.
          </span>
        </p>
      ) : (
        <>
          {problem && <CardDescription>{problem}</CardDescription>}
          <Button
            onClick={() => void approve()}
            disabled={!ready || busy || selected.length === 0}
            variant={card.highRisk ? "danger" : "primary"}
          >
            <KeyRound aria-hidden="true" />
            {busy ? "Waiting for your passkey…" : `Approve ${selected.length} with passkey`}
          </Button>
        </>
      )}
    </Card>
  );
}

/** On a phone: the PC hasn't confirmed this site matches the release (ADR-0027, T-03). */
export function SiteUnverified() {
  return (
    <p className="flex items-start gap-2 rounded-md bg-warning p-3 text-sm text-warning-foreground">
      <ShieldAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <span>
        Your PC hasn&apos;t confirmed this site is the version you deployed, so approving and
        resuming from this phone are paused. Deny and the emergency stop still work.
      </span>
    </p>
  );
}

export function ApprovalQueue() {
  const { refresh } = useSession();
  const now = useNow();
  const [approvals, setApprovals] = useState<Approval[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const remote = useMode() === "remote";
  const view = useLinkView();
  const unverified = remote && view?.status?.site_verified === false;

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setApprovals(await api.approvals());
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setError(describeError(caught));
    } finally {
      setLoading(false);
    }
  }, [refresh]);

  useEffect(() => {
    // Loading the queue is the external system this effect syncs with.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const cards = useMemo(() => groupIntoCards(approvals ?? []), [approvals]);

  function done(text: string) {
    setMessage(text);
    void load();
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <p role="status" aria-live="polite" className="text-sm">
          {message}
        </p>
        <Button variant="outline" onClick={() => void load()} disabled={loading}>
          <RefreshCw aria-hidden="true" />
          {loading ? "Loading…" : "Reload"}
        </Button>
      </div>
      {unverified && <SiteUnverified />}
      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      {approvals !== null && cards.length === 0 && !error && (
        <Card>
          <CardDescription>Nothing is waiting for your decision.</CardDescription>
        </Card>
      )}
      <ul className="space-y-4">
        {cards.map((card) => (
          // A new key after a reload resets the card's selection and errors.
          <li key={`${card.key}-${card.items.map((a) => a.approval_id).join("-")}`}>
            <ApprovalCard card={card} now={now} onDone={done} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The count on the home page, for a signed-in owner only. */
export function PendingApprovalsCount() {
  const { state } = useSession();
  const [localCount, setCount] = useState<number | null>(null);
  const signedIn = state.kind === "signed-in";
  const remote = useMode() === "remote";
  // From a phone the PC's status snapshot already carries the count: no request needed.
  const view = useLinkView();
  const count = remote ? (view?.status?.pending_approvals ?? null) : localCount;

  useEffect(() => {
    if (!signedIn || remote) return;
    let cancelled = false;
    api
      .approvals()
      .then((approvals) => !cancelled && setCount(approvals.length))
      .catch(() => !cancelled && setCount(null));
    return () => {
      cancelled = true;
    };
  }, [signedIn, remote]);

  if (!signedIn)
    return (
      <p className="text-sm text-muted-foreground">
        <Link href="/login/?next=%2F" className="font-medium text-foreground underline">
          Sign in
        </Link>{" "}
        to see what is waiting.
      </p>
    );
  return (
    <>
      <p className="text-3xl font-semibold tabular-nums">{count ?? "–"}</p>
      <Link href="/approvals/" className={buttonVariants({ variant: "outline" })}>
        Review approvals
      </Link>
    </>
  );
}
