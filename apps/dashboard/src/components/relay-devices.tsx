"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import qrcode from "qrcode-generator";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { ApiError, api, describeError, type Pairing, type RelayDevice } from "@/lib/runtime";

const DATE = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const when = (ts: number) => DATE.format(new Date(ts * 1000));

/** The QR code as SVG squares. Its URL holds the pairing secret: shown here, nowhere else. */
function PairingCode({ url }: { url: string }) {
  const cells = useMemo(() => {
    const code = qrcode(0, "M");
    code.addData(url, "Byte");
    code.make();
    const count = code.getModuleCount();
    const dark: string[] = [];
    for (let row = 0; row < count; row++)
      for (let col = 0; col < count; col++)
        if (code.isDark(row, col)) dark.push(`M${col} ${row}h1v1h-1z`);
    return { count, path: dark.join("") };
  }, [url]);
  const size = cells.count + 8; // a quiet zone of four modules on each side
  return (
    <svg
      role="img"
      aria-label="Pairing QR code: scan it with the phone"
      viewBox={`-4 -4 ${size} ${size}`}
      className="size-56 rounded-md bg-white"
      shapeRendering="crispEdges"
    >
      <path d={cells.path} fill="#000" />
    </svg>
  );
}

export function RelayDevices() {
  const [devices, setDevices] = useState<RelayDevice[] | null>(null);
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [configured, setConfigured] = useState(true);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setDevices(await api.relayDevices());
      setPairing(await api.pairing());
      setConfigured(true);
    } catch (caught) {
      if (caught instanceof ApiError && caught.code === "relay_not_configured")
        setConfigured(false);
      else setError(describeError(caught, "pairing"));
    }
  }, []);

  useEffect(() => {
    // Loading the list is the external system this effect syncs with.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  // While a pairing is open, follow it: the phone answers through the relay.
  const open = pairing?.state === "waiting" || pairing?.state === "confirm";
  useEffect(() => {
    if (!open) return;
    const timer = window.setInterval(() => {
      api
        .pairing()
        .then(setPairing)
        .catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [open]);

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await action();
    } catch (caught) {
      setError(describeError(caught, "pairing"));
      await load();
    } finally {
      setBusy(false);
    }
  }

  const start = () =>
    act(async () => {
      setCode("");
      setPairing(await api.startPairing());
    });

  const cancel = () =>
    act(async () => {
      await api.cancelPairing();
      setPairing(await api.pairing());
    });

  const confirm = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      // The local passkey signs over both public keys, so a swapped key can't be confirmed.
      const { options } = await api.pairingOptions();
      const credential = await startAuthentication({
        optionsJSON: options as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      const paired = await api.confirmPairing(code, credential);
      setMessage(`Paired “${paired.label}”.`);
      setCode("");
      await load();
    });
  };

  const revoke = (device: RelayDevice) =>
    act(async () => {
      setConfirming(null);
      await api.revokeRelayDevice(device.id);
      setMessage(`Unpaired “${device.label}”. Its passkey was revoked too.`);
      await load();
    });

  return (
    <Card className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle>Paired phones</CardTitle>
        {configured && !open && (
          <Button variant="outline" onClick={() => void start()} disabled={busy}>
            Pair a phone
          </Button>
        )}
      </div>
      <CardDescription>
        A paired phone reaches Syrion through the relay, end-to-end encrypted. It can chat, see the
        status, stop Syrion, and approve with its own passkey.
      </CardDescription>
      {!configured && (
        <p className="text-sm">
          The relay isn&apos;t set up. On this PC run{" "}
          <code className="font-mono">uv run syrion relay setup</code> and{" "}
          <code className="font-mono">uv run syrion relay enable</code>, then restart the runtime.
        </p>
      )}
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
      {pairing?.state === "waiting" && pairing.url && (
        <div className="flex flex-col items-start gap-3 rounded-md border p-4 sm:flex-row">
          <PairingCode url={pairing.url} />
          <div className="space-y-2 text-sm">
            <p>Scan this with the phone&apos;s camera. It works once, for ten minutes.</p>
            <p className="text-muted-foreground">
              Don&apos;t share or screenshot it: anyone who scans it can ask to pair.
            </p>
            <Button variant="ghost" onClick={() => void cancel()} disabled={busy}>
              Cancel
            </Button>
          </div>
        </div>
      )}
      {pairing?.state === "confirm" && (
        <form onSubmit={confirm} className="space-y-3 rounded-md border p-4">
          <p className="text-sm">
            “{pairing.label}” asked to pair. Type the six-digit code the phone shows, then confirm
            with your passkey. If the phone shows no code, cancel.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="pairing-code" className="sr-only">
              Code shown on the phone
            </label>
            <input
              id="pairing-code"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              required
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              className="min-h-10 w-32 rounded-md border bg-background px-3 font-mono tracking-widest"
            />
            <Button type="submit" disabled={busy || code.length !== 6}>
              Confirm with passkey
            </Button>
            <Button variant="ghost" onClick={() => void cancel()} disabled={busy}>
              Cancel
            </Button>
          </div>
        </form>
      )}
      {pairing?.state === "refused" && (
        <p role="status" className="text-sm">
          The last pairing was refused{pairing.reason ? ` (${pairing.reason})` : ""}. Nothing was
          paired.
        </p>
      )}
      {devices && devices.length > 0 && (
        <ul className="divide-y rounded-md border">
          {devices.map((device) => (
            <li
              key={device.id}
              className="flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium break-all">{device.label}</span>
                  <Badge>Paired</Badge>
                </div>
                <p className="text-xs text-muted-foreground">Paired {when(device.created_at)}</p>
              </div>
              {confirming === device.id ? (
                <div className="flex gap-2">
                  <Button variant="danger" onClick={() => void revoke(device)} disabled={busy}>
                    Unpair “{device.label}”
                  </Button>
                  <Button variant="ghost" onClick={() => setConfirming(null)}>
                    Cancel
                  </Button>
                </div>
              ) : (
                <Button variant="outline" onClick={() => setConfirming(device.id)}>
                  Unpair
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {devices && devices.length === 0 && configured && !open && (
        <p className="text-sm text-muted-foreground">No phones paired.</p>
      )}
    </Card>
  );
}
