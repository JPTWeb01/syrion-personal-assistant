"use client";

import { CircleCheck, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { NoteCard } from "@/components/notes";
import { RequireSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  api,
  describeError,
  SOCKET_OPEN,
  tasksSocketUrl,
  type Approval,
  type TaskItem,
  type TaskNote,
  type TasksList,
  type TasksStatus,
} from "@/lib/runtime";

const READ_TOOL = "productivity.read_tasks";

/** What the runtime sends on the tasks socket (see api/tasks.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: string; result: unknown }
  | { type: "tasks"; tasks: TasksList }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `uv run syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  no_projects_folder:
    "Your vault has no 03_Projects folder, so there are no project notes to read.",
  vault_moved: "The vault changed since the card was made. Load your tasks again.",
  not_loaded: "Load your tasks first, then mark an item done.",
  no_backups: "The runtime has nowhere to keep backups, so it won't change a note.",
  changed:
    "The note changed since you loaded it (perhaps a sync from your phone). Nothing was written. Load your tasks again.",
  edit_mismatch: "The note changed since you loaded it. Nothing was written. Load again.",
  two_done_lists:
    "That note has two Done headings. Merge them into one in Obsidian, then load your tasks again.",
  restricted: "That note is RESTRICTED, so Syrion won't read or write it.",
  too_large: "That note is too large for Syrion to change. Edit it in Obsidian.",
  invalid_params: "The runtime didn't understand that request.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was read or changed.",
  expired: "The request expired. Nothing was read or changed.",
  cancelled: "The request was discarded. Nothing was read or changed.",
};

function refusal(code: string, detail = ""): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function time(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(undefined, { timeStyle: "short" });
}

/** Whole days from `today` to `due`, both YYYY-MM-DD. */
export function daysUntil(today: string, due: string): number {
  return Math.round(
    (Date.parse(`${due}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`)) / 86_400_000,
  );
}

function DueBadge({ today, due }: { today: string; due: string }) {
  const days = daysUntil(today, due);
  if (days < 0) return <Badge tone="danger">Overdue · {due}</Badge>;
  if (days === 0) return <Badge tone="danger">Due today</Badge>;
  if (days <= 7) return <Badge tone="warning">Due {due}</Badge>;
  return <Badge>Due {due}</Badge>;
}

/** The tasks socket and its one waiting card. */
function useTasksSocket(onList: (list: TasksList) => void) {
  const [card, setCard] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(onList);
  useEffect(() => {
    handler.current = onList;
  }, [onList]);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        if (frame.tool === READ_TOOL) handler.current(frame.result as TasksList);
        else setNotice("Marked done. The item is now at the top of the note's Done list.");
        return;
      case "tasks":
        handler.current(frame.tasks);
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
      const ws = new WebSocket(tasksSocketUrl());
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

type Dated = { note: TaskNote; task: TaskItem; due: string };

/** Every dated item, soonest first. */
export function datedTasks(list: TasksList): Dated[] {
  const dated: Dated[] = [];
  for (const note of list.notes)
    for (const task of note.tasks) if (task.due) dated.push({ note, task, due: task.due });
  return dated.sort((a, b) => a.due.localeCompare(b.due));
}

function DueSoon({ list }: { list: TasksList }) {
  const dated = datedTasks(list);
  if (dated.length === 0) return null;
  return (
    <section aria-labelledby="tasks-dated" className="space-y-2">
      <h2 id="tasks-dated" className="text-sm font-semibold">
        With a date
      </h2>
      <ul className="space-y-2">
        {dated.map(({ note, task, due }) => (
          <li key={`${note.note}#${task.index}`} className="space-y-1 rounded-lg border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <DueBadge today={list.today} due={due} />
              <span className="text-xs text-muted-foreground">{note.name}</span>
            </div>
            <p className="text-sm break-words">{task.text}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ProjectTasks({
  note,
  today,
  busy,
  onDone,
}: {
  note: TaskNote;
  today: string;
  busy: boolean;
  onDone: (note: TaskNote, task: TaskItem) => void;
}) {
  const id = `tasks-${note.note}`;
  return (
    <section aria-labelledby={id} className="space-y-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={id} className="font-medium break-words">
          {note.name}
        </h3>
        {note.status && <Badge>{note.status}</Badge>}
      </div>
      <ol className="space-y-2">
        {note.tasks.map((task) => (
          <li key={task.index} className="flex flex-wrap items-start gap-2">
            <span className="min-w-0 flex-1 text-sm break-words">
              {task.text}
              {task.due && (
                <span className="ml-2 inline-block align-middle">
                  <DueBadge today={today} due={task.due} />
                </span>
              )}
            </span>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => onDone(note, task)}
              aria-label={`Mark done: ${task.text}`}
            >
              <CircleCheck className="size-4" aria-hidden="true" />
              Mark done
            </Button>
          </li>
        ))}
      </ol>
      {note.more && (
        <p className="text-xs text-muted-foreground">Only the first 30 items were read.</p>
      )}
    </section>
  );
}

function Results({
  list,
  busy,
  onDone,
}: {
  list: TasksList;
  busy: boolean;
  onDone: (note: TaskNote, task: TaskItem) => void;
}) {
  const withTasks = list.notes.filter((n) => n.tasks.length > 0);
  const empty = list.notes.filter((n) => n.next_heading && n.tasks.length === 0);
  const noHeading = list.notes.filter((n) => !n.next_heading);
  const total = withTasks.reduce((sum, n) => sum + n.tasks.length, 0);
  return (
    <div className="space-y-4">
      <p className="text-sm font-semibold">
        Loaded at {time(list.loaded_at)}: {count(total, "open item", "open items")} in{" "}
        {count(withTasks.length, "project", "projects")}
      </p>
      <DueSoon list={list} />
      <section aria-labelledby="tasks-projects" className="space-y-2">
        <h2 id="tasks-projects" className="text-sm font-semibold">
          By project
        </h2>
        {withTasks.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No project note has an open item under its Next heading.
          </p>
        ) : (
          withTasks.map((note) => (
            <ProjectTasks
              key={note.note}
              note={note}
              today={list.today}
              busy={busy}
              onDone={onDone}
            />
          ))
        )}
      </section>
      {empty.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Nothing next in: {empty.map((n) => n.name).join(", ")}.
        </p>
      )}
      {noHeading.length > 0 && (
        <p className="text-xs text-muted-foreground">
          No Next heading in: {noHeading.map((n) => n.name).join(", ")}.
        </p>
      )}
      {list.more && (
        <p className="text-xs text-muted-foreground">Only the first 40 project notes were read.</p>
      )}
    </div>
  );
}

function TasksPanel() {
  const [status, setStatus] = useState<TasksStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [list, setList] = useState<TasksList | null>(null);
  const { card, notice, send, setNotice, discard } = useTasksSocket(setList);

  useEffect(() => {
    let live = true;
    api
      .tasksStatus()
      .then((loaded) => {
        if (!live) return;
        setStatus(loaded);
        setList(loaded.last ?? null);
      })
      .catch((error: unknown) => live && setLoadError(describeError(error)));
    return () => {
      live = false;
    };
  }, []);

  const onDone = useCallback(
    (note: TaskNote, task: TaskItem) =>
      void send({ type: "done", path: note.note, index: task.index }),
    [send],
  );

  if (loadError)
    return (
      <p role="alert" className="text-sm">
        {loadError}
      </p>
    );
  if (!status) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!status.vault)
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>The vault is off</CardTitle>
        <CardDescription>
          Your tasks come from the Next lists of your notes in <code>03_Projects</code>. Set a vault
          with <code>uv run syrion vault set C:\Vault</code> on this PC, or turn it on in{" "}
          <Link href="/settings/">Settings → Sources</Link>.
        </CardDescription>
      </Card>
    );

  const editing = card?.tool === "obsidian.edit_note";
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <CardTitle>Next in your projects</CardTitle>
        <CardDescription>
          Reads the items under the Next heading of each open note in 03_Projects after you approve
          with your passkey on this PC. Mark done moves an item to the note&apos;s Done list, after
          another approval.
        </CardDescription>
        <div>
          <Button onClick={() => void send({ type: "read" })} disabled={card !== null}>
            <RefreshCw className="size-4" aria-hidden="true" />
            {list ? "Load again" : "Load tasks"}
          </Button>
        </div>
      </Card>
      {notice && (
        <p role="alert" className="text-sm">
          {notice}
        </p>
      )}
      {card && (
        <NoteCard
          approval={card}
          heading={editing ? "Mark this item done?" : "Read your project tasks?"}
          onDiscard={discard}
          onError={setNotice}
        />
      )}
      {list && <Results list={list} busy={card !== null} onDone={onDone} />}
    </div>
  );
}

/** The Tasks page (ADR-0047): on this PC only, since reading and marking done are approved here. */
export function Tasks() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Your tasks are on your PC&apos;s own dashboard. Home&apos;s brief shows the first Next
          item of each project.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your tasks">
      <TasksPanel />
    </RequireSession>
  );
}
