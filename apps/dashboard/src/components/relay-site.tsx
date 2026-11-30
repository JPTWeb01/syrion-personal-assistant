"use client";

import { ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";

import { useSession } from "@/components/session";
import { api, type RelaySite } from "@/lib/runtime";

const CHECK_EVERY_MS = 60_000;

/**
 * On the PC: a warning when the relay's site doesn't match the deployed release, or couldn't be
 * checked (ADR-0027, T-03). While it shows, phones can't approve or resume. Nothing shows when
 * the relay isn't set up or the site matches.
 */
export function RelaySiteWarning() {
  const { state } = useSession();
  const signedIn = state.kind === "signed-in";
  const [site, setSite] = useState<RelaySite | null>(null);

  useEffect(() => {
    if (!signedIn) return;
    let cancelled = false;
    const load = () =>
      api
        .relaySite()
        .then((answer) => !cancelled && setSite(answer))
        .catch(() => !cancelled && setSite(null));
    void load();
    const timer = window.setInterval(() => void load(), CHECK_EVERY_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [signedIn]);

  if (!site || (site.state !== "mismatch" && site.state !== "unavailable")) return null;
  const mismatch = site.state === "mismatch";
  return (
    <section
      aria-labelledby="relay-site-heading"
      className="flex items-start gap-3 rounded-md border-2 border-danger-foreground bg-danger p-4 text-sm text-danger-foreground"
    >
      <ShieldAlert aria-hidden="true" className="mt-0.5 size-5 shrink-0" />
      <div className="min-w-0 space-y-1">
        <h2 id="relay-site-heading" className="font-semibold">
          {mismatch
            ? "The relay site doesn't match the release you deployed"
            : "The relay site couldn't be checked"}
        </h2>
        <p>
          Phones can&apos;t approve or resume until a check passes. Deny and the emergency stop
          still work. {mismatch ? "Redeploy from GitHub, then run `syrion relay check`." : ""}
        </p>
        {site.detail && <p className="break-words">Detail: {site.detail}</p>}
        {site.files.length > 0 && (
          <ul className="list-disc pl-5 font-mono text-xs break-all">
            {site.files.map((file) => (
              <li key={file}>{file}</li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
