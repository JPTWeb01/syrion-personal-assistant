"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { useCallback, useEffect, useState } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { ApiError, api, describeError, type SearchStatus, type SearchSwitch } from "@/lib/runtime";

function day(seconds: number): string {
  return new Date(seconds * 1000).toLocaleDateString(undefined, { dateStyle: "medium" });
}

function size(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * Settings -> Chat search (ADR-0033). Each switch is off until the owner turns it on with a
 * passkey, and turns itself off after 90 days. Off works at once and forgets that index.
 */
export function ChatSearchSettings() {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const [status, setStatus] = useState<SearchStatus | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .searchStatus()
      .then(setStatus)
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  useEffect(load, [load]);

  // While the index is being built, check again now and then.
  useEffect(() => {
    if (!status?.index.running) return;
    const timer = window.setTimeout(load, 5000);
    return () => window.clearTimeout(timer);
  }, [status, load]);

  async function run(key: string, action: () => Promise<void>) {
    setBusy(key);
    setNotice(null);
    try {
      await action();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "search"));
    } finally {
      setBusy(null);
      load();
    }
  }

  function toggle(item: SearchSwitch) {
    return run(item.name, async () => {
      if (item.on) {
        await api.disableSearch(item.name);
        return;
      }
      const { options } = await api.searchEnableOptions(item.name);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.enableSearch(item.name, credential);
    });
  }

  const index = status?.index;
  return (
    <Card className="space-y-3" aria-labelledby="chat-search-heading">
      <CardTitle id="chat-search-heading">Chat search</CardTitle>
      <CardDescription>
        Let Chat look things up in your notes, past chats and code projects to answer you, and show
        where each answer came from. Everything stays on this PC. Restricted notes are never
        searched, and code projects are read from their last commit, never their source code. Each
        switch lasts 90 days.
      </CardDescription>
      {status === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <ul className="divide-y">
          {status.switches.map((item) => (
            <li key={item.name} className="flex flex-wrap items-center gap-3 py-3">
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2 font-medium">
                  {item.label}
                  <Badge tone={item.on ? "success" : "neutral"}>{item.on ? "On" : "Off"}</Badge>
                </p>
                <p className="text-sm text-muted-foreground">{item.description}</p>
                {item.on && item.until !== null && (
                  <p className="text-sm text-muted-foreground">Turns off on {day(item.until)}.</p>
                )}
                {!item.on && item.expired && (
                  <p className="text-sm text-muted-foreground">Its 90 days ran out.</p>
                )}
              </div>
              <Button
                variant={item.on ? "outline" : "primary"}
                role="switch"
                aria-checked={item.on}
                aria-label={`${item.label}: ${item.on ? "on" : "off"}`}
                disabled={busy !== null || (!item.on && !ready)}
                onClick={() => void toggle(item)}
              >
                {busy === item.name
                  ? item.on
                    ? "Switching off…"
                    : "Waiting for your passkey…"
                  : item.on
                    ? "Switch off"
                    : "Switch on with passkey"}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {index && (
        <div className="space-y-2 rounded-md border p-3 text-sm">
          <p>
            Index: {index.notes} {index.notes === 1 ? "note" : "notes"}, {index.chats}{" "}
            {index.chats === 1 ? "chat" : "chats"}, {index.jobs} Job Finder{" "}
            {index.jobs === 1 ? "item" : "items"}, {index.code} code project{" "}
            {index.code === 1 ? "file" : "files"}, {index.mail}{" "}
            {index.mail === 1 ? "email" : "emails"}, {index.passages} passages ({size(index.bytes)}
            ).
            {index.running && " Indexing now…"}
          </p>
          <p className="text-muted-foreground">
            {index.embedding_available
              ? `Searching by meaning with ${index.embedding_model} (${index.embedded} of ${index.passages} passages ready).`
              : `Searching by words only. For search by meaning, run "ollama pull ${index.embedding_model}" on this PC.`}
          </p>
          {index.full && (
            <p className="text-warning-foreground">
              The index is full, so some notes were left out.
            </p>
          )}
          {index.error && (
            <p className="text-danger-foreground">The last indexing pass failed ({index.error}).</p>
          )}
          <Button
            variant="outline"
            disabled={busy !== null || index.passages === 0}
            onClick={() => void run("rebuild", () => api.rebuildSearch())}
          >
            {busy === "rebuild" ? "Rebuilding…" : "Rebuild the index"}
          </Button>
        </div>
      )}
      {problem && <CardDescription>{problem}</CardDescription>}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
