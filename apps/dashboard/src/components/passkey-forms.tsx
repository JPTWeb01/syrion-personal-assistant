"use client";

import {
  browserSupportsWebAuthn,
  startAuthentication,
  startRegistration,
} from "@simplewebauthn/browser";
import { KeyRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { useSession } from "@/components/session";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { currentMode, useMode } from "@/lib/mode";
import { api, describeError } from "@/lib/runtime";

/** Only same-site paths: `next` must never send the owner to another origin after sign-in. */
export function safeNext(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.includes("\\"))
    // The audit log is only on the PC's dashboard; on the relay's origin go home.
    return currentMode() === "remote" ? "/" : "/audit/";
  return value;
}

/**
 * Whether this page can run a passkey ceremony. On this PC passkeys are bound to `localhost`; on
 * 127.0.0.1 the browser refuses them. On the relay's origin they need a secure (https) page. Until this has run (before hydration) the forms stay disabled, so an early
 * click can't submit the form natively and lose what was typed.
 */
export function usePasskeyReady(): { ready: boolean; problem: string | null } {
  const [state, setState] = useState<{ ready: boolean; problem: string | null }>({
    ready: false,
    problem: null,
  });
  useEffect(() => {
    // Reading browser-only facts after hydration.
    let problem: string | null = null;
    if (!browserSupportsWebAuthn()) problem = "This browser doesn't support passkeys.";
    else if (currentMode() === "remote") {
      if (!window.isSecureContext) problem = "Passkeys need this page to be opened over https.";
    } else if (window.location.hostname !== "localhost")
      problem = `Passkeys only work at http://localhost:${window.location.port || "8765"}.`;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setState({ ready: problem === null, problem });
  }, []);
  return state;
}

function Message({ error, children }: { error?: boolean; children: string }) {
  return (
    <p
      role={error ? "alert" : "status"}
      className={error ? "text-sm text-danger-foreground" : "text-sm"}
    >
      {children}
    </p>
  );
}

export function LoginForm() {
  const router = useRouter();
  const next = safeNext(useSearchParams().get("next"));
  const { refresh } = useSession();
  const { ready, problem: hostProblem } = usePasskeyReady();
  const mode = useMode();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function signIn() {
    setBusy(true);
    setError(null);
    try {
      const ceremony = await api.loginOptions();
      const credential = await startAuthentication({
        // The runtime builds these options with the webauthn library; the shape is the standard
        // PublicKeyCredentialRequestOptionsJSON.
        optionsJSON: ceremony.options as unknown as Parameters<
          typeof startAuthentication
        >[0]["optionsJSON"],
      });
      await api.loginVerify(ceremony.challenge_id, credential);
      await refresh();
      router.push(next);
    } catch (caught) {
      setError(describeError(caught));
      setBusy(false);
    }
  }

  return (
    <Card className="max-w-md space-y-4">
      <CardTitle>Sign in with your passkey</CardTitle>
      <CardDescription>
        Your device will ask for your PIN, fingerprint or face. Nothing is typed or stored here.
      </CardDescription>
      {hostProblem && <Message error>{hostProblem}</Message>}
      {error && <Message error>{error}</Message>}
      <Button onClick={() => void signIn()} disabled={busy || !ready}>
        <KeyRound aria-hidden="true" />
        {busy ? "Waiting for your passkey…" : "Sign in"}
      </Button>
      {mode === "remote" ? (
        <CardDescription>
          Use the passkey this phone made when you paired it. Not paired yet?{" "}
          <span className="font-medium text-foreground">
            Pair it from Settings on your PC&apos;s dashboard.
          </span>
        </CardDescription>
      ) : (
        <CardDescription>
          No passkey yet, or lost them all?{" "}
          <Link
            href="/enroll/"
            className="font-medium text-foreground underline underline-offset-4"
          >
            Add one with a code from this PC
          </Link>
          .
        </CardDescription>
      )}
    </Card>
  );
}

export function EnrollForm() {
  const { ready, problem: hostProblem } = usePasskeyReady();
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [added, setAdded] = useState<string | null>(null);

  async function enroll(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const ceremony = await api.enrollOptions(code);
      const credential = await startRegistration({
        optionsJSON: ceremony.options as unknown as Parameters<
          typeof startRegistration
        >[0]["optionsJSON"],
      });
      const passkey = await api.enrollVerify(ceremony.challenge_id, credential, label);
      setAdded(passkey.label);
      setCode("");
    } catch (caught) {
      setError(describeError(caught));
    } finally {
      setBusy(false);
    }
  }

  if (added)
    return (
      <Card className="max-w-md space-y-4" role="status">
        <CardTitle>Passkey “{added}” added</CardTitle>
        <CardDescription>
          Add a second passkey on another device too, so losing one doesn&apos;t lock you out.
        </CardDescription>
        <Link
          href="/login/"
          className="inline-flex min-h-10 items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground"
        >
          Sign in
        </Link>
      </Card>
    );

  return (
    <Card className="max-w-md">
      <form className="space-y-4" onSubmit={(event) => void enroll(event)}>
        <CardTitle>Add a passkey</CardTitle>
        <CardDescription>
          On this PC, run <code className="font-mono">uv run syrion passkey enroll</code> in{" "}
          <code className="font-mono">services/runtime</code>. It prints a code that works once, for
          10 minutes.
        </CardDescription>
        {hostProblem && <Message error>{hostProblem}</Message>}
        <div className="space-y-1">
          <label htmlFor="enroll-code" className="text-sm font-medium">
            One-time code
          </label>
          <input
            id="enroll-code"
            value={code}
            onChange={(event) => setCode(event.target.value)}
            required
            maxLength={32}
            autoComplete="one-time-code"
            autoCapitalize="characters"
            spellCheck={false}
            placeholder="XXXXX-XXXXX"
            className="block min-h-10 w-full rounded-md border bg-background px-3 font-mono tracking-wider"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="enroll-label" className="text-sm font-medium">
            Name for this passkey
          </label>
          <input
            id="enroll-label"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            required
            maxLength={64}
            placeholder="Laptop, phone, security key…"
            className="block min-h-10 w-full rounded-md border bg-background px-3"
          />
        </div>
        {error && <Message error>{error}</Message>}
        <Button type="submit" disabled={busy || !ready}>
          <KeyRound aria-hidden="true" />
          {busy ? "Waiting for your passkey…" : "Create passkey"}
        </Button>
      </form>
    </Card>
  );
}
