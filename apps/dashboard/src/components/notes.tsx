"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import {
  CalendarClock,
  CalendarRange,
  FilePlus,
  FileText,
  FolderGit2,
  FolderInput,
  KeyRound,
  LayoutTemplate,
  Pencil,
  RefreshCw,
  Save,
  Search,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { ApprovalDetails, Countdown, NoteWritePreview, useNow } from "@/components/approvals";
import { AskInChat } from "@/components/ask-in-chat";
import {
  fileName,
  InboxSuggestions,
  MoveBatch,
  SortIcon,
  type InboxSort,
} from "@/components/inbox-sort";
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
import { noteAttachment } from "@/lib/attachment";
import { noteEdits } from "@/lib/note-edits";
import {
  projectTemplate,
  repoLine,
  suggestRepo,
  validRepo,
  withRepoLine,
} from "@/lib/project-note";
import { RENEWALS_PATH, renewalsTemplate } from "@/lib/renewals";
import { WeeklyReviewView, type WeeklyReview } from "@/components/weekly-review";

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

type CreateResult = { path: string; bytes: number; sha256: string };
type EditResult = CreateResult & { backup: string };
type MoveResult = { from: string; to: string };
type InboxResult = {
  folder: string;
  notes: { path: string; name: string }[]; // the text went to the local model, not the page
  skipped: number;
  more: boolean;
  folders: string[];
  folders_more: boolean;
};
type RepoDoc = { name: string; found: boolean; text: string; left_out: string | null };
type RepoResult = {
  repo: string;
  commit: string;
  readme: RepoDoc;
  roadmap: RepoDoc;
  commits: { commit: string; date: string; subject: string }[];
  commits_left_out: number;
};
type ReviewResult = { since: string; projects: number; with_repo: number };

