"use client";

import { Save } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CardDescription } from "@/components/ui/card";
import { type NotesStatus } from "@/lib/runtime";

export type WeeklyReview = NonNullable<NotesStatus["review"]>;
export type ReviewProject = WeeklyReview["projects"][number];

/** Why the local model didn't write the lines (the plain commit list shows instead). */
const FALLBACKS: Record<string, string> = {
  no_model: "The local AI isn't running",
  unavailable: "The local AI isn't running",
  model_missing: "The local model (gemma3:4b) isn't installed",
  no_draft_model: "The local model (gemma3:4b) isn't set up in Syrion",
  insufficient_resources: "The PC didn't have enough free memory for the local model",
  stopped: "The emergency stop is on",
  timeout: "The local model took too long",
  review_failed: "The local model's answer wasn't usable for every project",
  cloud_model: "Only a local model may read your commits",
};

export function reviewFallback(code: string): string {
  const why = FALLBACKS[code] ?? `The local model couldn't be used (${code})`;
  return `${why}, so the plain commit messages are shown instead.`;
}

/** Why a project's repository wasn't read. */
const NOT_READ: Record<string, string> = {
  no_repo_line: "no repo line",
  repo_not_found: "repo folder not found",
  invalid_repo: "repo line isn't a folder in your projects folder",
  repo_link: "repo folder is a link, not read",
  outside_projects: "repo folder is outside your projects folder",
  not_a_repo: "repo folder isn't a git repository",
};

function commitCount(project: ReviewProject): string {
  const count = project.commits.length;
  return `${count}${project.more ? "+" : ""} ${count === 1 && !project.more ? "commit" : "commits"}`;
}

/**
 * This week's project review (ADR-0040): for each open project note, what changed (the local
 * model's lines from the commit messages, or the plain list) and the note's top Next item. Saving
 * it is an ordinary create card for 04_Reviews/<week>.md, approved on this PC.
 */
export function WeeklyReviewView({
  review,
  onSave,
  disabled,
}: {
  review: WeeklyReview;
  onSave: () => void;
  disabled: boolean;
}) {
  return (
    <div className="space-y-3" aria-label={`Review ${review.week}`}>
      <p className="text-sm">
        <span className="font-medium">Week {review.week}</span>
        <span className="text-muted-foreground"> · commits since {review.since}</span>
      </p>
      {review.fallback && (
        <p role="note" className="text-sm text-muted-foreground">
          {reviewFallback(review.fallback)}
        </p>
      )}
      {review.projects.length === 0 && (
        <p className="text-sm text-muted-foreground">No open project notes in 03_Projects.</p>
      )}
      <ul className="space-y-3">
        {review.projects.map((project) => (
          <li key={project.note} className="space-y-1 rounded-md border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium break-words">{project.name}</span>
              {project.by === "none" ? (
                <Badge tone="neutral">{NOT_READ[project.code ?? ""] ?? "repo not read"}</Badge>
              ) : project.by === "quiet" ? (
                <Badge tone="neutral">Quiet this week</Badge>
              ) : (
                <Badge tone="success">{commitCount(project)}</Badge>
              )}
            </div>
            {project.summary.length > 0 && (
              <ul className="list-disc space-y-0.5 pl-5 text-sm">
                {project.summary.map((line, index) => (
                  <li key={index}>{line}</li>
                ))}
              </ul>
            )}
            {project.by === "list" && (
              <ul className="list-disc space-y-0.5 pl-5 text-sm">
                {project.commits.slice(0, 10).map((commit) => (
                  <li key={commit.commit}>{commit.subject}</li>
                ))}
              </ul>
            )}
            {project.commits.length > 0 && project.by === "model" && (
              <details className="text-sm">
                <summary className="cursor-pointer text-muted-foreground">Commit messages</summary>
                <ul className="mt-1 list-disc space-y-0.5 pl-5">
                  {project.commits.map((commit) => (
                    <li key={commit.commit}>
                      {commit.subject}{" "}
                      <span className="text-muted-foreground">({commit.date})</span>
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {project.left_out > 0 && (
              <p className="text-xs text-muted-foreground">
                {project.left_out} commit message(s) left out because they looked like a key.
              </p>
            )}
            <p className="text-sm">
              <span className="text-muted-foreground">Next: </span>
              {project.next ?? <span className="text-muted-foreground">nothing open</span>}
            </p>
          </li>
        ))}
      </ul>
      {review.more && (
        <p className="text-sm text-muted-foreground">
          Only the first 20 open project notes were reviewed.
        </p>
      )}
      <CardDescription>
        Save it as a new note, 04_Reviews/{review.week}.md. Create the 04_Reviews folder in Obsidian
        first. Syrion never overwrites a note.
      </CardDescription>
      <Button variant="outline" onClick={onSave} disabled={disabled}>
        <Save aria-hidden="true" />
        Save as note
      </Button>
    </div>
  );
}
