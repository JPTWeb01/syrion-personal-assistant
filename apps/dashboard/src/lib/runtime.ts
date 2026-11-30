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
export type Approval = Schemas["ApprovalResponse"];
export type ApprovalItem = Schemas["ApprovalItemModel"];
export type BundleOptions = Schemas["BundleOptionsResponse"];
export type ApproveResponse = Schemas["ApproveResponse"];
export type StopStatus = Schemas["StopStatusResponse"];
export type EngageResponse = Schemas["EngageResponse"];
export type ResumeOptions = Schemas["ResumeOptionsResponse"];
export type SystemStatus = Schemas["SystemStatusResponse"];
export type CloudUsage = Schemas["CloudUsageResponse"];
export type ModelUsage = Schemas["ModelUsageResponse"];
export type UsageTotals = Schemas["UsageTotals"];
export type Conversation = Schemas["ConversationResponse"];
export type ConversationDetail = Schemas["ConversationDetailResponse"];
export type ChatMessage = Schemas["MessageResponse"];
export type DeleteResponse = Schemas["DeleteResponse"];
export type Pairing = Schemas["PairingResponse"];
export type PairedDevice = Schemas["PairedResponse"];
export type RelayDevice = Schemas["DeviceResponse"];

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
  approvals: () => request<Approval[]>("GET", "/api/approvals"),
  approvalOptions: (items: ApprovalItem[]) =>
    request<BundleOptions>("POST", "/api/approvals/options", { items }),
  approve: (items: ApprovalItem[], credential: unknown) =>
    request<ApproveResponse>("POST", "/api/approvals/approve", { items, credential }),
  deny: (item: ApprovalItem, reason: string) =>
    request<void>("POST", `/api/approvals/${encodeURIComponent(item.approval_id)}/deny`, {
      operation_hash: item.operation_hash,
      reason,
    }),
  stopStatus: () => request<StopStatus>("GET", "/api/stop"),
  engageStop: (reason?: string) =>
    request<EngageResponse>("POST", "/api/stop", reason ? { reason } : {}),
  resumeOptions: () => request<ResumeOptions>("POST", "/api/stop/resume/options"),
  resume: (stop_id: string, credential: unknown) =>
    request<void>("POST", "/api/stop/resume", { stop_id, credential }),
  systemStatus: () => request<SystemStatus>("GET", "/api/system/status"),
  cloudUsage: () => request<CloudUsage>("GET", "/api/usage/cloud"),
  conversations: () => request<{ conversations: Conversation[] }>("GET", "/api/chat/conversations"),
  conversation: (id: string) =>
    request<ConversationDetail>("GET", `/api/chat/conversations/${encodeURIComponent(id)}`),
  deleteConversation: (id: string) =>
    request<DeleteResponse>("POST", `/api/chat/conversations/${encodeURIComponent(id)}/delete`),
  deleteAllConversations: () =>
    request<DeleteResponse>("POST", "/api/chat/conversations/delete-all", { confirm: true }),
  pairing: () => request<Pairing>("GET", "/api/relay/pairing"),
  startPairing: () => request<Pairing>("POST", "/api/relay/pairing"),
  pairingOptions: () => request<{ options: unknown }>("POST", "/api/relay/pairing/options"),
  confirmPairing: (code: string, credential: unknown) =>
    request<PairedDevice>("POST", "/api/relay/pairing/confirm", { code, credential }),
  cancelPairing: () => request<void>("POST", "/api/relay/pairing/cancel"),
  relayDevices: () => request<RelayDevice[]>("GET", "/api/relay/devices"),
  revokeRelayDevice: (id: string) =>
    request<void>("POST", `/api/relay/devices/${encodeURIComponent(id)}/revoke`),
};

/** The chat WebSocket (ADR-0020). The browser sends the session cookie and its Origin. */
export function chatSocketUrl(): string {
  const base = RUNTIME_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}/api/chat/ws`;
}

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

/** Refusals from the pairing endpoints. */
const PAIRING_MESSAGES: Record<string, string> = {
  relay_not_configured:
    "The relay isn't set up. Run `syrion relay setup` and `syrion relay enable`, then restart.",
  no_pairing: "No pairing is in progress. Start again.",
  wrong_state: "The pairing moved on or expired. Start again.",
  code_mismatch: "That code doesn't match the phone's. The pairing was cancelled for safety.",
  verification_failed: "Your passkey couldn't be verified. Try confirming again.",
  already_registered: "The phone's passkey is already registered.",
  not_found: "That device is no longer paired.",
};

/** Refusals from the approval endpoints, which reuse some codes with another meaning. */
const APPROVAL_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match these requests. Nothing was approved.",
  not_found: "A request on this card no longer exists. Reload the list.",
  hash_mismatch: "A request changed since it was shown. Reload the list and check it again.",
  expired: "A request on this card expired. Nothing was approved.",
  invalid_state: "A request on this card was already decided. Reload the list.",
  mixed_agents: "One card can only hold requests from one agent.",
  high_risk_bundled: "High-risk requests must be approved one at a time.",
  invalid_bundle: "Select between 1 and 10 requests.",
  stopped: "The emergency stop is on. Nothing can be approved until you resume.",
};

/** Refusals from the emergency stop endpoints. */
const STOP_MESSAGES: Record<string, string> = {
  verification_failed: "The passkey signature didn't match this stop. Syrion is still stopped.",
  not_stopped: "Syrion isn't stopped any more.",
  stale_stop: "Syrion was stopped again since you started. Try resuming again.",
};

/** A sentence for the person, never the raw error. */
export function describeError(
  error: unknown,
  context: "approval" | "stop" | "pairing" | null = null,
): string {
  if (error instanceof ApiError) {
    const message =
      (context === "approval" && APPROVAL_MESSAGES[error.code]) ||
      (context === "stop" && STOP_MESSAGES[error.code]) ||
      (context === "pairing" && PAIRING_MESSAGES[error.code]) ||
      MESSAGES[error.code];
    return message ?? `The runtime refused (${error.code}).`;
  }
  if (error instanceof DOMException && error.name === "NotAllowedError")
    return "The passkey prompt was cancelled or timed out.";
  if (error instanceof Error && error.name === "WebAuthnError") return error.message;
  return "Can't reach the runtime. Is it running?";
}
