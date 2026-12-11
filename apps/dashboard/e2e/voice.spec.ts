/**
 * Voice (ADR-0051, T-22): the Settings choices, push-to-talk into the message box (never sent by
 * itself), reading replies aloud, and stopping. Chromium's fake microphone stands in for a real one.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Request, type WebSocketRoute } from "@playwright/test";

import type { SystemStatus, VoiceStatus } from "../src/lib/runtime";

test.use({
  permissions: ["microphone"],
  launchOptions: {
    args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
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

/** Silence as a WAV, like the runtime's spoken reply. */
function silence(seconds: number, rate = 22050): Buffer {
  const samples = Math.round(seconds * rate);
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

type Calls = { transcribe: Request[]; speak: string[] };

async function signedIn(page: Page, voice: VoiceStatus = READY, speakSeconds = 3) {
  const calls: Calls = { transcribe: [], speak: [] };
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
  await page.route("**/api/voice", (route) => route.fulfill({ json: voice }));
  await page.route("**/api/voice/transcribe", (route) => {
    calls.transcribe.push(route.request());
    return route.fulfill({ json: { text: "Show my tasks for today", seconds: 1.5 } });
  });
  await page.route("**/api/voice/speak", (route) => {
    calls.speak.push((route.request().postDataJSON() as { text: string }).text);
    return route.fulfill({
      body: silence(speakSeconds),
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

const voiceCard = (page: Page) => page.getByRole("region", { name: "Voice" });
const talk = (page: Page) => page.getByRole("button", { name: /^Talk/ });
const messages = (page: Page) => page.getByRole("list", { name: "Messages" });
const orb = (page: Page) => page.getByRole("img", { name: /^Syrion is/ });

test("Settings keeps both voice choices in this browser", async ({ page }) => {
  await signedIn(page);
  await page.goto("/settings/");
  const card = voiceCard(page);
  await expect(card.getByText("Speech to text (base.en)")).toBeVisible();
  const mic = card.getByLabel("Talk with the mic");
  await expect(mic).toBeChecked();
  await expect(card.getByLabel("Read aloud button")).toBeChecked();

  await mic.uncheck();
  await card.getByLabel("Speak after I use voice").check();
  await page.reload();
  await expect(voiceCard(page).getByLabel("Talk with the mic")).not.toBeChecked();
  await expect(voiceCard(page).getByLabel("Speak after I use voice")).toBeChecked();

  const results = await new AxeBuilder({ page })
    .include('section[aria-labelledby="voice-heading"]')
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("before voice is set up, Settings says how and Chat shows no voice buttons", async ({
  page,
}) => {
  await signedIn(page, { ...READY, listen: false, speak: false });
  await page.goto("/settings/");
  await expect(voiceCard(page).getByText("uv run syrion voice setup")).toBeVisible();
  await expect(voiceCard(page).getByRole("button", { name: "Play a sample" })).toHaveCount(0);

  await answering(page, "Hello.");
  await page.goto("/chat/");
  await page.getByLabel("Message", { exact: true }).fill("Hi");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("Hello.")).toBeVisible();
  await expect(talk(page)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Read aloud" })).toHaveCount(0);
  await expect(orb(page)).toHaveCount(0);
});

test("with the mic switched off in Settings, Chat has no Talk button", async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem("syrion-voice-mic", "off"));
  await signedIn(page);
  await page.goto("/chat/");
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  await expect(talk(page)).toHaveCount(0);
});

test("talking puts the words in the box to check, and nothing is sent by itself", async ({
  page,
}) => {
  const calls = await signedIn(page);
  const sent = await answering(page, "You have two tasks.");
  await page.goto("/chat/");
  const box = page.getByLabel("Message", { exact: true });
  await box.fill("Please:");

  await talk(page).click();
  await expect(
    page.getByRole("status").filter({ hasText: /Recording 0:0\d \/ 1:00/ }),
  ).toBeVisible();
  // Let the fake microphone send some sound first: on a busy PC the first samples come late.
  await page.waitForTimeout(500);
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(box).toHaveValue("Please: Show my tasks for today");
  await expect(box).toBeFocused();
  await expect(
    page.getByText("Check the words in the message box, then press Send."),
  ).toBeVisible();

  // What went to the runtime: one 16 kHz mono WAV.
  expect(calls.transcribe).toHaveLength(1);
  const request = calls.transcribe[0]!;
  expect(request.headers()["content-type"]).toBe("audio/wav");
  const wav = request.postDataBuffer()!;
  expect(wav.subarray(0, 4).toString()).toBe("RIFF");
  expect(wav.readUInt16LE(22)).toBe(1);
  expect(wav.readUInt32LE(24)).toBe(16_000);
  expect(wav.length).toBeGreaterThan(44);
  expect(sent).toEqual([]);

  // The owner can change the words before sending.
  await box.fill("Show my tasks for tomorrow");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("You have two tasks.")).toBeVisible();
  expect(sent.map((f) => f.content)).toEqual(["Show my tasks for tomorrow"]);
  // "Read aloud button" is the default: nothing plays until it is pressed.
  expect(calls.speak).toEqual([]);
});

test("holding the mic button records until it is let go", async ({ page }) => {
  const calls = await signedIn(page);
  await page.goto("/chat/");
  await talk(page).hover();
  await page.mouse.down();
  await expect(page.getByRole("button", { name: "Stop recording" })).toBeVisible();
  await page.waitForTimeout(800);
  await page.mouse.up();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Show my tasks for today");
  expect(calls.transcribe).toHaveLength(1);
});

test("Esc throws a recording away without sending it", async ({ page }) => {
  const calls = await signedIn(page);
  await page.goto("/chat/");
  await talk(page).click();
  await expect(page.getByRole("button", { name: "Stop recording" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByText("Recording cancelled. Nothing was kept.")).toBeVisible();
  await expect(talk(page)).toBeVisible();
  expect(calls.transcribe).toEqual([]);
});

test("a reply is read aloud on request and can be stopped", async ({ page }) => {
  const calls = await signedIn(page);
  await answering(page, "**Two** tasks: [call Ana](https://example.com).");
  await page.goto("/chat/");
  await page.getByLabel("Message", { exact: true }).fill("Tasks?");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("tasks:")).toBeVisible();

  await messages(page).getByRole("button", { name: "Read aloud" }).click();
  await expect(messages(page).getByRole("button", { name: "Stop reading" })).toBeVisible();
  expect(calls.speak).toEqual(["Two tasks: call Ana."]);
  await page.getByRole("button", { name: "Stop speaking" }).click();
  await expect(messages(page).getByRole("button", { name: "Read aloud" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop speaking" })).toHaveCount(0);
});

test("'Speak after I use voice' reads the reply to a spoken message by itself", async ({
  page,
}) => {
  await page.addInitScript(() =>
    window.localStorage.setItem("syrion-voice-replies", "after-voice"),
  );
  const calls = await signedIn(page);
  await answering(page, "You have two tasks.");
  await page.goto("/chat/");

  // Typed: not read aloud.
  await page.getByLabel("Message", { exact: true }).fill("Typed");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("You have two tasks.")).toBeVisible();
  await page.waitForTimeout(300);
  expect(calls.speak).toEqual([]);

  // Spoken: read aloud when the reply is done.
  await talk(page).click();
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Show my tasks for today");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Stop speaking" })).toBeVisible();
  expect(calls.speak).toEqual(["You have two tasks."]);
});

test("a refusal is explained in words", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/voice/transcribe", (route) =>
    route.fulfill({ status: 409, json: { error: "stopped" } }),
  );
  await page.goto("/chat/");
  await talk(page).click();
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByText("The emergency stop is on. Resume first.")).toBeVisible();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("");
});

// -- choosing the microphone and speaker -------------------------------------------------------

/** Records what the page asked the browser for: microphone constraints and speaker ids. */
async function watchDevices(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { mics: unknown[]; sinks: string[] };
    w.mics = [];
    w.sinks = [];
    const getUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (constraints) => {
      w.mics.push(constraints?.audio ?? null);
      return getUserMedia(constraints);
    };
    const proto = AudioContext.prototype as unknown as { setSinkId: (id: string) => Promise<void> };
    const setSinkId = proto.setSinkId;
    proto.setSinkId = function (this: AudioContext, id: string) {
      w.sinks.push(id);
      return setSinkId.call(this, id);
    };
  });
}

