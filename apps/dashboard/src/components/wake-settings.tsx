"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import { useEffect, useState } from "react";

import { usePasskeyReady } from "@/components/passkey-forms";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { api, describeError, type WakeStatus } from "@/lib/runtime";

const STATE: Record<WakeStatus["state"], { label: string; tone: "success" | "neutral" }> = {
  off: { label: "Off", tone: "neutral" },
  listening: { label: "Listening for “Syrion”", tone: "success" },
  paused: { label: "Paused", tone: "neutral" },
  unavailable: { label: "Can't listen", tone: "neutral" },
};

/**
 * Settings -> Wake by voice (ADR-0058): with it on, "Syrion" said near the PC opens Chat with
 * Hands-free on, even with the dashboard closed. The runtime keeps Windows' default microphone
 * open, so turning it on needs a passkey; turning it off doesn't.
 */
export function WakeSettings() {
  const { ready, problem } = usePasskeyReady();
  const [status, setStatus] = useState<WakeStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const load = () =>
      api
        .wakeStatus()
        .then(setStatus)
        .catch((error: unknown) => setNotice(describeError(error, "wake")));
    void load();
    // The state follows Hands-free and the stop, so look again now and then.
    const timer = window.setInterval(() => void load(), 5000);
    return () => window.clearInterval(timer);
  }, []);

  async function turnOn() {
    setBusy(true);
    setNotice(null);
    try {
      const { options } = await api.wakeOnOptions();
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      setStatus(await api.wakeOn(credential));
    } catch (error) {
      setNotice(describeError(error, "wake"));
    } finally {
      setBusy(false);
    }
  }

  async function turnOff() {
    setBusy(true);
    setNotice(null);
    try {
      await api.wakeOff();
      setStatus(await api.wakeStatus());
    } catch (error) {
      setNotice(describeError(error, "wake"));
    } finally {
      setBusy(false);
    }
  }

  const state = status ? STATE[status.state] : null;
  return (
    <Card className="space-y-4" aria-labelledby="wake-heading">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle id="wake-heading">Wake by voice</CardTitle>
        {state && <Badge tone={state.tone}>{state.label}</Badge>}
      </div>
      <CardDescription>
        Say &quot;Syrion&quot; near this PC, even with the dashboard closed, and Chat opens in its
        own window with Hands-free on: Syrion greets you, then listens for your message. While this
        is on, Syrion keeps the PC&apos;s default microphone open and Windows shows it in use.
        Speech is checked on this PC for the name and never kept.
      </CardDescription>
      {status?.state === "paused" && (
        <p className="text-sm text-muted-foreground">
          Paused while Hands-free is on in Chat, during an emergency stop, or for a few seconds
          after Syrion woke.
        </p>
      )}
      {status?.state === "unavailable" && (
        <p className="text-sm text-muted-foreground">
          Syrion can&apos;t listen now: set up speech to text (Voice, above) and check that a
          microphone is plugged in. It tries the microphone again by itself.
        </p>
      )}
      {status &&
        (status.on ? (
          <Button variant="outline" disabled={busy} onClick={() => void turnOff()}>
            Turn off
          </Button>
        ) : (
          <div className="space-y-2">
            <Button disabled={busy || !ready} onClick={() => void turnOn()}>
              Turn on with your passkey
            </Button>
            {problem && <p className="text-sm text-muted-foreground">{problem}</p>}
          </div>
        ))}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
