"use client";

/**
 * Which microphone and speaker voice uses (ADR-0051). The owner's choice is kept in this browser,
 * like the other voice choices; "Windows default" is the empty id. The browser gives the page only
 * device names and per-site ids, and only after the microphone has been allowed once. A chosen
 * device that is no longer connected falls back to the Windows default, and the owner is told.
 */

import { useCallback, useEffect, useState } from "react";

export type DeviceKind = "audioinput" | "audiooutput";
export type AudioDevice = { id: string; label: string };

const KEYS: Record<DeviceKind, string> = {
  audioinput: "syrion-voice-input",
  audiooutput: "syrion-voice-output",
};
const CHANGED = "syrion-voice-devices-changed";

/** The saved choice, or null for the Windows default. */
export function readDevice(kind: DeviceKind): AudioDevice | null {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(KEYS[kind]) ?? "null");
    if (
      value &&
      typeof value === "object" &&
      typeof (value as AudioDevice).id === "string" &&
      typeof (value as AudioDevice).label === "string" &&
      (value as AudioDevice).id !== ""
    )
      return { id: (value as AudioDevice).id, label: (value as AudioDevice).label };
  } catch {
    // a broken value is the default
  }
  return null;
}

export function saveDevice(kind: DeviceKind, device: AudioDevice | null) {
  if (device === null || device.id === "") window.localStorage.removeItem(KEYS[kind]);
  else window.localStorage.setItem(KEYS[kind], JSON.stringify(device));
  window.dispatchEvent(new Event(CHANGED));
}

/** True when this browser can play voice through a chosen speaker (Chrome and Edge can). */
export function canChooseSpeaker(): boolean {
  return typeof AudioContext !== "undefined" && "setSinkId" in AudioContext.prototype;
}

export type DeviceList = {
  inputs: AudioDevice[];
  outputs: AudioDevice[];
  /** False until the microphone has been allowed: the browser hides names and ids until then. */
  named: boolean;
};

// Windows' "Default" and "Communications" entries repeat a real device; "Windows default" covers them.
const ALIASES = new Set(["", "default", "communications"]);

export async function listDevices(): Promise<DeviceList> {
  const all = await navigator.mediaDevices.enumerateDevices();
  const pick = (kind: DeviceKind) =>
    all
      .filter((device) => device.kind === kind && !ALIASES.has(device.deviceId))
      .map((device, index) => ({
        id: device.deviceId,
        label: device.label || `${kind === "audioinput" ? "Microphone" : "Speaker"} ${index + 1}`,
      }));
  return {
    inputs: pick("audioinput"),
    outputs: pick("audiooutput"),
    named: all.some((device) => device.label !== ""),
  };
}

/**
 * The id to use for a saved choice: the same id, or a device with the same name (an id can change
 * when site data is cleared). "" is the Windows default. `missing` is the name of a chosen device
 * that is not connected.
 */
export function resolveDevice(
  saved: AudioDevice | null,
  devices: AudioDevice[],
): { id: string; missing: string | null } {
  if (saved === null) return { id: "", missing: null };
  const found =
    devices.find((device) => device.id === saved.id) ??
    devices.find((device) => device.label === saved.label);
  return found ? { id: found.id, missing: null } : { id: "", missing: saved.label };
}

/** The devices and the saved choices, kept up to date when a device is plugged in or removed. */
export function useDevices() {
  const [list, setList] = useState<DeviceList>({ inputs: [], outputs: [], named: false });
  const [input, setInput] = useState<AudioDevice | null>(null);
  const [output, setOutput] = useState<AudioDevice | null>(null);

  const refresh = useCallback(() => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    void listDevices()
      .then(setList)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const choices = () => {
      setInput(readDevice("audioinput"));
      setOutput(readDevice("audiooutput"));
    };
    choices();
    refresh();
    window.addEventListener(CHANGED, choices);
    window.addEventListener("storage", choices);
    navigator.mediaDevices?.addEventListener("devicechange", refresh);
    return () => {
      window.removeEventListener(CHANGED, choices);
      window.removeEventListener("storage", choices);
      navigator.mediaDevices?.removeEventListener("devicechange", refresh);
    };
  }, [refresh]);

  return { ...list, input, output, refresh };
}

// -- using the choices -------------------------------------------------------------------------

const MIC_SETTINGS = { channelCount: 1, echoCancellation: true, noiseSuppression: true };

/**
 * Opens the chosen microphone. When it is not connected, opens the Windows default instead and
 * says which one was missing.
 */
export async function openMicrophone(): Promise<{ stream: MediaStream; missing: string | null }> {
  const saved = readDevice("audioinput");
  if (saved !== null) {
    const list = await listDevices().catch(() => null);
    // Before the microphone is allowed there are no ids to compare: try the saved one.
    const { id, missing } =
      list && list.named ? resolveDevice(saved, list.inputs) : { id: saved.id, missing: null };
    if (id !== "") {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: { ...MIC_SETTINGS, deviceId: { exact: id } },
        });
        return { stream, missing: null };
      } catch (error) {
        if (
          !(error instanceof DOMException) ||
          (error.name !== "OverconstrainedError" && error.name !== "NotFoundError")
        )
          throw error;
      }
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: MIC_SETTINGS });
    return { stream, missing: missing ?? saved.label };
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: MIC_SETTINGS });
  return { stream, missing: null };
}

type SinkContext = AudioContext & { sinkId?: string; setSinkId?: (id: string) => Promise<void> };

/**
 * Points the context at the chosen speaker, or the Windows default. Returns the name of a chosen
 * speaker that is not connected, if any.
 */
export async function pointAtSpeaker(context: AudioContext): Promise<string | null> {
  const sink = context as SinkContext;
  if (typeof sink.setSinkId !== "function") return null;
  const saved = readDevice("audiooutput");
  const list = saved === null ? null : await listDevices().catch(() => null);
  const { id, missing } =
    saved === null
      ? { id: "", missing: null }
      : list && list.named
        ? resolveDevice(saved, list.outputs)
        : { id: saved.id, missing: null };
  if ((sink.sinkId ?? "") === id) return missing;
  try {
    await sink.setSinkId(id);
    return missing;
  } catch {
    if ((sink.sinkId ?? "") !== "") await sink.setSinkId("").catch(() => undefined);
    return saved?.label ?? null;
  }
}

export function missingMicMessage(name: string): string {
  return `The microphone you chose (${name}) isn't connected, so Syrion used the Windows default.`;
}

export function missingSpeakerMessage(name: string): string {
  return `The speaker you chose (${name}) isn't connected, so Syrion used the Windows default.`;
}