const micIds = (page: Page) =>
  page.evaluate(() =>
    (window as unknown as { mics: { deviceId?: { exact: string } }[] }).mics.map(
      (audio) => audio.deviceId?.exact ?? "default",
    ),
  );
const sinks = (page: Page) => page.evaluate(() => (window as unknown as { sinks: string[] }).sinks);
const deviceId = (page: Page, kind: MediaDeviceKind, label: string) =>
  page.evaluate(
    async ([kind, label]) =>
      (await navigator.mediaDevices.enumerateDevices()).find(
        (d) => d.kind === kind && d.label === label,
      )!.deviceId,
    [kind, label] as const,
  );

test("Chat's Devices panel chooses the microphone Talk records from and the speaker replies play on", async ({
  page,
}) => {
  await watchDevices(page);
  const calls = await signedIn(page);
  await answering(page, "You have two tasks.");
  await page.goto("/chat/");

  const toggle = page.getByRole("button", { name: "Devices" });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  const panel = page.getByRole("region", { name: "Voice devices" });
  const mic = panel.getByLabel("Microphone");
  const speaker = panel.getByLabel("Speaker");
  await expect(mic).toHaveValue("");
  await expect(mic.getByRole("option")).toHaveText([
    "Windows default",
    "Fake Audio Input 1",
    "Fake Audio Input 2",
  ]);
  await expect(speaker.getByRole("option")).toHaveText([
    "Windows default",
    "Fake Audio Output 1",
    "Fake Audio Output 2",
  ]);
  await mic.selectOption({ label: "Fake Audio Input 2" });
  await speaker.selectOption({ label: "Fake Audio Output 1" });

  const results = await new AxeBuilder({ page })
    .include("#voice-devices")
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);

  // Talk records from the chosen microphone.
  await talk(page).click();
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Show my tasks for today");
  expect(calls.transcribe).toHaveLength(1);
  expect(await micIds(page)).toEqual([await deviceId(page, "audioinput", "Fake Audio Input 2")]);

  // Read aloud plays on the chosen speaker.
  await page.keyboard.press("Enter");
  await messages(page).getByRole("button", { name: "Read aloud" }).click();
  await expect(page.getByRole("button", { name: "Stop speaking" })).toBeVisible();
  // "Stop speaking" shows as soon as reading starts; the speaker is switched a moment later,
  // before the first sound plays, so wait for it rather than reading it once.
  const output = await deviceId(page, "audiooutput", "Fake Audio Output 1");
  await expect.poll(() => sinks(page)).toEqual([output]);

  // Kept in this browser.
  await page.reload();
  await page.getByRole("button", { name: "Devices" }).click();
  await expect(
    page.getByRole("region", { name: "Voice devices" }).getByLabel("Microphone"),
  ).toHaveValue(await deviceId(page, "audioinput", "Fake Audio Input 2"));
});

