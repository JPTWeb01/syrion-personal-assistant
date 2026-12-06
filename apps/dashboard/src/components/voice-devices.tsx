"use client";

import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { describeVoiceError } from "@/lib/voice";
import {
  canChooseSpeaker,
  missingMicMessage,
  openMicrophone,
  resolveDevice,
  saveDevice,
  useDevices,
  type AudioDevice,
} from "@/lib/voice-devices";

/** How long the microphone test listens before it stops by itself. */
const TEST_SECONDS = 15;

function DeviceSelect({
  label,
  devices,
  chosen,
  onChoose,
}: {
  label: string;
  devices: AudioDevice[];
  chosen: AudioDevice | null;
  onChoose: (device: AudioDevice | null) => void;
}) {
  const id = useId();
  // The same device by id, or by name: the browser can give a device a new id.
  const { id: current, missing } = resolveDevice(chosen, devices);
  const value = missing === null ? current : (chosen?.id ?? "");
  return (
    <div className="flex flex-col gap-1 text-sm">
      <label htmlFor={id} className="font-medium">
        {label}
      </label>
      <select
        id={id}
        value={value}
        onChange={(event) => {
          const value = event.target.value;
          onChoose(value === "" ? null : (devices.find((device) => device.id === value) ?? null));
        }}
        className="min-h-9 rounded-md border bg-background px-2 py-1"
      >
        <option value="">Windows default</option>
        {devices.map((device) => (
          <option key={device.id} value={device.id}>
            {device.label}
          </option>
        ))}
        {missing !== null && chosen && (
          <option value={chosen.id}>{chosen.label} (not connected)</option>
        )}
      </select>
    </div>
  );
}

/** A live level from the chosen microphone, so the owner can see it hears them. Nothing is kept. */
function MicTest({ onDone }: { onDone: () => void }) {
  const [level, setLevel] = useState<number | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [heard, setHeard] = useState(false);
  const stopRef = useRef<(() => void) | null>(null);
  const [running, setRunning] = useState(false);

  const stop = () => {
    stopRef.current?.();
    stopRef.current = null;
    setRunning(false);
    setLevel(null);
  };

  const start = async () => {
    setMessage(null);
    setHeard(false);
    setRunning(true);
    try {
      const { stream, missing } = await openMicrophone();
      if (missing !== null) setMessage(missingMicMessage(missing));
      onDone(); // now allowed: the browser shows device names
      const context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 1024;
      context.createMediaStreamSource(stream).connect(analyser);
      const samples = new Float32Array(analyser.fftSize);
      let frame = 0;
      const tick = () => {
        analyser.getFloatTimeDomainData(samples);
        let peak = 0;
        for (const sample of samples) peak = Math.max(peak, Math.abs(sample));
        const percent = Math.min(100, Math.round(peak * 100));
        setLevel(percent);
        if (percent >= 5) setHeard(true);
        frame = requestAnimationFrame(tick);
      };
      tick();
      const timer = window.setTimeout(() => stop(), TEST_SECONDS * 1000);
      stopRef.current = () => {
        cancelAnimationFrame(frame);
        window.clearTimeout(timer);
        for (const track of stream.getTracks()) track.stop();
        void context.close();
        onDone();
      };
    } catch (error) {
      setRunning(false);
      setMessage(describeVoiceError(error));
      onDone();
    }
  };

  // Leaving the page releases the microphone.
  useEffect(() => () => stopRef.current?.(), []);

  return (
    <div className="space-y-2 text-sm">
      <Button variant="outline" onClick={running ? stop : () => void start()}>
        {running ? "Stop the test" : "Test the microphone"}
      </Button>
      {running && (
        <div className="space-y-1">
          <div
            role="meter"
            aria-label="Microphone level"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={level ?? 0}
            className="h-2 w-full overflow-hidden rounded-full bg-muted"
          >
            <div
              className="h-full bg-success-foreground transition-[width] duration-75"
              style={{ width: `${level ?? 0}%` }}
            />
          </div>
          <p role="status" className="text-muted-foreground">
            {heard ? "It hears you." : "Speak now. The bar moves when the microphone hears you."}
          </p>
        </div>
      )}
      {message && <p className="text-muted-foreground">{message}</p>}
    </div>
  );
}

/**
 * Which microphone Talk records from and which speaker replies play through (ADR-0051). Kept in
 * this browser; Windows' own default is not changed.
 */
export function VoiceDevices({ speaker = true }: { speaker?: boolean }) {
  const { inputs, outputs, named, input, output, refresh } = useDevices();
  const showSpeaker = speaker && canChooseSpeaker();
  return (
    <div className="space-y-3">
      {!named && (
        <p className="text-sm text-muted-foreground">
          Device names appear after you allow the microphone. Press Test the microphone, and allow
          it when the browser asks.
        </p>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <DeviceSelect
          label="Microphone"
          devices={inputs}
          chosen={input}
          onChoose={(device) => saveDevice("audioinput", device)}
        />
        {showSpeaker && (
          <DeviceSelect
            label="Speaker"
            devices={outputs}
            chosen={output}
            onChoose={(device) => saveDevice("audiooutput", device)}
          />
        )}
      </div>
      <MicTest onDone={refresh} />
      <p className="text-xs text-muted-foreground">
        Only Syrion uses these. Windows&apos; own default stays as it is. A device that isn&apos;t
        connected is replaced by the Windows default, and Syrion tells you.
      </p>
    </div>
  );
}
