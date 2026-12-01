"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { FileText, KeyRound, Search, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { ApprovalDetails, Countdown, useNow } from "@/components/approvals";
import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  api,
  describeError,
  notesSocketUrl,
  SOCKET_OPEN,
  type Approval,
  type NotesStatus,
} from "@/lib/runtime";

type Hit = { path: string; name_match: boolean; lines: { line: number; text: string }[] };
type SearchResult = {
  folder: string;
  results: Hit[];
  notes_searched: number;
  truncated: boolean;
};
type NoteResult = {
  path: string;
  classification: string;
  bytes: number;
  sha256: string;
  text: string;
};

/** What the runtime sends on the notes socket (see api/notes.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: string; result: SearchResult | NoteResult }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  outside_vault: "That path is outside the vault.",
  invalid_path:
    "That isn't a path inside the vault. Use forward slashes, like 03_Projects/Syrion.md.",
  hidden: "Hidden folders such as .obsidian aren't read.",
  restricted: "That note is RESTRICTED, so Syrion never reads or shows it.",
  not_found: "No such note.",
  not_a_note: "Only .md notes can be opened.",
  invalid_query: "Type a search of 1 to 200 characters on one line.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was read.",
  expired: "The request expired. Nothing was read.",
  cancelled: "The request was discarded. Nothing was read.",
};

function refusal(code: string, detail: string): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

/** "1 note", "3 notes", "1 matching note". */
function countNotes(count: number, adjective = ""): string {
  return `${count} ${adjective}${count === 1 ? "note" : "notes"}`;
}

function isNote(result: SearchResult | NoteResult): result is NoteResult {
  return "text" in result;
}

/**
 * Search and read the Obsidian vault (ADR-0029). Each search or open is a card the owner approves
 * with a passkey; RESTRICTED notes are never shown, and a note's text is only ever shown as text.
 */
