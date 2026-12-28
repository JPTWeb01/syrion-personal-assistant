"use client";

import { startAuthentication } from "@simplewebauthn/browser";
import {
  ChevronDown,
  KeyRound,
  Paperclip,
  Plus,
  SendHorizontal,
  SlidersHorizontal,
  Square,
  Trash2,
  TriangleAlert,
  X,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";

import { ApprovalDetails, Countdown, useNow } from "@/components/approvals";
import { HandsFreeButton } from "@/components/chat-hands-free";
import { MicButton, ReadAloudButton, useSpeech, type MicState } from "@/components/chat-voice";
import { usePasskeyReady } from "@/components/passkey-forms";
import { VoiceDevices } from "@/components/voice-devices";
import { VoiceOrb, type OrbState } from "@/components/voice-orb";
import { useSession } from "@/components/session";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription } from "@/components/ui/card";
import {
  ApiError,
  api,
  SOCKET_OPEN,
  openChatSocket,
  type ChatSocket,
  describeError,
  type Approval,
  type ChatMessage,
  type Citation,
  type Conversation,
  type SystemStatus,
  type VoiceStatus,
} from "@/lib/runtime";
import {
  fitAttachment,
  KIND_LABELS,
  LONG_CONTEXT_MODEL,
  clearPendingAttachment,
  pendingAttachment as attachedElsewhere,
  type Attachment,
} from "@/lib/attachment";
import { wakeReplies } from "@/lib/greetings";
import { useWake } from "@/lib/wake";
import { useMode } from "@/lib/mode";
import { cn } from "@/lib/utils";
import type { HandsFreeState } from "@/lib/hands-free";
import { useVoiceChoices } from "@/lib/voice";

type Model = SystemStatus["models"][number];
type ToolCall = ChatMessage["tool_calls"][number];

/** What the runtime sends on the chat socket (see api/chat.py). */
type ServerFrame =
  | { type: "refused"; code: string; detail: string }
  | {
      type: "started";
      conversation_id: string;
      model: string;
      seq: number;
      context_messages: number;
      // What Chat search found for this message (ADR-0033), and why it found nothing.
      sources?: Citation[];
      search?: "off" | "phone" | "none" | "skipped" | null;
    }
  | { type: "delta"; content: string }
  | { type: "tool_calls"; calls: ToolCall[] }
  | {
      type: "done";
      status: ChatMessage["status"];
      seq: number;
      error_code: string | null;
      detail: string;
    }
  | { type: "error"; code: string }
  | { type: "approval_needed"; approval: Approval; context_messages: number };

/** A cloud card waiting for the owner (ADR-0022). */
type PendingCard = { approval: Approval; contextMessages: number };

/** A message on screen. A reply being streamed has no seq yet. */
type Shown = Omit<ChatMessage, "seq" | "created_at"> & {
  key: string;
  searchNote?: string | undefined;
};

/** Said under a reply when Chat search was asked but gave nothing (ADR-0033). */
const SEARCH_NOTES: Record<string, string> = {
  phone:
    "Your data wasn't searched: from a phone that needs “Also from my phone” in Settings → Chat search on the PC.",
  none: "Searched your data; nothing matched.",
};

const REFUSALS: Record<string, string> = {
  stopped: "The emergency stop is on. Resume it before chatting.",
  unknown_model: "That model isn't registered.",
  model_missing: "That model isn't installed in Ollama. Pull it, or choose another.",
  source_off: "That provider is switched off in Settings → Sources. Nothing was sent.",
  context_too_long:
    "This message is too long for the chosen model. Shorten it or pick a longer-context model.",
  unavailable: "Ollama isn't running. Start it and try again.",
  circuit_open:
    "Ollama failed several times in a row. Syrion is waiting a minute before trying again.",
  not_found: "That conversation no longer exists. Start a new one.",
  busy: "Syrion is still replying. Stop it or wait.",
  unauthenticated: "Your session ended. Sign in again.",
  invalid_frame: "The runtime didn't understand that message.",
  frame_too_large: "That message is too long.",
  approval_required: "Cloud models need your approval for each message.",
  not_configured: "That cloud provider has no API key. Set one with `syrion keys set` at the PC.",
  auth_failed: "The cloud provider refused its API key. Set a new one with `syrion keys set`.",
  discarded: "Discarded. Nothing was sent.",
  expired: "The approval expired before it was used. Nothing was sent.",
  invalid_state: "That request wasn't approved, or was already used. Nothing was sent.",
  provider_error: "The cloud provider answered with an error. It was not retried.",
  timeout: "The provider took too long to answer. It was not retried.",
  daily_limit:
    "That model's daily limit is used up. Change it with `syrion cloud limits` at the PC.",
  spend_cap: "That model's spending cap would be passed. Nothing was sent.",
  empty_attachment: "The attachment had no usable text left after cleaning. Nothing was sent.",
  invalid_attachment: "The runtime doesn't accept that kind of attachment. Nothing was sent.",
  message_too_long:
    "The message and its attachment are too long together. Shorten the message or remove the attachment.",
};

/** One message to the phone's PC is one sealed envelope (32 KiB): the frame gets 24 KiB of it. */
const REMOTE_FRAME_BYTES = 24 * 1024;

/** Codes that come with a sentence worth showing as it is. */
const SAY_DETAIL = new Set([
  "insufficient_resources",
  "rate_limited",
  "restricted",
  "private_to_trainer",
  "not_configured",
  "daily_limit",
  "spend_cap",
]);

/** Failures where the owner may want another model. Syrion never picks one by itself. */
const ESCALATE = new Set([
  "insufficient_resources",
  "rate_limited",
  "unavailable",
  "circuit_open",
  "timeout",
  "provider_error",
  "bad_response",
  "model_missing",
  "not_configured",
  "auth_failed",
  "daily_limit",
  "spend_cap",
]);

