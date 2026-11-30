"use client";

import { Square, SendHorizontal, Trash2, Plus } from "lucide-react";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  api,
  chatSocketUrl,
  describeError,
  type ChatMessage,
  type Conversation,
  type SystemStatus,
} from "@/lib/runtime";
import { cn } from "@/lib/utils";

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
  | { type: "error"; code: string };

/** A message on screen. A reply being streamed has no seq yet. */
type Shown = Omit<ChatMessage, "seq" | "created_at"> & { key: string };

const REFUSALS: Record<string, string> = {
  stopped: "The emergency stop is on. Resume it before chatting.",
  unknown_model: "That model isn't registered.",
  model_missing: "That model isn't installed in Ollama. Pull it, or choose another.",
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
  approval_required: "Cloud models need your approval for each message, which isn't built yet.",
  not_configured: "That cloud provider has no API key. Set one with `syrion keys set` at the PC.",
  auth_failed: "The cloud provider refused its API key. Set a new one with `syrion keys set`.",
};

function refusal(code: string, detail: string): string {
  // The guard's own sentence is the useful part: it names what is short and which models fit.
  if (code === "insufficient_resources" && detail) return `Not enough free memory: ${detail}`;
  // It says which free limit ran out and when to try again; the owner picks what to do next.
  if (code === "rate_limited" && detail) return detail;
  return REFUSALS[code] ?? (detail || `The runtime refused (${code}).`);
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
        {!models && <option value="">Loading…</option>}
        {models?.map((m) => (
          <option key={m.name} value={m.name}>
            {m.name}
            {m.default ? " (default)" : ""}
            {m.installed === false ? " – not installed" : m.fits ? "" : " – doesn't fit now"}
          </option>
        ))}
      </select>
      {chosen && !chosen.fits && (
        <span className="text-sm text-muted-foreground">{chosen.reason}</span>
      )}
    </div>
  );
}

