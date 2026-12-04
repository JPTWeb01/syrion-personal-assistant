"use client";

import { BriefcaseBusiness, Check, Copy, ExternalLink, Play, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { LogFromMatch } from "@/components/applications";
import { AskInChat } from "@/components/ask-in-chat";
import { NoteCard } from "@/components/notes";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import {
  BUCKETS,
  FETCH_PROBLEMS,
  rememberJobs,
  topMatches,
  useLastJobs,
  type Guide,
  type JobsResult,
  type Match,
  type Report,
} from "@/lib/jobs";
import { guideAttachment, matchAttachment, TOP_COUNT, topAttachment } from "@/lib/attachment";
import { ApiError } from "@/lib/errors";
import { useMode } from "@/lib/mode";
import {
  describeError,
  openJobsSocket,
  SOCKET_OPEN,
  api,
  type Approval,
  type ChatSocket,
  type JobsStatus,
} from "@/lib/runtime";

/** What the runtime sends on the jobs socket (see api/jobs.py), or the phone's stand-in for it. */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: "jobfinder.read"; result: JobsResult }
  | { type: "result"; approval_id: string; tool: "jobfinder.run"; result: RunStarted }
  /** Only from the phone's relay socket: approved, and `loaded` of `pages` have arrived. */
  | { type: "progress"; loaded: number; pages: number | null }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string }
  | { type: "error"; code: string };

/** A fresh Job Finder run started on GitHub (ADR-0045). */
type RunStarted = {
  started: true;
  repo: string;
  workflow: string;
  branch: string;
  runs_url: string;
};

const OLD_RUNTIME =
  "Syrion on your PC is older than this page and doesn't know about Jobs yet. Restart Syrion on the PC, then reload this page.";

const REFUSALS: Record<string, string> = {
  no_repo:
    "Job Finder isn't set. On your PC run `uv run syrion jobs set C:\\path\\to\\job-finder`, then restart.",
  source_off: "Job Finder is switched off in Settings → Sources.",
  moved: "Job Finder's folder changed after this was proposed. Load again.",
  not_fetched:
    "Job Finder's folder has never fetched from GitHub. On your PC, run `git fetch` in it once.",
  no_matches: "The newest commit has no data/matches.json. Has Job Finder run yet?",
  too_large: "data/matches.json is too large to read (over 4 MB).",
  bad_data: "data/matches.json isn't in the format Syrion expects.",
  no_git: "Git isn't installed on this PC, or isn't on PATH.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
  stopped: "Syrion is stopped. Resume it, then load again.",
  site_unverified:
    "Your PC hasn't verified this site lately, so approving from the phone is paused.",
  lost: "Your PC no longer has this request (was Syrion restarted?). Load again.",
  incomplete: "Some matches didn't arrive. Load again.",
  not_ready: "The matches were no longer on your PC. Load again.",
  failed: "Reading Job Finder failed on your PC. Its log says why.",
  unreachable: "Couldn't reach your PC. Is it online?",
  unknown_type: OLD_RUNTIME,
  unavailable: OLD_RUNTIME,
  no_github_key:
    "No GitHub token is set. On your PC run `uv run syrion keys set github`, then restart the runtime.",
  not_github:
    "Job Finder's clone doesn't point at GitHub (its origin must be https://github.com/OWNER/REPO).",
  run_limit: "Syrion already started 3 runs in the last 24 hours. Try again later.",
  run_going: "A Job Finder run is already queued or running on GitHub. Nothing new was started.",
  github_key_rejected:
    "GitHub refused the token. It may have expired: make a new one and run `uv run syrion keys set github`.",
  github_forbidden:
    "GitHub didn't allow it. Check the token has Actions: Read and write for the job-finder repository.",
  github_not_found:
    "GitHub couldn't find the repository or its daily.yml workflow, or the token can't see it.",
  github_refused:
    "GitHub wouldn't start the workflow. Is it switched on in the repository's Actions?",
  github_error: "GitHub answered with an error. Nothing was started. Try again later.",
  github_timeout: "GitHub didn't answer in time. Check on GitHub before trying again.",
  github_offline: "Couldn't reach GitHub. Is this PC online?",
};

type CardKind = "read" | "run";

const ENDED: Record<CardKind, Record<string, string>> = {
  read: {
    denied: "The request was denied. Nothing was read.",
    expired: "The request expired. Nothing was read.",
    cancelled: "The request was discarded. Nothing was read.",
  },
  run: {
    denied: "The request was denied. No run was started.",
    expired: "The request expired. No run was started.",
    cancelled: "The request was discarded. No run was started.",
  },
};