test("a chosen device that isn't connected falls back to the Windows default and says so", async ({
  page,
}) => {
  await page.addInitScript(() => {
    window.localStorage.setItem(
      "syrion-voice-input",
      JSON.stringify({ id: "gone-mic", label: "Old headset" }),
    );
    window.localStorage.setItem(
      "syrion-voice-output",
      JSON.stringify({ id: "gone-speaker", label: "Old speakers" }),
    );
  });
  await watchDevices(page);
  await signedIn(page);
  await answering(page, "You have two tasks.");
  await page.goto("/chat/");

  await page.getByRole("button", { name: "Devices" }).click();
  const panel = page.getByRole("region", { name: "Voice devices" });
  await expect(panel.getByLabel("Microphone")).toHaveValue("gone-mic");
  await expect(panel.getByLabel("Microphone").locator("option:checked")).toHaveText(
    "Old headset (not connected)",
  );

  await talk(page).click();
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Show my tasks for today");
  await expect(
    page.getByText(
      "The microphone you chose (Old headset) isn't connected, so Syrion used the Windows default. Check the words",
    ),
  ).toBeVisible();
  expect(await micIds(page)).toEqual(["default"]);

  await page.keyboard.press("Enter");
  await messages(page).getByRole("button", { name: "Read aloud" }).click();
  await expect(
    page.getByText(
      "The speaker you chose (Old speakers) isn't connected, so Syrion used the Windows default.",
    ),
  ).toBeVisible();
  expect(await sinks(page)).toEqual([]);
});

test("Settings chooses the devices too and tests the microphone with a live level", async ({
  page,
}) => {
  await signedIn(page);
  await page.goto("/settings/");
  const devices = voiceCard(page).getByRole("group", { name: "Devices" });
  await devices.getByLabel("Microphone").selectOption({ label: "Fake Audio Input 1" });
  await expect(devices.getByLabel("Speaker")).toHaveValue("");

  await devices.getByRole("button", { name: "Test the microphone" }).click();
  await expect(devices.getByRole("meter", { name: "Microphone level" })).toBeVisible();
  // Chromium's fake microphone beeps: the bar moves.
  await expect(devices.getByText("It hears you.")).toBeVisible({ timeout: 10_000 });
  await devices.getByRole("button", { name: "Stop the test" }).click();
  await expect(devices.getByRole("meter")).toHaveCount(0);

  const results = await new AxeBuilder({ page })
    .include('section[aria-labelledby="voice-heading"]')
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("the voice orb shows when Syrion listens and speaks", async ({ page }) => {
  await signedIn(page);
  await answering(page, "You have two tasks.");
  await page.goto("/chat/");
  await expect(orb(page)).toHaveAccessibleName("Syrion is waiting");

  await talk(page).click();
  await expect(orb(page)).toHaveAccessibleName("Syrion is listening");
  await page.getByRole("button", { name: "Stop recording" }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Show my tasks for today");
  await expect(orb(page)).toHaveAccessibleName("Syrion is waiting");

  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("You have two tasks.")).toBeVisible();
  await messages(page).getByRole("button", { name: "Read aloud" }).click();
  await expect(orb(page)).toHaveAccessibleName("Syrion is speaking");
  await page.getByRole("button", { name: "Stop speaking" }).click();
  await expect(orb(page)).toHaveAccessibleName("Syrion is waiting");
});

test("the voice orb can be switched off in Settings", async ({ page }) => {
  await signedIn(page);
  await page.goto("/settings/");
  const choice = voiceCard(page).getByLabel("Voice orb in Chat");
  await expect(choice).toBeChecked();
  await choice.uncheck();
  await page.goto("/chat/");
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  await expect(talk(page)).toBeVisible();
  await expect(orb(page)).toHaveCount(0);
});