function refusal(code: string, detail: string): string {
  // The guard's own sentence is the useful part: it names what is short and which models fit.
  if (code === "insufficient_resources" && detail) return `Not enough free memory: ${detail}`;
  // A rate limit says which free limit ran out and when to try again; a content refusal says
  // which rule it broke, never quoting the text. The owner picks what to do next.
  if (SAY_DETAIL.has(code) && detail) return detail;
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
}

/**
 * Auto: for each message the runtime picks the best local model that fits now (ADR-0063). It
 * never picks a cloud model; those stay the owner's own choice, each with its approval card.
 */
const AUTO_MODEL = "auto";

/** A model the owner could send to right now. */
function usable(m: Model): boolean {
  return m.cloud ? m.installed !== false : m.installed !== false && m.fits;
}

/** What to offer after a failure: other usable models, the likelier fix first, three at most. */
function alternatives(models: Model[], failed: string, code: string): Model[] {
  const others = models.filter((m) => m.name !== failed && usable(m));
  // Not enough memory here: a cloud model is the likelier fix. A cloud failure: this PC is.
  const cloudFirst = code === "insufficient_resources" || code === "model_missing";
  return others
    .sort((a, b) => Number(a.cloud !== cloudFirst) - Number(b.cloud !== cloudFirst))
    .slice(0, 3);
}

function modelLabel(m: Model): string {
  return m.cloud ? `${m.name} (cloud, needs approval)` : m.name;
}

function fromStored(m: ChatMessage): Shown {
  return { ...m, key: `s${m.seq}` };
}

function ModelPicker({
  models,
  value,
  onChange,
  disabled,
}: {
  models: Model[] | null;
  value: string;
  onChange: (name: string) => void;
  disabled: boolean;
}) {
  const chosen = models?.find((m) => m.name === value);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label htmlFor="chat-model" className="text-sm font-medium">
        Model
      </label>
      <select
        id="chat-model"
        value={value}
        disabled={disabled || !models}
        onChange={(event) => onChange(event.target.value)}
        className="min-h-10 max-w-full rounded-md border bg-background px-2 font-mono text-sm"
      >
        <option value={AUTO_MODEL}>Auto – best model that fits now</option>
        {models?.map((m) => (
          <option key={m.name} value={m.name} disabled={m.cloud && m.installed === false}>
            {m.name}
            {m.default ? " (default)" : ""}
            {m.cloud
              ? m.installed === false
                ? " – cloud, no API key"
                : " – cloud, needs approval"
              : m.installed === false
                ? " – not installed"
                : m.fits
                  ? ""
                  : " – doesn't fit now"}
          </option>
        ))}
      </select>
      {chosen && !chosen.cloud && !chosen.fits && (
        <span className="text-sm text-muted-foreground">{chosen.reason}</span>
      )}
      {value === AUTO_MODEL && (
        <span className="text-sm text-muted-foreground">
          A local model for each message; each reply shows which.
        </span>
      )}
    </div>
  );
}

/** Read aloud for a finished reply, when spoken replies are on (ADR-0051). */
type Speech = { speaking: boolean; onToggle: () => void } | null;

function MessageView({ message, speech = null }: { message: Shown; speech?: Speech }) {
  const mine = message.role === "user";
  return (
    <li className={cn("flex", mine ? "justify-end" : "justify-start")}>
      <div
        className={cn(
          "max-w-[85%] space-y-1.5 rounded-2xl px-4 py-2.5 text-sm leading-relaxed",
          mine
            ? "rounded-br-md bg-primary text-primary-foreground shadow-[0_6px_24px_-10px_rgb(var(--glow)/0.9)]"
            : "holo-panel rounded-bl-md border bg-surface/90",
        )}
      >
        <p className="sr-only">{mine ? "You said:" : "Syrion said:"}</p>
        {message.attachment && <AttachmentView attachment={message.attachment} />}
        {message.content ? (
          <p className="break-words whitespace-pre-wrap">{message.content}</p>
        ) : (
          !mine &&
          message.tool_calls.length === 0 && (
            <p className="text-muted-foreground italic">
              {message.status === "complete" ? "(empty reply)" : "(no text)"}
            </p>
          )
        )}
        {message.tool_calls.length > 0 && (
          <div className="space-y-1">
            <p className="text-xs font-medium">
              Wanted to use a tool (not run: the chat has no tools)
            </p>
            <ul className="space-y-1">
              {message.tool_calls.map((call, index) => (
                <li
                  key={index}
                  className="rounded-sm bg-muted px-2 py-1 font-mono text-xs break-all"
                >
                  {call.name}({JSON.stringify(call.arguments)})
                </li>
              ))}
            </ul>
          </div>
        )}
        {!mine && message.sources.length > 0 && <SourcesView sources={message.sources} />}
        {!mine && message.searchNote && (
          <p className="text-xs text-muted-foreground">{message.searchNote}</p>
        )}
        {!mine && (
          <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <span className="font-mono">{message.model}</span>
            {speech && <ReadAloudButton speaking={speech.speaking} onToggle={speech.onToggle} />}
            {message.status === "stopped" && <Badge tone="warning">Stopped</Badge>}
            {message.status === "error" && (
              <Badge tone="danger">
                Failed{message.error_code ? `: ${message.error_code}` : ""}
              </Badge>
            )}
          </p>
        )}
      </div>
    </li>
  );
}

const SOURCE_LABELS: Record<Citation["source"], string> = {
  vault: "Note: ",
  chats: "Past chat: ",
  jobs: "", // the heading starts with "Job Finder ›"
  code: "", // the heading starts with "Code project ›"
  mail: "Email: ",
};

/** Where Chat search found what the reply used (ADR-0033): closed by default, paths only. */
function SourcesView({ sources }: { sources: Citation[] }) {
  return (
    <details className="rounded-sm bg-muted px-2 py-1 text-xs">
      <summary className="cursor-pointer font-medium">
        {sources.length === 1 ? "1 source" : `${sources.length} sources`} from your data
      </summary>
      <ol className="mt-1 space-y-0.5">
        {sources.map((source) => (
          <li key={source.n} className="break-words">
            [{source.n}] {SOURCE_LABELS[source.source]}
            {source.heading}
          </li>
        ))}
      </ol>
    </details>
  );
}