const HEADINGS: Record<CardKind, string> = {
  read: "Read Job Finder's matches?",
  run: "Start a fresh Job Finder run on GitHub?",
};

const PAGE = 25;
const SCORES = [0, 50, 60, 70, 80] as const;

function refusal(code: string, detail: string): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

/** Why Job Finder's status couldn't be read. A 404 means the runtime predates the Jobs page. */
function statusProblem(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 404) return OLD_RUNTIME;
    const known = Object.hasOwn(REFUSALS, error.code) ? REFUSALS[error.code] : undefined;
    if (known) return known;
  }
  return describeError(error);
}

function countMatches(count: number): string {
  return `${count} ${count === 1 ? "match" : "matches"}`;
}

function when(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

/**
 * Job Finder's matches (ADR-0031). Each load is a card approved with a passkey; Syrion then fetches
 * Job Finder's repository and reads data/matches.json without changing any file. Everything shown
 * comes from job postings, so it is shown as text only. Syrion never applies to a job.
 */
export function Jobs() {
  const [status, setStatus] = useState<JobsStatus | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [card, setCard] = useState<Approval | null>(null);
  /** Approved and on its way; `pages` is null until the read is done and the pages are known. */
  const [loading, setLoading] = useState<{ loaded: number; pages: number | null } | null>(null);
  /** Which card was asked for last: a read, or a fresh run on GitHub (ADR-0045). */
  const [kind, setKind] = useState<CardKind>("read");
  const kindRef = useRef<CardKind>("read");
  const [starting, setStarting] = useState(false);
  const [started, setStarted] = useState<RunStarted | null>(null);
  const local = useMode() === "local";
  const last = useLastJobs();
  const socket = useRef<ChatSocket | null>(null);

  useEffect(() => {
    api
      .jobsStatus()
      .then(setStatus)
      .catch((error: unknown) => setNotice(statusProblem(error)));
  }, []);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "progress":
        setCard(null);
        setLoading({ loaded: frame.loaded, pages: frame.pages });
        return;
      case "result":
        setCard(null);
        setLoading(null);
        setStarting(false);
        if (frame.tool === "jobfinder.run") setStarted(frame.result);
        else rememberJobs(frame.result);
        return;
      case "ended":
        setCard(null);
        setLoading(null);
        setStarting(false);
        setNotice(ENDED[kindRef.current][frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        setCard(null);
        setLoading(null);
        setStarting(false);
        setNotice(refusal(frame.code, frame.detail));
        return;
      case "error":
        setNotice(refusal(frame.code, ""));
        return;
    }
  }, []);

  const connect = useCallback((): Promise<ChatSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = openJobsSocket({
        open: () => resolve(ws),
        message: (data) => {
          try {
            onFrame(JSON.parse(data) as ServerFrame);
          } catch {
            setNotice("The runtime sent something this page can't read.");
          }
        },
        close: () => {
          if (socket.current === ws) socket.current = null;
          setCard(null); // the runtime cancels a waiting card when the socket closes
          setLoading(null);
          setStarting(false);
          reject(new Error("closed"));
        },
      });
      socket.current = ws;
    });
  }, [onFrame]);

  useEffect(() => () => socket.current?.close(), []);

  async function send(frame: Record<string, unknown>) {
    setNotice(null);
    if (frame.type === "read" || frame.type === "run") {
      kindRef.current = frame.type;
      setKind(frame.type);
      if (frame.type === "run") setStarted(null);
    }
    try {
      (await connect()).send(JSON.stringify(frame));
    } catch {
      setNotice("Couldn't reach the runtime. Is it running, and are you signed in?");
    }
  }

  if (status === null)
    return <p className="text-sm text-muted-foreground">{notice ?? "Loading…"}</p>;

  if (!status.repo)
    return (
      <Card className="space-y-2">
        <CardTitle>Job Finder isn&apos;t set</CardTitle>
        <CardDescription>
          On your PC, in the runtime folder, run{" "}
          <code>uv run syrion jobs set C:\path\to\job-finder</code> with the folder of your Job
          Finder clone, then restart the runtime.
        </CardDescription>
      </Card>
    );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          Job Finder: <code className="font-mono break-all">{status.repo}</code>{" "}
          {status.enabled ? (
            <Badge tone="success">on</Badge>
          ) : (
            <Badge tone="warning">switched off in Settings → Sources</Badge>
          )}
        </p>
        <div className="flex flex-wrap gap-2">
          {local && (
            <Button
              variant="outline"
              onClick={() => void send({ type: "run" })}
              disabled={
                card !== null ||
                loading !== null ||
                starting ||
                !status.enabled ||
                !status.github_key
              }
            >
              <Play aria-hidden="true" />
              Start a fresh run
            </Button>
          )}
          <Button
            onClick={() => void send({ type: "read" })}
            disabled={card !== null || loading !== null || starting || !status.enabled}
          >
            <RefreshCw aria-hidden="true" />
            {last ? "Load again" : "Load today's matches"}
          </Button>
        </div>
      </div>

      {local && !status.github_key && (
        <p className="text-sm text-muted-foreground">
          To start a fresh Job Finder run from here, make a GitHub token for the job-finder
          repository with only Actions: Read and write, then on your PC run{" "}
          <code>uv run syrion keys set github</code> and restart the runtime.
        </p>
      )}

      {notice && (
        <p role="status" className="text-sm">
          {notice}
        </p>
      )}

      {card && (
        <NoteCard
          approval={card}
          heading={HEADINGS[kind]}
          onDiscard={() => void send({ type: "cancel" })}
          onError={setNotice}
          onApproved={() => {
            setCard(null);
            if (kind === "run") setStarting(true);
            else setLoading({ loaded: 0, pages: null });
          }}
        />
      )}

      {starting && (
        <p role="status" className="text-sm text-muted-foreground">
          Asking GitHub to start the run…
        </p>
      )}

      {started && <RunStartedCard run={started} />}

      {loading && <Loading {...loading} />}

      {last ? (
        <Results result={last.result} readAt={last.readAt} />
      ) : (
        !card &&
        !loading && (
          <CardDescription>
            Nothing loaded yet. Loading asks for your passkey, then fetches Job Finder&apos;s newest
            results from GitHub. Your files in that folder aren&apos;t changed.
          </CardDescription>
        )
      )}
    </div>
  );
}

