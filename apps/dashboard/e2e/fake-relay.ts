/**
 * Test only: the relay's origin, faked inside Playwright (ADR-0026).
 *
 * `https://syrion.test` is served by `page.route`: the static export from `out/`, the relay's
 * browser API kept in memory, and a simulated PC that pairs, opens the phone's envelopes and
 * answers them, all with the same crypto module the dashboard uses. The real relay (PHP) and the
 * real runtime have their own tests; the shared vectors prove the two crypto sides agree.
 */
import { existsSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

import type { Page, Route } from "@playwright/test";

import {
  CryptoError,
  PairingSecret,
  b64url,
  b64urlDecode,
  deriveKeys,
  deviceId,
  newKeyPair,
  openEnvelope,
  seal,
  type EnvelopeKeys,
  type Message,
} from "../src/lib/relay/crypto";

export const ORIGIN = "https://syrion.test";
const OUT = path.resolve(__dirname, "../out");
const TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript",
  ".css": "text/css",
  ".json": "application/json",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".txt": "text/plain",
  ".woff2": "font/woff2",
};

const now = () => Math.floor(Date.now() / 1000);

export type Received = { type: string; [key: string]: unknown };

/** Job Finder on the faked PC (ADR-0031): the read's header and its matches, already in pages. */
export type FakeJobs = {
  repo: string | null;
  enabled: boolean;
  header: Record<string, unknown>;
  pages: Record<string, unknown>[][];
  /** The study guides' pages (8a-2a); absent, as from a PC that predates them. */
  guides?: Record<string, unknown>[][];
};

export class FakeRelay {
  readonly secret = crypto.getRandomValues(new Uint8Array(16));
  readonly handle = crypto.getRandomValues(new Uint8Array(32));
  /** What the phone sent the PC, opened. */
  readonly received: Received[] = [];
  approvals: Record<string, unknown>[] = [];
  stopped: { stop_id: string; reason: string | null; engaged_at: number } | null = null;
  /** The PC stops checking in: status is left as it was. */
  pcOffline = false;
  /** The relay forgot this phone, as after a revoke on the PC. */
  revoked = false;
  /** How old the PC's last status is, in seconds. */
  statusAge = 0;
  /** The PC's integrity check of this site (ADR-0027): unverified, it refuses approve and resume. */
  siteVerified = true;
  /** Whether the PC lets a phone approve high-risk (R2) requests. Off by default. */
  remoteR2 = false;
  /** Job Finder on the PC; null is a PC whose Syrion predates Jobs on the phone. */
  jobs: FakeJobs | null = null;
  /** The PC's morning brief; null answers as the PC does while the phone switch is off. */
  brief: Record<string, unknown> | null = null;
  briefAsks: { refresh: boolean }[] = [];
  /** The PC's voice (ADR-0059); null is a PC whose Syrion predates voice on the phone. */
  voice: { words: string; spoken: Uint8Array } | null = null;
  /** Each recording the phone sent, as its mu-law bytes, and each piece it asked to hear. */
  readonly heard: Uint8Array[] = [];
  readonly spoken: { text: string; format: string }[] = [];
  private hearing = new Map<number, Uint8Array>();
  private spokenRest: string | null = null;
  private jobsCard: string | null = null;
  private jobsState: "none" | "waiting" | "ready" | "denied" = "none";

  private pairing: { request: string; reply: string | null } | null = null;
  private pairSecret: PairingSecret | null = null;
  private credentialId: string | null = null;
  private keys: EnvelopeKeys | null = null;
  private device: string | null = null;
  private lastIn = 0;
  /** Envelopes the PC dropped as replays: their seq was not above the last one it took. */
  replayed = 0;
  private landing: Record<string, unknown>[] = [];
  private filed: Promise<void> | null = null;
  private outSeq = 0;
  private statusSeq = 0;
  private outbox: { id: number; envelope: unknown }[] = [];
  private nextId = 1;
  private status: unknown = null;
  private signedIn = false;
  private readonly csrf = b64url(crypto.getRandomValues(new Uint8Array(16)));
  code: string | null = null;

