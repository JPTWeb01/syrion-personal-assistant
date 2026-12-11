/**
 * Hands-free (ADR-0051 amendment, T-22): say "Syrion" and the message is sent after a pause;
 * speech without the wake word is never sent, nor is anything when the box already holds text.
 * Chromium's fake microphone plays a short burst of sound and then silence, from a file made here.
 */
import { writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

import { greetingsFor } from "../src/lib/greetings";
import type { SystemStatus, VoiceStatus } from "../src/lib/runtime";

/** A WAV: quiet, then `sound` seconds of a voice-like hum (rising and falling), then quiet. */
function speechFile(sound: number, after: number, rate = 48_000): Buffer {
  const lead = 0.5;
  const samples = Math.round((lead + sound + after) * rate);
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24);
  wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < samples; i++) {
    const t = i / rate - lead;
    const on = t >= 0 && t < sound;
    const level = on ? 0.35 * (0.6 + 0.4 * Math.sin(2 * Math.PI * 4 * t)) : 0;
    const value =
      level * (Math.sin(2 * Math.PI * 220 * t) * 0.6 + Math.sin(2 * Math.PI * 660 * t) * 0.4);
    wav.writeInt16LE(Math.round(value * 0x7fff), 44 + i * 2);
  }
  return wav;
}

const FILE = path.join(tmpdir(), `syrion-hands-free-${process.pid}.wav`);
writeFileSync(FILE, speechFile(1.2, 30));

test.use({
  permissions: ["microphone"],
  launchOptions: {
    args: [
      "--use-fake-device-for-media-stream",
      "--use-fake-ui-for-media-stream",
      `--use-file-for-fake-audio-capture=${FILE}%noloop`,
    ],
  },
});

const NOW = Math.floor(Date.now() / 1000);
const MODEL = "qwen3:4b-instruct-2507-q4_K_M";
const ID = "a".repeat(32);

const READY: VoiceStatus = {
  listen: true,
  speak: true,
  model: "base.en",
  max_seconds: 60,
  speak_chars: 1000,
};

const STATUS = {
  taken_at: NOW,
  cpu: { available: true, reason: null, percent: 10, cores: 16 },
  memory: { available: true, reason: null, total_bytes: 1, available_bytes: 1 },
  disk: { available: true, reason: null, total_bytes: 1, free_bytes: 1 },
  gpu: { available: false, reason: "none", devices: [] },
  ollama: { reachable: true, version: "0.40.16", detail: null, loaded: [] },
  models: [
    {
      name: MODEL,
      role: "instruct",
      provider: "ollama",
      cloud: false,
      free_tier_trains: false,
      default: true,
      installed: true,
      loaded: false,
      fits: true,
      reason: "fits",
      switched_off: false,
    },
  ],
} as SystemStatus;

/** A quarter of a second of silence as a WAV, like a short spoken reply. */
function shortReply(rate = 22050): Buffer {
  const samples = Math.round(rate / 4);
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24);
  wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(samples * 2, 40);
  return wav;
}

type Calls = { transcribe: number; speak: string[] };

/** Signed in, voice ready, and every bit of speech heard as `heard`. */
async function signedIn(page: Page, heard: string) {
  // A one-second pause keeps the tests short (the owner's default is two).
  await page.addInitScript(() => {
    if (window.localStorage.getItem("syrion-voice-pause") === null)
      window.localStorage.setItem("syrion-voice-pause", "1");
  });
  const calls: Calls = { transcribe: 0, speak: [] };
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({
      json: {
        created_at: NOW,
        expires_at: NOW + 3600,
        idle_expires_at: NOW + 900,
        passkey_id: "0".repeat(32),
        passkey_label: "Test PC",
      },
    }),
  );
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/stop", (route) =>
    route.fulfill({
      json: {
        stopped: false,
        stop_id: null,
        source: null,
        reason: null,
        engaged_at: null,
        in_flight: [],
      },
    }),
  );
  await page.route("**/api/system/status", (route) => route.fulfill({ json: STATUS }));
  await page.route("**/api/chat/conversations", (route) =>
    route.fulfill({ json: { conversations: [] } }),
  );
  await page.route("**/api/voice", (route) => route.fulfill({ json: READY }));
  await page.route("**/api/voice/transcribe", (route) => {
    calls.transcribe += 1;
    return route.fulfill({ json: { text: heard, seconds: 1.5 } });
  });
  await page.route("**/api/voice/speak", (route) => {
    calls.speak.push((route.request().postDataJSON() as { text: string }).text);
    return route.fulfill({
      body: shortReply(),
      headers: { "content-type": "audio/wav", "cache-control": "no-store" },
    });
  });
  return calls;
}

