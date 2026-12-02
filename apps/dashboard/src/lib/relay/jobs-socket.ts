/**
 * The Jobs page's transport on the phone (ADR-0031, part 8a-1b): shaped like the WebSocket the
 * page uses on the PC, and sending it the same frames, but built from sealed relay requests.
 *
 * `read` asks the PC for a card; the phone approves it with its own passkey like any other card.
 * The PC runs the read on its own once approved, and this socket asks how it is going every two
 * seconds. When it is ready the matches arrive in pages that each fit one sealed message, are put
 * back together here, followed by the study guides' pages (8a-2a), and the PC is told to forget
 * them. Nothing is saved in the browser.
 *
 * Meanwhile it sends the page `progress` frames, which the PC's own socket never sends: the PC
 * reads in a second or two, but the phone's pages take a round trip each through the relay.
 */
import { ApiError } from "@/lib/errors";
import type { Guide, JobsResult, Match } from "@/lib/jobs";
import type { RelayLink } from "@/lib/relay/link";

const WATCH_MS = 2_000;
const PAGES_AT_ONCE = 4;

type State =
  | { state: "none" }
  | { state: "waiting" | "loading"; approval_id: string }
  | { state: "ended" | "refused"; code: string }
  | ({ state: "ready"; pages: number; guide_pages?: number; total: number } & Omit<
      JobsResult,
      "matches" | "guides"
    >);

export class RelayJobsSocket {
  static readonly OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  private approvalId: string | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private watching = 0; // which watch is current; an older one stops when it sees a newer
  private readonly unwatch: () => void;

  constructor(private readonly link: RelayLink) {
    this.unwatch = link.subscribe(() => {
      if (link.state.ended) this.close();
    });
    queueMicrotask(() => {
      if (this.readyState !== 0) return;
      this.readyState = RelayJobsSocket.OPEN;
      this.onopen?.();
    });
  }

  send(text: string): void {
    const frame = JSON.parse(text) as { type?: string };
    if (frame.type === "read") void this.read();
    else if (frame.type === "cancel") void this.cancel();
    else this.emit({ type: "error", code: "invalid_frame" });
  }

  close(): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.stopWatching();
    // As on the PC, closing the page discards a card still waiting.
    if (this.approvalId) void this.link.request("jobs.cancel").catch(() => undefined);
    this.approvalId = null;
    this.unwatch();
    this.onclose?.();
  }

  private emit(frame: Record<string, unknown>) {
    if (this.readyState === RelayJobsSocket.OPEN) this.onmessage?.({ data: JSON.stringify(frame) });
  }

  private refused(error: unknown) {
    const code = error instanceof ApiError ? error.code : "unreachable";
    this.emit({ type: "refused", code, detail: "" });
  }

  private async read() {
    try {
      const { approval } = await this.link.request<{ approval: { approval_id: string } }>(
        "jobs.read",
      );
      this.approvalId = approval.approval_id;
      this.emit({ type: "approval_needed", approval });
      this.watch();
    } catch (error) {
      this.refused(error);
    }
  }

  private async cancel() {
    const approvalId = this.approvalId;
    this.stopWatching();
    this.approvalId = null;
    try {
      const { cancelled } = await this.link.request<{ cancelled: boolean }>("jobs.cancel");
      if (cancelled && approvalId)
        this.emit({ type: "ended", approval_id: approvalId, status: "cancelled" });
    } catch (error) {
      this.refused(error);
    }
  }

  private stopWatching() {
    this.watching += 1;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private watch() {
    this.stopWatching();
    const mine = this.watching;
    const tick = async () => {
      if (mine !== this.watching || this.readyState !== RelayJobsSocket.OPEN) return;
      let state: State;
      try {
        state = await this.link.request<State>("jobs.state");
      } catch (error) {
        if (mine !== this.watching) return;
        this.approvalId = null;
        this.refused(error);
        return;
      }
      if (mine !== this.watching) return;
      if (state.state === "waiting" || state.state === "loading") {
        if (state.state === "loading") this.emit({ type: "progress", loaded: 0, pages: null });
        this.timer = setTimeout(() => void tick(), WATCH_MS);
        return;
      }
      const approvalId = this.approvalId;
      this.approvalId = null;
      if (state.state === "ended")
        this.emit({ type: "ended", approval_id: approvalId, status: state.code });
      else if (state.state === "refused")
        this.emit({ type: "refused", code: state.code, detail: "" });
      else if (state.state === "ready") await this.take(state, approvalId, mine);
      else this.emit({ type: "refused", code: "lost", detail: "" });
    };
    this.timer = setTimeout(() => void tick(), WATCH_MS);
  }

  private async take(
    ready: Extract<State, { state: "ready" }>,
    approvalId: string | null,
    mine: number,
  ) {
    const { pages, total } = ready;
    const guidePages = ready.guide_pages ?? 0; // an older PC sends no guides
    const all = pages + guidePages;
    const parts: Match[][] = new Array<Match[]>(pages);
    const guideParts: Guide[][] = new Array<Guide[]>(guidePages);
    let next = 0;
    let loaded = 0;
    const progress = () => {
      if (mine === this.watching) this.emit({ type: "progress", loaded, pages: all });
    };
    progress();
    const worker = async () => {
      while (next < all) {
        const number = next++;
        if (number < pages) {
          const page = await this.link.request<{ page: number; matches: Match[] }>("jobs.page", {
            page: number,
          });
          parts[number] = page.matches;
        } else {
          const page = await this.link.request<{ page: number; guides: Guide[] }>("jobs.guide", {
            page: number - pages,
          });
          guideParts[number - pages] = page.guides;
        }
        loaded += 1;
        progress();
      }
    };
    try {
      await Promise.all(Array.from({ length: Math.min(PAGES_AT_ONCE, all) }, worker));
    } catch (error) {
      if (mine === this.watching) this.refused(error);
      return;
    }
    void this.link.request("jobs.done").catch(() => undefined);
    if (mine !== this.watching) return;
    const matches = parts.flat();
    if (matches.length !== total) {
      this.emit({ type: "refused", code: "incomplete", detail: "" });
      return;
    }
    const result: JobsResult = {
      fetched: ready.fetched,
      fetch_problem: ready.fetch_problem,
      commit: ready.commit,
      committed: ready.committed,
      skipped: ready.skipped,
      brief: ready.brief,
      report: ready.report ?? null,
      guides: guideParts.flat(),
      matches,
    };
    this.emit({ type: "result", approval_id: approvalId, tool: "jobfinder.read", result });
  }
}
