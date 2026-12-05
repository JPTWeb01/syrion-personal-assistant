"use client";

import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { api, describeError, type BackupStatus } from "@/lib/runtime";

const ERRORS: Record<string, string> = {
  no_folder: "the backup folder was not found (is the drive plugged in?)",
  write_failed: "the backup could not be written (is the drive full?)",
  snapshot_failed: "the database could not be copied",
  snapshot_broken: "the copy failed its check",
  no_database: "there was no database to back up",
};

function size(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

function when(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

/**
 * Settings -> Backups (ADR-0052). Read-only: the folder is chosen, and backups made or restored,
 * only at the PC with `syrion backup`, so nothing here can move or overwrite Syrion's data.
 */
export function BackupSettings() {
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .backupStatus()
      .then(setStatus)
      .catch((reason: unknown) => setError(describeError(reason)));
  }, []);

  let badge: { tone: "success" | "warning" | "danger" | "neutral"; text: string } | null = null;
  if (status) {
    if (status.folder === null) badge = { tone: "neutral", text: "Not set up" };
    else if (!status.folder_ok || status.last_error) badge = { tone: "danger", text: "Failing" };
    else if (status.stale) badge = { tone: "warning", text: "Out of date" };
    else badge = { tone: "success", text: "Working" };
  }

  return (
    <Card className="space-y-4" aria-labelledby="backup-heading">
      <div className="flex flex-wrap items-center gap-2">
        <CardTitle id="backup-heading">Backups</CardTitle>
        {badge && <Badge tone={badge.tone}>{badge.text}</Badge>}
      </div>
      <CardDescription>
        A copy of Syrion&apos;s own data (approvals, audit log, chats, search index and settings),
        made once a day while Syrion runs. API keys and the relay&apos;s keys are never in it.
        Backups are not encrypted, so the folder is limited to your Windows account.
      </CardDescription>

      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      {status === null && !error && <p className="text-sm text-muted-foreground">Loading…</p>}

      {status && status.folder === null && (
        <div className="space-y-1 text-sm text-muted-foreground">
          <p>To start daily backups:</p>
          <ol className="list-decimal space-y-1 pl-5">
            <li>
              Open a terminal in the <code>services\runtime</code> folder.
            </li>
            <li>
              Run <code>uv run syrion backup set H:\Syrion-backups</code> (or another folder outside
              your notes).
            </li>
            <li>Restart Syrion, then reload this page.</li>
          </ol>
        </div>
      )}

      {status && status.folder !== null && (
        <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
          <dt className="text-muted-foreground">Folder</dt>
          <dd className="break-all">
            <code>{status.folder}</code>
            {!status.folder_ok && " (not found)"}
          </dd>
          <dt className="text-muted-foreground">Newest</dt>
          <dd>
            {status.newest
              ? `${when(status.newest.created_at)}, ${size(status.newest.bytes)}${
                  status.newest.manual ? " (made by hand)" : ""
                }`
              : "None yet"}
          </dd>
          <dt className="text-muted-foreground">Kept</dt>
          <dd>
            {status.count} in the folder ({size(status.total_bytes)}); the newest {status.keep}{" "}
            daily backups are kept
          </dd>
        </dl>
      )}

      {status?.last_error && (
        <p role="alert" className="text-sm text-danger-foreground">
          The last daily backup failed
          {status.last_error_at ? ` (${when(status.last_error_at)})` : ""}:{" "}
          {ERRORS[status.last_error] ?? status.last_error}.
        </p>
      )}
      {status?.stale && !status.last_error && (
        <p role="alert" className="rounded-md bg-warning p-3 text-sm text-warning-foreground">
          No backup in the last 3 days. Syrion makes one only while it is running.
        </p>
      )}
      {status && status.folder !== null && (
        <p className="text-sm text-muted-foreground">
          At the PC: <code>uv run syrion backup create</code> makes one now,{" "}
          <code>uv run syrion backup verify NAME</code> checks one.
        </p>
      )}
    </Card>
  );
}
