"use client";

import { GitBranch, RefreshCw } from "lucide-react";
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
  developerSocketUrl,
  SOCKET_OPEN,
  type Approval,
  type DeveloperStatus,
  type RepoCheck,
  type RepoStatus,
} from "@/lib/runtime";

/** What the runtime sends on the developer socket (see api/developer.py). */
type ServerFrame =
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: "developer.repo_status"; result: RepoCheck }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const PROJECTS_SET = "uv run syrion projects set C:\\Users\\you\\Documents\\git-project";

const REFUSALS: Record<string, string> = {
  no_projects: `No projects folder is set. On this PC run \`${PROJECTS_SET}\`, then restart.`,
  code_off: "Code projects are switched off in Settings → Sources.",
  source_off: "The vault is switched off in Settings → Sources, or no vault is set.",
  no_projects_folder:
    "Your vault has no 03_Projects folder, so there are no project notes to read.",
  repo_moved: "The projects folder changed since the card was made. Check again.",
  invalid_params: "The runtime didn't understand that request.",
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

/** Why one repository wasn't checked. */
const NOT_CHECKED: Record<string, string> = {
  repo_not_found: "No folder with that name in your projects folder.",
  not_a_repo: "That folder isn't the top of a git repository.",
  repo_link: "That folder goes through a link or junction, so it isn't read.",
  outside_projects: "That folder isn't inside your projects folder.",
  invalid_repo: "The note's repo: line isn't a folder name.",
  git_failed: "git couldn't read this repository.",
  git_timeout: "git took too long on this repository.",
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

/** The repository's counts in words, the ones that need a look first. */
export function repoFacts(repo: RepoStatus): string[] {
  const facts: string[] = [];
  if (repo.conflicts > 0) facts.push(count(repo.conflicts, "conflict", "conflicts"));
  if (repo.changed > 0) facts.push(count(repo.changed, "changed file", "changed files"));
  if (repo.untracked > 0) facts.push(count(repo.untracked, "untracked file", "untracked files"));
  if (repo.ahead) facts.push(count(repo.ahead, "commit to push", "commits to push"));
  if (!repo.upstream && repo.last_commit) facts.push("not pushed anywhere yet");
  if (repo.behind) facts.push(`${repo.behind} behind`);
  if (repo.stashes > 0) facts.push(count(repo.stashes, "stash", "stashes"));
  if (repo.worktrees > 0) facts.push(count(repo.worktrees, "extra worktree", "extra worktrees"));
  return facts;
}

function branchLabel(repo: RepoStatus): string {
  if (repo.detached) return "detached";
  return repo.branch ?? "no branch";
}

/** The developer socket and its one waiting card. */
function useDeveloperSocket(onResult: (check: RepoCheck) => void) {
  const [card, setCard] = useState<Approval | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(onResult);
  useEffect(() => {
    handler.current = onResult;
  }, [onResult]);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result":
        setCard(null);
        handler.current(frame.result);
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
      const ws = new WebSocket(developerSocketUrl());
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

function Setup({ status }: { status: DeveloperStatus }) {
  if (!status.projects)
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>No projects folder is set</CardTitle>
        <CardDescription>
          On this PC run <code>{PROJECTS_SET}</code> with the folder that holds your repositories,
          then restart the runtime.
        </CardDescription>
      </Card>
    );
  if (!status.enabled)
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>Code projects are switched off</CardTitle>
        <CardDescription>
          Turn them on in <Link href="/settings/">Settings → Sources</Link>.
        </CardDescription>
      </Card>
    );
  return (
    <Card role="status" className="space-y-2">
      <CardTitle>The vault is off</CardTitle>
      <CardDescription>
        The repositories come from the <code>repo:</code> lines of your notes in{" "}
        <code>03_Projects</code>. Set a vault with <code>uv run syrion vault set C:\Vault</code> on
        this PC, or turn it on in <Link href="/settings/">Settings → Sources</Link>.
      </CardDescription>
    </Card>
  );
}

function RepoItem({ repo }: { repo: RepoStatus }) {
  const facts = repoFacts(repo);
  return (
    <li className="space-y-1 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">{repo.name}</span>
        {repo.code ? (
          <Badge tone="danger">Not checked</Badge>
        ) : repo.attention ? (
          <Badge tone="warning">Needs a look</Badge>
        ) : (
          <Badge tone="success">All clear</Badge>
        )}
      </div>
      <p className="text-xs break-words text-muted-foreground">
        {repo.repo}
        {repo.last_commit && ` · last commit ${repo.last_commit}`}
      </p>
      {repo.code ? (
        <p className="text-sm">{NOT_CHECKED[repo.code] ?? `Not checked (${repo.code}).`}</p>
      ) : (
        <>
          <p className="flex flex-wrap items-center gap-1 text-sm">
            <GitBranch className="size-4" aria-hidden="true" />
            <span className="break-all">{branchLabel(repo)}</span>
            {repo.other_branch && repo.default_branch && (
              <span className="text-muted-foreground">(not {repo.default_branch})</span>
            )}
          </p>
          <p className="text-sm">
            {facts.length > 0 ? facts.join(", ") : repo.last_commit ? "Clean" : "No commits yet"}
          </p>
        </>
      )}
    </li>
  );
}

function Results({ check }: { check: RepoCheck }) {
  // Not checked first, then the ones that need a look, then the rest; each group keeps its order.
  const rank = (r: RepoStatus) => (r.code ? 0 : r.attention ? 1 : 2);
  const repos = [...check.repos].sort((a, b) => rank(a) - rank(b));
  const attention = check.repos.filter((r) => !r.code && r.attention).length;
  return (
    <section aria-labelledby="repo-results" className="space-y-3">
      <h2 id="repo-results" className="text-sm font-semibold">
        Checked at {time(check.checked_at)}:{" "}
        {count(attention, "repository needs", "repositories need")} a look
      </h2>
      {repos.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No open note in 03_Projects has a <code>repo:</code> line. Add one at the top of a project
          note, like <code>repo: Syrion-Personal-Assistant</code>, between <code>---</code> lines.
        </p>
      ) : (
        <ul className="space-y-2">
          {repos.map((repo) => (
            <RepoItem key={repo.note} repo={repo} />
          ))}
        </ul>
      )}
      {check.without_repo > 0 && (
        <p className="text-xs text-muted-foreground">
          {count(check.without_repo, "project note has", "project notes have")} no{" "}
          <code>repo:</code> line, so {check.without_repo === 1 ? "it was" : "they were"} skipped.
        </p>
      )}
      {check.more && (
        <p className="text-xs text-muted-foreground">
          Only the first 20 project notes with a repo: line were checked.
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Commits ahead and behind are as of your last fetch: Syrion never fetches.
      </p>
    </section>
  );
}

function RepoStatusPanel() {
  const [status, setStatus] = useState<DeveloperStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [check, setCheck] = useState<RepoCheck | null>(null);
  const { card, notice, setNotice, send, discard } = useDeveloperSocket(setCheck);

  useEffect(() => {
    let live = true;
    api
      .developerStatus()
      .then((loaded) => {
        if (!live) return;
        setStatus(loaded);
        setCheck(loaded.last ?? null);
      })
      .catch((error: unknown) => live && setLoadError(describeError(error)));
    return () => {
      live = false;
    };
  }, []);

  if (loadError)
    return (
      <p role="alert" className="text-sm">
        {loadError}
      </p>
    );
  if (!status) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (!status.projects || !status.enabled || !status.vault) return <Setup status={status} />;

  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <CardTitle>Repo status</CardTitle>
        <CardDescription>
          Reads each repository named by a <code>repo:</code> line in your 03_Projects notes,
          offline through git, after you approve with your passkey on this PC. It changes nothing.
        </CardDescription>
        <div>
          <Button onClick={() => void send({ type: "check" })} disabled={card !== null}>
            <RefreshCw className="size-4" aria-hidden="true" />
            {check ? "Check again" : "Check repositories"}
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
          heading="Check your repositories?"
          onDiscard={discard}
          onError={setNotice}
        />
      )}
      {check && <Results check={check} />}
    </div>
  );
}

/** The Developer page (ADR-0046): on this PC only, since repository checks are approved here. */
export function Developer() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Repository checks are on your PC&apos;s own dashboard. While the brief&apos;s Repos switch
          is on, Home shows which repositories need a look after today&apos;s check.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your repositories">
      <RepoStatusPanel />
    </RequireSession>
  );
}