/** What the runtime sends on the notes socket (see api/notes.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: "obsidian.search"; result: SearchResult }
  | { type: "result"; approval_id: string; tool: "obsidian.read_note"; result: NoteResult }
  | { type: "result"; approval_id: string; tool: "obsidian.create_note"; result: CreateResult }
  | { type: "result"; approval_id: string; tool: "obsidian.edit_note"; result: EditResult }
  | { type: "result"; approval_id: string; tool: "obsidian.move_note"; result: MoveResult }
  | { type: "result"; approval_id: string; tool: "projects.read_repo"; result: RepoResult }
  | { type: "result"; approval_id: string; tool: "obsidian.read_inbox"; result: InboxResult }
  | { type: "result"; approval_id: string; tool: "projects.review"; result: ReviewResult }
  | { type: "drafting"; path: string }
  | { type: "draft"; path: string; text: string }
  | { type: "sorting" }
  | { type: "suggestions"; sort: InboxSort }
  | { type: "reviewing" }
  | { type: "review"; review: WeeklyReview }
  | { type: "batch"; approvals: Approval[]; refused: { path: string; code: string }[] }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  outside_vault: "That path is outside the vault.",
  invalid_path:
    "That isn't a path inside the vault. Use forward slashes, like 03_Projects/Syrion.md.",
  hidden: "Hidden folders such as .obsidian aren't read.",
  restricted:
    "That's RESTRICTED (a restricted folder, a note marked restricted, or text that looks like a password or key), so Syrion won't read, show or write it.",
  not_found: "No such note.",
  not_a_note: "Only .md notes can be opened or written.",
  not_text: "That note isn't UTF-8 text, so it can't be edited here.",
  exists: "Something already has that name. Pick another; Syrion never overwrites a note.",
  changed:
    "The note changed since you opened it (perhaps a sync from your phone). Nothing was written. Open it again and redo the change.",
  edit_mismatch: "The note changed since you opened it. Nothing was written. Open it again.",
  edit_ambiguous: "The note changed since you opened it. Nothing was written. Open it again.",
  edit_overlap: "Those changes overlap. Nothing was written. Open the note again and retry.",
  too_large: "That's too long for one change (40,000 characters at most).",
  link: "That path goes through a link or junction, so Syrion won't write there.",
  moved: "That path goes through a link or junction, so Syrion won't write there.",
  hard_link: "That note is hard-linked elsewhere, so Syrion won't change it.",
  access_denied: "Windows refused access to that file. Is it open in another program?",
  invalid_query: "Type a search of 1 to 200 characters on one line.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
  // Refreshing a project note from its repository (ADR-0035).
  no_projects:
    "No projects folder is set. On this PC run `uv run syrion projects set C:\\Users\\you\\Documents\\git-project`, then restart.",
  code_off: "Code projects are switched off in Settings → Sources.",
  no_repo_line: "This note has no repo: line yet. Add one first.",
  invalid_repo:
    "That repo: value isn't a folder inside your projects folder. Use its name, like DevQuiz or Syrion-Ecosystem/Syrion-Personal-Assistant.",
  repo_not_found: "There's no such folder in your projects folder. Check the repo: line.",
  repo_link: "That repository folder goes through a link or junction, so Syrion won't read it.",
  outside_projects: "That folder isn't inside your projects folder.",
  not_a_repo:
    "That folder isn't the top of a git repository. Name the folder that holds its .git folder.",
  repo_moved: "The repository's folder changed since the card was made. Try the refresh again.",
  no_commits: "That repository has no commits yet, so there's nothing to read.",
  nothing_read: "The repository has no README, roadmap or commits to draft from.",
  draft_failed:
    "The local model's draft wasn't usable. Nothing was changed. Try again, or edit the note yourself.",
  no_change: "The repository doesn't change anything in this note. Nothing was changed.",
  no_anchor: "Add Stack, Now and Next headings to the note, then refresh again.",
  no_model: "The local AI isn't running, so nothing could be drafted.",
  no_draft_model: "The drafting model (gemma3:4b) isn't set up in Syrion.",
  cloud_model: "Project notes are drafted only by a local model. Nothing was sent.",
  // Sorting the phone inbox (ADR-0038).
  not_the_inbox: "Only 00_Inbox/Mobile is read for sorting.",
  sort_failed: "The local model's suggestions weren't usable.",
  no_folders: "Your vault has no folders to suggest.",
  duplicate: "That note was listed twice.",
  // The weekly project review (ADR-0040).
  no_projects_folder: "Your vault has no 03_Projects folder, so there are no projects to review.",
  stale_review: "The week changed since the card was made. Review again.",
  no_review: "Review your projects first, then save the review.",
  no_review_folder:
    "Your vault has no 04_Reviews folder. Create it in Obsidian (right-click the vault, New folder, name it 04_Reviews), then save again.",
  review_failed: "The local model's review wasn't usable.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was read or changed.",
  expired: "The request expired. Nothing was read or changed.",
  cancelled: "The request was discarded. Nothing was read or changed.",
};

function refusal(code: string, detail: string): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

/** "1 note", "3 notes", "1 matching note". */
function countNotes(count: number, adjective = ""): string {
  return `${count} ${adjective}${count === 1 ? "note" : "notes"}`;
}

const CARD_HEADINGS: Record<string, string> = {
  "obsidian.search": "Search the vault?",
  "obsidian.read_note": "Read this note?",
  "obsidian.create_note": "Create this note?",
  "obsidian.edit_note": "Change this note?",
  "obsidian.move_note": "Move this note?",
  "obsidian.read_inbox": "Read the phone inbox?",
  "projects.read_repo": "Read this repository?",
  "projects.review": "Review your projects?",
};

/** The text as the runtime edits it: "\n" line breaks (it keeps the file's own endings itself). */
function editable(text: string): string {
  return text.replaceAll("\r\n", "\n");
}

