"use client";

import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";

import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { api, describeError, type SystemStatus } from "@/lib/runtime";

const POLL_MS = 10_000;
const GIB = 1024 ** 3;

function gib(bytes: number): string {
  return `${(bytes / GIB).toFixed(1)} GiB`;
}

type State =
  | { kind: "loading" }
  | { kind: "ready"; status: SystemStatus }
  | { kind: "error"; message: string };

function Reading({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="space-y-0.5">
      <dt className="text-xs font-medium tracking-wide text-muted-foreground uppercase">{label}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}

function Unavailable({ reason }: { reason: string | null | undefined }) {
  return (
    <span>
      <Badge tone="warning">Unavailable</Badge>
      {reason ? <span className="ml-2 text-muted-foreground">{reason}</span> : null}
    </span>
  );
}

function Readings({ status }: { status: SystemStatus }) {
  const { cpu, memory, disk, gpu, ollama, models } = status;
  return (
    <div className="space-y-4">
      <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Reading label="CPU">
          {cpu.available && cpu.percent != null && cpu.cores != null ? (
            `${Math.round(cpu.percent)}% in use, ${cpu.cores} logical cores`
          ) : (
            <Unavailable reason={cpu.reason} />
          )}
        </Reading>
        <Reading label="RAM">
          {memory.available && memory.available_bytes != null && memory.total_bytes != null ? (
            `${gib(memory.available_bytes)} free of ${gib(memory.total_bytes)}`
          ) : (
            <Unavailable reason={memory.reason} />
          )}
        </Reading>
        <Reading label="Disk (data folder)">
          {disk.available && disk.free_bytes != null && disk.total_bytes != null ? (
            `${gib(disk.free_bytes)} free of ${gib(disk.total_bytes)}`
          ) : (
            <Unavailable reason={disk.reason} />
          )}
        </Reading>
        {gpu.available && gpu.devices ? (
          gpu.devices.map((card) => (
            <Reading key={card.index} label={`GPU ${card.index}`}>
              <span className="block">{card.name}</span>
              <span className="block text-muted-foreground">
                VRAM {gib(card.memory_free_bytes)} free of {gib(card.memory_total_bytes)}
                {card.utilization_percent != null && `, load ${card.utilization_percent}%`}
                {card.temperature_c != null && `, ${card.temperature_c} °C`}
              </span>
            </Reading>
          ))
        ) : (
          <Reading label="GPU">
            <Unavailable reason={gpu.reason} />
          </Reading>
        )}
        <Reading label="Ollama">
          {ollama.reachable ? (
            <>
              <span className="block">{ollama.version ? `v${ollama.version}` : "Reachable"}</span>
              <span className="block text-muted-foreground">
                {ollama.loaded == null
                  ? "Loaded models unavailable"
                  : ollama.loaded.length === 0
                    ? "No model loaded"
                    : ollama.loaded.map((m) => `${m.name} (${gib(m.vram_bytes)})`).join(", ")}
              </span>
            </>
          ) : (
            <span>
              <Badge tone="danger">Not reachable</Badge>
              {ollama.detail ? (
                <span className="ml-2 text-muted-foreground">{ollama.detail}</span>
              ) : null}
            </span>
          )}
        </Reading>
      </dl>

      <div>
        <h3 className="mb-2 text-sm font-medium">Models</h3>
        <ul className="space-y-1.5 text-sm">
          {models.map((model) => (
            <li key={model.name} className="flex flex-wrap items-center gap-2">
              <span className="font-mono">{model.name}</span>
              {model.default && <Badge>default</Badge>}
              {model.cloud ? (
                // Runs elsewhere and uses nothing on this PC; each message needs approval.
                <>
                  <Badge>Cloud · {PROVIDER_LABELS[model.provider] ?? model.provider}</Badge>
                  {model.installed ? (
                    <Badge tone="success">API key set</Badge>
                  ) : (
                    <Badge tone="warning">No API key</Badge>
                  )}
                </>
              ) : model.loaded ? (
                <Badge tone="success">Loaded</Badge>
              ) : model.fits ? (
                <Badge tone="success">Fits now</Badge>
              ) : (
                <Badge tone="warning">Doesn&apos;t fit now</Badge>
              )}
              {!model.cloud && model.installed === false && (
                <Badge tone="warning">Not installed</Badge>
              )}
              {!model.cloud && !model.fits && (
                <span className="text-muted-foreground">{model.reason}</span>
              )}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

const PROVIDER_LABELS: Record<string, string> = { groq: "Groq", gemini: "Gemini" };

/** Live readings from this PC. Signed-in only: the runtime refuses without a session. */
export function SystemStatusPanel() {
  const { state: session } = useSession();
  const signedIn = session.kind === "signed-in";
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    if (!signedIn) return;
    let cancelled = false;
    const load = () => {
      api
        .systemStatus()
        .then((status) => !cancelled && setState({ kind: "ready", status }))
        .catch(
          (error: unknown) =>
            !cancelled && setState({ kind: "error", message: describeError(error) }),
        );
    };
    load();
    const timer = window.setInterval(load, POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [signedIn]);

  if (!signedIn)
    return (
      <p className="text-sm text-muted-foreground">
        <Link href="/login/?next=%2F" className="font-medium text-foreground underline">
          Sign in
        </Link>{" "}
        to see this PC&apos;s readings.
      </p>
    );
  return (
    <div role="status" aria-live="polite">
      {state.kind === "loading" && <p className="text-sm text-muted-foreground">Reading…</p>}
      {state.kind === "error" && (
        <p className="text-sm">
          <Badge tone="danger">Unavailable</Badge>
          <span className="ml-2 text-muted-foreground">{state.message}</span>
        </p>
      )}
      {state.kind === "ready" && <Readings status={state.status} />}
    </div>
  );
}