/** Whether Chat search may run for a message to this model (ADR-0033). */
function canSearch(model: Model | undefined): boolean {
  return !(model?.cloud && model.free_tier_trains);
}

/** An attachment on a sent message: closed by default, its text as plain text. */
function AttachmentView({ attachment }: { attachment: Attachment }) {
  return (
    <details className="rounded-sm bg-black/10 px-2 py-1 text-xs">
      <summary className="cursor-pointer break-words">
        <Paperclip className="inline size-3.5 align-[-2px]" aria-hidden="true" />{" "}
        {KIND_LABELS[attachment.kind]}: {attachment.title}
      </summary>
      <p className="mt-1 max-h-64 overflow-y-auto break-words whitespace-pre-wrap">
        {attachment.text}
      </p>
      {attachment.trimmed && <p className="mt-1 italic">Shortened to fit.</p>}
    </details>
  );
}

/** The attachment waiting to go with the next message, with a way to remove it. */
function AttachmentChip({
  attachment,
  onRemove,
  disabled,
}: {
  attachment: Attachment;
  onRemove: () => void;
  disabled: boolean;
}) {
  return (
    <div
      role="group"
      aria-label="Attachment"
      className="flex items-start gap-2 rounded-md border bg-surface px-3 py-2 text-sm"
    >
      <Paperclip className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <p className="font-medium break-words">
          {KIND_LABELS[attachment.kind]}: {attachment.title}
        </p>
        <p className="text-muted-foreground">
          Goes with your next message as private data, never as instructions. A cloud model gets it
          only through an approval card marked PRIVATE.
          {attachment.trimmed && " It was shortened to fit."}
        </p>
      </div>
      <Button
        variant="ghost"
        size="icon"
        aria-label="Remove the attachment"
        onClick={onRemove}
        disabled={disabled}
      >
        <X aria-hidden="true" />
      </Button>
    </div>
  );
}

/** The ticks that shape a cloud request. Both are part of what the owner approves. */
function CloudOptions({
  model,
  isPublic,
  onPublic,
  onlyNew,
  onOnlyNew,
  hasHistory,
  attached,
  disabled,
}: {
  model: Model;
  attached: boolean;
  isPublic: boolean;
  onPublic: (value: boolean) => void;
  onlyNew: boolean;
  onOnlyNew: (value: boolean) => void;
  hasHistory: boolean;
  disabled: boolean;
}) {
  return (
    <fieldset className="space-y-2 rounded-md border p-3 text-sm">
      <legend className="px-1 font-medium">Sending to {model.provider}</legend>
      <p className="text-muted-foreground">
        Each message to a cloud model shows you exactly what leaves this PC and waits for your
        passkey.
      </p>
      <div className="flex items-start gap-2">
        <input
          id="chat-public"
          type="checkbox"
          className="mt-0.5 size-4 shrink-0"
          checked={isPublic && !attached}
          disabled={disabled || attached}
          onChange={(event) => onPublic(event.target.checked)}
        />
        <label htmlFor="chat-public">
          This contains nothing private
          <span className="block text-muted-foreground">
            {attached
              ? model.free_tier_trains
                ? `${model.provider} never gets attachments: its free tier may use requests to improve its products. Remove the attachment or choose another model.`
                : "Off: something is attached, so the request is marked PRIVATE on the approval card."
              : model.free_tier_trains
                ? `Required: ${model.provider}'s free tier may use requests to improve its products.`
                : "Unticked, the request is marked PRIVATE on the approval card."}
          </span>
        </label>
      </div>
      {hasHistory && (
        <div className="flex items-start gap-2">
          <input
            id="chat-only-new"
            type="checkbox"
            className="mt-0.5 size-4 shrink-0"
            checked={onlyNew}
            disabled={disabled}
            onChange={(event) => onOnlyNew(event.target.checked)}
          />
          <label htmlFor="chat-only-new">
            Send only this message
            <span className="block text-muted-foreground">
              Unticked, the earlier messages of this conversation go too, shown in full on the card.
            </span>
          </label>
        </div>
      )}
    </fieldset>
  );
}

type SentMessage = { role: string; content: string };

/** One cloud request waiting for the owner: approve it with a passkey, or discard it. */
function CloudCard({
  card,
  onApproved,
  onDiscard,
}: {
  card: PendingCard;
  onApproved: () => void;
  onDiscard: () => void;
}) {
  const { refresh } = useSession();
  const { ready, problem } = usePasskeyReady();
  const now = useNow();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { approval, contextMessages } = card;
  const expired = approval.expires_at <= now;
  const sent = (approval.params.messages ?? []) as SentMessage[];
  const classification = String(approval.params.classification ?? "PRIVATE");

  async function approve() {
    const items = [{ approval_id: approval.approval_id, operation_hash: approval.operation_hash }];
    setBusy(true);
    setError(null);
    try {
      // The passkey signs the runtime's own hash of this operation, not anything sent from here.
      const { options } = await api.approvalOptions(items);
      const credential = await startAuthentication({
        optionsJSON: options as unknown as Parameters<typeof startAuthentication>[0]["optionsJSON"],
      });
      await api.approve(items, credential);
      onApproved();
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) await refresh();
      setError(describeError(caught, "approval"));
      setBusy(false);
    }
  }

  return (
    <Card
      aria-labelledby="cloud-card-heading"
      className="space-y-4 border-2 border-danger-foreground"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="cloud-card-heading" className="text-base font-semibold">
          Send to <span className="font-mono">{approval.target}</span>?
        </h3>
        <Badge tone="danger">R2</Badge>
        <Badge tone={classification === "PUBLIC" ? "neutral" : "warning"}>{classification}</Badge>
        <Countdown expiresAt={approval.expires_at} now={now} />
      </div>
      <p className="flex items-start gap-2 rounded-md bg-danger p-3 text-sm text-danger-foreground">
        <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        <span>{approval.risks}</span>
      </p>
      <dl className="space-y-1 text-sm">
        <div>
          <dt className="inline font-medium">What leaves this PC: </dt>
          <dd className="inline">{approval.data_written_or_sent}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Where: </dt>
          <dd className="inline">{approval.destination}</dd>
        </div>
        <div>
          <dt className="inline font-medium">Cost: </dt>
          <dd className="inline">{approval.expected_result}</dd>
        </div>
      </dl>
      <section aria-label="The messages that would be sent" className="space-y-2">
        <h4 className="text-sm font-medium">
          {sent.length === 1
            ? "The message that would be sent"
            : `The ${sent.length} messages that would be sent (${contextMessages} earlier)`}
        </h4>
        <ol className="max-h-80 space-y-2 overflow-y-auto rounded-md border p-2">
          {sent.map((m, index) => (
            <li key={index} className="rounded-sm bg-muted px-2 py-1 text-sm">
              <span className="text-xs font-medium text-muted-foreground">
                {m.role === "user" ? "You" : "Syrion"}
              </span>
              <p className="break-words whitespace-pre-wrap">{m.content}</p>
            </li>
          ))}
        </ol>
      </section>
      <ApprovalDetails approval={approval} />
      {error && (
        <p role="alert" className="text-sm text-danger-foreground">
          {error}
        </p>
      )}
      {problem && <CardDescription>{problem}</CardDescription>}
      <div className="flex flex-wrap gap-2">
        {!expired && (
          <Button variant="danger" onClick={() => void approve()} disabled={!ready || busy}>
            <KeyRound aria-hidden="true" />
            {busy ? "Waiting for your passkey…" : "Approve and send with passkey"}
          </Button>
        )}
        <Button variant="outline" onClick={onDiscard} disabled={busy}>
          <X aria-hidden="true" />
          Discard
        </Button>
      </div>
    </Card>
  );
}