/** Today in the PC's own time zone, as YYYY-MM-DD. */
function today(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${String(now.getDate()).padStart(2, "0")}`;
}

/** The folder picked for each suggestion, "" to leave it in the inbox. */
function picksOf(sort: InboxSort | null): Record<string, string> {
  return Object.fromEntries((sort?.suggestions ?? []).map((s) => [s.path, s.folder ?? ""]));
}

/** What was read from the repository, in one line for the page. */
function readSummary(result: RepoResult): string {
  const parts = [
    result.readme.found ? result.readme.name : "no README",
    result.roadmap.found ? result.roadmap.name : "no roadmap",
    `${result.commits.length} commit messages`,
  ];
  const left = [result.readme, result.roadmap].filter((doc) => doc.left_out).map((d) => d.name);
  const note = left.length ? ` Left out (too large or looked like a key): ${left.join(", ")}.` : "";
  const commits = result.commits_left_out
    ? ` ${result.commits_left_out} commit message(s) left out because they looked like a key.`
    : "";
  return `Read ${result.repo} at ${result.commit.slice(0, 7)}: ${parts.join(", ")}.${note}${commits}`;
}

/**
 * Search, read and change the Obsidian vault (ADR-0029, ADR-0030). Each search, open, create, edit
 * or move is a card the owner approves with a passkey, on this PC for changes; RESTRICTED notes are
 * never shown or written, and a note's text is only ever shown as text.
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
  const [newPath, setNewPath] = useState("");
  const [newText, setNewText] = useState("");
  const [draft, setDraft] = useState<string | null>(null);
  const [moveTo, setMoveTo] = useState<string | null>(null);
  const [repoDraft, setRepoDraft] = useState<string | null>(null);
  // Sorting the phone inbox (ADR-0038): today's suggestions, the folder picked for each, and
  // the move cards sent at once.
  const [sort, setSort] = useState<InboxSort | null>(null);
  const [picks, setPicks] = useState<Record<string, string>>({});
  const [batch, setBatch] = useState<Approval[]>([]);
  // This week's project review (ADR-0040), kept by the runtime for the rest of the week.
  const [review, setReview] = useState<WeeklyReview | null>(null);
  const socket = useRef<WebSocket | null>(null);
  // The edited text waiting on a card, so the open note can show it once the edit is written.
  const pendingText = useRef<string | null>(null);

  useEffect(() => {
    api
      .notesStatus()
      .then((loaded) => {
        setStatus(loaded);
        setSort(loaded.sort ?? null);
        setPicks(picksOf(loaded.sort ?? null));
        setReview(loaded.review ?? null);
      })
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  const onFrame = useCallback((frame: ServerFrame) => {
    /** The card or batch card with that id is decided: stop showing it. */
    const settled = (id: string) => {
      setCard((open) => (open && open.approval_id === id ? null : open));
      setBatch((cards) => cards.filter((c) => c.approval_id !== id));
    };
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        settled(frame.approval_id);
        switch (frame.tool) {
          case "obsidian.read_note":
            setNote(frame.result);
            setDraft(null);
            setMoveTo(null);
            setRepoDraft(null);
            return;
          case "obsidian.search":
            setSearch(frame.result);
            setNote(null);
            return;
          case "obsidian.create_note":
            setNewPath("");
            setNewText("");
            setNotice(`Created ${frame.result.path}.`);
            return;
          case "obsidian.edit_note": {
            const { result } = frame;
            const text = pendingText.current;
            pendingText.current = null;
            setNote((open) =>
              open && open.path === result.path && text !== null
                ? { ...open, text, bytes: result.bytes, sha256: result.sha256 }
                : open,
            );
            setDraft(null);
            setRepoDraft(null);
            setNotice(
              `Saved ${result.path}. The version before is backup ${result.backup}, kept 30 days; on this PC run \`uv run syrion notes restore ${result.backup}\` to put it back.`,
            );
            return;
          }
          case "obsidian.move_note": {
            const { result } = frame;
            setNote((open) =>
              open && open.path === result.from ? { ...open, path: result.to } : open,
            );
            setPath(result.to);
            setMoveTo(null);
            setSort((open) =>
              open
                ? { ...open, suggestions: open.suggestions.filter((s) => s.path !== result.from) }
                : open,
            );
            setNotice(`Moved to ${result.to}. Links to it in other notes weren't changed.`);
            return;
          }
          case "obsidian.read_inbox": {
            const { result } = frame;
            const parts = [`Read ${countNotes(result.notes.length)} from ${result.folder}.`];
            if (result.skipped) parts.push(`${countNotes(result.skipped)} skipped (RESTRICTED).`);
            if (result.more) parts.push("More are waiting: sort these first, then sort again.");
            setNotice(parts.join(" "));
            return;
          }
          case "projects.read_repo":
            setNotice(readSummary(frame.result));
            return;
          case "projects.review": {
            const { result } = frame;
            const notes = countNotes(result.projects, "project ");
            setNotice(`Read ${notes}, ${result.with_repo} with a repository.`);
            return;
          }
        }
        return;
      case "drafting":
        setNotice(
          "Your local model is drafting the new Stack, Now and Next. This can take a minute…",
        );
        return;
      case "draft":
        // The edit card follows; once it is written, the open note shows this text.
        pendingText.current = frame.text;
        setNotice("Draft ready. Read every change on the card below before you approve it.");
        return;
      case "sorting":
        setNotice("Suggesting a folder for each note. This can take a minute…");
        return;
      case "suggestions":
        setSort(frame.sort);
        setPicks(picksOf(frame.sort));
        setNotice(
          frame.sort.suggestions.length === 0
            ? "Nothing is waiting in the phone inbox."
            : "Suggestions ready. Change any folder, then send the move cards.",
        );
        return;
      case "reviewing":
        setNotice("Your local model is reviewing this week's commits. This can take a minute…");
        return;
      case "review":
        setReview(frame.review);
        setNotice(
          frame.review.projects.length === 0 ? "No open project notes to review." : "Review ready.",
        );
        return;
      case "batch": {
        setBatch(frame.approvals);
        const refused = frame.refused.map((r) => `${fileName(r.path)}: ${refusal(r.code, "")}`);
        setNotice(
          refused.length
            ? `Not sent: ${refused.join(" ")}`
            : "Approve the move cards below, together or one by one.",
        );
        return;
      }
      case "ended":
        settled(frame.approval_id);
        setNotice(ENDED[frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        if (frame.approval_id) settled(frame.approval_id);
        else setCard(null);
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
        // The runtime cancels every waiting card when the socket closes.
        setCard(null);
        setBatch([]);
        reject(new Error("closed"));
      };
    });
  }, [onFrame]);

  useEffect(() => () => socket.current?.close(), []);

  async function send(frame: Record<string, unknown>) {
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

  function onCreate(event: FormEvent) {
    event.preventDefault();
    void send({ type: "create", path: newPath.trim(), text: editable(newText) });
  }

  function onSave(event: FormEvent) {
    event.preventDefault();
    if (!note || draft === null) return;
    const after = editable(draft);
    const edits = noteEdits(editable(note.text), after);
    if (edits.length === 0) {
      setNotice("Nothing changed.");
      return;
    }
    pendingText.current = after;
    void send({ type: "edit", path: note.path, sha256: note.sha256, edits });
  }

  function onRefresh() {
    if (!note) return;
    void send({ type: "refresh", path: note.path, sha256: note.sha256, text: editable(note.text) });
  }

  function onAddRepo(event: FormEvent) {
    event.preventDefault();
    if (!note || repoDraft === null || !validRepo(repoDraft)) return;
    const before = editable(note.text);
    const after = withRepoLine(before, repoDraft);
    const edits = noteEdits(before, after);
    if (edits.length === 0) {
      setNotice("Nothing changed.");
      return;
    }
    pendingText.current = after;
    void send({ type: "edit", path: note.path, sha256: note.sha256, edits });
  }

  function onTemplate() {
    const file = newPath.trim().split("/").pop() ?? "";
    const name = file.replace(/\.md$/i, "");
    if (!newPath.trim()) setNewPath("03_Projects/");
    setNewText(projectTemplate(name, name, today()));
  }

  function onRenewals() {
    setNewPath(RENEWALS_PATH);
    setNewText(renewalsTemplate(today()));
  }

  function onSort() {
    void send({ type: "sort" });
  }

  function onReview() {
    void send({ type: "review" });
  }

  function onSaveReview() {
    void send({ type: "save_review" });
  }

  function onSendMoves() {
    if (!sort) return;
    const moves = sort.suggestions
      .filter((s) => picks[s.path])
      .map((s) => ({ path: s.path, to: `${picks[s.path]}/${fileName(s.path)}` }));
    if (moves.length > 0) void send({ type: "moves", moves });
  }

  function onMove(event: FormEvent) {
    event.preventDefault();
    if (!note || moveTo === null) return;
    void send({ type: "move", path: note.path, to: moveTo.trim() });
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

  const busy = card !== null || batch.length > 0;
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

      <Card>
        <details>
          <summary className="cursor-pointer font-semibold">New note</summary>
          <form onSubmit={onCreate} className="mt-3 space-y-3" aria-label="Create a note">
            <label className="block space-y-1 text-sm">
              <span className="font-medium">Path inside the vault</span>
              <input
                value={newPath}
                onChange={(event) => setNewPath(event.target.value)}
                placeholder="00_Inbox/idea.md"
                required
                className="min-h-10 w-full rounded-md border bg-background px-2 font-mono"
              />
            </label>
            <label className="block space-y-1 text-sm">
              <span className="font-medium">Text</span>
              <textarea
                value={newText}
                onChange={(event) => setNewText(event.target.value)}
                rows={8}
                maxLength={40000}
                className="w-full rounded-md border bg-background p-2 font-mono text-sm"
              />
            </label>
            <CardDescription>
              You approve the exact text with your passkey, on this PC. Syrion never overwrites an
              existing note.
            </CardDescription>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={busy || !status.enabled || !newPath.trim()}>
                <FilePlus aria-hidden="true" />
                Create
              </Button>
              <Button type="button" variant="outline" onClick={onTemplate} disabled={busy}>
                <LayoutTemplate aria-hidden="true" />
                Use project template
              </Button>
              <Button type="button" variant="outline" onClick={onRenewals} disabled={busy}>
                <CalendarClock aria-hidden="true" />
                Use renewals template
              </Button>
            </div>
          </form>
        </details>
      </Card>

      <Card id="inbox" className="space-y-3" aria-labelledby="inbox-heading">
        <CardTitle id="inbox-heading">Phone inbox</CardTitle>
        <CardDescription>
          Your local model suggests a folder for each note in 00_Inbox/Mobile (simple word rules do,
          if it isn&apos;t running). Nothing moves until you approve each move, on this PC.
        </CardDescription>
        <Button variant="outline" onClick={onSort} disabled={busy || !status.enabled}>
          <SortIcon aria-hidden="true" />
          Sort phone inbox
        </Button>
        {sort && (
          <InboxSuggestions
            sort={sort}
            picks={picks}
            onPick={(path, folder) => setPicks((current) => ({ ...current, [path]: folder }))}
            onSend={onSendMoves}
            disabled={busy || !status.enabled}
          />
        )}
      </Card>

      <Card id="projects" className="space-y-3" aria-labelledby="projects-heading">
        <CardTitle id="projects-heading">Projects</CardTitle>
        <CardDescription>
          What changed in each project this week, from the commit messages of the last 7 days, and
          its top Next item. Only git history is read, never your files; your local model writes the
          summary. You approve it with your passkey, on this PC.
        </CardDescription>
        {!status.projects && (
          <p className="text-sm text-muted-foreground">
            No projects folder is set. On this PC run{" "}
            <code>uv run syrion projects set C:\Users\you\Documents\git-project</code>, then
            restart.
          </p>
        )}
        <Button
          variant="outline"
          onClick={onReview}
          disabled={busy || !status.enabled || !status.code_enabled || !status.projects}
        >
          <CalendarRange aria-hidden="true" />
          Review this week
        </Button>
        {review && (
          <WeeklyReviewView
            review={review}
            onSave={onSaveReview}
            disabled={busy || !status.enabled}
          />
        )}
      </Card>

      {notice && (
        <p role="status" className="text-sm text-muted-foreground">
          {notice}
        </p>
      )}

      {batch.length > 0 && (
        <MoveBatch
          approvals={batch}
          vault={status.vault}
          onCancel={(id) =>
            void send(id === null ? { type: "cancel" } : { type: "cancel", approval_id: id })
          }
          onError={setNotice}
        />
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
              onClick={() => {
                setNote(null);
                setDraft(null);
                setMoveTo(null);
                setRepoDraft(null);
              }}
            >
              <X aria-hidden="true" />
            </Button>
          </div>
          {draft === null && moveTo === null && repoDraft === null && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                disabled={busy || !status.enabled}
                onClick={() => setDraft(editable(note.text))}
              >
                <Pencil aria-hidden="true" />
                Edit
              </Button>
              <Button
                variant="outline"
                disabled={busy || !status.enabled}
                onClick={() => setMoveTo(note.path)}
              >
                <FolderInput aria-hidden="true" />
                Move or rename
              </Button>
              {status.projects &&
                (repoLine(note.text) ? (
                  <Button
                    variant="outline"
                    disabled={busy || !status.enabled || !status.code_enabled}
                    onClick={onRefresh}
                  >
                    <RefreshCw aria-hidden="true" />
                    Refresh from repository
                  </Button>
                ) : (
                  <Button
                    variant="outline"
                    disabled={busy || !status.enabled}
                    onClick={() => setRepoDraft(suggestRepo(note.text, status.projects ?? null))}
                  >
                    <FolderGit2 aria-hidden="true" />
                    Link a repository
                  </Button>
                ))}
              <AskInChat attachment={() => noteAttachment(note.path, note.text)} />
            </div>
          )}
          {repoDraft !== null && (
            <form onSubmit={onAddRepo} className="space-y-3" aria-label="Link a repository">
              <label className="block space-y-1 text-sm">
                <span className="font-medium">Repository folder inside {status.projects}</span>
                <input
                  value={repoDraft}
                  onChange={(event) => setRepoDraft(event.target.value)}
                  placeholder="DevQuiz"
                  required
                  className="min-h-10 w-full rounded-md border bg-background px-2 font-mono"
                />
              </label>
              <CardDescription>
                This adds a <code>repo:</code> line to the note&apos;s frontmatter, shown on a card
                for you to approve. Then &quot;Refresh from repository&quot; can read its README,
                roadmap and recent commits, each read on its own card.
              </CardDescription>
              <div className="flex flex-wrap gap-2">
                <Button type="submit" disabled={busy || !validRepo(repoDraft)}>
                  <Save aria-hidden="true" />
                  Add repo line
                </Button>
                <Button variant="outline" onClick={() => setRepoDraft(null)} disabled={busy}>
                  Cancel
                </Button>
              </div>
            </form>
          )}
          {moveTo !== null && (
            <form onSubmit={onMove} className="space-y-3" aria-label="Move or rename the note">
              <label className="block space-y-1 text-sm">
                <span className="font-medium">New path inside the vault</span>
                <input
                  value={moveTo}
                  onChange={(event) => setMoveTo(event.target.value)}
                  required
                  className="min-h-10 w-full rounded-md border bg-background px-2 font-mono"
                />
              </label>
              <CardDescription>
                Links to this note in other notes aren&apos;t updated. Nothing is overwritten.
              </CardDescription>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="submit"
                  disabled={busy || !moveTo.trim() || moveTo.trim() === note.path}
                >
                  <FolderInput aria-hidden="true" />
                  Move
                </Button>
                <Button variant="outline" onClick={() => setMoveTo(null)} disabled={busy}>
                  Cancel
                </Button>
              </div>
            </form>
          )}
          {draft !== null ? (
            <form onSubmit={onSave} className="space-y-3" aria-label="Edit the note">
              <label className="block space-y-1 text-sm">
                <span className="font-medium">Text</span>
                <textarea
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  rows={18}
                  className="w-full rounded-md border bg-background p-2 font-mono text-sm"
                />
              </label>
              <CardDescription>
                Saving shows a card with each change. The note is backed up first, outside the
                vault, and the save is refused if the note changed meanwhile.
              </CardDescription>
              <div className="flex flex-wrap gap-2">
                <Button type="submit" disabled={busy}>
                  <Save aria-hidden="true" />
                  Save
                </Button>
                <Button variant="outline" onClick={() => setDraft(null)} disabled={busy}>
                  Cancel
                </Button>
              </div>
            </form>
          ) : (
            /* Plain text only: a note is data, never markup or instructions (S-10). */
            <pre className="max-h-[32rem] overflow-auto rounded-md bg-muted p-3 font-mono text-sm break-words whitespace-pre-wrap">
              {note.text}
            </pre>
          )}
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

/**
 * A card waiting for the owner on a page's own socket (Notes, Jobs): approve it here with a
 * passkey, or discard it. The result arrives on that socket; `onApproved` runs as soon as the
 * runtime has taken the approval, before the result.
 */
export function NoteCard({
  approval,
  onDiscard,
  onError,
  onApproved,
  heading,
}: {
  approval: Approval;
  onDiscard: () => void;
  onError: (message: string) => void;
  onApproved?: () => void;
  heading?: string;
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
      onApproved?.();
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
          {heading ?? CARD_HEADINGS[approval.tool] ?? "Approve this?"}
        </h3>
        <Badge>{approval.risk_tier}</Badge>
        <Countdown expiresAt={approval.expires_at} now={now} />
      </div>
      <p className="font-mono text-sm break-all">{approval.target}</p>
      <CardDescription>{approval.data_read}</CardDescription>
      <NoteWritePreview approval={approval} />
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
