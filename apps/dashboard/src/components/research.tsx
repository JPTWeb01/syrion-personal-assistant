"use client";

import { Cloud, Save, Search } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import { NoteCard } from "@/components/notes";
import { RequireSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { useMode } from "@/lib/mode";
import {
  api,
  describeError,
  researchSocketUrl,
  SOCKET_OPEN,
  type Approval,
  type ResearchAnswer,
  type ResearchStatus,
  type SystemStatus,
} from "@/lib/runtime";

type Model = SystemStatus["models"][number];

/** The runtime's limit for one question (research.py). */
export const QUESTION_CHARS = 500;

/** What the runtime sends on the research socket (see api/research.py). */
type ServerFrame =
  | { type: "answer"; research: ResearchAnswer }
  | { type: "approval_needed"; approval: Approval }
  | { type: "result"; approval_id: string; tool: string; result: unknown }
  | { type: "ended"; approval_id: string; status: string }
  | { type: "refused"; code: string; detail: string; approval_id?: string }
  | { type: "error"; code: string };

const REFUSALS: Record<string, string> = {
  search_off:
    "Chat search is off for every source, so there is nothing to search. Turn on your vault or chats in Settings → Chat search.",
  empty_question: "Type a question first.",
  stopped: "Syrion is stopped. Resume it in Settings first.",
  not_asked: "Ask a question first.",
  no_model: "The local AI isn't running, so the cloud card can't be made.",
  no_vault: "No vault is set. On this PC run `uv run syrion vault set C:\\Vault`, then restart.",
  source_off: "The vault is switched off in Settings → Sources.",
  no_research_folder:
    "Your vault has no 04_Resources/Research folder. Create it in Obsidian, then save again. Syrion never makes folders.",
  invalid_path: "That question doesn't make a usable note name. Ask it in other words.",
  exists: "A note with that name is already there. Nothing was overwritten.",
  restricted: "That looks like it holds a secret, so Syrion won't send it to a cloud or save it.",
  too_large: "The answer is too long to save as one note.",
  private_to_trainer:
    "That model's free tier may use requests to improve its products. Tick “This question contains nothing private”, or pick another model.",
  daily_limit: "That model's daily limit in Syrion is reached. Try another model or tomorrow.",
  spend_cap: "That request could pass this month's spending cap for the model.",
  unknown_model: "That model isn't available.",
  context_too_long: "That question is too long for one cloud card.",
  invalid_params: "The runtime didn't understand that request.",
  busy: "Decide the card first, or discard it.",
  invalid_frame: "The runtime didn't understand that request.",
  frame_too_large: "That request is too long.",
  unauthenticated: "Your session ended. Sign in again.",
};

const ENDED: Record<string, string> = {
  denied: "The request was denied. Nothing was sent or saved.",
  expired: "The request expired. Nothing was sent or saved.",
  cancelled: "The request was discarded. Nothing was sent or saved.",
};

/** Why the local model gave no answer: the passages are shown instead. */
const FALLBACKS: Record<string, string> = {
  no_model: "The local AI isn't running",
  no_draft_model: "The local model gemma3:4b isn't set up",
  model_missing: "The local model gemma3:4b isn't installed (run `ollama pull gemma3:4b`)",
  unavailable: "Ollama isn't running",
  insufficient_resources: "There isn't enough free memory to load the local model right now",
  timeout: "The local model took too long",
  stopped: "Syrion is stopped",
  no_answer: "The local model gave no answer",
};

const SOURCE_LABELS: Record<string, string> = {
  vault: "Note",
  chats: "Chat",
  jobs: "Job Finder",
  code: "Code project",
  mail: "Email",
};

function refusal(code: string, detail = ""): string {
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

/** The research socket and its one waiting card. */
function useResearchSocket(onAnswer: (research: ResearchAnswer) => void) {
  const [card, setCard] = useState<Approval | null>(null);
  const [asking, setAsking] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const handler = useRef(onAnswer);
  useEffect(() => {
    handler.current = onAnswer;
  }, [onAnswer]);

  const onFrame = useCallback((frame: ServerFrame) => {
    switch (frame.type) {
      case "answer":
        setAsking(false);
        handler.current(frame.research);
        return;
      case "approval_needed":
        setCard(frame.approval);
        return;
      case "result": {
        setCard(null);
        if (frame.tool === "cloud.chat") {
          const research = (frame.result as { research: ResearchAnswer | null }).research;
          if (research) handler.current(research);
        } else setNotice("Saved. The new note is in 04_Resources/Research.");
        return;
      }
      case "ended":
        setCard(null);
        setNotice(ENDED[frame.status] ?? `The request ended (${frame.status}).`);
        return;
      case "refused":
        setCard(null);
        setAsking(false);
        setNotice(refusal(frame.code, frame.detail));
        return;
      case "error":
        setAsking(false);
        setNotice(refusal(frame.code));
        return;
    }
  }, []);

  const connect = useCallback((): Promise<WebSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(researchSocketUrl());
      socket.current = ws;
      ws.onopen = () => resolve(ws);
      ws.onmessage = (event) => {
        try {
          onFrame(JSON.parse(String(event.data)) as ServerFrame);
        } catch {
          setNotice("The runtime sent something this page can't read.");
        }
      };
      ws.onclose = () => {
        if (socket.current === ws) socket.current = null;
        // The runtime cancels the waiting card when the socket closes.
        setCard(null);
        setAsking(false);
        reject(new Error("closed"));
      };
    });
  }, [onFrame]);

  useEffect(() => () => socket.current?.close(), []);

  const send = useCallback(
    async (frame: Record<string, unknown>) => {
      setNotice(null);
      if (frame.type === "ask") setAsking(true);
      try {
        (await connect()).send(JSON.stringify(frame));
      } catch {
        setAsking(false);
        setNotice("Couldn't reach the runtime. Is it running, and are you signed in?");
      }
    },
    [connect],
  );

  const discard = useCallback(() => void send({ type: "cancel" }), [send]);

  return { card, asking, notice, setNotice, send, discard };
}