/** A run started on GitHub: where to watch it, and what to do when it ends (ADR-0045). */
function RunStartedCard({ run }: { run: RunStarted }) {
  return (
    <Card className="space-y-2" role="region" aria-label="Run started">
      <CardTitle>Job Finder run started</CardTitle>
      <CardDescription>
        GitHub is running {run.workflow} for {run.repo}. It usually takes 10 to 30 minutes. When it
        has finished, press Load again to see the new matches.
      </CardDescription>
      {run.runs_url.startsWith("https://github.com/") && (
        <a
          href={run.runs_url}
          target="_blank"
          rel="noopener noreferrer"
          className={buttonVariants({ variant: "outline" })}
        >
          <ExternalLink aria-hidden="true" />
          Watch it on GitHub
        </a>
      )}
    </Card>
  );
}

/** After the passkey: the read is running, then (on the phone) its pages are arriving. */
function Loading({ loaded, pages }: { loaded: number; pages: number | null }) {
  return (
    <Card className="space-y-2" aria-labelledby="jobs-loading-heading">
      <CardTitle id="jobs-loading-heading">Approved. Loading your matches…</CardTitle>
      {pages === null ? (
        <CardDescription>Reading Job Finder&apos;s newest results on your PC.</CardDescription>
      ) : (
        <>
          <progress
            className="h-2 w-full accent-primary"
            max={pages}
            value={loaded}
            aria-label="Pages of matches received"
          />
          <CardDescription role="status">
            {loaded} of {pages} pages received. This takes a little while on the phone.
          </CardDescription>
        </>
      )}
    </Card>
  );
}

