"use client";

import { CloudOff, Clock, WifiOff } from "lucide-react";

import { useSession } from "@/components/session";
import { useLinkView, type LinkView } from "@/lib/relay/link";

function ago(seconds: number): string {
  if (seconds < 120) return "a minute ago";
  if (seconds < 7200) return `${Math.round(seconds / 60)} minutes ago`;
  if (seconds < 172_800) return `${Math.round(seconds / 3600)} hours ago`;
  return `${Math.round(seconds / 86_400)} days ago`;
}

function describe(view: LinkView): { icon: typeof WifiOff; title: string; text: string } | null {
  if (!view.relayReachable)
    return {
      icon: WifiOff,
      title: "Can't reach the relay",
      text: "Check this phone's connection. Syrion keeps trying.",
    };
  if (view.pc.kind === "clock")
    return {
      icon: Clock,
      title: "This phone's clock is wrong",
      text: "Set it to update automatically, then reload. Until then your PC refuses every request.",
    };
  if (view.pc.kind === "offline")
    return {
      icon: CloudOff,
      title: "Your PC is offline",
      text:
        (view.pc.seenAt === null
          ? "It hasn't checked in recently. "
          : `Last seen ${ago(Math.max(0, Math.floor(Date.now() / 1000) - view.pc.seenAt))}. `) +
        "What you send waits up to 5 minutes for it, then is dropped.",
    };
  return null;
}

/** Remote only: whether the PC is there to answer. Nothing on the PC's own dashboard. */
export function PcStatusBanner() {
  const view = useLinkView();
  const { state } = useSession();
  if (!view || view.ended || state.kind !== "signed-in") return null;
  const shown = describe(view);
  if (!shown) return null;
  const Icon = shown.icon;
  return (
    <section
      role="status"
      aria-labelledby="pc-status-title"
      className="border-b bg-muted px-4 py-3 sm:px-6"
    >
      <div className="mx-auto flex w-full max-w-6xl items-start gap-3">
        <Icon aria-hidden="true" className="mt-0.5 size-5 shrink-0" />
        <div className="min-w-0 space-y-0.5">
          <h2 id="pc-status-title" className="text-sm font-semibold">
            {shown.title}
          </h2>
          <p className="text-sm">{shown.text}</p>
        </div>
      </div>
    </section>
  );
}
