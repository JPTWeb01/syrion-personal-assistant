"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { AlertTriangle, CalendarRange, ExternalLink, GraduationCap, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { reason } from "@/components/websites";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import { ApiError, api, describeError, type Brief, type BriefSwitch } from "@/lib/runtime";

const UNAVAILABLE: Record<string, string> = {
  not_set: "Job Finder isn't set on the PC.",
  source_off: "The Job Finder source is off.",
  no_vault: "No vault is set, or the vault source is off.",
  no_folder: "The folder isn't in your vault.",
  no_note: "There's no 02_Areas/Renewals.md in your vault yet.",
  no_projects: "No projects folder is set on the PC.",
  mail_not_connected: "No Gmail is connected on the PC.",
  mail_source_off: "The Mail source is off.",
};

type Deadline = Brief["deadlines"]["items"][number];
type Websites = NonNullable<Brief["websites"]>;
type WebsiteItem = Websites["items"][number];
type Review = NonNullable<Brief["review"]>;
type Applications = NonNullable<Brief["applications"]>;
type Study = NonNullable<Brief["study"]>;
type Repos = NonNullable<Brief["repos"]>;
type RepoItem = Repos["items"][number];
type Mail = NonNullable<Brief["mail"]>;

/** Where to sort the inbox (ADR-0038): the suggestions themselves stay on the PC's Notes page. */
function SortLine({ suggested, remote }: { suggested: number; remote: boolean }) {
  const lead =
    suggested > 0 ? `${count(suggested, "note has", "notes have")} a suggested folder. ` : "";
  if (remote)
    return (
      <p className="text-sm text-muted-foreground">{lead}Sort them on the PC&apos;s Notes page.</p>
    );
  return (
    <p className="text-sm text-muted-foreground">
      {lead}
      <Link href="/notes/#inbox" className="text-primary underline underline-offset-4">
        Sort them on the Notes page
      </Link>
    </p>
  );
}

/** A PC whose runtime predates deadlines sends a brief without them: show no section. */
function deadlinesOf(brief: Brief): Brief["deadlines"] | undefined {
  return (brief as Partial<Brief>).deadlines;
}

/** Absent from an older PC's brief: show no section. */
function websitesOf(brief: Brief): Websites | undefined {
  return brief.websites ?? undefined;
}

/** Absent from an older PC's brief: show no section. */
function reviewOf(brief: Brief): Review | undefined {
  return brief.review ?? undefined;
}

/** Absent from an older PC's brief: show no section. */
function applicationsOf(brief: Brief): Applications | undefined {
  return brief.applications ?? undefined;
}

/** Absent from an older PC's brief: show no section. */
function studyOf(brief: Brief): Study | undefined {
  return brief.study ?? undefined;
}

/** Absent from an older PC's brief: show no section. */
function reposOf(brief: Brief): Repos | undefined {
  return brief.repos ?? undefined;
}

function DeveloperLink({ remote }: { remote: boolean }) {
  if (remote) return <>on the PC&apos;s Developer page</>;
  return (
    <Link href="/developer/" className="text-primary underline underline-offset-4">
      on the Developer page
    </Link>
  );
}

/** "3 changed, 1 untracked, 2 to push": counts only, never file or branch names. */
function repoCounts(item: RepoItem): string {
  const parts: string[] = [];
  if (item.changed > 0) parts.push(`${item.changed} changed`);
  if (item.untracked > 0) parts.push(`${item.untracked} untracked`);
  if (item.ahead > 0) parts.push(`${item.ahead} to push`);
  if (item.unpushed) parts.push("not pushed yet");
  if (item.other_branch) parts.push("on another branch");
  if (item.stashes > 0) parts.push(count(item.stashes, "stash", "stashes"));
  if (item.worktrees > 0) parts.push(count(item.worktrees, "extra worktree", "extra worktrees"));
  return parts.join(", ");
}