function Paragraphs({ text }: { text: string }) {
  return (
    <div className="space-y-2 text-sm break-words whitespace-pre-wrap">
      {text.split(/\n{2,}/).map((part, index) => (
        <p key={index}>{part}</p>
      ))}
    </div>
  );
}

function Answer({ research }: { research: ResearchAnswer }) {
  const found = research.sources.length > 0;
  return (
    <section aria-labelledby="research-answer" className="space-y-3 rounded-lg border p-3">
      <h2 id="research-answer" className="text-sm font-semibold break-words">
        {research.question}
      </h2>
      {!found ? (
        <p className="text-sm text-muted-foreground">
          Nothing in your notes or chats matched this question.
        </p>
      ) : research.answer ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="accent">From your notes</Badge>
            <span className="text-xs text-muted-foreground">
              Written by the local model; nothing left this PC
            </span>
          </div>
          <Paragraphs text={research.answer} />
        </>
      ) : (
        <p className="text-sm">
          {FALLBACKS[research.fallback ?? ""] ??
            `The local model couldn't answer (${research.fallback})`}
          , so here is what Chat search found.
        </p>
      )}
      {found && (
        <div className="space-y-1">
          <h3 className="text-xs font-semibold">Sources</h3>
          <ol className="space-y-2">
            {research.sources.map((source) => (
              <li key={source.n} className="text-xs break-words">
                <span className="font-medium">
                  [{source.n}] {SOURCE_LABELS[source.source] ?? source.source}: {source.heading}
                </span>
                {!research.answer && (
                  <span className="block text-muted-foreground">{source.excerpt}</span>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
      {research.cloud && (
        <div className="space-y-2 border-t pt-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="warning">From {research.cloud.model}</Badge>
            <span className="text-xs text-muted-foreground">
              Its own knowledge, not your notes and not a live web search; check the facts
            </span>
          </div>
          {research.cloud.text ? (
            <Paragraphs text={research.cloud.text} />
          ) : (
            <p className="text-sm">
              The cloud request ended without an answer ({research.cloud.code ?? "unknown"}).
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function CloudAsk({
  models,
  busy,
  onAsk,
}: {
  models: Model[];
  busy: boolean;
  onAsk: (model: string, isPublic: boolean) => void;
}) {
  const [model, setModel] = useState(models[0]?.name ?? "");
  const [isPublic, setIsPublic] = useState(false);
  const chosen = models.find((m) => m.name === model);
  const needsPublic = Boolean(chosen?.free_tier_trains) && !isPublic;
  if (models.length === 0)
    return (
      <p className="text-xs text-muted-foreground">
        No cloud model is on. Add a Groq or Gemini key and turn it on in Settings → Sources to ask
        the cloud too.
      </p>
    );
  return (
    <div className="space-y-2 rounded-lg border p-3">
      <h2 className="text-sm font-semibold">Ask the cloud too</h2>
      <p className="text-xs text-muted-foreground">
        Sends only your question, never your notes or the answer above, after you approve the card
        with your passkey. The model answers from what it already knows; it doesn&apos;t browse the
        web.
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1">
          <label htmlFor="research-model" className="text-xs font-medium">
            Cloud model
          </label>
          <select
            id="research-model"
            value={model}
            onChange={(event) => setModel(event.target.value)}
            className="rounded-md border bg-background px-2 py-1.5 text-sm"
          >
            {models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name} ({m.provider})
              </option>
            ))}
          </select>
        </div>
        <Button
          variant="outline"
          disabled={busy || !model || needsPublic}
          onClick={() => onAsk(model, isPublic)}
        >
          <Cloud className="size-4" aria-hidden="true" />
          Ask the cloud
        </Button>
      </div>
      <div className="flex items-start gap-2 text-sm">
        <input
          id="research-public"
          type="checkbox"
          className="mt-0.5 size-4 shrink-0"
          checked={isPublic}
          onChange={(event) => setIsPublic(event.target.checked)}
        />
        <label htmlFor="research-public">
          This question contains nothing private
          <span className="block text-xs text-muted-foreground">
            {chosen?.free_tier_trains
              ? `Needed for ${chosen.provider}: its free tier may use requests to improve its products.`
              : "Leave it unticked if you're not sure; the question is then sent as PRIVATE."}
          </span>
        </label>
      </div>
    </div>
  );
}

function ResearchPanel() {
  const [status, setStatus] = useState<ResearchStatus | null>(null);
  const [models, setModels] = useState<Model[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [research, setResearch] = useState<ResearchAnswer | null>(null);
  const [question, setQuestion] = useState("");
  const { card, asking, notice, send, setNotice, discard } = useResearchSocket(setResearch);

  useEffect(() => {
    let live = true;
    api
      .researchStatus()
      .then((loaded) => {
        if (!live) return;
        setStatus(loaded);
        setResearch(loaded.last ?? null);
      })
      .catch((error: unknown) => live && setLoadError(describeError(error)));
    api
      .systemStatus()
      .then((loaded) => live && setModels(loaded.models.filter((m) => m.cloud && !m.switched_off)))
      .catch(() => undefined); // without it, the cloud choice just isn't offered
    return () => {
      live = false;
    };
  }, []);

  const ask = (event: FormEvent) => {
    event.preventDefault();
    const asked = question.trim();
    if (asked) void send({ type: "ask", question: asked });
  };

  if (loadError)
    return (
      <p role="alert" className="text-sm">
        {loadError}
      </p>
    );
  if (!status) return <p className="text-sm text-muted-foreground">Loading…</p>;

  const busy = card !== null || asking;
  return (
    <div className="space-y-4">
      {!status.search && (
        <Card role="status" className="space-y-2">
          <CardTitle>Chat search is off</CardTitle>
          <CardDescription>
            Research looks only where Chat search may look. Turn on your vault or chats in{" "}
            <Link href="/settings/">Settings → Chat search</Link>.
          </CardDescription>
        </Card>
      )}
      <Card className="space-y-3">
        <CardTitle>Ask your notes</CardTitle>
        <CardDescription>
          Chat search finds the passages, and the local model writes a short answer that cites them.
          Nothing leaves this PC, and no card is needed.
        </CardDescription>
        <form onSubmit={ask} className="flex flex-col gap-2 sm:flex-row">
          <label htmlFor="research-question" className="sr-only">
            Question
          </label>
          <textarea
            id="research-question"
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={2}
            maxLength={QUESTION_CHARS}
            placeholder="What do my notes say about…"
            className="min-h-16 flex-1 resize-y rounded-md border bg-background px-3 py-2 text-sm"
          />
          <Button type="submit" disabled={busy || !question.trim()} className="sm:self-end">
            <Search className="size-4" aria-hidden="true" />
            {asking ? "Searching…" : "Ask"}
          </Button>
        </form>
      </Card>
      {notice && (
        <p role="alert" className="text-sm">
          {notice}
        </p>
      )}
      {card && (
        <NoteCard
          approval={card}
          heading={
            card.tool === "cloud.chat" ? "Send your question to the cloud?" : "Save this research?"
          }
          onDiscard={discard}
          onError={setNotice}
        />
      )}
      {research && (
        <>
          <Answer research={research} />
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={busy} onClick={() => void send({ type: "save" })}>
              <Save className="size-4" aria-hidden="true" />
              Save as note
            </Button>
          </div>
          <CloudAsk
            models={models}
            busy={busy}
            onAsk={(model, isPublic) => void send({ type: "cloud", model, public: isPublic })}
          />
        </>
      )}
    </div>
  );
}

/** The Research page (ADR-0048): on this PC only, since its search and cards are approved here. */
export function Research() {
  const mode = useMode();
  if (mode === null) return null;
  if (mode === "remote")
    return (
      <Card role="status" className="space-y-2">
        <CardTitle>On the PC</CardTitle>
        <CardDescription>
          Research is on your PC&apos;s own dashboard. From the phone, Chat can search your notes
          too when “Also from my phone” is on in Settings → Chat search on the PC.
        </CardDescription>
      </Card>
    );
  return (
    <RequireSession what="Research">
      <ResearchPanel />
    </RequireSession>
  );
}
