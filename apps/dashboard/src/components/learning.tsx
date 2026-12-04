"use client";

import { CircleCheck, GraduationCap, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { NoteCard } from "@/components/notes";
import { RequireSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  api,
  describeError,
  learningSocketUrl,
  SOCKET_OPEN,
  type Approval,
  type LearningStatus,
  type Quiz,
  type StudyList,
  type StudyNoteProgress,
  type StudyStep,
} from "@/lib/runtime";

const STUDY_TOOL = "learning.read_study";
const EDIT_TOOL = "obsidian.edit_note";
const READ_TOOL = "obsidian.read_note";
const PATH_CHARS = 400;

/** What the runtime sends on the learning socket (see api/learning.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: string; result: unknown }
  | { type: "study"; study: StudyList }
  | { type: "quizzing" }
  | { type: "quiz"; quiz: Quiz }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  no_vault: "No vault is set. On this PC run `uv run syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  no_study_folder:
    "Your vault has no 02_Areas/Career/Study folder yet. The Applications page saves weekly study plans there; or make the folder in Obsidian.",
  vault_moved: "The vault changed since the card was made. Load your study plans again.",
  not_loaded: "Load your study plans first, then tick a step.",
  already_done: "That step is already ticked.",
  no_backups: "The runtime has nowhere to keep backups, so it won't change a note.",
  changed:
    "The note changed since you loaded it (perhaps a sync from your phone). Nothing was written. Load your study plans again.",
  stale_note: "The note changed since you loaded it. Nothing was written. Load again.",
  edit_mismatch: "That step couldn't be ticked safely. Nothing was written. Tick it in Obsidian.",
  edit_ambiguous: "That step can't be told apart from another identical line. Tick it in Obsidian.",
  not_a_note: "Pick a note: its path ends in .md, like 04_Resources/Python.md.",
  invalid_path: "That isn't a note in your vault. Use its path from the vault's top folder.",
  not_found: "There's no note at that path.",
  restricted: "That note is RESTRICTED, so Syrion won't read or write it.",
  too_large: "That note is too large for Syrion to read or change.",
  invalid_params: "The runtime didn't understand that request.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
};

const FALLBACKS: Record<string, string> = {
  empty_note: "That note has nothing to ask about.",
  no_model: "The local AI isn't set up, so there's no quiz.",
  no_draft_model: "The local model gemma3:4b isn't set up. Pull it with Ollama, then try again.",
  cloud_model: "Only a local model may read your note, so there's no quiz.",
  model_missing:
    "The local model gemma3:4b isn't installed. On this PC run `ollama pull gemma3:4b`, then try again.",
  unavailable: "Ollama isn't running. Start it, then try again.",
  insufficient_resources: "The PC doesn't have enough free memory for the model right now.",
  timeout: "The model took too long. Try again, or pick a shorter note.",
  stopped: "Syrion is stopped, so the model didn't run.",
  quiz_failed: "The model's answer couldn't be used. Try again.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was read or changed.",
  expired: "The request expired. Nothing was read or changed.",
  cancelled: "The request was discarded. Nothing was read or changed.",
};

function refusal(code: string, detail = ""): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

function time(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(undefined, { timeStyle: "short" });
}

/** Whole percent done; 0 for a plan with no steps. */
export function percentDone(done: number, total: number): number {
  return total === 0 ? 0 : Math.round((done / total) * 100);
}

type Handlers = { onStudy: (list: StudyList) => void; onQuiz: (quiz: Quiz | null) => void };

/** The learning socket and its one waiting card. */
function useLearningSocket(handlers: Handlers) {
  const [card, setCard] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [quizzing, setQuizzing] = useState(false);
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(handlers);
  useEffect(() => {
    handler.current = handlers;
  }, [handlers]);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        if (frame.tool === STUDY_TOOL) handler.current.onStudy(frame.result as StudyList);
        else if (frame.tool === EDIT_TOOL) setNotice("Ticked. The step is marked [x] in the note.");
        return;
      case "study":
        handler.current.onStudy(frame.study);
        return;
      case "quizzing":
        setQuizzing(true);
        handler.current.onQuiz(null);
        return;
      case "quiz":
        setQuizzing(false);
        handler.current.onQuiz(frame.quiz);
        return;
      case "ended":
        setCard(null);
        setNotice(ENDED[frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        setCard(null);
        setQuizzing(false);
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
      const ws = new WebSocket(learningSocketUrl());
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
        setQuizzing(false);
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

  return { card, notice, quizzing, setNotice, send, discard };
}

function Plan({
  note,
  busy,
  onTick,
  onQuiz,
}: {
  note: StudyNoteProgress;
  busy: boolean;
  onTick: (note: StudyNoteProgress, step: StudyStep) => void;
  onQuiz: (path: string) => void;
}) {
  const id = `plan-${note.note}`;
  const percent = percentDone(note.done, note.total);
  const topics: { topic: string; steps: StudyStep[] }[] = [];
  for (const step of note.steps) {
    const last = topics.at(-1);
    if (last && last.topic === step.topic) last.steps.push(step);
    else topics.push({ topic: step.topic, steps: [step] });
  }
  return (
    <section aria-labelledby={id} className="space-y-3 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={id} className="min-w-0 flex-1 font-medium break-words">
          {note.name}
        </h3>
        <Badge tone={note.total > 0 && note.done === note.total ? "success" : undefined}>
          {percent}% done
        </Badge>
      </div>
      <div className="space-y-1">
        <progress
          className="h-2 w-full accent-primary"
          max={Math.max(note.total, 1)}
          value={note.done}
          aria-label={`${note.name}: ${note.done} of ${note.total} steps done`}
        />
        <p className="text-xs text-muted-foreground">
          {note.done} of {note.total} steps done
        </p>
      </div>
      {note.total === 0 ? (
        <p className="text-sm text-muted-foreground">
          This note has no checkbox steps (lines like <code>- [ ] Read the docs</code>).
        </p>
      ) : (
        topics.map(({ topic, steps }, n) => (
          <div key={`${topic}-${n}`} className="space-y-2">
            {topic && <h4 className="text-sm font-semibold break-words">{topic}</h4>}
            <ul className="space-y-2">
              {steps.map((step) => (
                <li key={step.index} className="flex flex-wrap items-start gap-2">
                  <span
                    className={`min-w-0 flex-1 text-sm break-words ${step.done ? "text-muted-foreground line-through" : ""}`}
                  >
                    <span className="sr-only">{step.done ? "Done: " : "Open: "}</span>
                    {step.text}
                  </span>
                  {step.done ? (
                    <Badge tone="success">Done</Badge>
                  ) : (
                    <Button
                      variant="outline"
                      disabled={busy}
                      onClick={() => onTick(note, step)}
                      aria-label={`Tick: ${step.text}`}
                    >
                      <CircleCheck className="size-4" aria-hidden="true" />
                      Tick
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          </div>
        ))
      )}
      {note.more && (
        <p className="text-xs text-muted-foreground">Only the first 60 steps were read.</p>
      )}
      <div>
        <Button
          variant="outline"
          disabled={busy}
          onClick={() => onQuiz(note.note)}
          aria-label={`Quiz me on this plan: ${note.name}`}
        >
          <GraduationCap className="size-4" aria-hidden="true" />
          Quiz me on this plan
        </Button>
      </div>
    </section>
  );
}

function Plans({
  list,
  busy,
  onTick,
  onQuiz,
}: {
  list: StudyList;
  busy: boolean;
  onTick: (note: StudyNoteProgress, step: StudyStep) => void;
  onQuiz: (path: string) => void;
}) {
  return (
    <section aria-labelledby="learning-plans" className="space-y-2">
      <h2 id="learning-plans" className="text-sm font-semibold">
        Study plans · loaded at {time(list.loaded_at)}
      </h2>
      {list.notes.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          02_Areas/Career/Study has no notes yet. Save a weekly study plan from the Applications
          page, or add a note with checkbox steps.
        </p>
      ) : (
        list.notes.map((note) => (
          <Plan key={note.note} note={note} busy={busy} onTick={onTick} onQuiz={onQuiz} />
        ))
      )}
      {list.more && (
        <p className="text-xs text-muted-foreground">Only the newest 20 study notes were read.</p>
      )}
    </section>
  );
}

function QuizResult({ quiz }: { quiz: Quiz }) {
  return (
    <section aria-labelledby="learning-quiz" className="space-y-2 rounded-lg border p-3">
      <h2 id="learning-quiz" className="text-sm font-semibold break-words">
        Quiz on {quiz.note}
      </h2>
      {quiz.fallback || quiz.questions.length === 0 ? (
        <p role="status" className="text-sm">
          {FALLBACKS[quiz.fallback ?? "quiz_failed"] ??
            `There's no quiz this time (${quiz.fallback}).`}
        </p>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">
            Written by your local model from that note alone. Answer in your head, then open each
            answer to check.
          </p>
          <ol className="list-decimal space-y-3 pl-5">
            {quiz.questions.map((q, n) => (
              <li key={n} className="space-y-1">
                <p className="text-sm break-words">{q.question}</p>
                <details className="text-sm">
                  <summary className="cursor-pointer text-muted-foreground">Show answer</summary>
                  <p className="mt-1 break-words">{q.answer}</p>
                </details>
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

function LearningPanel() {
  const [status, setStatus] = useState<LearningStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [list, setList] = useState<StudyList | null>(null);
  const [quiz, setQuiz] = useState<Quiz | null>(null);
  const [path, setPath] = useState("");
  const handlers = useMemo<Handlers>(() => ({ onStudy: setList, onQuiz: setQuiz }), []);
  const { card, notice, quizzing, send, setNotice, discard } = useLearningSocket(handlers);

  useEffect(() => {
    let live = true;
    api
      .learning()
      .then((loaded) => {
        if (!live) return;
        setStatus(loaded);
        setList(loaded.last ?? null);
        setQuiz(loaded.quiz ?? null);
      })
      .catch((error: unknown) => live && setLoadError(describeError(error)));
    return () => {
      live = false;
    };
  }, []);

  const onTick = useCallback(
    (note: StudyNoteProgress, step: StudyStep) =>
      void send({ type: "tick", path: note.note, index: step.index }),
    [send],
  );
  const onQuiz = useCallback((note: string) => void send({ type: "quiz", path: note }), [send]);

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
          Your study plans and notes come from your vault. Set one with{" "}
          <code>uv run syrion vault set C:\Vault</code> on this PC, or turn it on in{" "}
          <Link href="/settings/">Settings → Sources</Link>.
        </CardDescription>
      </Card>
    );

  const busy = card !== null || quizzing;
  const heading =
    card?.tool === EDIT_TOOL
      ? "Tick this step?"
      : card?.tool === READ_TOOL
        ? "Quiz you on this note?"
        : "Read your study plans?";
  const typed = path.trim();
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <CardTitle>Study progress</CardTitle>
        <CardDescription>
          Counts the ticked steps in each note in 02_Areas/Career/Study after you approve with your
          passkey on this PC. Tick marks one step [x] in its note, after another approval, with a
          backup first.
        </CardDescription>
        <div>
          <Button onClick={() => void send({ type: "read" })} disabled={busy}>
            <RefreshCw className="size-4" aria-hidden="true" />
            {list ? "Load again" : "Load study plans"}
          </Button>
        </div>
      </Card>
      <Card className="space-y-3">
        <CardTitle>Quiz me</CardTitle>
        <CardDescription>
          Your local model reads one note you pick and writes up to 5 questions, each with its
          answer hidden. Nothing is written and nothing leaves the PC.
        </CardDescription>
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (typed) onQuiz(typed);
          }}
        >
          <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm">
            Note path
            <input
              className="rounded-md border bg-background px-3 py-2 text-sm"
              value={path}
              maxLength={PATH_CHARS}
              placeholder="04_Resources/Python.md"
              onChange={(event) => setPath(event.target.value)}
            />
          </label>
          <Button type="submit" disabled={busy || typed === ""}>
            <GraduationCap className="size-4" aria-hidden="true" />
            Quiz me
          </Button>
        </form>
      </Card>
      {notice && (
        <p role="alert" className="text-sm">
          {notice}
        </p>
      )}
      {card && (
        <NoteCard approval={card} heading={heading} onDiscard={discard} onError={setNotice} />
      )}
      {quizzing && (
        <p role="status" className="text-sm text-muted-foreground">
          Your local model is writing the questions…
        </p>
      )}
      {quiz && !quizzing && <QuizResult quiz={quiz} />}
      {list && <Plans list={list} busy={busy} onTick={onTick} onQuiz={onQuiz} />}
    </div>
  );
}

/** The Learning page (ADR-0050): on this PC only, since reading and ticking are approved here. */
export function Learning() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Your study progress and quizzes are on your PC&apos;s own dashboard, because only its
          local model reads your notes.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your study progress">
      <LearningPanel />
    </RequireSession>
  );
}
