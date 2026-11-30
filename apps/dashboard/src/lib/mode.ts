import { useSyncExternalStore } from "react";

/**
 * One build, two modes (ADR-0026). Opened on this PC (localhost, 127.0.0.1 or [::1]) the dashboard
 * talks to the local runtime directly. Opened anywhere else, which can only be the relay's origin,
 * it is the remote dashboard: it signs in to the relay and talks to the PC through sealed envelopes.
 */
export type Mode = "local" | "remote";

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);

export function modeOf(hostname: string): Mode {
  return LOCAL_HOSTS.has(hostname) ? "local" : "remote";
}

/** The mode of this page. Outside a browser (the static build) it is local. */
export function currentMode(): Mode {
  return typeof window === "undefined" ? "local" : modeOf(window.location.hostname);
}

const subscribe = () => () => {};

/** The mode, or null while the static HTML hydrates, so nothing renders for the wrong mode. */
export function useMode(): Mode | null {
  return useSyncExternalStore(subscribe, currentMode, () => null);
}
