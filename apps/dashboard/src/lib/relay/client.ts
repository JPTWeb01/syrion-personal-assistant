/**
 * The relay's browser API (services/relay, ADR-0024). Same origin only: the session cookie is
 * HttpOnly and `__Host-`, and every change carries the session's CSRF token in a header. The token
 * is kept in memory only, and fetched again with the session after a reload.
 */
import { ApiError } from "@/lib/errors";
import type { Envelope } from "@/lib/relay/crypto";

export type RelaySession = {
  passkey_id: string;
  created_at: number;
  expires_at: number;
  idle_expires_at: number;
  csrf_token: string;
};
export type Ceremony = { challenge_id: string; options: Record<string, unknown> };
export type OutboxPage = { envelopes: { id: number; envelope: unknown }[]; more: boolean };

let csrf: string | null = null;

async function call<T>(
  method: "GET" | "POST",
  path: string,
  body?: unknown,
  { changes = method === "POST" }: { changes?: boolean } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  const init: RequestInit = { method, cache: "no-store", credentials: "same-origin", headers };
  if (method === "POST") {
    headers["content-type"] = "application/json";
    init.body = JSON.stringify(body ?? {});
  }
  if (changes && csrf) headers["x-csrf-token"] = csrf;
  const response = await fetch(path, init);
  if (response.status === 204) return undefined as T;
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const code =
      payload && typeof payload === "object" && "error" in payload
        ? String((payload as { error: unknown }).error)
        : `http_${response.status}`;
    if (response.status === 401) csrf = null;
    throw new ApiError(response.status, code);
  }
  return payload as T;
}

function remember(session: RelaySession): RelaySession {
  csrf = session.csrf_token;
  return session;
}

const device = (id: string) => `device=${encodeURIComponent(id)}`;

export const relay = {
  session: async () => remember(await call<RelaySession>("GET", "/api/auth/session")),
  loginOptions: () => call<Ceremony>("POST", "/api/auth/login/options", {}, { changes: false }),
  loginVerify: async (challenge_id: string, credential: unknown) =>
    remember(
      await call<RelaySession>(
        "POST",
        "/api/auth/login/verify",
        { challenge_id, credential },
        { changes: false },
      ),
    ),
  logout: async () => {
    try {
      await call<void>("POST", "/api/auth/logout");
    } finally {
      csrf = null;
    }
  },
  postInbox: (envelope: Envelope) => call<{ id: number }>("POST", "/api/inbox", { envelope }),
  readOutbox: (id: string, after: number) =>
    call<OutboxPage>("GET", `/api/outbox?${device(id)}&after=${after}`),
  ackOutbox: (id: string, ids: number[]) =>
    call<{ deleted: number }>("POST", "/api/outbox/ack", { device: id, ids }),
  status: (id: string) => call<{ envelope: unknown }>("GET", `/api/status?${device(id)}`),
  // Pairing comes before any session: the sealed request and the reply are their own proof.
  postPair: (id: string, request: string) =>
    call<{ expires_in: number }>("POST", "/api/pair", { id, request }, { changes: false }),
  readPair: (id: string) =>
    call<{ reply: string | null }>("GET", `/api/pair?id=${encodeURIComponent(id)}`),
};