function MessageView({ message }: { message: Shown }) {
  const mine = message.role === "user";
  return (
    <li className={cn("flex", mine ? "justify-end" : "justify-start")}>
      <div
        className={cn(
          "max-w-[85%] space-y-1.5 rounded-lg px-3 py-2 text-sm",
          mine ? "bg-primary text-primary-foreground" : "border bg-surface",
        )}
      >
        <p className="sr-only">{mine ? "You said:" : "Syrion said:"}</p>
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
        {!mine && (
          <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <span className="font-mono">{message.model}</span>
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

/** The dashboard chat. Closing the page closes the socket, which stops a reply in progress. */
export function Chat() {
  const [models, setModels] = useState<Model[] | null>(null);
  const [model, setModel] = useState("");
  const [conversations, setConversations] = useState<Conversation[] | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Shown[]>([]);
  const [draft, setDraft] = useState("");
  const [replying, setReplying] = useState(false);
  const replyingRef = useRef(false);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const pending = useRef<string>("");

  const loadHistory = useCallback(() => {
    api
      .conversations()
      .then((body) => setConversations(body.conversations))
      .catch((error: unknown) => setNotice(describeError(error)));
  }, []);

  useEffect(() => {
    api
      .systemStatus()
      .then((status) => {
        // Cloud models need the owner's approval for each message, and the approval cards
        // aren't built yet (ADR-0021), so the chat offers only the models on this PC.
        const local = status.models.filter((m) => !m.cloud);
        setModels(local);
        setModel((current) => current || (local.find((m) => m.default)?.name ?? ""));
      })
      .catch((error: unknown) => setNotice(describeError(error)));
    loadHistory();
  }, [loadHistory]);

  const onFrame = useCallback(
    (frame: ServerFrame) => {
      switch (frame.type) {
        case "refused":
          // Nothing was stored: give the text back so it can be sent again, maybe to another model.
          setMessages((list) => list.filter((m) => m.key !== "pending-user"));
          setDraft(pending.current);
          setReplying(false);
          setNotice(refusal(frame.code, frame.detail));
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

  const connect = useCallback((): Promise<WebSocket> => {
    const open = socket.current;
    if (open && open.readyState === WebSocket.OPEN) return Promise.resolve(open);
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(chatSocketUrl());
      ws.onopen = () => resolve(ws);
      ws.onmessage = (event) => {
        try {
          onFrame(JSON.parse(String(event.data)) as ServerFrame);
        } catch {
          setNotice("The runtime sent something the dashboard couldn't read.");
        }
      };
      ws.onclose = () => {
        if (socket.current === ws) socket.current = null;
        if (replyingRef.current)
          setNotice("The connection to the runtime closed. The reply was stopped.");
        setReplying(false);
        reject(new Error("closed"));
      };
      socket.current = ws;
    });
  }, [onFrame]);

  useEffect(() => {
    replyingRef.current = replying;
  }, [replying]);

  useEffect(() => () => socket.current?.close(), []);

  const send = async (event?: FormEvent) => {
    event?.preventDefault();
    const content = draft.trim();
    if (!content || replying) return;
    setNotice(null);
    pending.current = draft;
    setDraft("");
    setReplying(true);
    setMessages((list) => [
      ...list,
      {
        key: "pending-user",
        role: "user",
        content: draft,
        tool_calls: [],
        model: null,
        status: "complete",
        error_code: null,
      },
    ]);
    try {
      const ws = await connect();
      ws.send(
        JSON.stringify({
          type: "send",
          content: draft,
          model: model || null,
          conversation_id: conversationId,
        }),
      );
    } catch {
      setMessages((list) => list.filter((m) => m.key !== "pending-user"));
      setDraft(pending.current);
      setReplying(false);
      setNotice("Can't reach the runtime. Is it running? Are you signed in?");
    }
  };

  const stop = () => socket.current?.send(JSON.stringify({ type: "stop" }));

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

  return (
    <div className="grid gap-6 lg:grid-cols-[16rem_1fr]">
      <section aria-labelledby="history-heading" className="space-y-3 lg:order-none">
        <div className="flex items-center justify-between gap-2">
          <h2 id="history-heading" className="text-base font-semibold">
            History
          </h2>
          <Button variant="outline" onClick={startNew} disabled={replying}>
            <Plus aria-hidden="true" />
            New chat
          </Button>
        </div>
        <HistoryList
          conversations={conversations}
          current={conversationId}
          onOpen={open}
          onDelete={remove}
          onDeleteAll={removeAll}
          disabled={replying}
        />
      </section>

      <section aria-labelledby="conversation-heading" className="flex min-w-0 flex-col gap-4">
        <h2 id="conversation-heading" className="sr-only">
          Conversation
        </h2>
        <ModelPicker models={models} value={model} onChange={setModel} disabled={replying} />

        <ol aria-label="Messages" className="min-h-48 space-y-3">
          {messages.length === 0 && (
            <li className="text-sm text-muted-foreground">
              Ask anything. Replies come from the model above, on this PC. Nothing leaves it.
            </li>
          )}
          {messages.map((m) => (
            <MessageView key={m.key} message={m} />
          ))}
        </ol>

        <div role="status" aria-live="polite" className="min-h-5 text-sm">
          {replying && (
            <span className="text-muted-foreground">
              {replyModel ? `Replying with ${replyModel}…` : "Sending…"}
            </span>
          )}
          {notice && !replying && <span>{notice}</span>}
        </div>

        <form onSubmit={(event) => void send(event)} className="flex flex-col gap-2 sm:flex-row">
          <label htmlFor="chat-input" className="sr-only">
            Message
          </label>
          <textarea
            id="chat-input"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
            rows={3}
            maxLength={200_000}
            placeholder="Message Syrion (Enter to send, Shift+Enter for a new line)"
            className="min-h-20 flex-1 resize-y rounded-md border bg-background px-3 py-2 text-sm"
          />
          {replying ? (
            <Button variant="danger" onClick={stop} className="sm:self-end">
              <Square aria-hidden="true" />
              Stop reply
            </Button>
          ) : (
            <Button type="submit" disabled={!draft.trim()} className="sm:self-end">
              <SendHorizontal aria-hidden="true" />
              Send
            </Button>
          )}
        </form>
      </section>
    </div>
  );
}