/** "Repos needing attention" (ADR-0046): names and counts from today's check on the PC. */
function ReposSection({ repos, remote }: { repos: Repos; remote: boolean }) {
  return (
    <section aria-labelledby="brief-repos" className="space-y-2">
      <h3 id="brief-repos" className="text-sm font-semibold">
        Repos needing attention
      </h3>
      {repos.state !== "ok" ? (
        <Quiet state={repos.state} code={repos.code} remote={remote} />
      ) : !repos.checked ? (
        <p className="text-sm text-muted-foreground">
          Not checked today. Check them <DeveloperLink remote={remote} />.
        </p>
      ) : repos.total === 0 ? (
        <p className="text-sm text-muted-foreground">
          Today&apos;s check found no repository it could read. A project note needs a{" "}
          <code>repo:</code> line naming a git folder in your projects folder. See why{" "}
          <DeveloperLink remote={remote} />.
        </p>
      ) : repos.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          All {count(repos.total, "repository is", "repositories are")} clear.
        </p>
      ) : (
        <>
          <ul className="space-y-1 text-sm">
            {repos.items.map((item) => (
              <li key={item.name} className="break-words">
                {item.name}
                <span className="block text-xs text-muted-foreground">{repoCounts(item)}</span>
              </li>
            ))}
          </ul>
          {repos.more && <p className="text-xs text-muted-foreground">And more.</p>}
          <p className="text-xs text-muted-foreground">
            From the check at {time(repos.checked_at ?? 0)}. Details{" "}
            <DeveloperLink remote={remote} />.
          </p>
        </>
      )}
    </section>
  );
}

function MailLink({ remote }: { remote: boolean }) {
  if (remote) return <>on the PC&apos;s Mail page</>;
  return (
    <Link href="/mail/" className="text-primary underline underline-offset-4">
      on the Mail page
    </Link>
  );
}

/**
 * The last 24 hours of mail (ADR-0064). Suspicious mail is counted, never listed; a phone gets
 * the counts only, without a sender or a subject.
 */
