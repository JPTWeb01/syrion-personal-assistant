"use client";

import { RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { RequireSession, useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  ApiError,
  api,
  describeError,
  type MailCategory,
  type MailCheck,
  type MailItem,
  type MailMessage,
  type MailStatus,
  type MailVerdict,
} from "@/lib/runtime";

const VERDICT: Record<MailVerdict, { label: string; tone: BadgeTone }> = {
  safe: { label: "Safe", tone: "success" },
  caution: { label: "Caution", tone: "warning" },
  suspicious: { label: "Suspicious", tone: "danger" },
};

const CATEGORY: Record<MailCategory | "unsorted", string> = {
  reply: "Needs a reply",
  bills: "Bills",
  jobs: "Jobs",
  receipts: "Receipts",
  newsletters: "Newsletters",
  other: "Other",
  unsorted: "Not sorted yet",
};

type Filter = {
  verdict?: MailVerdict | undefined;
  category?: MailCategory | "unsorted" | undefined;
  q?: string | undefined;
};

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function when(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function sender(item: { sender_name: string; sender_address: string }): string {
  return item.sender_name ? `${item.sender_name} <${item.sender_address}>` : item.sender_address;
}

function LastCheck({ check }: { check: MailCheck | null }) {
  if (check === null) return <>Not checked yet.</>;
  if (!check.ok)
    return (
      <>
        Last check {when(check.at)} failed: {check.message ?? check.code}.
      </>
    );
  return (
    <>
      Last check {when(check.at)}: {plural(check.new, "new message", "new messages")}
      {check.suspicious > 0 && `, ${check.suspicious} suspicious`}.
    </>
  );
}

function StatusCard({
  status,
  checking,
  onCheck,
}: {
  status: MailStatus;
  checking: boolean;
  onCheck: () => void;
}) {
  const { connected, source_on: on, counts } = status;
  return (
    <Card className="space-y-3" aria-labelledby="mail-status-heading">
      <div className="flex flex-wrap items-center gap-3">
        <CardTitle id="mail-status-heading" className="flex-1">
          {connected ? status.address : "Not connected"}
        </CardTitle>
        <Badge tone={connected && on ? "success" : "neutral"}>
          {!connected ? "Not connected" : on ? "Checking" : "Source off"}
        </Badge>
        <Button variant="outline" disabled={checking || !connected || !on} onClick={onCheck}>
          <RefreshCw aria-hidden="true" className={checking ? "animate-spin" : undefined} />
          Check now
        </Button>
      </div>
      {!connected ? (
        <CardDescription>
          Connect your decoy Gmail at this PC&apos;s command line with{" "}
          <code className="font-mono">syrion mail connect FILE</code>. docs/MAIL_SETUP.md walks
          through it, including the forwarding filter for your own Gmail.
        </CardDescription>
      ) : !on ? (
        <CardDescription>
          The Mail source is off, so nothing is read. Turn it on with{" "}
          <code className="font-mono">syrion sources on mail</code>.
        </CardDescription>
      ) : (
        <CardDescription>
          Checked every {Math.round(status.every / 60)} minutes while Syrion runs. Mail is kept{" "}
          {status.keep_days} days (<code className="font-mono">syrion mail keep DAYS</code>).
        </CardDescription>
      )}
      <p className="text-sm" role="status">
        <LastCheck check={status.last_check} />{" "}
        {counts.total > 0 &&
          `${plural(counts.total, "message", "messages")} kept, ${counts.verdicts.suspicious ?? 0} suspicious.`}
      </p>
    </Card>
  );
}

/** One message, opened: plain text only. Links are shown, never followed. */
function Opened({ message }: { message: MailMessage }) {
  const auth = Object.entries(message.auth);
  return (
    <div className="space-y-3 rounded-md border bg-muted/40 p-3 text-sm">
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        <dt className="text-muted-foreground">From</dt>
        <dd className="break-all">{sender(message)}</dd>
        {message.reply_to && (
          <>
            <dt className="text-muted-foreground">Reply-To</dt>
            <dd className="break-all">{message.reply_to}</dd>
          </>
        )}
        <dt className="text-muted-foreground">Received</dt>
        <dd>{when(message.received_at)}</dd>
        {auth.length > 0 && (
          <>
            <dt className="text-muted-foreground">Sender checks</dt>
            <dd>{auth.map(([name, result]) => `${name.toUpperCase()} ${result}`).join(", ")}</dd>
          </>
        )}
      </dl>
      {message.reasons.length > 0 && (
        <ul className="list-disc space-y-1 pl-5">
          {message.reasons.map((why) => (
            <li key={why}>{why}</li>
          ))}
        </ul>
      )}
      {message.summary && (
        <p>
          <span className="font-medium">Summary: </span>
          {message.summary}
          {message.summarised_by && (
            <span className="text-muted-foreground"> ({message.summarised_by}, on this PC)</span>
          )}
        </p>
      )}
      <pre className="max-h-96 overflow-auto font-sans break-words whitespace-pre-wrap">
        {message.text || "(no text)"}
      </pre>
      {message.links.length > 0 && (
        <div className="space-y-1">
          <p className="font-medium">Links (not clickable: check where they really go)</p>
          <ul className="space-y-1">
            {message.links.map((link, index) => (
              <li key={`${link.url}-${index}`} className="break-all">
                {link.text && link.text !== link.url && <>&ldquo;{link.text}&rdquo; goes to </>}
                <span className="font-medium">{link.host || "an unknown place"}</span>
                <span className="block font-mono text-xs text-muted-foreground">{link.url}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {message.attachments.length > 0 && (
        <div className="space-y-1">
          <p className="font-medium">Attachments (not downloaded)</p>
          <ul className="space-y-1">
            {message.attachments.map((file, index) => (
              <li key={`${file.name}-${index}`} className="break-all">
                {file.name || "(no name)"}{" "}
                <span className="text-muted-foreground">
                  {file.mime}, {size(file.size)}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function MailRow({
  item,
  open,
  message,
  onToggle,
}: {
  item: MailItem;
  open: boolean;
  message: MailMessage | null;
  onToggle: () => void;
}) {
  const verdict = VERDICT[item.verdict];
  return (
    <li className="space-y-2 py-3">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        className="flex w-full flex-wrap items-start gap-x-3 gap-y-1 text-left"
      >
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">{item.subject || "(no subject)"}</span>
          <span className="block text-sm break-all text-muted-foreground">
            {sender(item)} · {when(item.received_at)}
            {item.attachments > 0 && ` · ${plural(item.attachments, "attachment", "attachments")}`}
          </span>
        </span>
        <Badge tone={verdict.tone}>{verdict.label}</Badge>
        <Badge>{CATEGORY[item.category ?? "unsorted"]}</Badge>
      </button>
      {!open && item.verdict !== "safe" && item.reasons[0] && (
        <p className="text-sm text-muted-foreground">{item.reasons[0]}</p>
      )}
      {!open && item.summary && <p className="text-sm">{item.summary}</p>}
      {open &&
        (message ? (
          <Opened message={message} />
        ) : (
          <p className="text-sm text-muted-foreground">Opening…</p>
        ))}
    </li>
  );
}

function MailList({
  title,
  items,
  empty,
  openId,
  opened,
  onToggle,
}: {
  title?: string;
  items: MailItem[];
  empty: string;
  openId: string | null;
  opened: MailMessage | null;
  onToggle: (id: string) => void;
}) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>;
  return (
    <ul className="divide-y" aria-label={title}>
      {items.map((item) => (
        <MailRow
          key={item.id}
          item={item}
          open={openId === item.id}
          message={openId === item.id && opened?.id === item.id ? opened : null}
          onToggle={() => onToggle(item.id)}
        />
      ))}
    </ul>
  );
}

function Mail() {
  const { refresh } = useSession();
  const [status, setStatus] = useState<MailStatus | null>(null);
  const [suspicious, setSuspicious] = useState<MailItem[]>([]);
  const [items, setItems] = useState<MailItem[] | null>(null);
  const [filter, setFilter] = useState<Filter>({});
  const [words, setWords] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [opened, setOpened] = useState<MailMessage | null>(null);
  const [checking, setChecking] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "mail"));
    },
    [refresh],
  );

  const load = useCallback(() => {
    Promise.all([api.mail(), api.mailMessages({ verdict: "suspicious" }), api.mailMessages(filter)])
      .then(([next, flagged, listed]) => {
        setStatus(next);
        setSuspicious(flagged.messages);
        setItems(listed.messages);
      })
      .catch(fail);
  }, [filter, fail]);

  // The timer runs in the runtime; the page only reads again each minute.
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60_000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function check() {
    setChecking(true);
    setNotice(null);
    try {
      const result = await api.checkMail();
      if (!result.ok) setNotice(result.message ?? `The check failed (${result.code}).`);
      load();
    } catch (caught) {
      await fail(caught);
    } finally {
      setChecking(false);
    }
  }

  async function toggle(id: string) {
    if (openId === id) {
      setOpenId(null);
      return;
    }
    setOpenId(id);
    setNotice(null);
    try {
      setOpened(await api.mailMessage(id));
    } catch (caught) {
      setOpenId(null);
      await fail(caught);
    }
  }

  function search(event: FormEvent) {
    event.preventDefault();
    setFilter((current) => ({ ...current, q: words.trim() || undefined }));
  }

  if (status === null)
    return notice ? (
      <p role="alert" className="text-sm text-danger-foreground">
        {notice}
      </p>
    ) : (
      <p className="text-sm text-muted-foreground">Loading…</p>
    );

  return (
    <div className="space-y-4">
      <StatusCard status={status} checking={checking} onCheck={() => void check()} />
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}

      {suspicious.length > 0 && (
        <Card className="space-y-3 border-danger" aria-labelledby="mail-suspicious-heading">
          <CardTitle id="mail-suspicious-heading">Suspicious ({suspicious.length})</CardTitle>
          <CardDescription>
            These look like phishing or a fake sender. Don&apos;t reply, don&apos;t open their links
            or attachments, and never type a password because of one. They are kept out of Chat
            search and never summarised.
          </CardDescription>
          <MailList
            title="Suspicious mail"
            items={suspicious}
            empty=""
            openId={openId}
            opened={opened}
            onToggle={(id) => void toggle(id)}
          />
        </Card>
      )}

      <Card className="space-y-3" aria-labelledby="mail-list-heading">
        <CardTitle id="mail-list-heading">Your mail</CardTitle>
        <div className="flex flex-wrap items-end gap-2">
          <select
            aria-label="Show"
            value={filter.verdict ?? ""}
            onChange={(event) =>
              setFilter((current) => ({
                ...current,
                verdict: (event.target.value || undefined) as MailVerdict | undefined,
              }))
            }
            className="min-h-10 rounded-md border bg-background px-2 text-sm"
          >
            <option value="">Every verdict</option>
            {Object.entries(VERDICT).map(([value, { label }]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <select
            aria-label="Category"
            value={filter.category ?? ""}
            onChange={(event) =>
              setFilter((current) => ({
                ...current,
                category: (event.target.value || undefined) as Filter["category"],
              }))
            }
            className="min-h-10 rounded-md border bg-background px-2 text-sm"
          >
            <option value="">Every category</option>
            {Object.entries(CATEGORY).map(([value, label]) => (
              <option key={value} value={value}>
                {label} ({status.counts.categories[value] ?? 0})
              </option>
            ))}
          </select>
          <form className="flex min-w-0 flex-1 gap-2" onSubmit={search} role="search">
            <input
              type="search"
              aria-label="Search mail"
              placeholder="Search sender, subject or text"
              maxLength={100}
              value={words}
              onChange={(event) => setWords(event.target.value)}
              className="block min-h-10 w-full min-w-0 rounded-md border bg-background px-3 text-sm"
            />
            <Button type="submit" variant="outline">
              Search
            </Button>
          </form>
        </div>
        {items === null ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : (
          <MailList
            title="Mail"
            items={items}
            empty={
              status.counts.total === 0
                ? "No mail yet. New mail shows here after the next check."
                : "No mail matches."
            }
            openId={openId}
            opened={opened}
            onToggle={(id) => void toggle(id)}
          />
        )}
      </Card>
    </div>
  );
}

/**
 * The Mail page (ADR-0064): on the PC only. A phone sees the brief's counts on Home, never a
 * sender or a subject.
 */
export function MailPage() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Mail is on your PC&apos;s own dashboard only. While the brief&apos;s Mail switch is on,
          Home shows how many messages came in and how many look suspicious.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your mail">
      <Mail />
    </RequireSession>
  );
}