/** A fake runtime chat socket that answers every message with `text`. */
async function answering(page: Page, text: string) {
  const sent: { type: string; content?: string }[] = [];
  await page.routeWebSocket("**/api/chat/ws", (ws: WebSocketRoute) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as { type: string; content?: string };
      sent.push(frame);
      if (frame.type !== "send") return;
      ws.send(
        JSON.stringify({
          type: "started",
          conversation_id: ID,
          model: MODEL,
          seq: 1,
          context_messages: 0,
        }),
      );
      ws.send(JSON.stringify({ type: "delta", content: text }));
      ws.send(
        JSON.stringify({ type: "done", status: "complete", seq: 2, error_code: null, detail: "" }),
      );
    });
  });
  return sent;
}

const handsFree = (page: Page) => page.getByRole("button", { name: /^Hands-free/ });
const messages = (page: Page) => page.getByRole("list", { name: "Messages" });
const status = (page: Page, text: string | RegExp) =>
  page.getByRole("status").filter({ hasText: text });

test("saying the wake word sends the message after a pause, and the reply is read aloud", async ({
  page,
}) => {
  const calls = await signedIn(page, "Syrian, what time is it?");
  const sent = await answering(page, "It is nine o'clock.");
  await page.goto("/chat/");
  // Talk and Send are still there; Hands-free is another choice.
  await expect(page.getByRole("button", { name: /^Talk/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();

  await handsFree(page).click();
  await expect(handsFree(page)).toHaveAttribute("aria-pressed", "true");
  await expect(status(page, 'Say "Syrion", then your message.')).toBeVisible();
  // Talk waits while Hands-free has the microphone.
  await expect(page.getByRole("button", { name: /^Talk/ })).toBeDisabled();

  await expect(messages(page).getByText("It is nine o'clock.")).toBeVisible({ timeout: 15_000 });
  expect(sent.filter((f) => f.type === "send").map((f) => f.content)).toEqual(["what time is it?"]);
  // Once to look for the wake word, once for the whole message.
  expect(calls.transcribe).toBe(2);
  // Replies to Hands-free are read aloud (spoken replies are on, as the button, by default).
  await expect.poll(() => calls.speak).toEqual(["It is nine o'clock."]);
  // Then a follow-up needs no wake word for a few seconds.
  await expect(status(page, /Go ahead, Syrion is listening \(\d s\)/)).toBeVisible();

  // Turning it off closes the microphone; Talk is back.
  await handsFree(page).click();
  await expect(page.getByText("Hands-free is off. The microphone is closed.")).toBeVisible();
  await expect(handsFree(page)).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByRole("button", { name: /^Talk/ })).toBeEnabled();

  const results = await new AxeBuilder({ page })
    .include("form")
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test('"Syrion" alone gets a spoken greeting, then the next words are the message', async ({
  page,
}) => {
  const calls = await signedIn(page, "Syrion.");
  const sent = await answering(page, "Never.");
  await page.goto("/chat/");
  await handsFree(page).click();
  // A polite greeting for the time of day, read aloud, and nothing sent.
  await expect.poll(() => calls.speak.length, { timeout: 15_000 }).toBe(1);
  expect(greetingsFor(new Date().getHours())).toContain(calls.speak[0]);
  // Then it listens for the message without the wake word.
  await expect(status(page, /Go ahead, Syrion is listening/)).toBeVisible();
  expect(sent.filter((f) => f.type === "send")).toEqual([]);
});

test("speech without the wake word is never sent", async ({ page }) => {
  const calls = await signedIn(page, "Okay, so what were we talking about?");
  const sent = await answering(page, "Never.");
  await page.goto("/chat/");
  await handsFree(page).click();
  await expect.poll(() => calls.transcribe, { timeout: 15_000 }).toBe(1);
  // Long enough for a pause to have sent it, had it been the wake word.
  await page.waitForTimeout(2500);
  expect(calls.transcribe).toBe(1);
  expect(sent.filter((f) => f.type === "send")).toEqual([]);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("");
  await expect(status(page, 'Say "Syrion", then your message.')).toBeVisible();
});

test("with something typed in the box, the spoken message is still sent, and the box is kept", async ({
  page,
}) => {
  await signedIn(page, "Syrion, add milk to my list");
  const sent = await answering(page, "Done.");
  await page.goto("/chat/");
  const box = page.getByLabel("Message", { exact: true });
  await box.fill("Draft:");
  await handsFree(page).click();
  await expect
    .poll(() => sent.filter((f) => f.type === "send").map((f) => f.content), { timeout: 15_000 })
    .toEqual(["add milk to my list"]);
  await expect(box).toHaveValue("Draft:");
  await expect(page.getByText("nothing was sent")).toHaveCount(0);
});

test("Settings keeps the hands-free pause in this browser", async ({ page }) => {
  await signedIn(page, "");
  await page.goto("/settings/");
  const card = page.getByRole("region", { name: "Voice" });
  await expect(card.getByLabel("1 second", { exact: true })).toBeChecked();
  await card.getByLabel("3 seconds").check();
  await page.reload();
  await expect(page.getByRole("region", { name: "Voice" }).getByLabel("3 seconds")).toBeChecked();
});