function MailSection({ mail, remote }: { mail: Mail; remote: boolean }) {
  return (
    <section aria-labelledby="brief-mail" className="space-y-2">
      <h3 id="brief-mail" className="text-sm font-semibold">
        Mail
      </h3>
      {mail.state !== "ok" ? (
        <Quiet state={mail.state} code={mail.code} remote={remote} />
      ) : mail.total === 0 ? (
        <p className="text-sm text-muted-foreground">No new mail in the last 24 hours.</p>
      ) : (
        <>
          <p className="text-sm">
            {count(mail.total, "message", "messages")} in the last 24 hours
            {mail.reply > 0 && `, ${mail.reply} needing a reply`}
            {mail.bills > 0 && `, ${count(mail.bills, "bill", "bills")}`}.
          </p>
          {mail.suspicious > 0 && (
            <p className="text-sm font-medium text-danger-foreground">
              {count(mail.suspicious, "suspicious message", "suspicious messages")}: don&apos;t open{" "}
              {mail.suspicious === 1 ? "its" : "their"} links. Look <MailLink remote={remote} />.
            </p>
          )}
          {mail.items.length > 0 && (
            <ul className="space-y-1 text-sm">
              {mail.items.map((item) => (
                <li key={item.id} className="break-words">
                  {item.subject || "(no subject)"}
                  <span className="block text-xs text-muted-foreground">
                    {item.sender}
                    {item.category === "bills" ? " · bill" : " · needs a reply"}
                    {item.verdict === "caution" && " · caution"}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">
            {mail.last_check ? `Checked at ${time(mail.last_check)}. ` : ""}Read it{" "}
            <MailLink remote={remote} />.
          </p>
        </>
      )}
    </section>
  );
}

function StudyLink({ remote }: { remote: boolean }) {
  if (remote) return <>on the PC&apos;s Applications page</>;
  return (
    <Link href="/applications/" className="text-primary underline underline-offset-4">
      on the Applications page
    </Link>
  );
}

/** "Study this week" (ADR-0042): topic names only; the steps and the gaps stay on the PC. */
function StudySection({ study, remote }: { study: Study; remote: boolean }) {
  return (
    <section aria-labelledby="brief-study" className="space-y-2">
      <h3 id="brief-study" className="text-sm font-semibold">
        Study this week
      </h3>
      {study.state !== "ok" ? (
        <Quiet state={study.state} code={study.code} remote={remote} />
      ) : !study.planned ? (
        <p className="text-sm text-muted-foreground">
          No plan yet this week. Make one <StudyLink remote={remote} />.
        </p>
      ) : study.topics.length === 0 ? (
        <p className="text-sm text-muted-foreground">No gaps to plan from this week.</p>
      ) : (
        <>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">
            {study.topics.map((topic) => (
              <li key={topic} className="break-words">
                {topic}
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">
            From this week&apos;s plan ({study.week}). The steps are <StudyLink remote={remote} />.
          </p>
        </>
      )}
    </section>
  );
}

/** The Monday reminder to plan the week's study (ADR-0042), until it is done. */
function StudyReminder({ remote }: { remote: boolean }) {
  return (
    <section aria-labelledby="study-reminder" className="rounded-lg border bg-muted p-4 text-sm">
      <h2 id="study-reminder" className="flex items-center gap-2 font-semibold">
        <GraduationCap aria-hidden="true" className="size-4" />
        It&apos;s Monday: plan your study
      </h2>
      <p className="mt-1">
        Turn this week&apos;s job gaps into a few topics. Press Plan this week{" "}
        <StudyLink remote={remote} />.
      </p>
    </section>
  );
}

const APPLICATION_STATUSES = ["applied", "interview", "offer", "rejected", "withdrawn"] as const;

/** "Applications" (ADR-0041): counts by status only, never a company or a role. */
function ApplicationsSection({
  applications,
  remote,
}: {
  applications: Applications;
  remote: boolean;
}) {
  const { statuses } = applications;
  const shown = APPLICATION_STATUSES.filter((status) => statuses[status] > 0);
  return (
    <section aria-labelledby="brief-applications" className="space-y-2">
      <h3 id="brief-applications" className="text-sm font-semibold">
        Applications
      </h3>
      {applications.state !== "ok" ? (
        applications.code === "no_folder" ? (
          <p className="text-sm text-muted-foreground">
            There&apos;s no 02_Areas/Career/Applications folder in your vault yet.
          </p>
        ) : (
          <Quiet state={applications.state} code={applications.code} remote={remote} />
        )
      ) : applications.total === 0 ? (
        <p className="text-sm text-muted-foreground">No applications logged yet.</p>
      ) : (
        <>
          <p className="text-sm">
            {count(applications.total, "application", "applications")}
            {applications.more && " or more"}
            {shown.length > 0 && `: ${shown.map((s) => `${statuses[s]} ${s}`).join(", ")}`}
          </p>
          {applications.follow_up > 0 && (
            <p className="text-sm">
              <Badge tone="warning">Follow up?</Badge>{" "}
              {count(applications.follow_up, "has", "have")} been at applied for 14 days or more.
            </p>
          )}
          <p className="text-xs text-muted-foreground">
            {remote ? (
              "See them on the PC's Applications page."
            ) : (
              <Link href="/applications/" className="text-primary underline underline-offset-4">
                See them on the Applications page
              </Link>
            )}
          </p>
        </>
      )}
    </section>
  );
}

function ReviewLink({ remote }: { remote: boolean }) {
  if (remote) return <>on the PC&apos;s Notes page</>;
  return (
    <Link href="/notes/#projects" className="text-primary underline underline-offset-4">
      on the Notes page
    </Link>
  );
}

/** "Projects this week" (ADR-0040): names and commit counts only; the review stays on the PC. */
function ReviewSection({ review, remote }: { review: Review; remote: boolean }) {
  return (
    <section aria-labelledby="brief-review" className="space-y-2">
      <h3 id="brief-review" className="text-sm font-semibold">
        Projects this week
      </h3>
      {review.state !== "ok" ? (
        <Quiet state={review.state} code={review.code} remote={remote} />
      ) : !review.reviewed ? (
        <p className="text-sm text-muted-foreground">
          Not reviewed yet this week. Review them <ReviewLink remote={remote} />.
        </p>
      ) : review.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No project has a repo line yet.</p>
      ) : (
        <>
          <ul className="space-y-1 text-sm">
            {review.items.map((item) => (
              <li key={item.name} className="break-words">
                <span className="font-medium">{item.name}</span>
                {": "}
                {item.commits === 0 ? (
                  <span className="text-muted-foreground">quiet</span>
                ) : (
                  `${item.commits}${item.more ? "+" : ""} ${item.commits === 1 && !item.more ? "commit" : "commits"}`
                )}
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">
            From this week&apos;s review ({review.week}). What changed{" "}
            <ReviewLink remote={remote} />.
          </p>
        </>
      )}
    </section>
  );
}

/** The Monday reminder to review the week's projects (ADR-0040), until it is done. */
function ReviewReminder({ remote }: { remote: boolean }) {
  return (
    <section aria-labelledby="review-reminder" className="rounded-lg border bg-muted p-4 text-sm">
      <h2 id="review-reminder" className="flex items-center gap-2 font-semibold">
        <CalendarRange aria-hidden="true" className="size-4" />
        It&apos;s Monday: review your projects
      </h2>
      <p className="mt-1">
        See what changed last week and what&apos;s next. Press Review this week{" "}
        <ReviewLink remote={remote} />.
      </p>
    </section>
  );
}

/** "its padlock expires in 5 days", "today" or "has expired". */
function padlockLeft(days: number | null): string {
  if (days === null || days < 0) return "its padlock has expired";
  if (days === 0) return "its padlock expires today";
  return `its padlock expires in ${count(days, "day", "days")}`;
}

/** "Down", "Padlock 5 days" or "Padlock expired". */
function siteLabel(item: WebsiteItem): string {
  if (item.state === "down") return "Down";
  if (item.cert_days === null) return "Padlock";
  return item.cert_days < 0 ? "Padlock expired" : `Padlock ${count(item.cert_days, "day", "days")}`;
}

function WebsitesLink({ remote }: { remote: boolean }) {
  if (remote) return <>on the PC&apos;s Websites page</>;
  return (
    <Link href="/websites/" className="text-primary underline underline-offset-4">
      on the Websites page
    </Link>
  );
}

function WebsitesSection({ websites, remote }: { websites: Websites; remote: boolean }) {
  return (
    <section aria-labelledby="brief-websites" className="space-y-2">
      <h3 id="brief-websites" className="text-sm font-semibold">
        Websites
      </h3>
      {websites.state !== "ok" ? (
        <Quiet state={websites.state} code={websites.code} remote={remote} />
      ) : websites.total === 0 ? (
        <p className="text-sm text-muted-foreground">
          No site is ticked. Add or tick one <WebsitesLink remote={remote} />.
        </p>
      ) : (
        <>
          <p className="text-sm">
            {websites.up} of {count(websites.total, "site", "sites")} up
            {websites.unchecked > 0 && `, ${websites.unchecked} not checked yet`}
          </p>
          {websites.items.length > 0 && (
            <ul className="space-y-1 text-sm">
              {websites.items.map((item) => (
                <li key={item.host} className="break-words">
                  {item.host}{" "}
                  <Badge tone={item.state === "soon" ? "warning" : "danger"}>
                    {siteLabel(item)}
                  </Badge>
                  {item.state === "down" && reason(item.detail) && (
                    <span className="block text-xs text-muted-foreground">
                      {reason(item.detail)}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-muted-foreground">
            From the last checks. Details <WebsitesLink remote={remote} />.
          </p>
        </>
      )}
    </section>
  );
}

/** "overdue by 2 days", "today", "tomorrow" or "in 5 days". */
function when(days: number): string {
  if (days < 0) return `overdue by ${count(-days, "day", "days")}`;
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  return `in ${days} days`;
}

function time(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString(undefined, { timeStyle: "short" });
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** What a section says when it has nothing to show. */
function Quiet({
  state,
  code,
  remote,
}: {
  state: string;
  code?: string | null | undefined;
  remote: boolean;
}) {
  if (state === "off")
    return (
      <p className="text-sm text-muted-foreground">
        Off.{" "}
        {remote ? (
          "Turn it on in Settings on the PC."
        ) : (
          <Link href="/settings/" className="text-primary underline-offset-4 hover:underline">
            Turn it on in Settings
          </Link>
        )}
      </p>
    );
  if (code === "no_note")
    return (
      <p className="text-sm text-muted-foreground">
        {UNAVAILABLE.no_note}{" "}
        {remote ? (
          "Make it on the Notes page on the PC."
        ) : (
          <Link href="/notes/" className="text-primary underline-offset-4 hover:underline">
            Make it on the Notes page
          </Link>
        )}{" "}
        with New note, then Use renewals template.
      </p>
    );
  if (state === "error")
    return <p className="text-sm text-danger-foreground">Couldn&apos;t read this part today.</p>;
  return (
    <p className="text-sm text-muted-foreground">
      {(code && UNAVAILABLE[code]) || `Not available (${code ?? "unknown"}).`}
    </p>
  );
}

function BriefBody({ brief, remote }: { brief: Brief; remote: boolean }) {
  const { jobs, inbox, projects } = brief;
  const deadlines = deadlinesOf(brief);
  const websites = websitesOf(brief);
  const review = reviewOf(brief);
  const applications = applicationsOf(brief);
  const study = studyOf(brief);
  const repos = reposOf(brief);
  const mail = brief.mail ?? undefined;
  return (
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
      <section aria-labelledby="brief-jobs" className="space-y-2">
        <h3 id="brief-jobs" className="text-sm font-semibold">
          New job matches
        </h3>
        {jobs.state !== "ok" ? (
          <Quiet state={jobs.state} code={jobs.code} remote={remote} />
        ) : (
          <>
            <p className="text-sm">
              {jobs.date
                ? `${count(jobs.new, "match", "matches")} on ${jobs.date}`
                : "Job Finder hasn't found any matches yet."}
            </p>
            {jobs.top.length > 0 && (
              <ol className="space-y-1 text-sm">
                {jobs.top.map((match) => (
                  <li key={match.id} className="flex items-baseline gap-2">
                    <Badge tone={match.score >= 70 ? "success" : "neutral"}>{match.score}</Badge>
                    {match.url ? (
                      <a
                        href={match.url}
                        target="_blank"
                        rel="noopener noreferrer nofollow"
                        className="truncate text-primary underline-offset-4 hover:underline"
                      >
                        {match.title} · {match.company}
                        <ExternalLink className="ml-1 inline size-3" aria-label="opens a new tab" />
                      </a>
                    ) : (
                      <span className="truncate">
                        {match.title} · {match.company}
                      </span>
                    )}
                  </li>
                ))}
              </ol>
            )}
            <p className="text-xs text-muted-foreground">
              From Job Finder&apos;s last fetched results. Load the Jobs page to fetch new ones.
            </p>
          </>
        )}
      </section>

      <section aria-labelledby="brief-inbox" className="space-y-2">
        <h3 id="brief-inbox" className="text-sm font-semibold">
          Phone inbox
        </h3>
        {inbox.state !== "ok" ? (
          <Quiet state={inbox.state} code={inbox.code} remote={remote} />
        ) : (
          <>
            <p className="text-sm">
              {inbox.count === 0
                ? "Nothing waiting in 00_Inbox/Mobile."
                : `${count(inbox.count, "note", "notes")}${inbox.more ? " or more" : ""} waiting in 00_Inbox/Mobile`}
            </p>
            {inbox.notes.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 text-sm">
                {inbox.notes.map((name) => (
                  <li key={name} className="break-words">
                    {name}
                  </li>
                ))}
              </ul>
            )}
            {inbox.count > 0 && <SortLine suggested={inbox.suggested ?? 0} remote={remote} />}
          </>
        )}
      </section>

      <section aria-labelledby="brief-projects" className="space-y-2">
        <h3 id="brief-projects" className="text-sm font-semibold">
          Next in your projects
        </h3>
        {projects.state !== "ok" ? (
          <Quiet state={projects.state} code={projects.code} remote={remote} />
        ) : projects.items.length === 0 ? (
          <p className="text-sm text-muted-foreground">No open project notes in 03_Projects.</p>
        ) : (
          <ul className="space-y-1 text-sm">
            {projects.items.map((item) => (
              <li key={item.note} className="break-words">
                <span className="font-medium">{item.name}</span>
                {": "}
                {item.next ?? <span className="text-muted-foreground">no open Next item</span>}
              </li>
            ))}
            {projects.more && <li className="text-muted-foreground">and more…</li>}
          </ul>
        )}
      </section>

      {deadlines && (
        <section aria-labelledby="brief-deadlines" className="space-y-2">
          <h3 id="brief-deadlines" className="text-sm font-semibold">
            Upcoming deadlines
          </h3>
          {deadlines.state !== "ok" ? (
            <Quiet state={deadlines.state} code={deadlines.code} remote={remote} />
          ) : (
            <>
              {deadlines.items.length === 0 ? (
                <p className="text-sm text-muted-foreground">Nothing due in the next 30 days.</p>
              ) : (
                <ul className="space-y-1 text-sm">
                  {deadlines.items.map((item) => (
                    <li key={`${item.date} ${item.name}`} className="break-words">
                      <span className="font-mono text-xs">{item.date}</span> {item.name}{" "}
                      <Badge
                        tone={
                          item.level === "overdue"
                            ? "danger"
                            : item.level === "soon"
                              ? "warning"
                              : "neutral"
                        }
                      >
                        {when(item.days)}
                      </Badge>
                    </li>
                  ))}
                  {deadlines.more && <li className="text-muted-foreground">and more…</li>}
                </ul>
              )}
              {deadlines.later > 0 && (
                <p className="text-xs text-muted-foreground">
                  {count(deadlines.later, "more line is", "more lines are")} further out.
                </p>
              )}
            </>
          )}
        </section>
      )}

      {websites && <WebsitesSection websites={websites} remote={remote} />}
      {review && <ReviewSection review={review} remote={remote} />}
      {applications && <ApplicationsSection applications={applications} remote={remote} />}
      {study && <StudySection study={study} remote={remote} />}
      {repos && <ReposSection repos={repos} remote={remote} />}
      {mail && <MailSection mail={mail} remote={remote} />}
    </div>
  );
}

/**
 * The Home banner for a ticked site that is down or whose padlock has 7 days or less (ADR-0039).
 * Like the deadline banner it comes from the brief, so it needs the Websites switch on and shows
 * on a paired phone too while the phone switch is on. It goes once the next check is fine.
 */
function WebsiteBanner({ items }: { items: WebsiteItem[] }) {
  const urgent = items.filter((item) => item.state !== "soon");
  if (urgent.length === 0) return null;
  const down = urgent.filter((item) => item.state === "down").length;
  return (
    <section
      aria-labelledby="website-banner"
      className="rounded-lg border border-danger-foreground bg-danger p-4 text-danger-foreground"
    >
      <h2 id="website-banner" className="flex items-center gap-2 font-semibold">
        <AlertTriangle aria-hidden="true" className="size-4" />
        {down > 0
          ? `${count(down, "site is", "sites are")} down`
          : `${count(urgent.length, "padlock expires", "padlocks expire")} within 7 days`}
      </h2>
      <ul className="mt-2 space-y-1 text-sm">
        {urgent.map((item) => (
          <li key={item.host}>
            {item.host}:{" "}
            {item.state === "down"
              ? (reason(item.detail) ?? "it didn't load")
              : padlockLeft(item.cert_days)}
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * The Home banner for deadlines that are overdue or due in 7 days or less (ADR-0037). It comes
 * from today's brief, so it shows on the PC and, while the phone switch is on, on a paired phone.
 * Ticking the line in the note and pressing Refresh takes it away.
 */
function DeadlineBanner({ items }: { items: Deadline[] }) {
  const urgent = items.filter((item) => item.level !== "ahead");
  if (urgent.length === 0) return null;
  const overdue = urgent.filter((item) => item.level === "overdue").length;
  return (
    <section
      aria-labelledby="deadline-banner"
      className="rounded-lg border border-danger-foreground bg-danger p-4 text-danger-foreground"
    >
      <h2 id="deadline-banner" className="flex items-center gap-2 font-semibold">
        <AlertTriangle aria-hidden="true" className="size-4" />
        {overdue > 0
          ? `${count(overdue, "deadline is", "deadlines are")} overdue`
          : `${count(urgent.length, "deadline is", "deadlines are")} due this week`}
      </h2>
      <ul className="mt-2 space-y-1 text-sm">
        {urgent.map((item) => (
          <li key={`${item.date} ${item.name}`}>
            {item.name}: {when(item.days)} ({item.date})
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs">
        Tick the line in 02_Areas/Renewals.md once it&apos;s done, then Refresh the brief.
      </p>
    </section>
  );
}

/**
 * The morning brief on Home (ADR-0036): built the first time the dashboard opens each day, on
 * the PC or a paired phone, and kept until midnight. Refresh builds it again.
 */
export function MorningBrief() {
  const mode = useMode();
  const { refresh: refreshSession } = useSession();
  const [brief, setBrief] = useState<Brief | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refreshSession();
      setProblem(describeError(caught, "brief"));
    },
    [refreshSession],
  );

  // The first open today builds it on the PC; after that the PC answers with the kept one.
  useEffect(() => {
    if (mode === null) return;
    api
      .brief()
      .then((built) => {
        setBrief(built);
        setProblem(null);
      })
      .catch(fail);
  }, [mode, fail]);

  async function rebuild() {
    setBusy(true);
    setProblem(null);
    try {
      setBrief(await api.refreshBrief());
    } catch (caught) {
      await fail(caught);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      {brief && websitesOf(brief)?.state === "ok" && (
        <WebsiteBanner items={websitesOf(brief)?.items ?? []} />
      )}
      {brief && deadlinesOf(brief)?.state === "ok" && (
        <DeadlineBanner items={deadlinesOf(brief)?.items ?? []} />
      )}
      {brief && reviewOf(brief)?.state === "ok" && reviewOf(brief)?.remind && (
        <ReviewReminder remote={mode === "remote"} />
      )}
      {brief && studyOf(brief)?.state === "ok" && studyOf(brief)?.remind && (
        <StudyReminder remote={mode === "remote"} />
      )}
      <Card className="space-y-3" aria-labelledby="brief-heading">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle id="brief-heading">Morning brief</CardTitle>
          <Button variant="outline" disabled={busy} onClick={() => void rebuild()}>
            <RefreshCw aria-hidden="true" className={busy ? "animate-spin" : undefined} />
            {busy ? "Building…" : "Refresh"}
          </Button>
        </div>
        {brief ? (
          <>
            <BriefBody brief={brief} remote={mode === "remote"} />
            <CardDescription>
              Built at {time(brief.built_at)} and kept until midnight. Read on your PC only; nothing
              here was sent to a model.
              {brief.trimmed &&
                " Part of it was too long for the phone; the whole brief is on the PC."}
            </CardDescription>
          </>
        ) : (
          !problem && <p className="text-sm text-muted-foreground">Building today&apos;s brief…</p>
        )}
        {problem && (
          <p role="alert" className="text-sm text-danger-foreground">
            {problem}
          </p>
        )}
      </Card>
    </div>
  );
}

function day(seconds: number): string {
  return new Date(seconds * 1000).toLocaleDateString(undefined, { dateStyle: "medium" });
}

/**
 * Settings -> Morning brief (ADR-0036). Each switch is off until the owner turns it on with a
 * passkey on this PC, and turns itself off after 90 days. Off works at once.
 */
export function BriefSettings() {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const [switches, setSwitches] = useState<BriefSwitch[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .briefSwitches()
      .then(({ switches }) => setSwitches(switches))
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  useEffect(load, [load]);

  async function toggle(item: BriefSwitch) {
    setBusy(item.name);
    setNotice(null);
    try {
      if (item.on) {
        await api.disableBriefSwitch(item.name);
      } else {
        const { options } = await api.briefSwitchEnableOptions(item.name);
        const credential = await startAuthentication({
          optionsJSON: options as unknown as Parameters<
            typeof startAuthentication
          >[0]["optionsJSON"],
        });
        await api.enableBriefSwitch(item.name, credential);
      }
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "brief"));
    } finally {
      setBusy(null);
      load();
    }
  }

  return (
    <Card className="space-y-3" aria-labelledby="brief-settings-heading">
      <CardTitle id="brief-settings-heading">Morning brief</CardTitle>
      <CardDescription>
        What the brief on Home may read. It only reads, on this PC, and never sends anything to a
        model. Restricted notes are left out. Each switch lasts 90 days.
      </CardDescription>
      {switches === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <ul className="divide-y">
          {switches.map((item) => (
            <li key={item.name} className="flex flex-wrap items-center gap-3 py-3">
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2 font-medium">
                  {item.label}
                  <Badge tone={item.on ? "success" : "neutral"}>{item.on ? "On" : "Off"}</Badge>
                </p>
                <p className="text-sm text-muted-foreground">{item.description}</p>
                {item.on && item.until !== null && (
                  <p className="text-sm text-muted-foreground">Turns off on {day(item.until)}.</p>
                )}
                {!item.on && item.expired && (
                  <p className="text-sm text-muted-foreground">Its 90 days ran out.</p>
                )}
              </div>
              <Button
                variant={item.on ? "outline" : "primary"}
                role="switch"
                aria-checked={item.on}
                aria-label={`Brief, ${item.label}: ${item.on ? "on" : "off"}`}
                disabled={busy !== null || (!item.on && !ready)}
                onClick={() => void toggle(item)}
              >
                {busy === item.name
                  ? item.on
                    ? "Switching off…"
                    : "Waiting for your passkey…"
                  : item.on
                    ? "Switch off"
                    : "Switch on with passkey"}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {problem && <CardDescription>{problem}</CardDescription>}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
