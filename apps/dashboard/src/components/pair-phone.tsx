"use client";

import { browserSupportsWebAuthn, startRegistration } from "@simplewebauthn/browser";
import { KeyRound } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/errors";
import { useMode } from "@/lib/mode";
import { relay } from "@/lib/relay/client";
import {
  PairingSecret,
  b64url,
  b64urlDecode,
  deriveKeys,
  deviceId,
  newKeyPair,
  supportsX25519,
  type EnvelopeKeys,
} from "@/lib/relay/crypto";
import { savePhone } from "@/lib/relay/store";

const POLL_MS = 2_000;
const SECRET_BYTES = 16;
const HANDLE_BYTES = 32;

type Step =
  | { kind: "loading" }
  | { kind: "problem"; title: string; text: string }
  | { kind: "ready" }
  | { kind: "registering" }
  | { kind: "waiting" }
  | { kind: "code"; code: string }
  | { kind: "paired"; label: string }
  | { kind: "failed"; title: string; text: string };

type Fragment = { secret: Uint8Array; handle: Uint8Array };

/** `#<secret>.<user handle>` from the QR code. Never sent anywhere: fragments stay in the browser. */
function readFragment(hash: string): Fragment | null {
  const parts = hash.replace(/^#/, "").split(".");
  if (parts.length !== 2) return null;
  try {
    const secret = b64urlDecode(parts[0], 32);
    const handle = b64urlDecode(parts[1], 64);
    if (secret.length !== SECRET_BYTES || handle.length !== HANDLE_BYTES) return null;
    return { secret, handle };
  } catch {
    return null;
  }
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Pairing a phone (ADR-0025, ADR-0026), on the relay's origin. The phone makes an X25519 key that
 * can't be exported and a passkey bound to it, sends both sealed with the QR code's secret, and
 * shows the 6 digits the owner types on the PC. Only the derived envelope keys are kept, in
 * IndexedDB; the private key lives in this page's memory until pairing ends.
 */
export function PairPhone() {
  const mode = useMode();
  const [step, setStep] = useState<Step>({ kind: "loading" });
  const [label, setLabel] = useState("");
  const fragment = useRef<Fragment | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    if (mode !== "remote") return;
    // Read the secret once, then take it out of the address bar and the history.
    const found = fragment.current ?? readFragment(window.location.hash);
    if (window.location.hash)
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    fragment.current = found;
    let next: Step = { kind: "ready" };
    if (!found)
      next = {
        kind: "problem",
        title: "This link isn't a pairing code",
        text: "On your PC, open Settings, choose Pair a phone and scan the new QR code.",
      };
    else if (!window.isSecureContext || !browserSupportsWebAuthn())
      next = {
        kind: "problem",
        title: "This browser can't make passkeys",
        text: "Open the link in your phone's main browser, such as Safari or Chrome.",
      };
    void (async () => {
      if (next.kind === "ready" && !(await supportsX25519()))
        next = {
          kind: "problem",
          title: "This browser is too old to pair",
          text: "It can't make the encryption key pairing needs (X25519). Update it, or use another browser, then scan the code again.",
        };
      // Reading browser-only facts after hydration.
      if (alive.current) setStep(next);
    })();
  }, [mode]);

  async function pair(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const found = fragment.current;
    const name = label.trim();
    if (!found || !name) return;
    setStep({ kind: "registering" });
    try {
      const secret = await PairingSecret.from(found.secret);
      const { privateKey, publicKey } = await newKeyPair();
      const device = await deviceId(publicKey);
      const challenge = await secret.registrationChallenge(publicKey);
      const credential = await startRegistration({
        optionsJSON: {
          rp: { id: window.location.hostname, name: "Syrion" },
          user: { id: b64url(found.handle), name: "owner", displayName: "Syrion owner" },
          challenge: b64url(challenge),
          pubKeyCredParams: [
            { type: "public-key", alg: -7 },
            { type: "public-key", alg: -257 },
          ],
          timeout: 120_000,
          authenticatorSelection: {
            residentKey: "required",
            requireResidentKey: true,
            userVerification: "required",
          },
          attestation: "none",
        },
      });
      const request = await secret.seal("request", {
        v: 1,
        device_pub: b64url(publicKey),
        credential,
        label: name,
      });
      await relay.postPair(secret.pairId, request);
      if (!alive.current) return;
      setStep({ kind: "waiting" });

      let keys: EnvelopeKeys | null = null;
      while (alive.current) {
        await sleep(POLL_MS);
        const { reply } = await relay.readPair(secret.pairId);
        if (reply === null) continue;
        const message = await secret.open("reply", reply);
        if (message.stage === "refused") {
          setStep({
            kind: "failed",
            title: "Your PC refused this phone",
            text: "Its passkey or request couldn't be checked. Start a new pairing on your PC and scan the new code.",
          });
          return;
        }
        if (message.stage === "key" && keys === null) {
          // The PC names this phone from its key: if the names differ, the reply isn't for us.
          if (message.device !== device || typeof message.runtime_pub !== "string")
            throw new ApiError(400, "pair_mismatch");
          const runtimePublic = b64urlDecode(message.runtime_pub, 43);
          keys = await deriveKeys(privateKey, runtimePublic, { secret: secret.raw, device });
          setStep({ kind: "code", code: await secret.code(publicKey, runtimePublic) });
        } else if (message.stage === "paired" && keys !== null) {
          await savePhone({ device, label: name, keys, pairedAt: Date.now() });
          setStep({ kind: "paired", label: name });
          return;
        }
      }
    } catch (error) {
      if (!alive.current) return;
      if (error instanceof ApiError && error.code === "not_found")
        setStep({
          kind: "failed",
          title: "This pairing expired",
          text: "Pairing codes last 10 minutes. Start a new pairing on your PC and scan the new code.",
        });
      else if (error instanceof DOMException && error.name === "NotAllowedError")
        setStep({ kind: "ready" });
      else
        setStep({
          kind: "failed",
          title: "Pairing didn't finish",
          text:
            error instanceof ApiError
              ? `The relay refused (${error.code}). Start a new pairing on your PC.`
              : "Check this phone's connection, then start a new pairing on your PC.",
        });
    }
  }

  if (mode === null) return null;
  if (mode === "local")
    return (
      <Card className="max-w-md space-y-2" role="status">
        <CardTitle>Pair from your phone</CardTitle>
        <CardDescription>
          This page runs on your phone. On this PC, open Settings, choose{" "}
          <strong>Pair a phone</strong> and scan the QR code with your phone&apos;s camera.
        </CardDescription>
      </Card>
    );

  return (
    <Card className="max-w-md space-y-4">
      {step.kind === "loading" && <CardDescription>Checking this browser…</CardDescription>}

      {(step.kind === "problem" || step.kind === "failed") && (
        <div role="alert" className="space-y-2">
          <CardTitle>{step.title}</CardTitle>
          <CardDescription>{step.text}</CardDescription>
        </div>
      )}

      {(step.kind === "ready" || step.kind === "registering") && (
        <form className="space-y-4" onSubmit={(event) => void pair(event)}>
          <CardTitle>Pair this phone with your PC</CardTitle>
          <CardDescription>
            This phone makes its own passkey and encryption key. Neither can be copied out of it,
            and the relay never sees what you send.
          </CardDescription>
          <div className="space-y-1">
            <label htmlFor="phone-label" className="text-sm font-medium">
              Name for this phone
            </label>
            <input
              id="phone-label"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              required
              maxLength={64}
              placeholder="Pixel, iPhone…"
              className="block min-h-10 w-full rounded-md border bg-background px-3"
            />
          </div>
          <Button type="submit" disabled={step.kind === "registering" || !label.trim()}>
            <KeyRound aria-hidden="true" />
            {step.kind === "registering" ? "Waiting for your passkey…" : "Pair this phone"}
          </Button>
        </form>
      )}

      {step.kind === "waiting" && (
        <div role="status" className="space-y-2">
          <CardTitle>Waiting for your PC…</CardTitle>
          <CardDescription>
            Keep this page open. Your PC picks up the request within a few seconds while its
            dashboard shows the QR code.
          </CardDescription>
        </div>
      )}

      {step.kind === "code" && (
        <div role="status" className="space-y-3">
          <CardTitle>Type this code on your PC</CardTitle>
          <p
            className="font-mono text-4xl font-semibold tracking-[0.3em] tabular-nums"
            aria-label={`Code ${step.code.split("").join(" ")}`}
          >
            {step.code}
          </p>
          <CardDescription>
            Then confirm with your PC&apos;s passkey. Keep this page open until it says paired. If
            the PC shows a different code, cancel there: someone else may be pairing.
          </CardDescription>
        </div>
      )}

      {step.kind === "paired" && (
        <div role="status" className="space-y-3">
          <CardTitle>“{step.label}” is paired</CardTitle>
          <CardDescription>
            Sign in with the passkey this phone just made to chat, approve requests and stop Syrion
            from here.
          </CardDescription>
          <Link
            href="/login/?next=%2F"
            className="inline-flex min-h-10 items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground"
          >
            Sign in
          </Link>
        </div>
      )}
    </Card>
  );
}
