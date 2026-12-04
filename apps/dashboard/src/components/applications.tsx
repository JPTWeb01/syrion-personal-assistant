"use client";

import { ClipboardCheck, ExternalLink, FilePlus, MessagesSquare, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { PrepCard, type Prep } from "@/components/interview-prep";
import { NoteCard } from "@/components/notes";
import { RequireSession } from "@/components/session";
import { StudyPlanCard, type StudyPlan } from "@/components/study-plan";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import type { Match } from "@/lib/jobs";
import { useMode } from "@/lib/mode";
import {
  api,
  careerSocketUrl,
  describeError,
  SOCKET_OPEN,
  type Application,
  type ApplicationStatus,
  type Approval,
  type CareerStatus,
} from "@/lib/runtime";

export const CAREER_FOLDER = "02_Areas/Career/Applications";
const STUDY_FOLDER = "02_Areas/Career/Study";
const PREP_FOLDER = "02_Areas/Career/Interviews";

/** What the runtime sends on the career socket (see api/career.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | {
      type: "result";
      approval_id: string;
      tool: "career.read_applications";
      result: { applications: Application[]; more: boolean };
    }
  | {
      type: "result";
      approval_id: string;
      tool: "career.read_gaps";
      result: { since: string; matches: number; recent: number };
    }
  | {
      type: "result";
      approval_id: string;
      tool: "career.read_prep";
      result: { job_id: string };
    }
  | {
      type: "result";
      approval_id: string;
      tool: "career.read_stack_prep";
      result: { stack: string[] };
    }
  | { type: "result"; approval_id: string; tool: "obsidian.create_note"; result: { path?: string } }
  | { type: "result"; approval_id: string; tool: "obsidian.edit_note"; result: { path?: string } }
  | { type: "planning" }
  | { type: "plan"; plan: StudyPlan }
  | { type: "prep"; prep: Prep }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault or Job Finder is switched off in Settings → Sources.",
  no_repo: "Job Finder isn't set up. On this PC run `uv run syrion jobs set PATH`, then restart.",
  not_fetched:
    "Job Finder's matches haven't been downloaded yet. Press Load matches on the Jobs page first.",
  stale_plan: "The week changed since the card was made. Plan again.",
  moved: "Job Finder's folder changed since the card was made. Plan again.",
  no_plan: "Plan this week first, then save it.",
  no_research:
    "Prepare works for applications logged with I applied on the Jobs page, where Job Finder has researched the job.",
  not_interview: "Set the application's status to interview first, then press Prepare.",
  invalid_stack:
    "Type 1 to 30 techs separated by commas, each 2 to 60 characters long. Don't type keys or passwords.",
  gone: "That job is no longer in Job Finder's matches. Press Load matches on the Jobs page, then try again.",
  no_prep: "Press Prepare on an interview first, then save it.",
  no_interview_folder: `Your vault has no ${PREP_FOLDER} folder. Create it in Obsidian (right-click the Career folder, New folder, name it Interviews), then press Save as note again. Syrion never makes folders.`,
  no_study_folder: `Your vault has no ${STUDY_FOLDER} folder. Create it in Obsidian (right-click the Career folder, New folder, name it Study), then press Save as note again. Syrion never makes folders.`,
  no_career_folder: `Your vault has no ${CAREER_FOLDER} folder. Create it in Obsidian (right-click the vault, New folder, name it 02_Areas/Career/Applications), then try again. Syrion never makes folders.`,
  exists:
    "A note with that name exists: this application is already logged, or this plan or prep is already saved.",
  already_logged: "This job is already logged.",
  invalid_params: "Fill in the company and the role (120 characters each at most).",
  invalid_date: "Pick the day you applied: today or up to a year ago, not in the future.",
  invalid_link: "The link must start with https://.",
  invalid_status: "Pick applied, interview, offer, rejected or withdrawn.",
  same_status: "That's already its status.",
  no_status_line: "That note has no status line, so change it in Obsidian.",
  not_loaded: "Load your applications first, then change the status.",
  no_backups: "The runtime has nowhere to keep backups, so it won't change a note.",
  changed:
    "The note changed since you loaded it (perhaps a sync from your phone). Nothing was written. Load your applications again.",
  edit_mismatch: "The note changed since you loaded it. Nothing was written. Load again.",
  restricted: "That note is RESTRICTED, so Syrion won't read or write it.",
  vault_moved: "The vault changed since the card was made. Try again.",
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

const HEADINGS: Record<string, string> = {
  "career.read_applications": "Read your applications?",
  "career.read_gaps": "Read this week's job gaps for your study plan?",
  "career.read_prep": "Read Job Finder's research and your project notes for this interview?",
  "career.read_stack_prep": "Read your project notes for the tech stack you typed?",
  "obsidian.create_note": "Log this application?",
  "obsidian.edit_note": "Change this status?",
};

export function careerRefusal(code: string, detail = ""): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

const STATUS_TONE: Record<Application["status"], BadgeTone> = {
  applied: "neutral",
  interview: "warning",
  offer: "success",
  rejected: "danger",
  withdrawn: "neutral",
  other: "neutral",
};

/** Today in the PC's own time zone, as YYYY-MM-DD. */
function today(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${String(now.getDate()).padStart(2, "0")}`;
}

/**
 * The career socket and its one waiting card. `onResult` gets each approved result; a refusal,
 * an ended card or a lost socket becomes `notice`.
 */
function useCareerSocket(
  onResult: (frame: Extract<ServerFrame, { type: "result" }>) => void,
  onPlan: (plan: StudyPlan) => void = () => {},
  onPrep: (prep: Prep) => void = () => {},
) {
  const [card, setCard] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [planning, setPlanning] = useState(false);
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(onResult);
  const planHandler = useRef(onPlan);
  const prepHandler = useRef(onPrep);
  useEffect(() => {
    handler.current = onResult;
    planHandler.current = onPlan;
    prepHandler.current = onPrep;
  }, [onResult, onPlan, onPrep]);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        handler.current(frame);
        return;
      case "planning":
        setPlanning(true);
        return;
      case "plan":
        setPlanning(false);
        planHandler.current(frame.plan);
        return;
      case "prep":
        prepHandler.current(frame.prep);
        return;
      case "ended":
        setCard(null);
        setNotice(ENDED[frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        setCard(null);
        setPlanning(false);
        setNotice(careerRefusal(frame.code, frame.detail));
        return;
      case "error":
        setNotice(careerRefusal(frame.code));
        return;
    }
  }, []);

  const connect = useCallback((): Promise<WebSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(careerSocketUrl());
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
        setPlanning(false);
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

  return { card, notice, setNotice, planning, send, discard };
}

function CareerCard({
  card,
  onDiscard,
  onError,
}: {
  card: Approval;
  onDiscard: () => void;
  onError: (message: string) => void;
}) {
  return (
    <NoteCard
      approval={card}
      heading={HEADINGS[card.tool] ?? "Approve this?"}
      onDiscard={onDiscard}
      onError={onError}
    />
  );
}

/**
 * "I applied" on a Job Finder match (ADR-0041), on this PC only. It proposes a new note in
 * 02_Areas/Career/Applications with the match's company, role, link, place and score; it never
 * applies or sends anything, and a job already logged is refused.
 */
export function LogFromMatch({ match }: { match: Match }) {
  const [logged, setLogged] = useState<string | null>(null);
  const { card, notice, setNotice, send, discard } = useCareerSocket((frame) => {
    if (frame.tool === "obsidian.create_note") setLogged(frame.result.path ?? CAREER_FOLDER);
  });
  return (
    <div className="space-y-2">
      {logged ? (
        <p role="status" className="text-sm">
          Logged in your vault.{" "}
          <Link href="/applications/" className="text-primary underline underline-offset-4">
            See your applications
          </Link>
        </p>
      ) : (
        <Button
          variant="outline"
          disabled={card !== null}
          onClick={() =>
            void send({
              type: "log",
              company: match.company,
              role: match.title,
              link: match.url && match.url.startsWith("https://") ? match.url : null,
              location: match.location,
              score: match.score,
              job_id: match.id,
            })
          }
        >
          <ClipboardCheck aria-hidden="true" />I applied
        </Button>
      )}
      {notice && (
        <p role="alert" className="text-sm">
          {notice}
        </p>
      )}
      {card && <CareerCard card={card} onDiscard={discard} onError={setNotice} />}
    </div>
  );
}

function FolderHelp({ status }: { status: CareerStatus }) {
  if (!status.vault)
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>No vault is set</CardTitle>
        <CardDescription>
          On this PC run <code>uv run syrion vault set C:\Vault</code>, then restart the runtime.
        </CardDescription>
      </Card>
    );
  if (!status.enabled)
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>The vault is switched off</CardTitle>
        <CardDescription>
          Turn it on in <Link href="/settings/">Settings → Sources</Link>.
        </CardDescription>
      </Card>
    );
  return (
    <Card role="status" className="space-y-2">
      <CardTitle>Create the folder first</CardTitle>
      <CardDescription>
        Syrion keeps one note per application in <code>{status.folder}</code>, but it never makes
        folders. In Obsidian, right-click your vault, choose New folder and make{" "}
        <code>02_Areas</code>, then <code>Career</code> inside it, then <code>Applications</code>{" "}
        inside that. Then reload this page.
      </CardDescription>
    </Card>
  );
}

/** The typed stack, split on commas, trimmed and without empty items. */
function splitStack(typed: string): string[] {
  return typed
    .split(",")
    .map((tech) => tech.trim().replace(/\s+/g, " "))
    .filter((tech) => tech !== "");
}

function stackProblem(stack: string[]): string | null {
  if (stack.length === 0) return "Type at least one tech, for example React.";
  if (stack.length > 30) return "Type 30 techs or fewer.";
  if (stack.some((tech) => tech.length < 2 || tech.length > 60))
    return "Each tech is 2 to 60 characters long.";
  return null;
}

function ApplicationItem({
  item,
  statuses,
  busy,
  onChange,
  onPrepare,
  onPrepareStack,
}: {
  item: Application;
  statuses: ApplicationStatus[];
  busy: boolean;
  onChange: (status: ApplicationStatus) => void;
  onPrepare: () => void;
  onPrepareStack: (stack: string[]) => void;
}) {
  const [pick, setPick] = useState<ApplicationStatus | "">("");
  const [asking, setAsking] = useState(false);
  const [typed, setTyped] = useState("");
  const [wrong, setWrong] = useState<string | null>(null);
  const name = `${item.role || "Untitled role"} at ${item.company || "an unnamed company"}`;
  return (
    <li className="space-y-2 rounded-md border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 flex-1 font-medium break-words">{name}</span>
        <Badge tone={STATUS_TONE[item.status]}>{item.status}</Badge>
        {item.follow_up && <Badge tone="warning">Follow up?</Badge>}
      </div>
      <p className="text-sm text-muted-foreground">
        {item.applied ? `Applied ${item.applied}` : "No applied date"}
        {item.updated && item.updated !== item.applied && ` · updated ${item.updated}`}
        {item.job_id && " · from Job Finder"}
      </p>
      <div className="flex flex-wrap items-end gap-2">
        {item.link && (
          <a
            href={item.link}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="inline-flex min-h-10 items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
          >
            <ExternalLink className="size-4" aria-hidden="true" />
            Open the posting
          </a>
        )}
        <label className="space-y-1 text-sm">
          <span className="block font-medium">New status</span>
          <select
            aria-label={`New status for ${name}`}
            value={pick}
            onChange={(event) => setPick(event.target.value as ApplicationStatus | "")}
            className="min-h-10 rounded-md border bg-background px-2"
          >
            <option value="">Pick one</option>
            {statuses
              .filter((status) => status !== item.status)
              .map((status) => (
                <option key={status} value={status}>
                  {status}
                </option>
              ))}
          </select>
        </label>
        <Button
          variant="outline"
          disabled={busy || pick === ""}
          onClick={() => pick && onChange(pick)}
          aria-label={`Change the status of ${name}`}
        >
          Change
        </Button>
        {item.status === "interview" && (
          <Button
            variant="outline"
            disabled={busy}
            onClick={item.job_id ? onPrepare : () => setAsking((open) => !open)}
            aria-label={`Prepare for the interview: ${name}`}
            aria-expanded={item.job_id ? undefined : asking}
          >
            <MessagesSquare aria-hidden="true" />
            Prepare
          </Button>
        )}
      </div>
      {asking && !item.job_id && item.status === "interview" && (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            const stack = splitStack(typed);
            const problem = stackProblem(stack);
            setWrong(problem);
            if (problem === null) onPrepareStack(stack);
          }}
        >
          <label className="block space-y-1 text-sm">
            <span className="block font-medium">Tech stack for this job</span>
            <input
              value={typed}
              maxLength={2000}
              placeholder="React, TypeScript, AWS"
              onChange={(event) => setTyped(event.target.value)}
              className="min-h-10 w-full rounded-md border bg-background px-2"
            />
            <span className="block text-muted-foreground">
              You logged this job by hand, so Job Finder has no research for it. Type its techs,
              separated by commas, and Syrion finds your project notes and study topics that match.
            </span>
          </label>
          {wrong && (
            <p role="alert" className="text-sm text-danger-foreground">
              {wrong}
            </p>
          )}
          <Button type="submit" variant="outline" disabled={busy}>
            Find my matches
          </Button>
        </form>
      )}
    </li>
  );
}

function Tracker() {
  const [status, setStatus] = useState<CareerStatus | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [company, setCompany] = useState("");
  const [role, setRole] = useState("");
  const [link, setLink] = useState("");
  const [applied, setApplied] = useState(today);

  const reload = useCallback(() => {
    api
      .careerStatus()
      .then(setStatus)
      .catch((error: unknown) => setProblem(describeError(error)));
  }, []);
  useEffect(reload, [reload]);

  const { card, notice, setNotice, planning, send, discard } = useCareerSocket(
    (frame) => {
      // The plan and the prep follow in their own frames.
      if (
        frame.tool === "career.read_gaps" ||
        frame.tool === "career.read_prep" ||
        frame.tool === "career.read_stack_prep"
      )
        return;
      if (frame.tool === "career.read_applications") {
        setDone(null);
        setStatus((old) =>
          old ? { ...old, applications: frame.result.applications, more: frame.result.more } : old,
        );
        return;
      }
      if (frame.tool === "obsidian.create_note") {
        setCompany("");
        setRole("");
        setLink("");
        setApplied(today());
        const path = frame.result.path ?? "";
        setDone(
          path.startsWith(STUDY_FOLDER)
            ? "Saved. The study plan is a new note in your vault."
            : path.startsWith(PREP_FOLDER)
              ? "Saved. The interview prep is a new note in your vault."
              : "Logged. The note is in your vault.",
        );
      } else setDone("Status changed. A backup of the note was kept first.");
      // The runtime updated its loaded list; show it.
      reload();
    },
    (plan) => {
      setDone(null);
      setStatus((old) => (old ? { ...old, plan } : old));
    },
    (prep) => {
      setDone(null);
      setStatus((old) => (old ? { ...old, prep } : old));
    },
  );

  function onLog(event: FormEvent) {
    event.preventDefault();
    setDone(null);
    void send({
      type: "log",
      company: company.trim(),
      role: role.trim(),
      applied,
      link: link.trim() || null,
    });
  }

  if (problem)
    return (
      <Card role="alert" className="space-y-2">
        <CardTitle>Couldn&apos;t reach the runtime</CardTitle>
        <CardDescription>{problem}</CardDescription>
      </Card>
    );
  if (!status) return <CardDescription>Checking…</CardDescription>;
  if (!status.vault || !status.enabled || !status.folder_ready)
    return <FolderHelp status={status} />;

  const items = status.applications;
  const followUps = items?.filter((item) => item.follow_up).length ?? 0;
  return (
    <div className="space-y-6">
      {notice && (
        <p role="alert" className="rounded-md border p-3 text-sm">
          {notice}
        </p>
      )}
      {done && (
        <p role="status" className="rounded-md border p-3 text-sm">
          {done}
        </p>
      )}
      {card && <CareerCard card={card} onDiscard={discard} onError={setNotice} />}

      <section aria-labelledby="applications-list" className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <h2 id="applications-list" className="text-lg font-semibold">
            Your applications
          </h2>
          <Button
            variant={items ? "outline" : "primary"}
            disabled={card !== null}
            onClick={() => void send({ type: "read" })}
          >
            <RefreshCw aria-hidden="true" />
            {items ? "Load again" : "Load your applications"}
          </Button>
        </div>
        {items === null ? (
          <p className="text-sm text-muted-foreground">
            Loading reads the notes in <code>{status.folder}</code> once you approve it with your
            passkey. Nothing leaves this PC.
          </p>
        ) : items.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No applications yet. Log one below, or press I applied on a match on the Jobs page.
          </p>
        ) : (
          <>
            <p className="text-sm text-muted-foreground" aria-live="polite">
              {items.length} {items.length === 1 ? "application" : "applications"}
              {status.more && " (the newest 200)"}
              {followUps > 0 &&
                ` · ${followUps} still at applied after ${status.follow_up_days} days: follow up?`}
            </p>
            <ul className="space-y-3">
              {items.map((item) => (
                <ApplicationItem
                  key={item.path}
                  item={item}
                  statuses={status.statuses}
                  busy={card !== null}
                  onChange={(next) => {
                    setDone(null);
                    void send({ type: "status", path: item.path, status: next });
                  }}
                  onPrepare={() => {
                    setDone(null);
                    void send({ type: "prep", path: item.path });
                  }}
                  onPrepareStack={(stack) => {
                    setDone(null);
                    void send({ type: "stack_prep", path: item.path, stack });
                  }}
                />
              ))}
            </ul>
          </>
        )}
      </section>

      {status.prep && (
        <PrepCard
          prep={status.prep}
          status={status}
          busy={card !== null}
          onSave={() => {
            setDone(null);
            void send({ type: "save_prep" });
          }}
        />
      )}

      <StudyPlanCard
        status={status}
        plan={status.plan ?? null}
        planning={planning}
        busy={card !== null}
        onPlan={() => {
          setDone(null);
          void send({ type: "plan" });
        }}
        onSave={() => {
          setDone(null);
          void send({ type: "save_plan" });
        }}
      />

      <Card className="space-y-3">
        <CardTitle className="text-lg">Log an application</CardTitle>
        <CardDescription>
          For a job you applied to outside Job Finder. Syrion writes a new note after you approve
          it; it never applies or sends anything for you.
        </CardDescription>
        <form
          aria-label="Log an application"
          className="grid gap-3 sm:grid-cols-2"
          onSubmit={onLog}
        >
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Company</span>
            <input
              required
              maxLength={120}
              value={company}
              onChange={(event) => setCompany(event.target.value)}
              className="min-h-10 w-full rounded-md border bg-background px-2"
            />
          </label>
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Role</span>
            <input
              required
              maxLength={120}
              value={role}
              onChange={(event) => setRole(event.target.value)}
              className="min-h-10 w-full rounded-md border bg-background px-2"
            />
          </label>
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Link (optional)</span>
            <input
              type="url"
              inputMode="url"
              placeholder="https://"
              maxLength={2000}
              value={link}
              onChange={(event) => setLink(event.target.value)}
              className="min-h-10 w-full rounded-md border bg-background px-2"
            />
          </label>
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Applied on</span>
            <input
              type="date"
              required
              max={today()}
              value={applied}
              onChange={(event) => setApplied(event.target.value)}
              className="min-h-10 w-full rounded-md border bg-background px-2"
            />
          </label>
          <div className="sm:col-span-2">
            <Button type="submit" disabled={card !== null}>
              <FilePlus aria-hidden="true" />
              Log it
            </Button>
          </div>
        </form>
      </Card>
    </div>
  );
}

/** The Applications page (ADR-0041): on this PC only, since every change is approved here. */
export function Applications() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Your applications are on your PC&apos;s own dashboard. While the brief&apos;s Applications
          switch is on, Home shows how many are at each status.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your applications">
      <Tracker />
    </RequireSession>
  );
}
