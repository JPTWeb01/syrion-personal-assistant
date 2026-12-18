"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { useCallback, useEffect, useMemo, useState } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { RequireSession, useSession } from "@/components/session";
import { useMode } from "@/lib/mode";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import {
  ApiError,
  api,
  describeError,
  type AppBrowser,
  type AppKind,
  type AppShortcut,
  type AppsStatus,
} from "@/lib/runtime";

const FIELD = "min-h-10 w-full rounded-md border bg-background px-2";
const SHOWN = 8;

const KIND_LABEL: Record<AppKind, string> = {
  app: "App",
  site: "Website",
  file: "File",
  folder: "Folder",
};

/** The last part of a path, without its extension: a name to say when none is typed. */
function spokenName(path: string): string {
  const last = path
    .trim()
    .replace(/^"|"$/g, "")
    .replace(/[\\/]+$/, "")
    .split(/[\\/]/)
    .pop();
  return (last ?? "").replace(/\.[A-Za-z0-9]{1,5}$/, "").slice(0, 40);
}

/** The Macro settings page: on the PC only, behind a session, like Websites. */
export function Macros() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Macro settings are on your PC&apos;s own dashboard. Apps open only from Chat on the PC.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="your macros">
      <AppsSettings />
    </RequireSession>
  );
}

/**
 * Macro settings (ADR-0057): the apps and websites Chat opens when the owner says "open" and a
 * name. Adding one needs a passkey; removing one and choosing the browser don't, since they only
 * take permission away or pick among the browsers already installed. On the PC only.
 */
