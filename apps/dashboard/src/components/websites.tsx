"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { RequireSession, useSession } from "@/components/session";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  ApiError,
  api,
  describeError,
  type Website,
  type WebsiteCheck,
  type WebsiteEvery,
} from "@/lib/runtime";

const EVERY: { value: WebsiteEvery; label: string }[] = [
  { value: 900, label: "Every 15 minutes" },
  { value: 3600, label: "Every hour" },
  { value: 21600, label: "Every 6 hours" },
  { value: 86400, label: "Once a day" },
];

/** Why a check failed, in words (the codes come from the runtime's probe, ADR-0039). */
const REASONS: Record<string, string> = {
  dns: "its name didn't resolve",
  blocked_address: "its name points to a private address, so it isn't checked",
  timeout: "it didn't answer within 10 seconds",
  unreachable: "the connection was refused",
  certificate_expired: "its padlock (certificate) has expired",
  certificate: "its padlock (certificate) isn't valid for this name",
  tls: "the secure connection failed",
  bad_response: "it didn't answer like a web server",
  error: "the check itself failed on this PC",
};

export function reason(detail: string | null | undefined): string | null {
  if (!detail) return null;
  const http = /^http_(\d{3})$/.exec(detail);
  if (http) return `the home page answered with error ${http[1]}`;
  return REASONS[detail] ?? detail;
}

