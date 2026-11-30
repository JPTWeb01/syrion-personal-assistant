"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";

import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import { useLinkView } from "@/lib/relay/link";
import { ApiError, api, type SessionResponse } from "@/lib/runtime";

export type SessionState =
  | { kind: "checking" }
  | { kind: "signed-in"; session: SessionResponse }
  | { kind: "signed-out" }
  | { kind: "offline" }
  /** Remote only: this browser holds no pairing. */
  | { kind: "unpaired" }
  /** Remote only: the relay no longer knows this phone (revoked on the PC). */
  | { kind: "unknown-device" };

type SessionContextValue = {
  state: SessionState;
  refresh: () => Promise<void>;
  signOut: () => Promise<void>;
};

const SessionContext = createContext<SessionContextValue | null>(null);

/** Re-check often enough that an idle or revoked session disappears from the screen promptly. */
const CHECK_MS = 60_000;

export function SessionProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>({ kind: "checking" });

  const refresh = useCallback(async () => {
    try {
      setState({ kind: "signed-in", session: await api.session() });
    } catch (error) {
      if (error instanceof ApiError && error.code === "not_paired") setState({ kind: "unpaired" });
      else setState(error instanceof ApiError ? { kind: "signed-out" } : { kind: "offline" });
    }
  }, []);

  const signOut = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setState({ kind: "signed-out" });
    }
  }, []);

  useEffect(() => {
    // Fetching the session is the external system this effect syncs with.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void refresh();
    const timer = window.setInterval(() => void refresh(), CHECK_MS);
    return () => window.clearInterval(timer);
  }, [refresh]);

  // On the relay's origin the link notices first when the session ends or the phone is revoked.
  const ended = useLinkView()?.ended ?? null;
  const shown = useMemo<SessionState>(() => {
    if (state.kind !== "signed-in" || ended === null) return state;
    return ended === "unknown_device" ? { kind: "unknown-device" } : { kind: "signed-out" };
  }, [state, ended]);

  const value = useMemo(() => ({ state: shown, refresh, signOut }), [shown, refresh, signOut]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession needs a SessionProvider");
  return value;
}

/** Sign-in state and sign-out, for the header. */
export function SessionMenu() {
  const { state, signOut } = useSession();
  const pathname = usePathname();
  if (state.kind === "signed-in")
    return (
      <div className="flex items-center gap-2">
        <span className="hidden text-sm text-muted-foreground sm:inline">
          {state.session.passkey_label}
        </span>
        <Button variant="outline" onClick={() => void signOut()}>
          Sign out
        </Button>
      </div>
    );
  if (state.kind === "signed-out" && pathname !== "/login/")
    return (
      <Link
        href={`/login/?next=${encodeURIComponent(pathname)}`}
        className="text-sm font-medium underline-offset-4 hover:underline"
      >
        Sign in
      </Link>
    );
  return null;
}

/** Shows its children only to a signed-in owner; everyone else gets a way to sign in. */
export function RequireSession({ children, what }: { children: ReactNode; what: string }) {
  const { state } = useSession();
  const pathname = usePathname();
  const mode = useMode();
  if (state.kind === "signed-in") return <>{children}</>;
  return (
    <Card role="status" className="space-y-2">
      {state.kind === "checking" && <CardDescription>Checking your session…</CardDescription>}
      {state.kind === "offline" && mode === "remote" && (
        <>
          <CardTitle>Can&apos;t reach the relay</CardTitle>
          <CardDescription>Check your connection, then reload to see {what}.</CardDescription>
        </>
      )}
      {state.kind === "unpaired" && (
        <>
          <CardTitle>This phone isn&apos;t paired</CardTitle>
          <CardDescription>
            On your PC, open the dashboard&apos;s Settings, choose <strong>Pair a phone</strong> and
            scan the code with this phone.
          </CardDescription>
        </>
      )}
      {state.kind === "unknown-device" && (
        <>
          <CardTitle>This phone was unpaired</CardTitle>
          <CardDescription>
            The relay no longer knows this phone. Forget it in Settings here, then pair it again
            from your PC.
          </CardDescription>
          <Link
            href="/settings/"
            className="font-medium text-foreground underline underline-offset-4"
          >
            Open Settings
          </Link>
        </>
      )}
      {state.kind === "offline" && mode !== "remote" && (
        <>
          <CardTitle>Runtime offline</CardTitle>
          <CardDescription>
            Start the runtime on this PC to see {what}: <code>uv run syrion-runtime</code>.
          </CardDescription>
        </>
      )}
      {state.kind === "signed-out" && (
        <>
          <CardTitle>Sign in to see {what}</CardTitle>
          <CardDescription>
            <Link
              href={`/login/?next=${encodeURIComponent(pathname)}`}
              className="font-medium text-foreground underline underline-offset-4"
            >
              Sign in with your passkey
            </Link>
          </CardDescription>
        </>
      )}
    </Card>
  );
}