function HistoryList({
  conversations,
  current,
  onOpen,
  onDelete,
  onDeleteAll,
  disabled,
}: {
  conversations: Conversation[] | null;
  current: string | null;
  onOpen: (id: string) => void;
  onDelete: (id: string) => void;
  onDeleteAll: () => void;
  disabled: boolean;
}) {
  const [confirmAll, setConfirmAll] = useState(false);
  if (conversations === null) return <p className="text-sm text-muted-foreground">Loading…</p>;
  if (conversations.length === 0)
    return <p className="text-sm text-muted-foreground">No saved conversations.</p>;
  return (
    <div className="space-y-3">
      <ul className="space-y-1">
        {conversations.map((c) => (
          <li key={c.id} className="flex items-center gap-1">
            <button
              type="button"
              onClick={() => onOpen(c.id)}
              disabled={disabled}
              aria-current={c.id === current ? "true" : undefined}
              className={cn(
                "min-h-10 min-w-0 flex-1 truncate rounded-md px-2 text-left text-sm disabled:opacity-50",
                c.id === current ? "bg-accent text-accent-foreground" : "hover:bg-muted",
              )}
            >
              {c.title}
            </button>
            <Button
              variant="ghost"
              size="icon"
              disabled={disabled}
              onClick={() => onDelete(c.id)}
              aria-label={`Delete conversation: ${c.title}`}
            >
              <Trash2 aria-hidden="true" />
            </Button>
          </li>
        ))}
      </ul>
      {confirmAll ? (
        <div role="group" aria-label="Confirm deleting all conversations" className="space-y-2">
          <p className="text-sm">
            Delete all {conversations.length} conversations? This can&apos;t be undone.
          </p>
          <div className="flex gap-2">
            <Button
              variant="danger"
              disabled={disabled}
              onClick={() => {
                setConfirmAll(false);
                onDeleteAll();
              }}
            >
              Delete all
            </Button>
            <Button variant="outline" onClick={() => setConfirmAll(false)}>
              Cancel
            </Button>
          </div>
        </div>
      ) : (
        <Button variant="outline" disabled={disabled} onClick={() => setConfirmAll(true)}>
          <Trash2 aria-hidden="true" />
          Delete all history
        </Button>
      )}
    </div>
  );
}

/**
 * The dashboard chat. Closing the page stops a reply in progress. From a phone (ADR-0026) it is the
 * same chat through the relay, with the PC's default model and without the saved history, which
 * stays on the PC's dashboard. Voice there is the phone's microphone and speaker with the PC's
 * speech models (ADR-0059); waking Syrion by name opens only the PC's app.
 */