export function hostOf(url: string): string {
  return url.replace(/^https:\/\//, "");
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

const STATE: Record<WebsiteCheck["state"], { label: string; tone: BadgeTone; dot: string }> = {
  up: { label: "Up", tone: "success", dot: "bg-success-foreground" },
  soon: { label: "Padlock soon", tone: "warning", dot: "bg-warning-foreground" },
  expiring: { label: "Padlock expiring", tone: "danger", dot: "bg-danger-foreground" },
  down: { label: "Down", tone: "danger", dot: "bg-danger-foreground" },
};

function when(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function Summary({ check }: { check: WebsiteCheck }) {
  const why = reason(check.detail);
  return (
    <p className="text-sm text-muted-foreground">
      {check.state === "down" ? (
        <>Down: {why ?? "it didn't load"}.</>
      ) : (
        <>
          Loaded in {check.ms ?? "?"} ms.
          {check.cert_days !== null && ` Padlock: ${plural(check.cert_days, "day", "days")} left.`}
        </>
      )}{" "}
      Checked {when(check.checked_at)}.
    </p>
  );
}

/** The last checks as dots, oldest first, with the same in words for screen readers. */
function History({ checks }: { checks: WebsiteCheck[] }) {
  if (checks.length === 0) return null;
  const down = checks.filter((check) => check.state === "down").length;
  return (
    <div
      className="flex items-center gap-1"
      role="img"
      aria-label={`Last ${plural(checks.length, "check", "checks")}: ${down === 0 ? "all loaded" : `${down} down`}`}
    >
      {checks.map((check) => (
        <span
          key={check.checked_at}
          title={`${STATE[check.state].label}, ${when(check.checked_at)}`}
          className={`size-2.5 rounded-full ${STATE[check.state].dot}`}
        />
      ))}
    </div>
  );
}

function SiteRow({
  site,
  busy,
  onChange,
  onCheck,
  onRemove,
}: {
  site: Website;
  busy: boolean;
  onChange: (change: { enabled?: boolean; every?: WebsiteEvery }) => void;
  onCheck: () => void;
  onRemove: () => void;
}) {
  const host = hostOf(site.url);
  const state = site.last ? STATE[site.last.state] : null;
  return (
    <li className="space-y-2 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <input
          id={`site-${site.id}`}
          type="checkbox"
          className="size-4 shrink-0"
          checked={site.enabled}
          disabled={busy}
          onChange={(event) => onChange({ enabled: event.target.checked })}
        />
        <label htmlFor={`site-${site.id}`} className="min-w-0 flex-1 font-medium break-words">
          {host}
          <span className="sr-only">, checked on a timer</span>
        </label>
        <Badge tone={state?.tone ?? "neutral"}>{state?.label ?? "Not checked yet"}</Badge>
        <select
          aria-label={`How often to check ${host}`}
          value={site.every}
          disabled={busy || !site.enabled}
          onChange={(event) => onChange({ every: Number(event.target.value) as WebsiteEvery })}
          className="min-h-10 rounded-md border bg-background px-2 text-sm"
        >
          {EVERY.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <Button variant="outline" disabled={busy} onClick={onCheck}>
          <RefreshCw aria-hidden="true" className={busy ? "animate-spin" : undefined} />
          Check now
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Remove ${host}`}
          disabled={busy}
          onClick={onRemove}
        >
          <X aria-hidden="true" />
        </Button>
      </div>
      {site.last ? (
        <Summary check={site.last} />
      ) : (
        <p className="text-sm text-muted-foreground">
          {site.enabled ? "Waiting for its first check." : "Unticked: not checked on the timer."}
        </p>
      )}
      <History checks={site.history} />
    </li>
  );
}

function SiteList() {
  const { refresh } = useSession();
  const { ready, problem: passkeyProblem } = usePasskeyReady();
  const [sites, setSites] = useState<Website[] | null>(null);
  const [address, setAddress] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const fail = useCallback(
    async (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "website"));
    },
    [refresh],
  );

  const load = useCallback(() => {
    api
      .websites()
      .then(({ sites }) => setSites(sites))
      .catch(fail);
  }, [fail]);

  // The timer runs in the runtime; the page only reads its record again each minute.
  useEffect(() => {
    load();
    const timer = window.setInterval(load, 60_000);
    return () => window.clearInterval(timer);
  }, [load]);

  function replace(updated: Website) {
    setSites(
      (current) => current?.map((site) => (site.id === updated.id ? updated : site)) ?? null,
    );
  }

  async function run(id: string, action: () => Promise<void>) {
    setBusy(id);
    setNotice(null);
    try {
      await action();
    } catch (caught) {
      await fail(caught);
    } finally {
      setBusy(null);
    }
  }

  /** Shown at once; the runtime's answer replaces it, and a refusal reloads the list. */
  async function applyChange(site: Website, change: { enabled?: boolean; every?: WebsiteEvery }) {
    replace({ ...site, ...change });
    setNotice(null);
    try {
      replace(await api.changeWebsite(site.id, change));
    } catch (caught) {
      await fail(caught);
      load();
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    await run("add", async () => {
      const { url, options } = await api.addWebsiteOptions(address.trim());
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      const added = await api.addWebsite(url, credential);
      setSites((current) => [...(current ?? []), added]);
      setAddress("");
    });
  }

  const ticked = sites?.filter((site) => site.enabled) ?? [];
  const down = ticked.filter((site) => site.last?.state === "down").length;

  return (
    <div className="space-y-4">
      <Card className="space-y-3" aria-labelledby="websites-heading">
        <CardTitle id="websites-heading">Your sites</CardTitle>
        <CardDescription>
          Ticked sites are checked on their timer while Syrion runs on this PC. Each check loads
          only the home page over https, signs in nowhere and follows no links. Unticking, the timer
          and removing work at once; adding a site needs your passkey.
        </CardDescription>
        {sites === null ? (
          !notice && <p className="text-sm text-muted-foreground">Loading…</p>
        ) : sites.length === 0 ? (
          <p className="text-sm text-muted-foreground">No sites yet. Add the first one below.</p>
        ) : (
          <>
            <p className="text-sm" role="status">
              {ticked.length === 0
                ? "No site is ticked."
                : `${plural(ticked.length, "ticked site", "ticked sites")}, ${down === 0 ? "none down" : `${down} down`}.`}
            </p>
            <ul className="divide-y">
              {sites.map((site) => (
                <SiteRow
                  key={site.id}
                  site={site}
                  busy={busy !== null}
                  onChange={(change) => void applyChange(site, change)}
                  onCheck={() =>
                    void run(site.id, async () => replace(await api.checkWebsite(site.id)))
                  }
                  onRemove={() =>
                    void run(site.id, async () => {
                      await api.removeWebsite(site.id);
                      setSites((current) => current?.filter((s) => s.id !== site.id) ?? null);
                    })
                  }
                />
              ))}
            </ul>
          </>
        )}
        {notice && (
          <p role="alert" className="text-sm text-danger-foreground">
            {notice}
          </p>
        )}
      </Card>

      <Card className="space-y-3" aria-labelledby="add-website-heading">
        <CardTitle id="add-website-heading">Add website</CardTitle>
        <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => void add(event)}>
          <div className="min-w-0 flex-1 space-y-1">
            <label htmlFor="website-address" className="text-sm font-medium">
              Address
            </label>
            <input
              id="website-address"
              type="text"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              placeholder="example.com"
              maxLength={270}
              value={address}
              onChange={(event) => setAddress(event.target.value)}
              className="block min-h-10 w-full rounded-md border bg-background px-3 font-mono text-sm"
            />
          </div>
          <Button type="submit" disabled={busy !== null || !ready || address.trim() === ""}>
            {busy === "add" ? "Waiting for your passkey…" : "Add with passkey"}
          </Button>
        </form>
        <CardDescription>
          Only https home pages, by name: no IP addresses, no other pages. Up to 20 sites.
        </CardDescription>
        {passkeyProblem && <CardDescription>{passkeyProblem}</CardDescription>}
      </Card>
    </div>
  );
}

/**
 * The Websites page (ADR-0039), on the PC only. A paired phone sees the sites in the brief.
 */
export function WebsiteList() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          The website list is on your PC&apos;s own dashboard. While the brief&apos;s Websites
          switch is on, Home shows how your sites are doing.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your websites">
      <SiteList />
    </RequireSession>
  );
}
