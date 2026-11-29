import type { components } from "@syrion/contracts/runtime";

export type HealthResponse = components["schemas"]["HealthResponse"];

/**
 * Base URL of the local runtime. Empty means same origin, which is how the runtime will serve the
 * built dashboard. During `next dev` set NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:8765 and start the
 * runtime with SYRION_ALLOWED_ORIGINS='["http://localhost:3000"]'.
 */
export const RUNTIME_URL = process.env.NEXT_PUBLIC_RUNTIME_URL ?? "";

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const response = await fetch(`${RUNTIME_URL}/api/health`, {
    signal: signal ?? null,
    cache: "no-store",
    credentials: "omit",
  });
  if (!response.ok) throw new Error(`Runtime returned ${response.status}`);
  return (await response.json()) as HealthResponse;
}
