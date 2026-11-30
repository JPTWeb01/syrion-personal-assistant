"use client";

import { Badge } from "@/components/ui/badge";
import { useLinkView } from "@/lib/relay/link";

/** Remote only: is the PC there, and is it stopped. From its last sealed status snapshot. */
export function PcSummary() {
  const view = useLinkView();
  if (!view) return <p className="text-sm text-muted-foreground">Sign in to see your PC.</p>;
  const { pc, status } = view;
  return (
    <div role="status" aria-live="polite" className="flex flex-wrap items-center gap-2 text-sm">
      {pc.kind === "checking" && <Badge>Checking your PC…</Badge>}
      {pc.kind === "online" && <Badge tone="success">PC online</Badge>}
      {pc.kind === "offline" && <Badge tone="danger">PC offline</Badge>}
      {pc.kind === "clock" && <Badge tone="warning">Phone clock is wrong</Badge>}
      {status?.stopped && <Badge tone="danger">Emergency stop on</Badge>}
      {pc.kind !== "checking" && pc.kind !== "clock" && pc.seenAt !== null && (
        <span className="text-muted-foreground">
          Checked in {new Date(pc.seenAt * 1000).toLocaleTimeString()}
        </span>
      )}
    </div>
  );
}
