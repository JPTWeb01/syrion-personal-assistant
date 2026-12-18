/**
 * The remote dashboard's link to the PC through the relay (ADR-0025, ADR-0026).
 *
 * Everything the phone asks is sealed with its `in` key and posted to the relay's inbox. The PC
 * polls the relay, acts, and seals its answers with the `out` key into this phone's outbox, which
 * the link polls every 2 seconds while the page is visible. Requests carry a random `rid` the
 * answer repeats. Chat frames arrive as they are produced, deltas merged.
 *
 * The PC is "online" while its sealed status snapshot (one every 30 seconds) is fresh. The relay
 * only ever sees ciphertext, ids and timing.
 */
import { useSyncExternalStore } from "react";

import { ApiError } from "@/lib/errors";
import { relay } from "@/lib/relay/client";
import { CryptoError, openEnvelope, seal, type Message } from "@/lib/relay/crypto";
import { accept, lastSeq, nextSeq, type PairedPhone } from "@/lib/relay/store";

export type StatusSnapshot = {
  stopped: boolean;
  stop: { stop_id: string; reason: string | null; engaged_at: number } | null;
  pending_approvals: number;
  /** The PC's last integrity check of this site passed and is fresh (ADR-0027). */
  site_verified?: boolean;
  /** The PC lets this phone approve high-risk (R2) requests. */
  remote_r2?: boolean;
};

export type PcState =
  | { kind: "checking" }
  | { kind: "online"; seenAt: number }
  | { kind: "offline"; seenAt: number | null }
  /** The PC's snapshot is from the future: this phone's clock is wrong, and every envelope fails. */
  | { kind: "clock" };

export type LinkView = {
  pc: PcState;
  status: StatusSnapshot | null;
  relayReachable: boolean;
  /** Why the link ended: the session expired, or the relay no longer knows this phone. */
  ended: null | "signed_out" | "unknown_device";
};

/** A snapshot this old means the PC has missed three updates. */
export const ONLINE_WITHIN = 90;
/** The PC drops anything sealed more than 5 minutes before it reads it. */
export const REQUEST_TIMEOUT_MS = 60_000;
const POLL_VISIBLE_MS = 2_000;
/** While an answer is awaited, such as a spoken piece (ADR-0059), the outbox is read more often. */
const POLL_WAITING_MS = 1_000;
const POLL_HIDDEN_MS = 15_000;
const STATUS_EVERY_MS = 10_000;

const now = () => Math.floor(Date.now() / 1000);

type Pending = {
  resolve: (data: Record<string, unknown>) => void;
  reject: (error: Error) => void;
  timer: ReturnType<typeof setTimeout>;
};

export class RelayLink {
  private view: LinkView = {
    pc: { kind: "checking" },
    status: null,
    relayReachable: true,
    ended: null,
  };
  private readonly listeners = new Set<() => void>();
  private readonly chatListeners = new Set<(frames: Record<string, unknown>[]) => void>();
  private readonly pending = new Map<string, Pending>();
  private after = 0;
  private statusAt = 0;
  private wakeUp: (() => void) | null = null;
  /** The last message being posted; the next one waits for it (see `send`). */
  private sending: Promise<unknown> = Promise.resolve();

  constructor(readonly phone: PairedPhone) {}

  get state(): LinkView {
    return this.view;
  }

  get device(): string {
    return this.phone.device;
  }

