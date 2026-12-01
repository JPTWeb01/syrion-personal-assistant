"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { useCallback, useEffect, useState } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { ApiError, api, describeError, type Source } from "@/lib/runtime";

/**
 * Settings -> Sources (ADR-0029). Off takes effect at once and needs only the session; on needs a
 * passkey, because it gives Syrion back the authority to read or send.
 */
export function Sources() {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const [sources, setSources] = useState<Source[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .sources()
      .then(setSources)
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  useEffect(load, [load]);

  async function toggle(source: Source) {
    setBusy(source.name);
    setNotice(null);
    try {
      if (source.enabled) {
        await api.disableSource(source.name);
      } else {
        const { options } = await api.sourceEnableOptions(source.name);
        const credential = await startAuthentication({
          optionsJSON: options as unknown as Parameters<
            typeof startAuthentication
          >[0]["optionsJSON"],
        });
        await api.enableSource(source.name, credential);
      }
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setNotice(describeError(caught, "source"));
    } finally {
      setBusy(null);
      load();
    }
  }

  return (
    <Card className="space-y-3" aria-labelledby="sources-heading">
      <CardTitle id="sources-heading">Sources</CardTitle>
      <CardDescription>
        Switch off what Syrion may read or send to. Off works at once; switching back on asks for
        your passkey. A switched-off cloud provider isn&apos;t offered in Chat.
      </CardDescription>
      {sources === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <ul className="divide-y">
          {sources.map((source) => (
            <li key={source.name} className="flex flex-wrap items-center gap-3 py-3">
              <div className="min-w-0 flex-1">
                <p className="flex items-center gap-2 font-medium">
                  {source.label}
                  <Badge tone={source.enabled ? "success" : "neutral"}>
                    {source.enabled ? "On" : "Off"}
                  </Badge>
                </p>
                <p className="text-sm text-muted-foreground">{source.description}</p>
              </div>
              <Button
                variant={source.enabled ? "outline" : "primary"}
                role="switch"
                aria-checked={source.enabled}
                aria-label={`${source.label}: ${source.enabled ? "on" : "off"}`}
                disabled={busy !== null || (!source.enabled && !ready)}
                onClick={() => void toggle(source)}
              >
                {busy === source.name
                  ? source.enabled
                    ? "Switching off…"
                    : "Waiting for your passkey…"
                  : source.enabled
                    ? "Switch off"
                    : "Switch on with passkey"}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {problem && <CardDescription>{problem}</CardDescription>}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
