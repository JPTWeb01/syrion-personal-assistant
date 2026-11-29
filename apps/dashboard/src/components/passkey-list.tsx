"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { api, describeError, type PasskeyResponse } from "@/lib/runtime";

const DATE = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const when = (ts: number | null | undefined) => (ts ? DATE.format(new Date(ts * 1000)) : "never");

export function PasskeyList() {
  const { refresh } = useSession();
  const [passkeys, setPasskeys] = useState<PasskeyResponse[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setPasskeys(await api.passkeys());
    } catch (caught) {
      setError(describeError(caught));
    }
  }, []);

  useEffect(() => {
    // Loading the list is the external system this effect syncs with.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  async function revoke(passkey: PasskeyResponse) {
    setError(null);
    setConfirming(null);
    try {
      const result = await api.revokePasskey(passkey.id);
      setMessage(
        `Revoked “${passkey.label}”. Sessions ended: ${result.sessions_ended}.` +
          (passkey.current ? " You've been signed out." : ""),
      );
      if (passkey.current) await refresh();
      else await load();
    } catch (caught) {
      setError(describeError(caught));
    }
  }

  const active = passkeys?.filter((p) => p.revoked_at == null) ?? [];

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle>Passkeys</CardTitle>
        <Link href="/enroll/" className="text-sm font-medium underline-offset-4 hover:underline">
          Add a passkey
        </Link>
      </div>
      <CardDescription>
        Keep at least two, on different devices. If you lose them all, run{" "}
        <code className="font-mono">uv run syrion passkey enroll</code> on this PC.
      </CardDescription>
      {message && (
        <p role="status" className="text-sm">
          {message}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      {passkeys && (
        <ul className="divide-y rounded-md border">
          {passkeys.map((passkey) => (
            <li
              key={passkey.id}
              className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium break-all">{passkey.label}</span>
                  {passkey.current && <Badge tone="accent">This session</Badge>}
                  {passkey.revoked_at != null && <Badge tone="danger">Revoked</Badge>}
                </div>
                <p className="text-xs text-muted-foreground">
                  Added {when(passkey.created_at)} · last used {when(passkey.last_used_at)}
                </p>
              </div>
              {passkey.revoked_at == null &&
                (confirming === passkey.id ? (
                  <div className="flex gap-2">
                    <Button variant="danger" onClick={() => void revoke(passkey)}>
                      Revoke “{passkey.label}”
                    </Button>
                    <Button variant="ghost" onClick={() => setConfirming(null)}>
                      Cancel
                    </Button>
                  </div>
                ) : (
                  <Button
                    variant="outline"
                    onClick={() => setConfirming(passkey.id)}
                    disabled={active.length <= 1}
                    title={
                      active.length <= 1
                        ? "Add another passkey before revoking this one"
                        : undefined
                    }
                  >
                    Revoke
                  </Button>
                ))}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
