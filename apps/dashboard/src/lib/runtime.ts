import type { components } from "@syrion/contracts/runtime";

type Schemas = components["schemas"];
export type HealthResponse = Schemas["HealthResponse"];
export type SessionResponse = Schemas["SessionResponse"];
export type PasskeyResponse = Schemas["PasskeyResponse"];
export type CeremonyResponse = Schemas["CeremonyResponse"];
export type AuditEvent = Schemas["AuditEventResponse"];
export type AuditPage = Schemas["AuditPageResponse"];
export type AuditVerify = Schemas["AuditVerifyResponse"];
export type RevokeResponse = Schemas["RevokeResponse"];

/**
 * Base URL of the local runtime. Empty means same origin: the runtime serves the built dashboard at
 * http://localhost:8765. Passkeys are bound to `localhost`, so during `next dev` open
 * http://localhost:3000, set NEXT_PUBLIC_RUNTIME_URL=http://localhost:8765 and start the runtime
 * with SYRION_ALLOWED_ORIGINS='["http://localhost:3000"]'.
 */
export const RUNTIME_URL = process.env.NEXT_PUBLIC_RUNTIME_URL ?? "";

/** A refusal from the runtime. `code` is the runtime's `{"error": code}`. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
    this.name = "ApiError";
  }
}

async function request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
  const init: RequestInit = {
    method,
    cache: "no-store",
    // The session cookie is HttpOnly: the browser sends it, scripts never see it.
    credentials: "include",
  };
  if (method === "POST") {
    init.headers = { "content-type": "application/json" };
    init.body = JSON.stringify(body ?? {});
  }
  const response = await fetch(`${RUNTIME_URL}${path}`, init);
  if (response.status === 204) return undefined as T;
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const code =
      payload && typeof payload === "object" && "error" in payload
        ? String((payload as { error: unknown }).error)
        : `http_${response.status}`;
    throw new ApiError(response.status, code);
  }
  return payload as T;
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const response = await fetch(`${RUNTIME_URL}/api/health`, {
    signal: signal ?? null,
    cache: "no-store",
    credentials: "omit",
  });
  if (!response.ok) throw new Error(`Runtime returned ${response.status}`);
  return (await response.json()) as HealthResponse;
}

export const api = {
  session: () => request<SessionResponse>("GET", "/api/auth/session"),
  logout: () => request<void>("POST", "/api/auth/logout"),
  loginOptions: () => request<CeremonyResponse>("POST", "/api/auth/login/options"),
  loginVerify: (challenge_id: string, credential: unknown) =>
    request<SessionResponse>("POST", "/api/auth/login/verify", { challenge_id, credential }),
  enrollOptions: (code: string) =>
    request<CeremonyResponse>("POST", "/api/auth/enroll/options", { code }),
  enrollVerify: (challenge_id: string, credential: unknown, label: string) =>
    request<PasskeyResponse>("POST", "/api/auth/enroll/verify", {
      challenge_id,
      credential,
      label,
    }),
  passkeys: () => request<PasskeyResponse[]>("GET", "/api/passkeys"),
  revokePasskey: (id: string) =>
    request<RevokeResponse>("POST", `/api/passkeys/${encodeURIComponent(id)}/revoke`),
  audit: (before?: number) =>
    request<AuditPage>("GET", `/api/audit?limit=50${before ? `&before=${before}` : ""}`),
  verifyAudit: () => request<AuditVerify>("GET", "/api/audit/verify"),
};

const MESSAGES: Record<string, string> = {
  invalid_code: "That code is wrong, used or expired. Run `syrion passkey enroll` for a new one.",
  invalid_challenge: "That attempt expired. Try again.",
  verification_failed: "The passkey could not be verified. Try again.",
  unknown_passkey: "This passkey isn't registered here, or it was revoked.",
  already_registered: "This passkey is already registered.",
  invalid_label: "Give the passkey a name of 1 to 64 characters.",
  rate_limited: "Too many failed attempts. Wait five minutes and try again.",
  last_passkey: "You can't revoke your only passkey here. Add another one first.",
  unauthenticated: "Your session ended. Sign in again.",
  not_found: "That passkey no longer exists or is already revoked.",
};

/** A sentence for the person, never the raw error. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError)
    return MESSAGES[error.code] ?? `The runtime refused (${error.code}).`;
  if (error instanceof DOMException && error.name === "NotAllowedError")
    return "The passkey prompt was cancelled or timed out.";
  if (error instanceof Error && error.name === "WebAuthnError") return error.message;
  return "Can't reach the runtime. Is it running?";
}
