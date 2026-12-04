"use client";

import { GraduationCap, Save } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { type CareerStatus } from "@/lib/runtime";

export type StudyPlan = NonNullable<CareerStatus["plan"]>;

/** Why the local model didn't write the plan (the counted tech names show instead). */
const FALLBACKS: Record<string, string> = {
  no_model: "The local AI isn't running",
  unavailable: "The local AI isn't running",
  model_missing: "The local model (gemma3:4b) isn't installed",
  no_draft_model: "The local model (gemma3:4b) isn't set up in Syrion",
  insufficient_resources: "The PC didn't have enough free memory for the local model",
  stopped: "The emergency stop is on",
  timeout: "The local model took too long",
  plan_failed: "The local model's answer wasn't usable",
  cloud_model: "Only a local model may read your job matches",
};

export function studyFallback(code: string): string {
  const why = FALLBACKS[code] ?? `The local model couldn't be used (${code})`;
  return `${why}, so the tech names your matches' gaps mention most are shown instead.`;
}

/**
 * This week's study plan (ADR-0042), on this PC only: the local model groups the gaps of the
 * week's best Job Finder matches into a few topics with small steps. Planning needs one approval
 * (the read); saving is an ordinary create card for 02_Areas/Career/Study/<week>.md.
 */
export function StudyPlanCard({
  status,
  plan,
  planning,
  busy,
  onPlan,
  onSave,
}: {
  status: CareerStatus;
  plan: StudyPlan | null;
  planning: boolean;
  busy: boolean;
  onPlan: () => void;
  onSave: () => void;
}) {
  return (
    <Card className="space-y-3" aria-labelledby="study-plan">
      <div className="flex flex-wrap items-center gap-3">
        <CardTitle id="study-plan" className="text-lg">
          Study plan
        </CardTitle>
        {status.jobs && (
          <Button
            variant={plan ? "outline" : "primary"}
            disabled={busy || planning}
            onClick={onPlan}
          >
            <GraduationCap aria-hidden="true" />
            {plan ? "Plan again" : "Plan this week"}
          </Button>
        )}
      </div>
      {!status.jobs ? (
        <CardDescription>
          The plan comes from the gaps in your Job Finder matches. Set Job Finder up and switch it
          on first: see the <Link href="/jobs/">Jobs page</Link>.
        </CardDescription>
      ) : planning ? (
        <p role="status" className="text-sm">
          Planning with the local model on this PC…
        </p>
      ) : plan === null ? (
        <CardDescription>
          After you approve with your passkey, Syrion reads only the gaps and tech stack of this
          week&apos;s best matches (no company, title or link), and your local model groups them
          into up to 5 topics with small steps. Nothing leaves this PC.
        </CardDescription>
      ) : (
        <StudyPlanView plan={plan} status={status} busy={busy} onSave={onSave} />
      )}
    </Card>
  );
}

function StudyPlanView({
  plan,
  status,
  busy,
  onSave,
}: {
  plan: StudyPlan;
  status: CareerStatus;
  busy: boolean;
  onSave: () => void;
}) {
  return (
    <div className="space-y-3" aria-label={`Study plan ${plan.week}`}>
      <p className="text-sm">
        <span className="font-medium">Week {plan.week}</span>
        <span className="text-muted-foreground">
          {" "}
          · from {plan.considered} {plan.considered === 1 ? "match" : "matches"} found since{" "}
          {plan.since}
          {plan.recent > plan.considered && ` (the best ${plan.considered} of ${plan.recent})`}
        </span>
      </p>
      {plan.fallback && (
        <p role="note" className="text-sm text-muted-foreground">
          {studyFallback(plan.fallback)}
        </p>
      )}
      {plan.topics.length === 0 && (
        <p className="text-sm text-muted-foreground">
          No gaps to plan from this week. Job Finder found no eligible matches with gaps in the last
          7 days.
        </p>
      )}
      <ol className="space-y-3">
        {plan.topics.map((topic) => (
          <li key={topic.name} className="space-y-1 rounded-md border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium break-words">{topic.name}</span>
              <Badge tone="neutral">
                {topic.matches} of {plan.considered} {plan.considered === 1 ? "match" : "matches"}
              </Badge>
            </div>
            {topic.why && <p className="text-sm text-muted-foreground">{topic.why}</p>}
            {topic.steps.length > 0 && (
              <ul className="list-disc space-y-0.5 pl-5 text-sm">
                {topic.steps.map((step, index) => (
                  <li key={index}>{step}</li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ol>
      {plan.guides.length > 0 && (
        <p className="text-sm">
          <span className="text-muted-foreground">Job Finder&apos;s study guides: </span>
          {plan.guides.join(", ")}
        </p>
      )}
      {plan.left_out > 0 && (
        <p className="text-xs text-muted-foreground">
          {plan.left_out} gap line(s) left out because they looked like a key.
        </p>
      )}
      {plan.by === "model" && (
        <p className="text-xs text-muted-foreground">
          Written by {plan.model} on this PC. Its steps can be off; the counts are Syrion&apos;s
          own.
        </p>
      )}
      {plan.topics.length > 0 && (
        <>
          <CardDescription>
            Save it as a new note, {status.study_folder}/{plan.week}.md.
            {!status.study_folder_ready &&
              ` Create the ${status.study_folder} folder in Obsidian first.`}{" "}
            Syrion never overwrites a note.
          </CardDescription>
          <Button variant="outline" onClick={onSave} disabled={busy}>
            <Save aria-hidden="true" />
            Save as note
          </Button>
        </>
      )}
    </div>
  );
}
