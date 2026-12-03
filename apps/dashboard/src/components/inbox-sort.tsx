"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { FolderInput, KeyRound, Sparkles, X } from "lucide-react";
import { useState } from "react";

import { ApprovalDetails, Countdown, useNow } from "@/components/approvals";
import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription } from "@/components/ui/card";
import { ApiError, api, describeError, type Approval, type NotesStatus } from "@/lib/runtime";

export type InboxSort = NonNullable<NotesStatus["sort"]>;
export type InboxSuggestion = InboxSort["suggestions"][number];

/** Why the local model didn't suggest (the rules did instead). */
const FALLBACKS: Record<string, string> = {
  no_model: "The local AI isn't running",
  unavailable: "The local AI isn't running",
  model_missing: "The local model (gemma3:4b) isn't installed",
  no_draft_model: "The local model (gemma3:4b) isn't set up in Syrion",
  insufficient_resources: "The PC didn't have enough free memory for the local model",
  stopped: "The emergency stop is on",
  timeout: "The local model took too long",
  sort_failed: "The local model's answer wasn't usable",
  cloud_model: "Only a local model may read your notes",
  no_folders: "Your vault has no folders to suggest",
};

export function fallbackNotice(code: string): string {
  const why = FALLBACKS[code] ?? `The local model couldn't be used (${code})`;
  return code === "no_folders"
    ? `${why}, so nothing is suggested.`
    : `${why}, so simple word rules suggested instead. Check each one.`;
}

const BY: Record<InboxSuggestion["by"], string> = {
  model: "local model",
  rules: "word rules",
  none: "no suggestion",
};

/** The note's file name: 00_Inbox/Mobile/call.md -> call.md */
export function fileName(path: string): string {
  return path.split("/").pop() ?? path;
}

/**
 * The phone inbox's suggestions (ADR-0038): change any folder, or leave a note where it is, then
 * send one move card per note. Nothing moves until each card is approved on this PC.
 */
export function InboxSuggestions({
  sort,
  picks,
  onPick,
  onSend,
  disabled,
}: {
  sort: InboxSort;
  picks: Record<string, string>;
  onPick: (path: string, folder: string) => void;
  onSend: () => void;
  disabled: boolean;
}) {
  const moving = sort.suggestions.filter((s) => picks[s.path]);
  if (sort.suggestions.length === 0)
    return <CardDescription>Every note from the last sort has been moved.</CardDescription>;
  return (
    <div className="space-y-3">
      {sort.fallback && <CardDescription>{fallbackNotice(sort.fallback)}</CardDescription>}
      <ul className="space-y-2" aria-label="Suggested folders">
        {sort.suggestions.map((suggestion) => (
          <li
            key={suggestion.path}
            className="flex flex-wrap items-center gap-2 rounded-md border p-2"
          >
            <span className="min-w-0 flex-1 text-sm font-medium break-words">
              {suggestion.name}
            </span>
            <Badge tone={suggestion.by === "model" ? "success" : "neutral"}>
              {BY[suggestion.by]}
            </Badge>
            <label className="flex items-center gap-1 text-sm">
              <span className="sr-only">Folder for {suggestion.name}</span>
              <select
                value={picks[suggestion.path] ?? ""}
                onChange={(event) => onPick(suggestion.path, event.target.value)}
                disabled={disabled}
                className="min-h-10 rounded-md border bg-background px-2 font-mono text-sm"
              >
                <option value="">Leave in inbox</option>
                {sort.folders.map((folder) => (
                  <option key={folder} value={folder}>
                    {folder}
                  </option>
                ))}
              </select>
            </label>
          </li>
        ))}
      </ul>
      <CardDescription>
        Each move is its own card. Approve them together or one by one, on this PC. Links to a moved
        note in other notes aren&apos;t updated, and nothing is overwritten.
      </CardDescription>
      <Button onClick={onSend} disabled={disabled || moving.length === 0}>
        <FolderInput aria-hidden="true" />
        {moving.length === 0
          ? "Send move cards"
          : `Send ${moving.length} move card${moving.length === 1 ? "" : "s"}`}
      </Button>
    </div>
  );
}

/** "00_Inbox/Mobile/call.md -> 02_Areas/Career/call.md", relative to the vault. */
function moveLine(approval: Approval, vault: string): string {
  const relative = (absolute: string) => {
    const path = absolute.replaceAll("\\", "/");
    const root = vault.replaceAll("\\", "/").replace(/\/$/, "");
    return path.toLowerCase().startsWith(`${root.toLowerCase()}/`)
      ? path.slice(root.length + 1)
      : path;
  };
  const to = typeof approval.params.to === "string" ? approval.params.to : "";
  return `${relative(approval.target)} → ${relative(to)}`;
}

/**
 * The move cards sent at once: tick the ones to approve with one passkey tap; the unticked are
 * discarded. A card can also be discarded on its own.
 */
export function MoveBatch({
  approvals,
  vault,
  onCancel,
  onError,
}: {
  approvals: Approval[];
  vault: string;
  onCancel: (approvalId: string | null) => void;
  onError: (message: string) => void;
}) {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const now = useNow();
  const [unticked, setUnticked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const live = approvals.filter((a) => a.expires_at > now);
  const chosen = live.filter((a) => !unticked.has(a.approval_id));
  const soonest = approvals.length ? Math.min(...approvals.map((a) => a.expires_at)) : null;

  function toggle(id: string) {
    setUnticked((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function approve() {
    const items = chosen.map((a) => ({
      approval_id: a.approval_id,
      operation_hash: a.operation_hash,
    }));
    setBusy(true);
    try {
      const { options } = await api.approvalOptions(items);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.approve(items, credential);
      // The ones left unticked are discarded, so nothing waits on a card no one meant to approve.
      for (const approval of approvals)
        if (unticked.has(approval.approval_id)) onCancel(approval.approval_id);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      onError(describeError(caught, "approval"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card aria-labelledby="move-batch-heading" className="space-y-3 border-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="move-batch-heading" className="text-base font-semibold">
          {approvals.length === 1 ? "Move this note?" : `Move these ${approvals.length} notes?`}
        </h3>
        <Badge>{approvals[0]?.risk_tier ?? "R1"}</Badge>
        {soonest !== null && <Countdown expiresAt={soonest} now={now} />}
      </div>
      <ul className="space-y-2" aria-label="Move cards">
        {approvals.map((approval) => (
          <li key={approval.approval_id} className="flex flex-wrap items-center gap-2">
            <label className="flex min-w-0 flex-1 items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={!unticked.has(approval.approval_id)}
                onChange={() => toggle(approval.approval_id)}
                disabled={busy || approval.expires_at <= now}
                className="size-4"
              />
              <span className="font-mono break-all">{moveLine(approval, vault)}</span>
            </label>
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Discard the move of ${fileName(approval.target.replaceAll("\\", "/"))}`}
              onClick={() => onCancel(approval.approval_id)}
              disabled={busy}
            >
              <X aria-hidden="true" />
            </Button>
          </li>
        ))}
      </ul>
      {approvals[0] && <ApprovalDetails approval={approvals[0]} />}
      {problem && <CardDescription>{problem}</CardDescription>}
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void approve()} disabled={!ready || busy || chosen.length === 0}>
          <KeyRound aria-hidden="true" />
          {busy ? "Waiting for your passkey…" : `Approve ${chosen.length} with passkey`}
        </Button>
        <Button variant="outline" onClick={() => onCancel(null)} disabled={busy}>
          <X aria-hidden="true" />
          Discard all
        </Button>
      </div>
    </Card>
  );
}

export const SortIcon = Sparkles;