  private update(changes: Partial<LinkView>) {
    this.view = { ...this.view, ...changes };
    for (const listener of this.listeners) listener();
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  onChat(listener: (frames: Record<string, unknown>[]) => void): () => void {
    this.chatListeners.add(listener);
    return () => this.chatListeners.delete(listener);
  }

  start(): void {
    void this.loop();
  }

  end(reason: LinkView["ended"] = "signed_out"): void {
    if (this.view.ended) return;
    for (const [rid, pending] of this.pending) {
      clearTimeout(pending.timer);
      pending.reject(new ApiError(401, "unauthenticated"));
      this.pending.delete(rid);
    }
    this.update({ ended: reason });
    this.wake();
  }

  private wake() {
    this.wakeUp?.();
  }

  private sleep(ms: number): Promise<void> {
    return new Promise((resolve) => {
      const timer = setTimeout(done, ms);
      function done() {
        clearTimeout(timer);
        resolve();
      }
      this.wakeUp = done;
    });
  }

  private async loop() {
    while (!this.view.ended) {
      if (Date.now() - this.statusAt >= STATUS_EVERY_MS) await this.refreshStatus();
      await this.pollOutbox();
      if (this.view.ended) break;
      const visible = typeof document === "undefined" || document.visibilityState === "visible";
      await this.sleep(
        this.pending.size > 0 ? POLL_WAITING_MS : visible ? POLL_VISIBLE_MS : POLL_HIDDEN_MS,
      );
    }
  }

  private fail(error: unknown) {
    if (error instanceof ApiError && error.status === 401) this.end("signed_out");
    else if (error instanceof ApiError && error.code === "unknown_device")
      this.end("unknown_device");
    else if (!(error instanceof ApiError)) this.update({ relayReachable: false });
  }

  // -- the PC's answers --------------------------------------------------------------------------

  private async pollOutbox() {
    try {
      for (let pages = 0; pages < 10 && !this.view.ended; pages++) {
        const page = await relay.readOutbox(this.device, this.after);
        if (!this.view.relayReachable) this.update({ relayReachable: true });
        const ids: number[] = [];
        for (const item of page.envelopes) {
          this.after = Math.max(this.after, item.id);
          ids.push(item.id);
          await this.take(item.envelope);
        }
        // Read means done: a refused envelope is dropped too, so it can't block the queue.
        if (ids.length > 0) await relay.ackOutbox(this.device, ids);
        if (!page.more || ids.length === 0) break;
      }
    } catch (error) {
      this.fail(error);
    }
  }

  private async take(envelope: unknown) {
    let message: Message;
    try {
      const opened = await openEnvelope(this.phone.keys, envelope, {
        kind: "out",
        afterSeq: await lastSeq("out"),
        now: now(),
      });
      await accept("out", opened.seq);
      message = opened.message;
    } catch (error) {
      if (error instanceof CryptoError) return; // forged, replayed or stale: never acted on
      throw error;
    }
    if (message.type === "result" && typeof message.rid === "string") {
      const pending = this.pending.get(message.rid);
      if (!pending) return;
      this.pending.delete(message.rid);
      clearTimeout(pending.timer);
      const { ok, error } = message;
      const data = Object.fromEntries(
        Object.entries(message).filter(([key]) => !["type", "rid", "ok", "error"].includes(key)),
      );
      if (ok === true) pending.resolve(data);
      else pending.reject(new ApiError(409, typeof error === "string" ? error : "refused"));
    } else if (message.type === "chat" && Array.isArray(message.frames)) {
      const frames = message.frames.filter(
        (frame): frame is Record<string, unknown> => typeof frame === "object" && frame !== null,
      );
      for (const listener of this.chatListeners) listener(frames);
    }
  }

  // -- status ------------------------------------------------------------------------------------

  /** Read the PC's latest sealed snapshot. Its `ts` says when the PC was last there. */
  async refreshStatus(): Promise<LinkView> {
    this.statusAt = Date.now();
    let envelope: unknown;
    try {
      ({ envelope } = await relay.status(this.device));
      if (!this.view.relayReachable) this.update({ relayReachable: true });
    } catch (error) {
      this.fail(error);
      return this.view;
    }
    const seenAt =
      this.view.pc.kind === "online" || this.view.pc.kind === "offline"
        ? this.view.pc.seenAt
        : null;
    if (envelope === null || envelope === undefined) {
      this.update({ pc: { kind: "offline", seenAt } });
      return this.view;
    }
    const at = now();
    try {
      // The same snapshot comes back until the PC sends a newer one: seeing it again is fine.
      const last = await lastSeq("status");
      const opened = await openEnvelope(this.phone.keys, envelope, {
        kind: "status",
        afterSeq: Math.max(0, last - 1),
        now: at,
      });
      await accept("status", opened.seq);
      const status = opened.message as unknown as StatusSnapshot;
      this.update({
        status,
        pc:
          at - opened.ts <= ONLINE_WITHIN
            ? { kind: "online", seenAt: opened.ts }
            : { kind: "offline", seenAt: opened.ts },
      });
    } catch (error) {
      if (!(error instanceof CryptoError)) throw error;
      const ts = (envelope as { ts?: unknown }).ts;
      if (error.code === "stale" && typeof ts === "number")
        this.update({ pc: ts > at ? { kind: "clock" } : { kind: "offline", seenAt: ts } });
      // Anything else is the relay's doing or an older snapshot: keep what was known.
    }
    return this.view;
  }

  // -- requests ----------------------------------------------------------------------------------

  /**
   * The PC takes an envelope only if its seq is above the last one it took, and drops it as a
   * replay otherwise. Posts sent together can reach the relay in any order, so each message is
   * numbered, sealed and posted only once the one before it is in the relay.
   */
  private send(message: Message): Promise<void> {
    const turn = this.sending.then(() => this.sendNow(message));
    this.sending = turn.catch(() => undefined);
    return turn;
  }

  private async sendNow(message: Message) {
    if (this.view.ended) throw new ApiError(401, "unauthenticated");
    const envelope = await seal(this.phone.keys, {
      kind: "in",
      device: this.device,
      seq: await nextSeq(),
      ts: now(),
      message,
    });
    try {
      await relay.postInbox(envelope);
    } catch (error) {
      this.fail(error);
      throw error;
    }
    this.wake();
  }

  /** Ask the PC for something and wait for its answer. */
  async request<T>(type: string, body: Record<string, unknown> = {}): Promise<T> {
    const rid = Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
    const answer = new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(rid);
        reject(new ApiError(504, "pc_offline"));
      }, REQUEST_TIMEOUT_MS);
      this.pending.set(rid, { resolve, reject, timer });
    });
    try {
      await this.send({ type, rid, ...body });
    } catch (error) {
      const pending = this.pending.get(rid);
      if (pending) clearTimeout(pending.timer);
      this.pending.delete(rid);
      throw error;
    }
    return (await answer) as T;
  }

  /** One chat frame, exactly as the local WebSocket would send it. */
  chat(frame: Record<string, unknown>): Promise<void> {
    return this.send({ type: "chat", frame });
  }
}