  get fragment(): string {
    return `${b64url(this.secret)}.${b64url(this.handle)}`;
  }

  async install(page: Page): Promise<void> {
    this.pairSecret = await PairingSecret.from(this.secret);
    await page.route(`${ORIGIN}/**`, (route) => this.handle_(route));
  }

  // -- the owner at the PC ---------------------------------------------------------------------

  /** The owner typed the phone's code and confirmed with the PC's passkey. */
  async confirm(): Promise<void> {
    if (!this.pairing || !this.pairSecret) throw new Error("no pairing");
    this.pairing.reply = await this.pairSecret.seal("reply", { v: 1, stage: "paired" });
    await this.putStatus();
  }

  async putStatus(): Promise<void> {
    if (!this.keys || !this.device) return;
    this.status = await seal(this.keys, {
      kind: "status",
      device: this.device,
      seq: ++this.statusSeq,
      ts: now() - this.statusAge,
      message: {
        type: "status",
        stopped: this.stopped !== null,
        stop: this.stopped,
        pending_approvals: this.approvals.length,
        site_verified: this.siteVerified,
        remote_r2: this.remoteR2,
      },
    });
  }

  // -- serving ---------------------------------------------------------------------------------

  private async handle_(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.startsWith("/api/")) return this.api(route, url);
    let file = path.join(OUT, decodeURIComponent(url.pathname));
    if (existsSync(file) && statSync(file).isDirectory()) file = path.join(file, "index.html");
    else if (!path.extname(file) && existsSync(`${file}.html`)) file = `${file}.html`;
    if (!file.startsWith(OUT) || !existsSync(file))
      return route.fulfill({ status: 404, body: "not found" });
    return route.fulfill({
      status: 200,
      body: readFileSync(file),
      headers: { "content-type": TYPES[path.extname(file)] ?? "application/octet-stream" },
    });
  }

  private json(route: Route, status: number, body: unknown) {
    return route.fulfill({
      status,
      contentType: "application/json",
      body: JSON.stringify(body),
    });
  }

  private session() {
    const at = now();
    return {
      passkey_id: "p".repeat(32),
      created_at: at,
      expires_at: at + 43_200,
      idle_expires_at: at + 1800,
      csrf_token: this.csrf,
    };
  }

  private async api(route: Route, url: URL) {
    const request = route.request();
    const method = request.method();
    const body = method === "POST" ? (request.postDataJSON() as Record<string, unknown>) : {};
    const path_ = url.pathname;
    const refuse = (status: number, error: string) => this.json(route, status, { error });

    // Pairing needs no session: the sealed blobs are their own proof.
    if (path_ === "/api/pair" && method === "POST") {
      this.pairing = { request: String(body.request), reply: null };
      await this.takePairRequest();
      return this.json(route, 201, { expires_in: 600 });
    }
    if (path_ === "/api/pair" && method === "GET") {
      if (!this.pairing || url.searchParams.get("id") !== this.pairSecret?.pairId)
        return refuse(404, "not_found");
      return this.json(route, 200, { reply: this.pairing.reply });
    }

    if (path_ === "/api/auth/login/options")
      return this.json(route, 200, {
        challenge_id: "c".repeat(32),
        options: {
          challenge: b64url(crypto.getRandomValues(new Uint8Array(32))),
          rpId: "syrion.test",
          timeout: 120_000,
          userVerification: "required",
          allowCredentials: [],
        },
      });
    if (path_ === "/api/auth/login/verify") {
      const credential = body.credential as { id?: unknown } | undefined;
      if (!this.credentialId || credential?.id !== this.credentialId)
        return refuse(400, "unknown_passkey");
      this.signedIn = true;
      return this.json(route, 200, this.session());
    }

    if (!this.signedIn) return refuse(401, "unauthenticated");
    if (path_ === "/api/auth/session") return this.json(route, 200, this.session());
    if (method === "POST" && request.headers()["x-csrf-token"] !== this.csrf)
      return refuse(403, "csrf");
    if (path_ === "/api/auth/logout") {
      this.signedIn = false;
      return route.fulfill({ status: 204 });
    }

    const device = method === "GET" ? url.searchParams.get("device") : body.device;
    if (path_ === "/api/inbox") {
      if (this.revoked) return refuse(403, "unknown_device");
      await this.land((body.envelope ?? null) as Record<string, unknown>);
      return this.json(route, 201, { id: this.nextId++ });
    }
    if (this.revoked || device !== this.device) return refuse(403, "unknown_device");
    if (path_ === "/api/outbox" && method === "GET") {
      const after = Number(url.searchParams.get("after") ?? 0);
      return this.json(route, 200, {
        envelopes: this.outbox.filter((item) => item.id > after),
        more: false,
      });
    }
    if (path_ === "/api/outbox/ack") {
      const ids = new Set(body.ids as number[]);
      const before = this.outbox.length;
      this.outbox = this.outbox.filter((item) => !ids.has(item.id));
      return this.json(route, 200, { deleted: before - this.outbox.length });
    }
    if (path_ === "/api/status") return this.json(route, 200, { envelope: this.status });
    return refuse(404, "not_found");
  }

  // -- the simulated PC ------------------------------------------------------------------------

  private async takePairRequest() {
    if (!this.pairing || !this.pairSecret) return;
    const request = await this.pairSecret.open("request", this.pairing.request);
    const devicePublic = b64urlDecode(request.device_pub, 43);
    const credential = request.credential as {
      id: string;
      response: { clientDataJSON: string };
    };
    // The passkey must have signed over the challenge bound to this phone's key.
    const client = JSON.parse(
      new TextDecoder().decode(b64urlDecode(credential.response.clientDataJSON)),
    ) as {
      challenge: string;
      origin: string;
    };
    const expected = b64url(await this.pairSecret.registrationChallenge(devicePublic));
    if (client.challenge !== expected || client.origin !== ORIGIN) {
      this.pairing.reply = await this.pairSecret.seal("reply", { v: 1, stage: "refused" });
      return;
    }
    const runtime = await newKeyPair();
    this.device = await deviceId(devicePublic);
    this.keys = await deriveKeys(runtime.privateKey, devicePublic, {
      secret: this.secret,
      device: this.device,
    });
    this.credentialId = credential.id;
    this.code = await this.pairSecret.code(devicePublic, runtime.publicKey);
    this.pairing.reply = await this.pairSecret.seal("reply", {
      v: 1,
      stage: "key",
      runtime_pub: b64url(runtime.publicKey),
      device: this.device,
    });
  }

  private async send(message: Message) {
    if (!this.keys || !this.device) return;
    const envelope = await seal(this.keys, {
      kind: "out",
      device: this.device,
      seq: ++this.outSeq,
      ts: now(),
      message,
    });
    this.outbox.push({ id: this.nextId++, envelope });
  }

  /**
   * Posts sent at the same time can reach the real relay in any order, and it files them as they
   * land. Here, posts landing within a moment of each other are filed last one first, so a phone
   * that doesn't wait for one post before the next is caught.
   */
  private land(envelope: Record<string, unknown>): Promise<void> {
    this.landing.push(envelope);
    this.filed ??= new Promise((resolve) => {
      setTimeout(() => {
        const batch = this.landing.reverse();
        this.landing = [];
        this.filed = null;
        void (async () => {
          for (const item of batch) await this.takeInbox(item);
          resolve();
        })();
      }, 40);
    });
    return this.filed;
  }

  private async takeInbox(envelope: Record<string, unknown>) {
    if (!this.keys) return;
    let opened;
    try {
      opened = await openEnvelope(this.keys, envelope, {
        kind: "in",
        afterSeq: this.lastIn,
        now: now(),
      });
    } catch (error) {
      // Like the PC: an envelope it can't take is dropped and logged, never answered.
      if (error instanceof CryptoError && error.code === "replayed") {
        this.replayed += 1;
        return;
      }
      throw error;
    }
    this.lastIn = opened.seq;
    const message = opened.message as Received;
    this.received.push(message);
    if (this.pcOffline) return;
    if (message.type === "chat") return this.chat(message.frame as Received);
    const rid = message.rid;
    const ok = (data: Record<string, unknown> = {}) =>
      this.send({ type: "result", rid, ok: true, ...data });
    const refuse = (error: string) => this.send({ type: "result", rid, ok: false, error });
    const gated = ["approvals.options", "approvals.approve", "stop.resume.options", "stop.resume"];
    if (gated.includes(message.type) && !this.siteVerified) return refuse("site_unverified");
    if (message.type === "approvals.options" || message.type === "approvals.approve") {
      const ids = new Set((message.items as { approval_id: string }[]).map((i) => i.approval_id));
      const highRisk = this.approvals.some(
        (a) => ids.has(String(a.approval_id)) && a.risk_tier === "R2",
      );
      if (highRisk && !this.remoteR2) return refuse("local_only");
    }
    switch (message.type) {
      case "approvals.list":
        return ok({ approvals: this.approvals });
      case "approvals.options":
        return ok({
          bundle: "b".repeat(64),
          options: {
            challenge: b64url(crypto.getRandomValues(new Uint8Array(32))),
            rpId: "syrion.test",
            timeout: 120_000,
            userVerification: "required",
            allowCredentials: [{ id: this.credentialId, type: "public-key" }],
          },
        });
      case "approvals.approve": {
        const items = message.items as { approval_id: string }[];
        const ids = new Set(items.map((item) => item.approval_id));
        this.approvals = this.approvals.filter((a) => !ids.has(String(a.approval_id)));
        if (this.jobsCard && ids.has(this.jobsCard)) this.jobsState = "ready";
        await this.putStatus();
        return ok({ bundle: "b".repeat(64), approved: items.length });
      }
      case "approvals.deny":
        if (message.approval_id === this.jobsCard) this.jobsState = "denied";
        this.approvals = this.approvals.filter((a) => a.approval_id !== message.approval_id);
        await this.putStatus();
        return ok();
      case "stop.engage":
        this.stopped = { stop_id: "s".repeat(32), reason: null, engaged_at: now() };
        await this.putStatus();
        return ok({ stop_id: this.stopped.stop_id, already_stopped: false, cancelled: 0 });
      case "stop.resume.options":
        return ok({
          stop_id: this.stopped?.stop_id,
          challenge: "r".repeat(64),
          options: {
            challenge: b64url(crypto.getRandomValues(new Uint8Array(32))),
            rpId: "syrion.test",
            timeout: 120_000,
            userVerification: "required",
            allowCredentials: [{ id: this.credentialId, type: "public-key" }],
          },
        });
      case "stop.resume":
        this.stopped = null;
        await this.putStatus();
        return ok({ resumed_by: "passkey:test" });
      case "status.get":
        await this.putStatus();
        return ok();
      case "brief.get":
        this.briefAsks.push({ refresh: message.refresh === true });
        return this.brief ? ok({ brief: this.brief }) : refuse("phone_off");
      case "voice.status":
        if (!this.voice) return refuse("unknown_type");
        return ok({
          listen: true,
          speak: true,
          model: "base.en",
          max_seconds: 60,
          speak_chars: 1000,
        });
      case "voice.hear": {
        if (!this.voice) return refuse("unknown_type");
        const parts = Number(message.parts);
        this.hearing.set(Number(message.part), b64urlDecode(message.audio));
        if (this.hearing.size < parts) return ok({ received: message.part });
        const audio = [...this.hearing.entries()].sort(([a], [b]) => a - b).map(([, b]) => b);
        this.hearing.clear();
        const all = new Uint8Array(audio.reduce((n, b) => n + b.length, 0));
        audio.reduce((at, b) => (all.set(b, at), at + b.length), 0);
        this.heard.push(all);
        return ok({ text: this.voice.words, seconds: all.length / 16000 });
      }
      case "voice.speak": {
        if (!this.voice) return refuse("unknown_type");
        this.spoken.push({ text: String(message.text), format: String(message.format) });
        // Two parts, as a long piece comes from the PC.
        const encoded = b64url(this.voice.spoken);
        const half = Math.ceil(encoded.length / 2);
        this.spokenRest = encoded.slice(half);
        return ok({
          format: message.format,
          audio: encoded.slice(0, half),
          parts: 2,
          clip: "c".repeat(32),
        });
      }
      case "voice.part":
        return this.spokenRest === null ? refuse("gone") : ok({ audio: this.spokenRest });
      default:
        if (this.jobs && message.type.startsWith("jobs.")) return this.job(message, ok, refuse);
        return this.send({ type: "result", rid, ok: false, error: "unknown_type" });
    }
  }

  private async job(
    message: Received,
    ok: (data?: Record<string, unknown>) => Promise<void>,
    refuse: (error: string) => Promise<void>,
  ) {
    const jobs = this.jobs;
    if (!jobs) return refuse("unknown_type");
    switch (message.type) {
      case "jobs.status":
        return ok({ repo: jobs.repo, enabled: jobs.enabled });
      case "jobs.read": {
        if (!jobs.enabled) return refuse("source_off");
        this.approvals = this.approvals.filter((a) => a.approval_id !== this.jobsCard);
        this.jobsCard = "f".repeat(32);
        this.jobsState = "waiting";
        const card = {
          approval_id: this.jobsCard,
          operation_hash: "e".repeat(64),
          agent_id: "jobs",
          tool: "jobfinder.read",
          target: jobs.repo,
          params: {},
          scope: `Read Job Finder's latest matches from ${jobs.repo}`,
          data_read: "git fetches the newest main from GitHub with your saved sign-in.",
          data_written_or_sent: "git updates its own copy of GitHub's main inside the clone.",
          destination: "Only the paired phone that asked, sealed end to end through the relay",
          expected_result: "Today's brief and every match",
          risks: "Job text is shown as plain text only.",
          risk_tier: "R0",
          reversible: true,
          created_at: now(),
          expires_at: now() + 300,
          provenance: { conversation_id: null, sources_read: [] },
        };
        this.approvals.push(card);
        await this.putStatus();
        return ok({ approval: card });
      }
      case "jobs.cancel": {
        const waiting = this.jobsState === "waiting";
        this.approvals = this.approvals.filter((a) => a.approval_id !== this.jobsCard);
        this.jobsState = "none";
        return ok({ cancelled: waiting });
      }
      case "jobs.state": {
        const state = this.jobsState;
        if (state === "waiting") return ok({ state, approval_id: this.jobsCard });
        if (state === "denied") {
          this.jobsState = "none";
          return ok({ state: "ended", code: "denied" });
        }
        if (state === "ready") {
          const total = jobs.pages.reduce((sum, page) => sum + page.length, 0);
          const guides = jobs.guides ? { guide_pages: jobs.guides.length } : {};
          return ok({ state, ...jobs.header, total, pages: jobs.pages.length, ...guides });
        }
        return ok({ state: "none" });
      }
      case "jobs.page": {
        const page = jobs.pages[Number(message.page)];
        if (this.jobsState !== "ready") return refuse("not_ready");
        return page ? ok({ page: message.page, matches: page }) : refuse("bad_page");
      }
      case "jobs.guide": {
        const page = jobs.guides?.[Number(message.page)];
        if (this.jobsState !== "ready") return refuse("not_ready");
        return page ? ok({ page: message.page, guides: page }) : refuse("bad_page");
      }
      case "jobs.done":
        this.jobsState = "none";
        return ok();
      default:
        return refuse("unknown_type");
    }
  }

  private async chat(frame: Received) {
    if (frame.type !== "send") return;
    await this.send({
      type: "chat",
      frames: [
        { type: "started", conversation_id: "v".repeat(32), model: "qwen3:4b", seq: 2 },
        { type: "delta", content: "Hello from your PC." },
        { type: "done", status: "complete", seq: 2, error_code: null, detail: "" },
      ],
    });
  }
}
