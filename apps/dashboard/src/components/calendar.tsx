"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { RequireSession, useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  ApiError,
  api,
  describeError,
  type CalendarEvent,
  type CalendarFields,
  type CalendarOverview,
} from "@/lib/runtime";

const FIELD = "min-h-10 w-full rounded-md border bg-background px-2";

/** Minutes before the start, as the runtime accepts them (ADR-0067). */
const REMINDERS: { value: number | null; label: string }[] = [
  { value: null, label: "No reminder" },
  { value: 0, label: "When it starts" },
  { value: 5, label: "5 minutes before" },
  { value: 10, label: "10 minutes before" },
  { value: 15, label: "15 minutes before" },
  { value: 30, label: "30 minutes before" },
  { value: 60, label: "1 hour before" },
  { value: 120, label: "2 hours before" },
  { value: 1440, label: "1 day before" },
  { value: 2880, label: "2 days before" },
  { value: 10080, label: "1 week before" },
];

const SOURCES: Record<string, string> = {
  pc: "Typed on the PC",
  phone: "Typed on the phone",
  chat: "From Chat",
  mail: "From Mail",
  receipt: "From a receipt",
};

/** Why an event came back from Google or its card, in a sentence. */
const PROBLEMS: Record<string, string> = {
  denied: "You denied the card.",
  expired: "The card expired before anyone decided. Press Add again to make a new one.",
  failed: "That didn't finish. Try again.",
  card_missing: "Its card is gone. Try again.",
  forbidden:
    "Google refused. Check the Calendar API is on and the decoy account still has its sign-in.",
  signed_out: "The Google sign-in ended. On the PC, run: syrion calendar connect",
  not_connected: "Google Calendar isn't connected. On the PC, run: syrion calendar connect",
  other_calendar: "The Syrion calendar changed since the card was made. Press Add again.",
  offline: "Google couldn't be reached. Try again.",
  rate_limited: "Google asked Syrion to slow down. Try again in a minute.",
  tool_error: "Something went wrong adding it. Try again.",
};

const STATUS: Record<string, { label: string; tone: BadgeTone }> = {
  suggested: { label: "Suggestion", tone: "neutral" },
  waiting: { label: "Waiting for your approval", tone: "warning" },
  added: { label: "On Google Calendar", tone: "success" },
  removing: { label: "Removal waiting for approval", tone: "warning" },
};

function problemText(code: string): string {
  return PROBLEMS[code] ?? `That didn't finish (${code}). Try again.`;
}

type Draft = {
  title: string;
  start_date: string;
  end_date: string;
  allDay: boolean;
  start_time: string;
  end_time: string;
  location: string;
  notes: string;
  reminder: string;
};

function draftOf(event: CalendarEvent | null, today: string): Draft {
  return {
    title: event?.title ?? "",
    start_date: event?.start_date ?? today,
    end_date: event?.end_date ?? event?.start_date ?? today,
    allDay: event ? event.start_time === null : false,
    start_time: event?.start_time ?? "09:00",
    end_time: event?.end_time ?? "10:00",
    location: event?.location ?? "",
    notes: event?.notes ?? "",
    reminder: event?.reminder === null || event === null ? "30" : String(event.reminder),
  };
}

function fieldsOf(draft: Draft): CalendarFields {
  return {
    title: draft.title.trim(),
    start_date: draft.start_date,
    end_date: draft.end_date || draft.start_date,
    start_time: draft.allDay ? null : draft.start_time,
    end_time: draft.allDay ? null : draft.end_time,
    location: draft.location.trim(),
    notes: draft.notes.trim(),
    reminder: draft.reminder === "" ? null : Number(draft.reminder),
  };
}