// -- the one link of this page ---------------------------------------------------------------------

let current: RelayLink | null = null;
const holders = new Set<() => void>();

export function currentLink(): RelayLink | null {
  return current && !current.state.ended ? current : null;
}

export function startLink(phone: PairedPhone): RelayLink {
  const live = currentLink();
  if (live && live.device === phone.device) return live;
  current?.end();
  current = new RelayLink(phone);
  current.start();
  for (const holder of holders) holder();
  return current;
}

export function stopLink(): void {
  current?.end();
  current = null;
  for (const holder of holders) holder();
}

/** The link's state for a component, or null without a link (local mode, or signed out). */
export function useLinkView(): LinkView | null {
  return useSyncExternalStore(
    (listener) => {
      // Re-subscribe to the new link whenever it changes.
      let inner = current?.subscribe(listener);
      const onLink = () => {
        inner?.();
        inner = current?.subscribe(listener);
        listener();
      };
      holders.add(onLink);
      return () => {
        holders.delete(onLink);
        inner?.();
      };
    },
    () => current?.state ?? null,
    () => null,
  );
}

/** The chat's transport in remote mode: shaped like the WebSocket the local chat uses. */
export class RelayChatSocket {
  static readonly OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  private readonly unsubscribe: () => void;
  private readonly unwatch: () => void;

  constructor(private readonly link: RelayLink) {
    this.unsubscribe = link.onChat((frames) => {
      for (const frame of frames) this.onmessage?.({ data: JSON.stringify(frame) });
    });
    this.unwatch = link.subscribe(() => {
      if (link.state.ended) this.close();
    });
    queueMicrotask(() => {
      if (this.readyState !== 0) return;
      this.readyState = RelayChatSocket.OPEN;
      this.onopen?.();
    });
  }

  send(text: string): void {
    const frame = JSON.parse(text) as Record<string, unknown>;
    this.link.chat(frame).catch(() => this.close());
  }

  close(): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.unsubscribe();
    this.unwatch();
    this.onclose?.();
  }
}
