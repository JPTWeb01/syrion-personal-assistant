"use client";

import { ExternalLink, Save } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { type CareerStatus } from "@/lib/runtime";

export type Prep = NonNullable<CareerStatus["prep"]>;

/**
 * An interview's prep (ADR-0043), on this PC only: what Job Finder already researched for the
 * match, the project notes and guide sections that mention its tech stack, and this week's study
 * topics that touch it. No AI model writes any of it; saving is an ordinary create card for
 * 02_Areas/Career/Interviews/<Company - Role>.md, which never overwrites.
 */
export function PrepCard({
  prep,
  status,
  busy,
  onSave,
}: {
  prep: Prep;
  status: CareerStatus;
  busy: boolean;
  onSave: () => void;
}) {
  const { job } = prep;
  return (
    <Card className="space-y-4" aria-labelledby="interview-prep">
      <div className="space-y-1">
        <CardTitle id="interview-prep" className="text-lg break-words">
          Interview prep: {prep.role || job.title} at {prep.company || job.company}
        </CardTitle>
        <CardDescription>
          From Job Finder&apos;s research
          {prep.committed && ` (downloaded ${prep.committed.slice(0, 10)})`}. Research can be wrong
          or out of date, so check the facts before the interview.
        </CardDescription>
        {job.url && (
          <a
            href={job.url}
            target="_blank"
            rel="noopener noreferrer nofollow"
            className="inline-flex min-h-10 items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
          >
            <ExternalLink className="size-4" aria-hidden="true" />
            Open the posting
          </a>
        )}
      </div>

      {(job.company_summary || job.facts.length > 0) && (
        <section className="space-y-1">
          <h3 className="font-medium">The company</h3>
          {job.company_summary && (
            <p className="text-sm whitespace-pre-line">{job.company_summary}</p>
          )}
          {job.facts.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-5 text-sm">
              {job.facts.map((fact, index) => (
                <li key={index} className="break-words">
                  {fact.fact}
                  {fact.source && <span className="text-muted-foreground"> ({fact.source})</span>}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {job.tech_stack.length > 0 && (
        <section className="space-y-1">
          <h3 className="font-medium">Tech stack</h3>
          <div className="flex flex-wrap gap-1">
            {job.tech_stack.map((tech) => (
              <Badge key={tech} tone="neutral">
                {tech}
              </Badge>
            ))}
          </div>
        </section>
      )}

      <section className="space-y-1">
        <h3 className="font-medium">Questions they may ask</h3>
        {job.questions.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            Job Finder wrote no questions for this job.
          </p>
        ) : (
          <ul className="space-y-2 text-sm">
            {job.questions.map((item, index) => (
              <li key={index} className="space-y-0.5">
                <span className="break-words">
                  {item.type && <span className="text-muted-foreground">({item.type}) </span>}
                  {item.question}
                </span>
                {item.talking_points.length > 0 && (
                  <ul className="list-disc pl-5 text-muted-foreground">
                    {item.talking_points.map((point, i) => (
                      <li key={i}>{point}</li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {job.ask_them.length > 0 && (
        <section className="space-y-1">
          <h3 className="font-medium">Questions to ask them</h3>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">
            {job.ask_them.map((question, index) => (
              <li key={index}>{question}</li>
            ))}
          </ul>
        </section>
      )}

      {job.gaps.length > 0 && (
        <section className="space-y-1">
          <h3 className="font-medium">Gaps to be ready for</h3>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">
            {job.gaps.map((gap, index) => (
              <li key={index}>{gap}</li>
            ))}
          </ul>
        </section>
      )}

      <section className="space-y-1">
        <h3 className="font-medium">Your projects to talk about</h3>
        {!prep.vault ? (
          <p className="text-sm text-muted-foreground">
            The vault is off, so your project notes weren&apos;t looked at.
          </p>
        ) : prep.projects.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            None of your notes in 03_Projects mention this job&apos;s tech stack.
          </p>
        ) : (
          <ul className="space-y-1 text-sm">
            {prep.projects.map((project) => (
              <li key={project.note} className="break-words">
                <span className="font-medium">{project.name}</span>
                <span className="text-muted-foreground">: {project.techs.join(", ")}</span>
                {project.next && (
                  <span className="text-muted-foreground"> · next: {project.next}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {(prep.guides.length > 0 || prep.study.length > 0) && (
        <section className="space-y-1">
          <h3 className="font-medium">Study</h3>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">
            {prep.guides.map((guide) => (
              <li key={guide.project}>
                Guide {guide.project}: {guide.sections.join(", ")}
              </li>
            ))}
            {prep.study.map((topic) => (
              <li key={topic}>This week&apos;s study plan: {topic}</li>
            ))}
          </ul>
        </section>
      )}

      <CardDescription>
        Save it as a new note in {status.prep_folder}, with a box to tick per question and room for
        your answers.
        {!status.prep_folder_ready &&
          ` Create the ${status.prep_folder} folder in Obsidian first.`}{" "}
        Syrion never overwrites a note.
      </CardDescription>
      <Button variant="outline" onClick={onSave} disabled={busy}>
        <Save aria-hidden="true" />
        Save as note
      </Button>
    </Card>
  );
}
