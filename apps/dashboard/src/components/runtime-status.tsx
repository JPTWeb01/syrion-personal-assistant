"use client";

import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { fetchHealth, type HealthResponse } from "@/lib/runtime";

type State =
  { kind: "checking" } | { kind: "online"; health: HealthResponse } | { kind: "offline" };

const POLL_MS = 15_000;

export function RuntimeStatus() {
  const [state, setState] = useState<State>({ kind: "checking" });

  useEffect(() => {
    let controller = new AbortController();
    const check = () => {
      controller.abort();
      controller = new AbortController();
      fetchHealth(controller.signal)
        .then((health) => setState({ kind: "online", health }))
        .catch((error: unknown) => {
          if (error instanceof DOMException && error.name === "AbortError") return;
          setState({ kind: "offline" });
        });
    };
    check();
    const timer = window.setInterval(check, POLL_MS);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, []);

  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2 text-sm">
      {state.kind === "checking" && <Badge>Checking runtime…</Badge>}
      {state.kind === "offline" && <Badge tone="danger">Runtime offline</Badge>}
      {state.kind === "online" && (
        <>
          <Badge tone={state.health.status === "ok" ? "success" : "warning"}>
            Runtime {state.health.status === "ok" ? "online" : "degraded"}
          </Badge>
          <span className="text-muted-foreground">v{state.health.version}</span>
        </>
      )}
    </div>
  );
}