function EventForm({
  event,
  today,
  submit,
  cancel,
  busy,
}: {
  event: CalendarEvent | null;
  today: string;
  submit: (fields: CalendarFields) => void;
  cancel: () => void;
  busy: boolean;
}) {
  const [draft, setDraft] = useState(() => draftOf(event, today));
  const set = (change: Partial<Draft>) => setDraft((current) => ({ ...current, ...change }));
  const prefix = event ? `event-${event.id}` : "event-new";
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    submit(fieldsOf(draft));
  };
  return (
    <form
      onSubmit={onSubmit}
      className="space-y-3"
      aria-label={event ? "Change event" : "New event"}
    >
      <label className="block space-y-1 text-sm">
        <span className="block font-medium">Title</span>
        <input
          required
          maxLength={400}
          value={draft.title}
          onChange={(e) => set({ title: e.target.value })}
          className={FIELD}
        />
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={draft.allDay}
          onChange={(e) => set({ allDay: e.target.checked })}
        />
        All day
      </label>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="space-y-1 text-sm">
          <span className="block font-medium">Starts</span>
          <input
            id={`${prefix}-start`}
            type="date"
            required
            value={draft.start_date}
            onChange={(e) =>
              set({
                start_date: e.target.value,
                end_date: draft.end_date < e.target.value ? e.target.value : draft.end_date,
              })
            }
            className={FIELD}
          />
        </label>
        {!draft.allDay && (
          <label className="space-y-1 text-sm">
            <span className="block font-medium">Start time</span>
            <input
              type="time"
              required
              value={draft.start_time}
              onChange={(e) => set({ start_time: e.target.value })}
              className={FIELD}
            />
          </label>
        )}
        <label className="space-y-1 text-sm">
          <span className="block font-medium">Ends</span>
          <input
            type="date"
            required
            min={draft.start_date}
            value={draft.end_date}
            onChange={(e) => set({ end_date: e.target.value })}
            className={FIELD}
          />
        </label>
        {!draft.allDay && (
          <label className="space-y-1 text-sm">
            <span className="block font-medium">End time</span>
            <input
              type="time"
              required
              value={draft.end_time}
              onChange={(e) => set({ end_time: e.target.value })}
              className={FIELD}
            />
          </label>
        )}
      </div>
      <label className="block space-y-1 text-sm">
        <span className="block font-medium">Place (optional)</span>
        <input
          maxLength={400}
          value={draft.location}
          onChange={(e) => set({ location: e.target.value })}
          className={FIELD}
        />
      </label>
      <label className="block space-y-1 text-sm">
        <span className="block font-medium">Notes (optional)</span>
        <textarea
          maxLength={2000}
          rows={3}
          value={draft.notes}
          onChange={(e) => set({ notes: e.target.value })}
          className={`${FIELD} py-2`}
        />
      </label>
      <label className="block space-y-1 text-sm">
        <span className="block font-medium">Reminder</span>
        <select
          value={draft.reminder}
          onChange={(e) => set({ reminder: e.target.value })}
          className={FIELD}
        >
          {REMINDERS.map((r) => (
            <option key={r.label} value={r.value === null ? "" : String(r.value)}>
              {r.label}
            </option>
          ))}
        </select>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy}>
          Save
        </Button>
        <Button type="button" variant="outline" onClick={cancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function EventCard({
  event,
  today,
  connected,
  act,
  busy,
}: {
  event: CalendarEvent;
  today: string;
  connected: boolean;
  act: (work: () => Promise<unknown>, done?: string) => Promise<boolean>;
  busy: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const status = STATUS[event.status] ?? { label: event.status, tone: "neutral" as BadgeTone };
  if (editing)
    return (
      <Card>
        <EventForm
          event={event}
          today={today}
          busy={busy}
          cancel={() => setEditing(false)}
          submit={(fields) =>
            void act(() => api.saveEvent(event.id, fields), "Saved.").then(
              (ok) => ok && setEditing(false),
            )
          }
        />
      </Card>
    );
  return (
    <Card className="space-y-2" aria-labelledby={`event-${event.id}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <CardTitle id={`event-${event.id}`} className="text-base">
          {event.title}
        </CardTitle>
        <Badge tone={status.tone}>{status.label}</Badge>
      </div>
      <CardDescription>
        {event.when}
        {event.location && ` · ${event.location}`}
      </CardDescription>
      {event.notes && <p className="text-sm whitespace-pre-wrap">{event.notes}</p>}
      <p className="text-xs text-muted-foreground">{SOURCES[event.source] ?? event.source}</p>
      {event.problem && (
        <p className="text-sm text-danger-foreground">{problemText(event.problem)}</p>
      )}
      <div className="flex flex-wrap gap-2">
        {event.status === "suggested" && (
          <>
            <Button
              disabled={busy || !connected}
              onClick={() =>
                void act(
                  () => api.proposeEvent(event.id),
                  "Approve the card under Approvals to add it to Google Calendar.",
                )
              }
            >
              Add to Google Calendar
            </Button>
            <Button variant="outline" disabled={busy} onClick={() => setEditing(true)}>
              Change
            </Button>
            <Button
              variant="ghost"
              disabled={busy}
              onClick={() => void act(() => api.discardEvent(event.id), "Thrown away.")}
            >
              Throw away
            </Button>
          </>
        )}
        {(event.status === "waiting" || event.status === "removing") && (
          <>
            <Link href="/approvals/" className={buttonVariants()}>
              Open Approvals
            </Link>
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => void act(() => api.withdrawEvent(event.id), "Card withdrawn.")}
            >
              Withdraw the card
            </Button>
          </>
        )}
        {event.status === "added" && (
          <Button
            variant="outline"
            disabled={busy || !connected}
            onClick={() =>
              void act(
                () => api.removeEvent(event.id),
                "Approve the card under Approvals to take it off Google Calendar.",
              )
            }
          >
            Remove from Google Calendar
          </Button>
        )}
      </div>
    </Card>
  );
}

function BusyCard({
  busy: saved,
  onSaved,
  onError,
}: {
  busy: string[];
  onSaved: () => void;
  onError: (caught: unknown) => void;
}) {
  const [text, setText] = useState(saved.join("\n"));
  const [working, setWorking] = useState(false);
  const [done, setDone] = useState(false);
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setWorking(true);
    setDone(false);
    try {
      const calendars = text
        .split(/[\s,]+/)
        .map((c) => c.trim())
        .filter(Boolean);
      await api.saveBusyCalendars(calendars);
      setDone(true);
      onSaved();
    } catch (caught) {
      onError(caught);
    } finally {
      setWorking(false);
    }
  };
  return (
    <Card className="space-y-3" aria-labelledby="calendar-busy-heading">
      <CardTitle id="calendar-busy-heading">Check for clashes</CardTitle>
      <CardDescription>
        The Syrion calendar is always checked. Add up to 5 more calendars, like your personal
        address, after sharing their free/busy times with the decoy account. Only busy times are
        read, never what the events are.
      </CardDescription>
      <form onSubmit={(e) => void save(e)} className="space-y-3">
        <label className="block space-y-1 text-sm">
          <span className="block font-medium">Calendars, one per line</span>
          <textarea
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="me@gmail.com"
            className={`${FIELD} py-2`}
          />
        </label>
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={working}>
            Save calendars
          </Button>
          {done && (
            <span role="status" className="text-sm">
              Saved.
            </span>
          )}
        </div>
      </form>
    </Card>
  );
}

function CalendarView({ remote }: { remote: boolean }) {
  const { refresh } = useSession();
  const [overview, setOverview] = useState<CalendarOverview | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [creating, setCreating] = useState(false);
  const [busy, setBusy] = useState(false);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setSaid(null);
      setNotice(describeError(caught, "calendar"));
    },
    [refresh],
  );

  const load = useCallback(() => {
    api
      .calendar()
      .then((found) => {
        setOverview(found);
        setNotice(null);
      })
      .catch(fail);
  }, [fail]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 30_000);
    return () => window.clearInterval(timer);
  }, [load]);

  const act = useCallback(
    async (work: () => Promise<unknown>, done?: string): Promise<boolean> => {
      setBusy(true);
      try {
        await work();
        setNotice(null);
        setSaid(done ?? null);
        load();
        return true;
      } catch (caught) {
        await fail(caught);
        return false;
      } finally {
        setBusy(false);
      }
    },
    [fail, load],
  );

  const suggest = (e: FormEvent) => {
    e.preventDefault();
    const typed = text.trim();
    if (!typed) return;
    void act(() => api.suggestEvent(typed), "Check the suggestion below, then press Add.").then(
      (ok) => ok && setText(""),
    );
  };

  const today = overview?.today ?? new Date().toISOString().slice(0, 10);
  const events = overview?.events ?? [];

  return (
    <div className="space-y-4">
      {overview && (
        <p className="text-sm text-muted-foreground">
          {overview.connected
            ? `Events go on the Syrion calendar in ${overview.address ?? "the decoy account"}.`
            : "Google Calendar isn't connected, so suggestions can't be added yet. On the PC, run: syrion calendar connect"}
        </p>
      )}
      <Card className="space-y-3" aria-labelledby="calendar-suggest-heading">
        <CardTitle id="calendar-suggest-heading">Suggest an event</CardTitle>
        <CardDescription>
          Type it in your own words, like &ldquo;dentist Friday 3pm for an hour&rdquo;. Syrion fills
          in the details for you to check. Nothing goes on Google Calendar until you approve its
          card.
        </CardDescription>
        <form onSubmit={suggest} className="flex flex-col gap-2 sm:flex-row">
          <label className="flex-1">
            <span className="sr-only">What to put on the calendar</span>
            <input
              maxLength={1000}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Dentist Friday 3pm for an hour"
              className={FIELD}
            />
          </label>
          <Button type="submit" disabled={busy || !text.trim()}>
            Suggest
          </Button>
          <Button type="button" variant="outline" onClick={() => setCreating(true)}>
            Type the details
          </Button>
        </form>
      </Card>
      {creating && (
        <Card>
          <EventForm
            event={null}
            today={today}
            busy={busy}
            cancel={() => setCreating(false)}
            submit={(fields) =>
              void act(
                () => api.createEvent(fields),
                "Check the suggestion below, then press Add.",
              ).then((ok) => ok && setCreating(false))
            }
          />
        </Card>
      )}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
      {said && (
        <p role="status" className="text-sm">
          {said}
        </p>
      )}
      {overview === null ? (
        !notice && <p className="text-sm text-muted-foreground">Loading…</p>
      ) : events.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No events yet. Suggest one above, or type /calendar and what to add in Chat.
        </p>
      ) : (
        <section aria-label="Events" className="space-y-3">
          {events.map((event) => (
            <EventCard
              key={`${event.id}-${event.status}`}
              event={event}
              today={today}
              connected={overview.connected}
              act={act}
              busy={busy}
            />
          ))}
        </section>
      )}
      {overview &&
        (remote ? (
          <p className="text-sm text-muted-foreground">
            The calendars checked for clashes are set on the PC&apos;s Calendar page.
          </p>
        ) : (
          <BusyCard
            key={overview.busy.join(",")}
            busy={overview.busy}
            onSaved={load}
            onError={(caught) => void fail(caught)}
          />
        ))}
    </div>
  );
}

export function CalendarPage() {
  const mode = useMode();
  if (mode === null) return null;
  return (
    <RequireSession what="your calendar">
      <CalendarView remote={mode === "remote"} />
    </RequireSession>
  );
}