export function AppsSettings() {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const [status, setStatus] = useState<AppsStatus | null>(null);
  const [shortcuts, setShortcuts] = useState<AppShortcut[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [path, setPath] = useState("");
  const [pathName, setPathName] = useState("");
  const [filePath, setFilePath] = useState("");
  const [fileName, setFileName] = useState("");
  const [siteName, setSiteName] = useState("");
  const [url, setUrl] = useState("");

  const load = useCallback(() => {
    api
      .apps()
      .then(setStatus)
      .catch((error: unknown) => setNotice(describeError(error, "apps")));
  }, []);

  useEffect(load, [load]);

  useEffect(() => {
    api
      .appShortcuts()
      .then(({ shortcuts }) => setShortcuts(shortcuts))
      .catch(() => setShortcuts([]));
  }, []);

  const listed = useMemo(
    () => new Set((status?.apps ?? []).map((app) => app.name.toLowerCase())),
    [status],
  );

  const matches = useMemo(() => {
    const words = search.trim().toLowerCase();
    if (!shortcuts || words === "") return [];
    return shortcuts
      .filter((shortcut) => shortcut.name.toLowerCase().includes(words))
      .slice(0, SHOWN);
  }, [shortcuts, search]);

  async function run(key: string, action: () => Promise<string | null>) {
    setBusy(key);
    setNotice(null);
    setDone(null);
    try {
      setDone(await action());
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "apps"));
    } finally {
      setBusy(null);
      load();
    }
  }

  /** Asks the runtime for a prompt naming exactly this entry, then signs it with a passkey. */
  function add(key: string, name: string, kind: AppKind, target: string, after: () => void) {
    return run(key, async () => {
      const { app, options } = await api.addAppOptions(name, kind, target);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.addApp(name, kind, target, credential);
      after();
      return `Added ${app.name}. Say "open ${app.name}" in Chat.`;
    });
  }

  function remove(name: string) {
    return run(`remove:${name}`, async () => {
      await api.removeApp(name);
      return `Removed ${name}.`;
    });
  }

  function choose(browser: AppBrowser) {
    return run("browser", async () => {
      await api.setAppBrowser(browser);
      return null;
    });
  }

  const adding = !ready || busy !== null;
  const waiting = (key: string, label: string) =>
    busy === key ? "Waiting for your passkey…" : label;

  return (
    <Card className="space-y-4" aria-labelledby="apps-heading">
      <CardTitle id="apps-heading">Open by name</CardTitle>
      <CardDescription>
        Apps, websites, files and folders Chat opens when you say &quot;open&quot; and the name,
        like &quot;open VS Code&quot;, &quot;open YouTube&quot; or &quot;open budget&quot;. Only
        these open, only from this PC&apos;s dashboard, and never while the emergency stop is on.
        Adding one needs your passkey.
      </CardDescription>

      {status === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : status.apps.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing on the list yet.</p>
      ) : (
        <ul className="divide-y" aria-label="Your apps list">
          {status.apps.map((app) => (
            <li key={app.name} className="flex flex-wrap items-center gap-3 py-3">
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2 font-medium">
                  {app.name}
                  <Badge>{KIND_LABEL[app.kind]}</Badge>
                  {!app.found && <Badge tone="warning">Not found</Badge>}
                </p>
                <p className="truncate text-sm text-muted-foreground" title={app.target}>
                  {app.target}
                </p>
              </div>
              <Button
                variant="outline"
                disabled={busy !== null}
                aria-label={`Remove ${app.name}`}
                onClick={() => void remove(app.name)}
              >
                {busy === `remove:${app.name}` ? "Removing…" : "Remove"}
              </Button>
            </li>
          ))}
        </ul>
      )}

      {status && (
        <label className="block max-w-sm space-y-1 text-sm">
          <span className="block font-medium">Open websites in</span>
          <select
            value={status.browser}
            disabled={busy !== null}
            onChange={(event) => void choose(event.target.value as AppBrowser)}
            className={FIELD}
          >
            {status.browsers.map((browser) => (
              <option key={browser.id} value={browser.id}>
                {browser.label}
              </option>
            ))}
          </select>
        </label>
      )}

      <section className="space-y-2 rounded-md border p-3" aria-labelledby="apps-start-menu">
        <h3 id="apps-start-menu" className="font-medium">
          Add an app from the Start menu
        </h3>
        <label className="block space-y-1 text-sm">
          <span className="block">Search your Start menu</span>
          <input
            value={search}
            maxLength={80}
            placeholder="Code, Chrome, Spotify…"
            onChange={(event) => setSearch(event.target.value)}
            className={FIELD}
          />
        </label>
        {shortcuts === null && <p className="text-sm text-muted-foreground">Loading…</p>}
        {search.trim() !== "" && shortcuts !== null && matches.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No shortcut matches. Paste the program&apos;s path below instead.
          </p>
        )}
        {matches.length > 0 && (
          <ul className="divide-y text-sm">
            {matches.map((shortcut) => {
              const on = listed.has(shortcut.name.toLowerCase());
              return (
                <li key={shortcut.path} className="flex flex-wrap items-center gap-3 py-2">
                  <span className="min-w-0 flex-1 truncate" title={shortcut.path}>
                    {shortcut.name}
                  </span>
                  <Button
                    variant={on ? "outline" : "primary"}
                    disabled={adding || on}
                    aria-label={`Add ${shortcut.name}`}
                    onClick={() =>
                      void add(`lnk:${shortcut.path}`, shortcut.name, "app", shortcut.path, () =>
                        setSearch(""),
                      )
                    }
                  >
                    {on ? "On the list" : waiting(`lnk:${shortcut.path}`, "Add with passkey")}
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <form
        className="space-y-2 rounded-md border p-3"
        aria-labelledby="apps-path"
        onSubmit={(event) => {
          event.preventDefault();
          const name = pathName.trim() || spokenName(path);
          void add("path", name, "app", path, () => {
            setPath("");
            setPathName("");
          });
        }}
      >
        <h3 id="apps-path" className="font-medium">
          Add a program by its path
        </h3>
        <label className="block space-y-1 text-sm">
          <span className="block">Path to the .exe or .lnk</span>
          <input
            value={path}
            maxLength={1024}
            placeholder="C:\Program Files\App\App.exe"
            onChange={(event) => setPath(event.target.value)}
            className={FIELD}
          />
          <span className="block text-muted-foreground">
            In File Explorer, right-click the program and pick &quot;Copy as path&quot;.
          </span>
        </label>
        <label className="block space-y-1 text-sm">
          <span className="block">Name you&apos;ll say</span>
          <input
            value={pathName}
            maxLength={40}
            placeholder="Taken from the file name if left empty"
            onChange={(event) => setPathName(event.target.value)}
            className={FIELD}
          />
        </label>
        <Button type="submit" disabled={adding || path.trim() === ""}>
          {waiting("path", "Add with passkey")}
        </Button>
      </form>

      <form
        className="space-y-2 rounded-md border p-3"
        aria-labelledby="apps-file"
        onSubmit={(event) => {
          event.preventDefault();
          const name = fileName.trim() || spokenName(filePath);
          void add("file", name, "file", filePath, () => {
            setFilePath("");
            setFileName("");
          });
        }}
      >
        <h3 id="apps-file" className="font-medium">
          Add a file or folder
        </h3>
        <label className="block space-y-1 text-sm">
          <span className="block">Path to the file or folder</span>
          <input
            value={filePath}
            maxLength={1024}
            placeholder="C:\Users\you\Documents\Budget.xlsx"
            onChange={(event) => setFilePath(event.target.value)}
            className={FIELD}
          />
          <span className="block text-muted-foreground">
            Documents, pictures, music and videos open in their usual program, and folders in File
            Explorer. Files that can run code, like .bat or .ps1, can&apos;t be added.
          </span>
        </label>
        <label className="block space-y-1 text-sm">
          <span className="block">Name you&apos;ll say</span>
          <input
            value={fileName}
            maxLength={40}
            placeholder="Taken from the file name if left empty"
            onChange={(event) => setFileName(event.target.value)}
            className={FIELD}
          />
        </label>
        <Button type="submit" disabled={adding || filePath.trim() === ""}>
          {waiting("file", "Add with passkey")}
        </Button>
      </form>

      <form
        className="space-y-2 rounded-md border p-3"
        aria-labelledby="apps-site"
        onSubmit={(event) => {
          event.preventDefault();
          void add("site", siteName.trim(), "site", url, () => {
            setSiteName("");
            setUrl("");
          });
        }}
      >
        <h3 id="apps-site" className="font-medium">
          Add a website
        </h3>
        <label className="block space-y-1 text-sm">
          <span className="block">Name you&apos;ll say</span>
          <input
            value={siteName}
            maxLength={40}
            placeholder="YouTube"
            onChange={(event) => setSiteName(event.target.value)}
            className={FIELD}
          />
        </label>
        <label className="block space-y-1 text-sm">
          <span className="block">Address</span>
          <input
            value={url}
            maxLength={2048}
            placeholder="youtube.com"
            inputMode="url"
            onChange={(event) => setUrl(event.target.value)}
            className={FIELD}
          />
        </label>
        <Button type="submit" disabled={adding || siteName.trim() === "" || url.trim() === ""}>
          {waiting("site", "Add with passkey")}
        </Button>
      </form>

      {problem && <CardDescription>{problem}</CardDescription>}
      {done && (
        <p role="status" className="text-sm">
          {done}
        </p>
      )}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