function Results({ result, readAt }: { result: JobsResult; readAt: number }) {
  const [text, setText] = useState("");
  const [bucket, setBucket] = useState("");
  const [minScore, setMinScore] = useState(0);
  const [eligibleOnly, setEligibleOnly] = useState(true);
  const [newOnly, setNewOnly] = useState(false);
  const [shown, setShown] = useState(PAGE);

  const buckets = useMemo(
    () => [...new Set(result.matches.map((match) => match.bucket).filter(Boolean))].sort(),
    [result.matches],
  );
  const filtered = useMemo(() => {
    const words = text.trim().toLocaleLowerCase();
    return result.matches.filter(
      (match) =>
        (!eligibleOnly || match.eligible) &&
        (!newOnly || match.found === result.brief.date) &&
        (!bucket || match.bucket === bucket) &&
        match.score >= minScore &&
        (!words ||
          `${match.title} ${match.company} ${match.location} ${match.tech_stack.join(" ")}`
            .toLocaleLowerCase()
            .includes(words)),
    );
  }, [result, text, bucket, minScore, eligibleOnly, newOnly]);

  return (
    <div className="space-y-6">
      <BriefCard result={result} readAt={readAt} />
      {result.report && <ReportCard report={result.report} />}

      <section aria-labelledby="all-matches" className="space-y-3">
        <h2 id="all-matches" className="text-lg font-semibold">
          All matches
        </h2>
        <form
          aria-label="Filter matches"
          className="flex flex-wrap items-end gap-3 text-sm"
          onSubmit={(event) => event.preventDefault()}
        >
          <label className="space-y-1">
            <span className="block font-medium">Find</span>
            <input
              type="search"
              value={text}
              onChange={(event) => {
                setText(event.target.value);
                setShown(PAGE);
              }}
              placeholder="Title, company or skill"
              className="min-h-10 w-56 rounded-md border bg-background px-2"
            />
          </label>
          <label className="space-y-1">
            <span className="block font-medium">Where</span>
            <select
              value={bucket}
              onChange={(event) => setBucket(event.target.value)}
              className="min-h-10 rounded-md border bg-background px-2"
            >
              <option value="">Anywhere</option>
              {buckets.map((name) => (
                <option key={name} value={name}>
                  {BUCKETS[name] ?? name}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1">
            <span className="block font-medium">Score at least</span>
            <select
              value={minScore}
              onChange={(event) => setMinScore(Number(event.target.value))}
              className="min-h-10 rounded-md border bg-background px-2"
            >
              {SCORES.map((score) => (
                <option key={score} value={score}>
                  {score === 0 ? "Any" : score}
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-h-10 items-center gap-2">
            <input
              type="checkbox"
              className="size-6 shrink-0"
              checked={eligibleOnly}
              onChange={(event) => setEligibleOnly(event.target.checked)}
            />
            Eligible only
          </label>
          <label className="flex min-h-10 items-center gap-2">
            <input
              type="checkbox"
              className="size-6 shrink-0"
              checked={newOnly}
              onChange={(event) => setNewOnly(event.target.checked)}
            />
            Newest run only
          </label>
        </form>
        <p className="text-sm text-muted-foreground" aria-live="polite">
          {countMatches(filtered.length)} of {result.matches.length}
        </p>
        <ul className="space-y-3">
          {filtered.slice(0, shown).map((match) => (
            <li key={match.id}>
              <MatchCard match={match} />
            </li>
          ))}
        </ul>
        {filtered.length > shown && (
          <Button variant="outline" onClick={() => setShown((count) => count + PAGE)}>
            Show {Math.min(PAGE, filtered.length - shown)} more
          </Button>
        )}
      </section>

      {result.guides && result.guides.length > 0 && <Guides guides={result.guides} />}
    </div>
  );
}

function BriefCard({ result, readAt }: { result: JobsResult; readAt: number }) {
  const top = topMatches(result);
  const { brief } = result;
  return (
    <Card role="region" className="space-y-3" aria-labelledby="jobs-brief">
      <CardTitle id="jobs-brief">Today&apos;s brief</CardTitle>
      {brief.date ? (
        <p className="text-sm">
          Job Finder&apos;s newest run, on <strong>{brief.date}</strong>, found{" "}
          <strong>{countMatches(brief.new)}</strong> you&apos;re eligible for.
        </p>
      ) : (
        <p className="text-sm">Job Finder hasn&apos;t found any matches yet.</p>
      )}
      {top.length > 0 && (
        <ol className="space-y-1 text-sm">
          {top.map((match) => (
            <li key={match.id} className="flex flex-wrap items-baseline gap-2">
              <Badge tone={match.score >= 70 ? "success" : "neutral"}>{match.score}</Badge>
              <span className="font-medium">{match.title}</span>
              <span className="text-muted-foreground">{match.company}</span>
            </li>
          ))}
        </ol>
      )}
      {top.length > 0 && (
        <AskInChat
          label={`Ask in Chat about the top ${Math.min(top.length, TOP_COUNT)}`}
          attachment={() => topAttachment(result)}
        />
      )}
      {!result.fetched && (
        <p className="rounded-md bg-warning p-3 text-sm text-warning-foreground">
          {FETCH_PROBLEMS[result.fetch_problem ?? ""] ?? FETCH_PROBLEMS.fetch_failed}
        </p>
      )}
      <CardDescription>
        From commit <code className="font-mono">{result.commit.slice(0, 7)}</code>
        {result.committed && <>, committed {when(result.committed)}</>}. Loaded{" "}
        {new Date(readAt).toLocaleTimeString()}.
        {result.skipped > 0 && ` ${result.skipped} unreadable entries were skipped.`}
      </CardDescription>
    </Card>
  );
}

const AI_WROTE =
  "Written by Job Finder's AI from your code and job postings. It can be wrong: check it before you rely on it.";

/** The newest daily report's lesson and how the search went (8a-2a). Plain text only. */
function ReportCard({ report }: { report: Report }) {
  return (
    <Card role="region" className="space-y-3" aria-labelledby="jobs-lesson">
      <CardTitle id="jobs-lesson">
        {report.lesson ? "Today's lesson" : "How the search went"}
        {report.lesson?.topic && (
          <span className="font-normal text-muted-foreground">: {report.lesson.topic}</span>
        )}
      </CardTitle>
      {report.lesson && <p className="text-sm whitespace-pre-line">{report.lesson.text}</p>}
      {report.search &&
        (report.lesson ? (
          <details className="space-y-2">
            <summary className="cursor-pointer text-sm font-medium">How the search went</summary>
            <p className="text-sm whitespace-pre-line">{report.search}</p>
          </details>
        ) : (
          <p className="text-sm whitespace-pre-line">{report.search}</p>
        ))}
      {report.trimmed && (
        <p className="text-sm text-muted-foreground">
          Part of this report was too long to send to the phone. The whole report is on your PC.
        </p>
      )}
      <CardDescription>
        From Job Finder&apos;s report of {report.date}. {AI_WROTE}
      </CardDescription>
    </Card>
  );
}

/** Job Finder's study guides on the owner's projects (8a-2a). Plain text only. */
function Guides({ guides }: { guides: Guide[] }) {
  return (
    <section aria-labelledby="study-guides" className="space-y-3">
      <h2 id="study-guides" className="text-lg font-semibold">
        Study guides
      </h2>
      <p className="text-sm text-muted-foreground">{AI_WROTE}</p>
      {guides.map((guide) => (
        <Card key={guide.project} className="space-y-2">
          <details className="space-y-3">
            <summary className="cursor-pointer font-medium break-words">{guide.project}</summary>
            {guide.note && <p className="text-sm text-muted-foreground">{guide.note}</p>}
            {guide.sections.map((section, index) => (
              <div key={`${index}-${section.title}`} className="space-y-1">
                <h3 className="text-sm font-semibold">{section.title}</h3>
                <p className="text-sm whitespace-pre-line">{section.text}</p>
              </div>
            ))}
            {guide.trimmed && (
              <p className="text-sm text-muted-foreground">
                The rest of this guide was too long to send to the phone. The whole guide is on your
                PC.
              </p>
            )}
            <AskInChat attachment={() => guideAttachment(guide)} />
          </details>
        </Card>
      ))}
    </section>
  );
}

function MatchCard({ match }: { match: Match }) {
  // Logging an application is a vault write, approved on this PC only (ADR-0041).
  const local = useMode() === "local";
  const facts = [
    match.location,
    match.remote ? "remote" : "",
    match.contract ? "contract" : match.job_type.replaceAll("_", " "),
    match.salary,
    match.found ? `found ${match.found}` : "",
  ].filter(Boolean);
  return (
    <Card className="space-y-2">
      <details className="group space-y-3">
        <summary className="flex cursor-pointer list-none flex-wrap items-start gap-x-3 gap-y-1">
          <Badge tone={match.score >= 70 ? "success" : match.eligible ? "neutral" : "warning"}>
            {match.score}
          </Badge>
          <span className="min-w-0 flex-1">
            <span className="block font-medium break-words">{match.title}</span>
            <span className="block text-sm break-words text-muted-foreground">
              {match.company}
              {facts.length > 0 && ` · ${facts.join(" · ")}`}
            </span>
          </span>
          {!match.eligible && <Badge tone="warning">not eligible</Badge>}
          {match.letter && <Badge>letter</Badge>}
          {match.questions.length > 0 && <Badge>interview prep</Badge>}
        </summary>

        {match.url && (
          <a
            href={match.url}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
          >
            <ExternalLink className="size-4" aria-hidden="true" />
            Open the posting
          </a>
        )}
        <div className="flex flex-wrap items-start gap-2">
          <AskInChat attachment={() => matchAttachment(match)} />
          {local && <LogFromMatch match={match} />}
        </div>
        {match.trimmed && (
          <p className="text-sm text-muted-foreground">
            Part of this match was too long to send to the phone. The whole match is on your PC.
          </p>
        )}
        <List title="Why it fits" items={match.why} />
        <List title="Gaps" items={match.gaps} />
        {match.score_reason && <Section title="About the score" text={match.score_reason} />}
        {(match.company_summary || match.tech_stack.length > 0 || match.facts.length > 0) && (
          <div className="space-y-2">
            <h3 className="text-sm font-semibold">About {match.company || "the company"}</h3>
            {match.company_summary && (
              <p className="text-sm whitespace-pre-wrap">{match.company_summary}</p>
            )}
            {match.tech_stack.length > 0 && (
              <p className="flex flex-wrap gap-1">
                {match.tech_stack.map((tech) => (
                  <Badge key={tech}>{tech}</Badge>
                ))}
              </p>
            )}
            {match.facts.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {match.facts.map((fact) => (
                  <li key={fact.fact}>
                    {fact.fact}{" "}
                    {fact.source && (
                      <a
                        href={fact.source}
                        target="_blank"
                        rel="noopener noreferrer nofollow"
                        className="text-primary underline-offset-4 hover:underline"
                      >
                        source
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {match.letter && <Letter subject={match.letter_subject} letter={match.letter} />}
        {match.questions.length > 0 && (
          <div className="space-y-2">
            <h3 className="text-sm font-semibold">Interview prep</h3>
            <ol className="list-decimal space-y-2 pl-5 text-sm">
              {match.questions.map((question) => (
                <li key={question.question} className="space-y-1">
                  <p className="whitespace-pre-wrap">
                    {question.type && (
                      <span className="text-muted-foreground">{question.type}: </span>
                    )}
                    {question.question}
                  </p>
                  {question.talking_points.length > 0 && (
                    <ul className="list-disc pl-5 text-muted-foreground">
                      {question.talking_points.map((point) => (
                        <li key={point} className="whitespace-pre-wrap">
                          {point}
                        </li>
                      ))}
                    </ul>
                  )}
                </li>
              ))}
            </ol>
          </div>
        )}
        <List title="Questions to ask them" items={match.ask_them} />
      </details>
    </Card>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div className="space-y-1">
      <h3 className="text-sm font-semibold">{title}</h3>
      <ul className="list-disc space-y-1 pl-5 text-sm">
        {items.map((item) => (
          <li key={item} className="whitespace-pre-wrap">
            {item}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Section({ title, text }: { title: string; text: string }) {
  return (
    <div className="space-y-1">
      <h3 className="text-sm font-semibold">{title}</h3>
      <p className="text-sm whitespace-pre-wrap">{text}</p>
    </div>
  );
}

function Letter({ subject, letter }: { subject: string; letter: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(subject ? `${subject}\n\n${letter}` : letter);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold">Cover letter draft</h3>
        <Button variant="outline" onClick={() => void copy()}>
          {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      {subject && <p className="text-sm font-medium">{subject}</p>}
      <p className="rounded-md border bg-muted/40 p-3 text-sm whitespace-pre-wrap">{letter}</p>
      <CardDescription>
        A draft from Job Finder. Read and change it before you send it yourself; Syrion never
        applies for you.
      </CardDescription>
    </div>
  );
}

/** Home's short view: the brief from the last load in this tab, or a link to load it. */
export function JobsBrief() {
  const last = useLastJobs();
  if (!last)
    return (
      <>
        <CardDescription>Not loaded in this tab yet. Loading needs your passkey.</CardDescription>
        <Link href="/jobs/" className={buttonVariants({ variant: "outline" })}>
          <BriefcaseBusiness aria-hidden="true" />
          Open Jobs
        </Link>
      </>
    );
  const { brief } = last.result;
  const top = topMatches(last.result).slice(0, 3);
  return (
    <>
      <p className="text-sm">
        {brief.date
          ? `${countMatches(brief.new)} on ${brief.date}`
          : "Job Finder hasn't found any matches yet."}
      </p>
      {top.length > 0 && (
        <ol className="space-y-1 text-sm">
          {top.map((match) => (
            <li key={match.id} className="flex items-baseline gap-2">
              <Badge tone={match.score >= 70 ? "success" : "neutral"}>{match.score}</Badge>
              <span className="truncate">
                {match.title} · {match.company}
              </span>
            </li>
          ))}
        </ol>
      )}
      <Link href="/jobs/" className="text-sm text-primary underline-offset-4 hover:underline">
        See all matches
      </Link>
    </>
  );
}
