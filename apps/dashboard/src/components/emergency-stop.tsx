"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { OctagonX, Play } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { ApiError, api, describeError, type StopStatus } from "@/lib/runtime";

/** A stop engaged from the PC (`syrion stop`) shows up here within this time. */
const CHECK_MS = 10_000;

type StopContextValue = {
  status: StopStatus | null;
  refresh: () => Promise<void>;
};

const StopContext = createContext<StopContextValue | null>(null);

/** Keeps the stop state for the header button and the banner, while signed in. */
export function StopProvider({ children }: { children: ReactNode }) {
  const { state } = useSession();
  const signedIn = state.kind === "signed-in";
  const [status, setStatus] = useState<StopStatus | null>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await api.stopStatus());
    } catch {
      setStatus(null); // signed out or offline: the session UI explains which
    }
  }, []);

  useEffect(() => {
    if (!signedIn) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setStatus(null);
      return;
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), CHECK_MS);
    return () => window.clearInterval(timer);
  }, [signedIn, refresh]);

  const value = useMemo(() => ({ status, refresh }), [status, refresh]);
  return <StopContext.Provider value={value}>{children}</StopContext.Provider>;
}

function useStop(): StopContextValue {
  const value = useContext(StopContext);
  if (!value) throw new Error("useStop needs a StopProvider");
  return value;
}

/**
 * The header's Stop button. One press, no confirmation: an emergency stop has to be fast, and it
 * only takes authority away. Undoing it needs a passkey.
 */
export function StopButton() {
  const { status, refresh } = useStop();
  const { refresh: refreshSession } = useSession();
  const [busy, setBusy] = useState(false);
  if (!status || status.stopped) return null;

  async function stop() {
    setBusy(true);
    try {
      await api.engageStop();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refreshSession();
    } finally {
      await refresh();
      setBusy(false);
    }
  }

  return (
    <Button variant="danger" onClick={() => void stop()} disabled={busy}>
      <OctagonX aria-hidden="true" />
      {busy ? "Stopping…" : "Stop"}
    </Button>
  );
}

const SOURCES: Record<string, string> = {
  cli: "the command line",
  dashboard: "the dashboard",
  tray: "the tray icon",
  hotkey: "the hotkey",
};

/** Shown on every page while stopped, with a passkey-signed Resume. */
export function StopBanner() {
  const { status, refresh } = useStop();
  const { refresh: refreshSession } = useSession();
  const { ready, problem } = usePasskeyReady();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!status?.stopped) return null;

  async function resume() {
    setBusy(true);
    setError(null);
    try {
      // The challenge names this stop, so the signature can't end a later one.
      const { stop_id, options } = await api.resumeOptions();
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.resume(stop_id, credential);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refreshSession();
      setError(describeError(caught, "stop"));
    } finally {
      await refresh();
      setBusy(false);
    }
  }

  const since = status.engaged_at ? new Date(status.engaged_at * 1000).toLocaleString() : "";
  return (
    <section
      aria-labelledby="stop-banner-title"
      className="border-b-2 border-danger-foreground bg-danger px-4 py-4 text-danger-foreground sm:px-6"
    >
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
        <div className="min-w-0 space-y-1">
          <h2 id="stop-banner-title" className="flex items-center gap-2 text-base font-semibold">
            <OctagonX aria-hidden="true" className="size-5 shrink-0" />
            Emergency stop is on
          </h2>
          <p className="text-sm">
            Stopped since {since}
            {status.source !== null && ` from ${SOURCES[status.source] ?? "an unknown source"}`}.
            Nothing can be proposed, approved or run. Pending requests were cancelled.
          </p>
          {status.reason && <p className="text-sm break-words">Reason: {status.reason}</p>}
          {status.in_flight.length > 0 && (
            <div className="text-sm">
              <p>Already running, could not be cancelled:</p>
              <ul className="list-disc pl-5">
                {status.in_flight.map((item) => (
                  <li key={item.approval_id} className="break-all">
                    <code className="font-mono">{item.tool}</code> for {item.agent_id}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {(error ?? problem) && (
            <p role="alert" className="text-sm font-medium">
              {error ?? problem}
            </p>
          )}
        </div>
        <Button
          variant="outline"
          className="shrink-0 border-danger-foreground text-foreground"
          onClick={() => void resume()}
          disabled={!ready || busy}
        >
          <Play aria-hidden="true" />
          {busy ? "Waiting for passkey…" : "Resume with passkey"}
        </Button>
      </div>
    </section>
  );
}