export function Notes() {
  const [status, setStatus] = useState<NotesStatus | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [folder, setFolder] = useState("");
  const [path, setPath] = useState("");
  const [card, setCard] = useState<Approval | null>(null);
  const [search, setSearch] = useState<SearchResult | null>(null);
  const [note, setNote] = useState<NoteResult | null>(null);
  const socket = useRef<WebSocket | null>(null);

  useEffect(() => {
    api
      .notesStatus()
      .then(setStatus)
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        if (isNote(frame.result)) setNote(frame.result);
        else {
          setSearch(frame.result);
          setNote(null);
        }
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
        setNotice(refusal(frame.code, ""));
        return;
    }
  }, []);

  const connect = useCallback((): Promise<WebSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(notesSocketUrl());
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
        // The runtime cancels a waiting card when the socket closes.
        setCard(null);
        reject(new Error("closed"));
      };
    });
  }, [onFrame]);

  useEffect(() => () => socket.current?.close(), []);

  async function send(frame: Record<string, string>) {
    setNotice(null);
    try {
      (await connect()).send(JSON.stringify(frame));
    } catch {
      setNotice("Couldn't reach the runtime. Is it running, and are you signed in?");
    }
  }

  function onSearch(event: FormEvent) {
    event.preventDefault();
    void send({ type: "search", query: query.trim(), folder: folder.trim() });
  }

  function onOpen(event: FormEvent) {
    event.preventDefault();
    void send({ type: "open", path: path.trim() });
  }

  if (status === null)
    return <p className="text-sm text-muted-foreground">{notice ?? "Loading…"}</p>;

  if (!status.vault)
    return (
      <Card className="space-y-2">
        <CardTitle>No vault set</CardTitle>
        <CardDescription>
          On this PC, in the runtime folder, run <code>uv run syrion vault set C:\Vault</code>, then
          restart the runtime.
        </CardDescription>
      </Card>
    );

  const busy = card !== null;
  return (
    <div className="space-y-6">
      <p className="text-sm text-muted-foreground">
        Vault: <code className="font-mono">{status.vault}</code>{" "}
        {status.enabled ? (
          <Badge tone="success">on</Badge>
        ) : (
          <Badge tone="warning">switched off in Settings → Sources</Badge>
        )}
      </p>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <form onSubmit={onSearch} className="space-y-3" aria-label="Search the vault">
            <CardTitle>Search</CardTitle>
            <label className="block space-y-1 text-sm">
              <span className="font-medium">Words to find</span>
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                maxLength={200}
                required
                className="min-h-10 w-full rounded-md border bg-background px-2"
              />
            </label>
            <label className="block space-y-1 text-sm">
              <span className="font-medium">Only in this folder (optional)</span>
              <input
                value={folder}
                onChange={(event) => setFolder(event.target.value)}
                placeholder="03_Projects"
                className="min-h-10 w-full rounded-md border bg-background px-2 font-mono"
              />
            </label>
            <Button type="submit" disabled={busy || !status.enabled || !query.trim()}>
              <Search aria-hidden="true" />
              Search
            </Button>
          </form>
        </Card>
        <Card>
          <form onSubmit={onOpen} className="space-y-3" aria-label="Open a note">
            <CardTitle>Open a note</CardTitle>
            <label className="block space-y-1 text-sm">
              <span className="font-medium">Path inside the vault</span>
              <input
                value={path}
                onChange={(event) => setPath(event.target.value)}
                placeholder="03_Projects/Syrion.md"
                required
                className="min-h-10 w-full rounded-md border bg-background px-2 font-mono"
              />
            </label>
            <Button type="submit" disabled={busy || !status.enabled || !path.trim()}>
              <FileText aria-hidden="true" />
              Open
            </Button>
          </form>
        </Card>
      </div>

      {notice && (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      )}

      {card && (
        <NoteCard
          approval={card}
          onDiscard={() => void send({ type: "cancel" })}
          onError={setNotice}
        />
      )}

      {note && (
        <Card className="space-y-3" aria-labelledby="note-heading">
          <div className="flex flex-wrap items-center gap-2">
            <h3 id="note-heading" className="font-mono text-base font-semibold break-all">
              {note.path}
            </h3>
            <Badge tone={note.classification === "PUBLIC" ? "neutral" : "warning"}>
              {note.classification}
            </Badge>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Close the note"
              onClick={() => setNote(null)}
            >
              <X aria-hidden="true" />
            </Button>
          </div>
          {/* Plain text only: a note is data, never markup or instructions (S-10). */}
          <pre className="max-h-[32rem] overflow-auto rounded-md bg-muted p-3 font-mono text-sm break-words whitespace-pre-wrap">
            {note.text}
          </pre>
        </Card>
      )}

      {search && (
        <section aria-labelledby="results-heading" className="space-y-3">
          <h3 id="results-heading" className="text-base font-semibold">
            {search.results.length === 0
              ? `No matches in ${countNotes(search.notes_searched)}`
              : `${countNotes(search.results.length, "matching ")} of ${search.notes_searched} searched`}
            {search.truncated ? " (stopped early: narrow the search)" : ""}
          </h3>
          <ul className="space-y-2">
            {search.results.map((hit) => (
              <li key={hit.path}>
                <Card className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono text-sm break-all">{hit.path}</span>
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() => {
                        setPath(hit.path);
                        void send({ type: "open", path: hit.path });
                      }}
                    >
                      <FileText aria-hidden="true" />
                      Open
                    </Button>
                  </div>
                  {hit.lines.length > 0 && (
                    <ul className="space-y-1 text-sm">
                      {hit.lines.map((line) => (
                        <li key={line.line} className="break-words">
                          <span className="text-muted-foreground tabular-nums">{line.line}: </span>
                          {line.text}
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** A search or open waiting for the owner: approve it here with a passkey, or discard it. */
function NoteCard({
  approval,
  onDiscard,
  onError,
}: {
  approval: Approval;
  onDiscard: () => void;
  onError: (message: string) => void;
}) {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const now = useNow();
  const [busy, setBusy] = useState(false);
  const expired = approval.expires_at <= now;

  async function approve() {
    const items = [{ approval_id: approval.approval_id, operation_hash: approval.operation_hash }];
    setBusy(true);
    try {
      // The passkey signs the runtime's own hash of this operation; the result comes on the socket.
      const { options } = await api.approvalOptions(items);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.approve(items, credential);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      onError(describeError(caught, "approval"));
      setBusy(false);
    }
  }

  return (
    <Card aria-labelledby="note-card-heading" className="space-y-3 border-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="note-card-heading" className="text-base font-semibold">
          {approval.tool === "obsidian.search" ? "Search the vault?" : "Read this note?"}
        </h3>
        <Badge>{approval.risk_tier}</Badge>
        <Countdown expiresAt={approval.expires_at} now={now} />
      </div>
      <p className="font-mono text-sm break-all">{approval.target}</p>
      <CardDescription>{approval.data_read}</CardDescription>
      <ApprovalDetails approval={approval} />
      {problem && <CardDescription>{problem}</CardDescription>}
      <div className="flex flex-wrap gap-2">
        {!expired && (
          <Button onClick={() => void approve()} disabled={!ready || busy}>
            <KeyRound aria-hidden="true" />
            {busy ? "Waiting for your passkey…" : "Approve with passkey"}
          </Button>
        )}
        <Button variant="outline" onClick={onDiscard} disabled={busy}>
          <X aria-hidden="true" />
          Discard
        </Button>
      </div>
    </Card>
  );
}