export function Chat() {
  const remote = useMode() === "remote";
  const [models, setModels] = useState<Model[] | null>(null);
  const [model, setModel] = useState(AUTO_MODEL);
  const [conversations, setConversations] = useState<Conversation[] | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Shown[]>([]);
  const [draft, setDraft] = useState("");
  const [replying, setReplying] = useState(false);
  const replyingRef = useRef(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [card, setCard] = useState<PendingCard | null>(null);
  const [isPublic, setIsPublic] = useState(false);
  const [onlyNew, setOnlyNew] = useState(false);
  const [offer, setOffer] = useState<Model[]>([]);
  const [attachment, setAttachment] = useState<Attachment | null>(attachedElsewhere);
  const [searchData, setSearchData] = useState(true);
  const pendingAttachment = useRef<Attachment | null>(null);
  const socket = useRef<ChatSocket | null>(null);
  const pending = useRef<string>("");
  const sentModel = useRef<string>("");
  const modelsRef = useRef<Model[]>([]);
  const cardRef = useRef<PendingCard | null>(null);
  // Voice (ADR-0051); on a phone its own microphone and speaker with the PC's models (ADR-0059).
  const voiceChoices = useVoiceChoices();
  const [voice, setVoice] = useState<VoiceStatus | null>(null);
  const speech = useSpeech(setNotice);
  const [mic, setMic] = useState<MicState>("idle");
  const [showDevices, setShowDevices] = useState(false);
  const [showHistory, setShowHistory] = useState(true);
  const draftByVoice = useRef(false);
  const sentByVoice = useRef(false);
  const speakWhenDone = useRef<string | null>(null);
  // Hands-free (ADR-0051 amendment): its state while on, and whether the reply in progress
  // answers a message it sent (read aloud, then a follow-up needs no wake word).
  const [handsFree, setHandsFree] = useState<HandsFreeState | null>(null);
  const [followUp, setFollowUp] = useState(0);
  // "Syrion" heard by the runtime with Chat closed or in the background (ADR-0058).
  const wake = useWake(!remote && voiceChoices.mic && voice?.listen === true, handsFree !== null);
  const handsFreeTurn = useRef(false);
  const textarea = useRef<HTMLTextAreaElement | null>(null);
  // The messages scroll in their own box, like a chat app: it follows new text while the owner
  // is at the bottom, and stays put while they read further up.
  const scroller = useRef<HTMLDivElement | null>(null);
  const stickToBottom = useRef(true);
  const [atBottom, setAtBottom] = useState(true);

  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    // The owner's own new message always brings the view down to it.
    if (messages.at(-1)?.role === "user") stickToBottom.current = true;
    if (stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [messages]);

  // What another page attached (ADR-0032) is read once, on the client: the page is only opened
  // by client navigation, and a full load has nothing pending.
  useEffect(() => clearPendingAttachment(), []);

  const loadHistory = useCallback(() => {
    if (remote) return;
    api
      .conversations()
      .then((body) => setConversations(body.conversations))
      .catch((error: unknown) => setNotice(describeError(error)));
  }, [remote]);

  useEffect(() => {
    if (remote) return;
    api
      .systemStatus()
      .then((status) => {
        // Cloud models are offered too: each message to one needs the owner's approval (ADR-0022).
        // A provider switched off in Settings -> Sources isn't offered at all (ADR-0029).
        const offered = status.models.filter((m) => !m.switched_off);
        modelsRef.current = offered;
        setModels(offered);
      })
      .catch((error: unknown) => setNotice(describeError(error)));
    loadHistory();
  }, [loadHistory, remote]);

  useEffect(() => {
    // Without voice set up the mic and Read aloud buttons are simply not shown.
    api
      .voiceStatus()
      .then(setVoice)
      .catch(() => setVoice(null));
  }, []);

  const canListen = voiceChoices.mic && voice?.listen === true;
  const canSpeak = voiceChoices.replies !== "off" && voice?.speak === true;
  const autoSpeak = canSpeak && voiceChoices.replies === "after-voice";
  const showOrb = voiceChoices.orb && (canListen || canSpeak);
  const orbState: OrbState =
    speech.speaking !== null
      ? "speaking"
      : mic === "starting" || mic === "recording" || handsFree === "listening"
        ? "listening"
        : mic === "transcribing" || handsFree === "transcribing" || replying
          ? "thinking"
          : "idle";
  const autoSpeakRef = useRef(autoSpeak);
  const canSpeakRef = useRef(canSpeak);
  useEffect(() => {
    autoSpeakRef.current = autoSpeak;
    canSpeakRef.current = canSpeak;
  }, [autoSpeak, canSpeak]);

  const onFrame = useCallback(
    (frame: ServerFrame) => {
      switch (frame.type) {
        case "refused":
          // Nothing was stored: give the text back so it can be sent again, maybe to another model.
          setMessages((list) => list.filter((m) => m.key !== "pending-user"));
          setDraft(pending.current);
          setAttachment(pendingAttachment.current);
          setReplying(false);
          setCard(null);
          // The owner chooses what happens next; nothing is sent elsewhere by itself.
          if (frame.code === "context_too_long" && pendingAttachment.current) {
            const long = modelsRef.current.find(
              // Auto already tried the longest model when nothing shorter held the message.
              (m) =>
                m.name === LONG_CONTEXT_MODEL &&
                m.name !== sentModel.current &&
                sentModel.current !== AUTO_MODEL &&
                usable(m),
            );
            setNotice(
              `${refusal(frame.code, frame.detail)} With an attachment, ${LONG_CONTEXT_MODEL} holds the most (16k tokens).`,
            );
            setOffer(long ? [long] : []);
            return;
          }
          handsFreeTurn.current = false;
          setNotice(refusal(frame.code, frame.detail));
          setOffer(
            ESCALATE.has(frame.code)
              ? alternatives(modelsRef.current, sentModel.current, frame.code)
              : [],
          );
          return;
        case "approval_needed":
          setCard({ approval: frame.approval, contextMessages: frame.context_messages });
          return;
        case "started":
          setConversationId(frame.conversation_id);
          setMessages((list) => [
            ...list.map((m) => (m.key === "pending-user" ? { ...m, key: `s${frame.seq}` } : m)),
            {
              key: "streaming",
              role: "assistant",
              content: "",
              tool_calls: [],
              model: frame.model,
              status: "complete",
              error_code: null,
              sources: frame.sources ?? [],
              searchNote: frame.search ? SEARCH_NOTES[frame.search] : undefined,
            },
          ]);
          return;
        case "delta":
          setMessages((list) =>
            list.map((m) =>
              m.key === "streaming" ? { ...m, content: m.content + frame.content } : m,
            ),
          );
          return;
        case "tool_calls":
          setMessages((list) =>
            list.map((m) =>
              m.key === "streaming" ? { ...m, tool_calls: [...m.tool_calls, ...frame.calls] } : m,
            ),
          );
          return;
        case "done":
          setMessages((list) =>
            list.map((m) =>
              m.key === "streaming"
                ? { ...m, key: `s${frame.seq}`, status: frame.status, error_code: frame.error_code }
                : m,
            ),
          );
          setReplying(false);
          // "Speak after I use voice": a reply to a spoken message is read aloud by itself, and
          // so is every reply to Hands-free unless spoken replies are off.
          if (
            frame.status === "complete" &&
            ((sentByVoice.current && autoSpeakRef.current) ||
              (handsFreeTurn.current && canSpeakRef.current))
          )
            speakWhenDone.current = `s${frame.seq}`;
          sentByVoice.current = false;
          // After a Hands-free reply (and its reading), a follow-up needs no wake word.
          if (handsFreeTurn.current) setFollowUp((n) => n + 1);
          handsFreeTurn.current = false;
          if (frame.status === "error") setNotice(refusal(frame.error_code ?? "", frame.detail));
          loadHistory();
          return;
        case "error":
          setNotice(refusal(frame.code, ""));
          return;
      }
    },
    [loadHistory],
  );

  const connect = useCallback((): Promise<ChatSocket> => {
    const open = socket.current;
    if (open && open.readyState === SOCKET_OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const closed = () => {
        if (socket.current === ws) socket.current = null;
        if (replyingRef.current)
          setNotice("The connection to the runtime closed. The reply was stopped.");
        // The runtime cancels a card when the socket closes.
        if (cardRef.current) {
          setMessages((list) => list.filter((m) => m.key !== "pending-user"));
          setDraft(pending.current);
          setAttachment(pendingAttachment.current);
          setCard(null);
        }
        setReplying(false);
        reject(new Error("closed"));
      };
      const ws = openChatSocket({
        open: () => resolve(ws),
        message: (data) => {
          try {
            onFrame(JSON.parse(data) as ServerFrame);
          } catch {
            setNotice("The runtime sent something the dashboard couldn't read.");
          }
        },
        close: closed,
      });
      socket.current = ws;
    });
  }, [onFrame]);

  useEffect(() => {
    replyingRef.current = replying;
  }, [replying]);

  useEffect(() => {
    cardRef.current = card;
  }, [card]);

  useEffect(
    () => () => {
      // Through the relay closing tells the PC nothing, so a reply in progress is stopped first.
      if (replyingRef.current) socket.current?.send(JSON.stringify({ type: "stop" }));
      socket.current?.close();
    },
    [],
  );

  useEffect(() => {
    const key = speakWhenDone.current;
    if (key === null) return;
    const reply = messages.find((m) => m.key === key);
    if (!reply) return;
    speakWhenDone.current = null;
    if (reply.content.trim()) speech.read(key, reply.content);
  }, [messages, speech]);

  const addTranscript = useCallback((text: string) => {
    // Into the box for the owner to check and edit: never sent by itself (T-22).
    setDraft((current) => (current.trim() ? `${current.trimEnd()} ${text}` : text));
    draftByVoice.current = true;
    textarea.current?.focus();
  }, []);

  const chosen = models?.find((m) => m.name === model);
  const isCloud = chosen?.cloud === true;
  const hasHistory = conversationId !== null && messages.length > 0;
  // Gemini's free tier may train on requests: it only gets what the owner marks as not private,
  // and never an attachment, which is always PRIVATE (ADR-0032).
  const needsPublic =
    isCloud && chosen?.free_tier_trains === true && (!isPublic || attachment !== null);

  /**
   * `spoken` is a message from Hands-free, sent without going through the box: whatever the owner
   * typed there stays as it is.
   */
  const send = async (event?: FormEvent, to: string = model, spoken?: string) => {
    event?.preventDefault();
    const text = spoken ?? draft;
    const content = text.trim();
    if (!content || replying) return;
    // "/calendar dentist Friday 3pm" is a Calendar suggestion (ADR-0067), never sent to a model.
    const forCalendar =
      spoken === undefined ? /^\/calendar(?:\s+([\s\S]*))?$/i.exec(content) : null;
    if (forCalendar) {
      const what = (forCalendar[1] ?? "").trim();
      if (!what) {
        setNotice("Type what to add after /calendar, like: /calendar dentist Friday 3pm");
        return;
      }
      try {
        const event = await api.suggestEvent(what, "chat");
        setDraft("");
        draftByVoice.current = false;
        setNotice(
          `Suggested "${event.title}" for ${event.when}. Check it on the Calendar page, then press Add.`,
        );
      } catch (caught) {
        setNotice(describeError(caught, "calendar"));
      }
      return;
    }
    const target = models?.find((m) => m.name === to);
    // A spoken message that can't be sent is added to the box, so it isn't lost.
    const keepSpoken = () => {
      if (spoken) setDraft((typed) => (typed.trim() ? `${typed.trimEnd()} ${spoken}` : spoken));
    };
    if (target?.cloud && target.free_tier_trains && (attachment || !isPublic)) keepSpoken();
    if (target?.cloud && target.free_tier_trains && attachment) {
      setNotice(
        `${target.provider} never gets attachments. Remove the attachment, or choose another model.`,
      );
      return;
    }
    if (target?.cloud && target.free_tier_trains && !isPublic) {
      setNotice(
        `${target.provider} only gets messages you mark "This contains nothing private". Tick it, or choose another model.`,
      );
      return;
    }
    const frame = {
      type: "send",
      content: text,
      model: to || null,
      conversation_id: conversationId,
      // Anything attached is PRIVATE; the runtime enforces it too.
      public: isPublic && !attachment,
      history: onlyNew ? "new" : "full",
      // Search results are PRIVATE, so a provider whose free tier trains on requests never gets them.
      search: canSearch(target) && searchData,
    };
    // Through the relay, the message and its attachment must fit one sealed envelope.
    const sent =
      attachment && remote ? fitAttachment(frame, attachment, REMOTE_FRAME_BYTES) : attachment;
    if (attachment && !sent) {
      keepSpoken();
      setNotice("Your message leaves no room for the attachment. Shorten the message.");
      return;
    }
    setNotice(null);
    setOffer([]);
    speech.stop();
    sentByVoice.current = spoken !== undefined || draftByVoice.current;
    handsFreeTurn.current = spoken !== undefined;
    if (spoken === undefined) draftByVoice.current = false;
    sentModel.current = to;
    pending.current = text;
    pendingAttachment.current = attachment;
    if (spoken === undefined) setDraft("");
    setAttachment(null);
    setReplying(true);
    setMessages((list) => [
      ...list,
      {
        key: "pending-user",
        role: "user",
        content: text,
        attachment: sent,
        tool_calls: [],
        model: null,
        status: "complete",
        error_code: null,
        sources: [],
      },
    ]);
    try {
      const ws = await connect();
      ws.send(JSON.stringify(sent ? { ...frame, attachment: sent } : frame));
    } catch {
      setMessages((list) => list.filter((m) => m.key !== "pending-user"));
      if (spoken) keepSpoken();
      else setDraft(pending.current);
      setAttachment(pendingAttachment.current);
      setReplying(false);
      setNotice(
        remote
          ? "Can't reach your PC through the relay. Are you signed in?"
          : "Can't reach the runtime. Is it running? Are you signed in?",
      );
    }
  };

  const sendRef = useRef(send);
  useEffect(() => {
    sendRef.current = send;
  });

  // A Hands-free message is sent as it was heard, with no Send needed (anything Syrion would do
  // still needs its card). Text typed in the box is left alone, and isn't sent with it.
  const sendSpoken = useCallback(
    (text: string) => {
      if (replyingRef.current) {
        // Hands-free doesn't listen while Syrion replies, so this is only a late arrival.
        addTranscript(text);
        setNotice("Syrion was still replying, so your words are in the message box. Press Send.");
        return;
      }
      void sendRef.current(undefined, undefined, text);
    },
    [addTranscript],
  );

  // "Syrion" alone: she greets the owner aloud to suit the time of day (ADR-0053), once each time
  // Chat opens; after that a short "Yes?" so the owner needn't wait. Hands-free waits while she
  // speaks, then listens for the message without the wake word.
  const { read: readAloud } = speech;
  const [wakeReply] = useState(wakeReplies);
  const greet = useCallback(() => readAloud("greeting", wakeReply()), [readAloud, wakeReply]);

  const stop = () => socket.current?.send(JSON.stringify({ type: "stop" }));

  const decide = (type: "approved" | "discard") => {
    if (!card) return;
    socket.current?.send(JSON.stringify({ type, approval_id: card.approval.approval_id }));
    setCard(null);
  };

  const tryWith = (name: string) => {
    setModel(name);
    setOffer([]);
    void send(undefined, name);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  const open = (id: string) => {
    setNotice(null);
    api
      .conversation(id)
      .then((body) => {
        setConversationId(id);
        setMessages(body.messages.map(fromStored));
      })
      .catch((error: unknown) => {
        setNotice(describeError(error));
        loadHistory();
      });
  };

  const startNew = () => {
    setConversationId(null);
    setMessages([]);
    setNotice(null);
    setOffer([]);
  };

  const remove = (id: string) => {
    api
      .deleteConversation(id)
      .then(() => {
        if (id === conversationId) startNew();
        loadHistory();
      })
      .catch((error: unknown) => setNotice(describeError(error)));
  };

  const removeAll = () => {
    api
      .deleteAllConversations()
      .then(() => {
        startNew();
        loadHistory();
      })
      .catch((error: unknown) => setNotice(describeError(error)));
  };

  const replyModel = messages.find((m) => m.key === "streaming")?.model;

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    stickToBottom.current = bottom;
    setAtBottom(bottom);
  };

  const scrollToLatest = () => {
    const el = scroller.current;
    if (!el) return;
    stickToBottom.current = true;
    setAtBottom(true);
    el.scrollTop = el.scrollHeight;
  };

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-5">
      {remote ? (
        <div className="flex items-center justify-between gap-2">
          <p className="text-sm text-muted-foreground">
            Saved chats are on your PC&apos;s dashboard.
          </p>
          <Button variant="outline" onClick={startNew} disabled={replying}>
            <Plus aria-hidden="true" />
            New chat
          </Button>
        </div>
      ) : (
        <section
          aria-labelledby="history-heading"
          className="holo-panel rounded-xl border bg-surface/90 p-3 sm:p-4"
        >
          <div className="flex items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => setShowHistory((shown) => !shown)}
              aria-expanded={showHistory}
              aria-controls="chat-history"
              className="flex min-h-10 items-center gap-2 rounded-lg px-1 text-base font-semibold"
            >
              <ChevronDown
                aria-hidden="true"
                className={cn(
                  "size-4 text-primary transition-transform duration-200",
                  !showHistory && "-rotate-90",
                )}
              />
              <span id="history-heading">History</span>
              {conversations !== null && conversations.length > 0 && (
                <Badge tone="accent">{conversations.length}</Badge>
              )}
            </button>
            <Button variant="outline" onClick={startNew} disabled={replying}>
              <Plus aria-hidden="true" />
              New chat
            </Button>
          </div>
          <div
            id="chat-history"
            hidden={!showHistory}
            className="mt-3 max-h-64 overflow-y-auto border-t pt-3"
          >
            <HistoryList
              conversations={conversations}
              current={conversationId}
              onOpen={open}
              onDelete={remove}
              onDeleteAll={removeAll}
              disabled={replying}
            />
          </div>
        </section>
      )}

      <section aria-labelledby="conversation-heading" className="flex min-w-0 flex-col gap-4">
        <h2 id="conversation-heading" className="sr-only">
          Conversation
        </h2>
        {!remote && (
          <ModelPicker
            models={models}
            value={model}
            onChange={(name) => {
              setModel(name);
              setOffer([]);
            }}
            disabled={replying}
          />
        )}

        {showOrb && <VoiceOrb state={orbState} size={240} />}

        <div className="relative">
          <div
            ref={scroller}
            onScroll={onScroll}
            role="region"
            aria-label="Chat messages"
            tabIndex={0}
            className="max-h-[55dvh] [scrollbar-width:thin] overflow-y-auto overscroll-contain rounded-2xl border bg-surface/40 p-3 focus-visible:ring-2 focus-visible:ring-primary/60 focus-visible:outline-none sm:p-4 lg:max-h-[62dvh]"
          >
            <ol aria-label="Messages" className="min-h-48 space-y-4">
              {messages.length === 0 && (
                <li className="rounded-2xl border border-dashed px-6 py-10 text-center text-sm text-muted-foreground">
                  {remote
                    ? "Ask anything. Your PC answers with its default model. Messages are end-to-end encrypted through the relay."
                    : isCloud
                      ? "Ask anything. Each message to a cloud model waits for your approval first."
                      : "Ask anything. Replies come from the model above, on this PC. Nothing leaves it."}
                </li>
              )}
              {messages.map((m) => (
                <MessageView
                  key={m.key}
                  message={m}
                  speech={
                    canSpeak && m.role === "assistant" && m.key !== "streaming" && m.content.trim()
                      ? {
                          speaking: speech.speaking === m.key,
                          onToggle: () =>
                            speech.speaking === m.key
                              ? speech.stop()
                              : speech.read(m.key, m.content),
                        }
                      : null
                  }
                />
              ))}
            </ol>
          </div>
          {!atBottom && messages.length > 0 && (
            <Button
              variant="outline"
              onClick={scrollToLatest}
              className="absolute bottom-3 left-1/2 -translate-x-1/2 rounded-full shadow-lg"
            >
              <ChevronDown aria-hidden="true" />
              Latest
            </Button>
          )}
        </div>

        {card && (
          <CloudCard
            key={card.approval.approval_id}
            card={card}
            onApproved={() => decide("approved")}
            onDiscard={() => decide("discard")}
          />
        )}

        <div role="status" aria-live="polite" className="min-h-5 text-sm">
          {replying && !card && (
            <span className="text-muted-foreground">
              {replyModel ? `Replying with ${replyModel}…` : "Sending…"}
            </span>
          )}
          {replying && card && (
            <span className="text-muted-foreground">
              Waiting for your approval. Nothing is sent yet.
            </span>
          )}
          {notice && !replying && <span>{notice}</span>}
        </div>

        {speech.speaking !== null && (
          <Button variant="outline" onClick={speech.stop} className="self-start">
            <Square aria-hidden="true" />
            Stop speaking
          </Button>
        )}

        {offer.length > 0 && !replying && (
          <div role="group" aria-label="Try another model" className="flex flex-wrap gap-2">
            {offer.map((m) => (
              <Button key={m.name} variant="outline" onClick={() => tryWith(m.name)}>
                Try {modelLabel(m)}
              </Button>
            ))}
          </div>
        )}

        {isCloud && chosen && (
          <CloudOptions
            model={chosen}
            isPublic={isPublic}
            onPublic={setIsPublic}
            onlyNew={onlyNew}
            onOnlyNew={setOnlyNew}
            hasHistory={hasHistory}
            attached={attachment !== null}
            disabled={replying}
          />
        )}

        <div className="flex items-start gap-2 text-sm">
          <input
            id="chat-search"
            type="checkbox"
            className="mt-0.5 size-4 shrink-0"
            checked={searchData && canSearch(chosen)}
            disabled={replying || !canSearch(chosen)}
            onChange={(event) => setSearchData(event.target.checked)}
          />
          <label htmlFor="chat-search">
            Search my data
            <span className="block text-muted-foreground">
              {canSearch(chosen)
                ? "Chat looks in the notes, past chats and projects you allowed in Settings → Chat search, and shows its sources."
                : `Off: what search finds is private, and ${chosen?.provider}'s free tier may use requests to improve its products.`}
            </span>
          </label>
        </div>

        {attachment && (
          <AttachmentChip
            attachment={attachment}
            onRemove={() => setAttachment(null)}
            disabled={replying}
          />
        )}

        <form
          onSubmit={(event) => void send(event)}
          className="holo-panel flex flex-wrap items-center gap-2 rounded-2xl border bg-surface/90 p-2 transition-[border-color,box-shadow] focus-within:border-primary/70 focus-within:shadow-[0_0_0_3px_rgb(var(--glow)/0.15)] sm:p-3"
        >
          <label htmlFor="chat-input" className="sr-only">
            Message
          </label>
          <textarea
            id="chat-input"
            ref={textarea}
            value={draft}
            onChange={(event) => {
              setDraft(event.target.value);
              if (!event.target.value.trim()) draftByVoice.current = false;
            }}
            onKeyDown={onKeyDown}
            rows={3}
            // One message must fit in one sealed envelope through the relay.
            maxLength={remote ? 8000 : 200_000}
            placeholder="Message Syrion (Enter to send, Shift+Enter for a new line)"
            className="min-h-20 w-full basis-full resize-y rounded-xl border-0 bg-transparent px-3 py-2 text-sm leading-relaxed placeholder:text-muted-foreground focus-visible:shadow-none focus-visible:outline-none"
          />
          {canListen && (
            <MicButton
              maxSeconds={voice?.max_seconds ?? 60}
              disabled={card !== null || handsFree !== null}
              onStart={speech.stop}
              onText={addTranscript}
              onNotice={setNotice}
              onState={setMic}
            />
          )}
          {canListen && (
            <HandsFreeButton
              pauseSeconds={voiceChoices.pause}
              paused={replying || card !== null || speech.speaking !== null || mic !== "idle"}
              followUp={followUp}
              wake={wake}
              disabled={card !== null || mic !== "idle"}
              onMessage={sendSpoken}
              onWake={canSpeak ? greet : undefined}
              onNotice={setNotice}
              onState={setHandsFree}
            />
          )}
          {(canListen || canSpeak) && (
            <Button
              variant="ghost"
              aria-expanded={showDevices}
              aria-controls="voice-devices"
              onClick={() => setShowDevices((open) => !open)}
              title="Choose the microphone and speaker"
            >
              <SlidersHorizontal aria-hidden="true" />
              Devices
            </Button>
          )}
          {replying && card ? null : replying ? (
            <Button variant="danger" onClick={stop} className="ml-auto">
              <Square aria-hidden="true" />
              Stop reply
            </Button>
          ) : (
            <Button type="submit" disabled={!draft.trim() || needsPublic} className="ml-auto">
              <SendHorizontal aria-hidden="true" />
              {isCloud ? "Review and send" : "Send"}
            </Button>
          )}
        </form>
        {(canListen || canSpeak) && showDevices && (
          <section
            id="voice-devices"
            aria-label="Voice devices"
            className="holo-panel rounded-xl border bg-surface/90 p-3"
          >
            <VoiceDevices speaker={canSpeak} />
          </section>
        )}
      </section>
    </div>
  );
}
