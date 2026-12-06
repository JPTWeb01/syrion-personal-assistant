"use client";

import { Mic, Square, Volume2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";

import { Button } from "@/components/ui/button";
import { clock } from "@/lib/voice-audio";
import { Reader, Recording, describeVoiceError, transcribe } from "@/lib/voice";

/** Holding the mic button at least this long means "stop when I let go". */
const HOLD_MS = 500;

/** One reply read aloud at a time; `key` says which. */
export function useSpeech(onError: (message: string) => void) {
  const [speaking, setSpeaking] = useState<string | null>(null);
  const reader = useRef<Reader | null>(null);
  const onErrorRef = useRef(onError);
  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  const stop = useCallback(() => {
    reader.current?.stop();
    reader.current = null;
    setSpeaking(null);
  }, []);

  const read = useCallback(
    (key: string, text: string) => {
      stop();
      const current = new Reader(
        (error) => {
          if (reader.current !== current) return;
          reader.current = null;
          setSpeaking(null);
          if (error) onErrorRef.current(describeVoiceError(error));
        },
        (message) => onErrorRef.current(message),
      );
      reader.current = current;
      setSpeaking(key);
      void current.read(text);
    },
    [stop],
  );

  useEffect(() => () => reader.current?.stop(), []);
  return { speaking, read, stop };
}

/** "Read aloud" under a reply, or "Stop reading" while it plays. */
export function ReadAloudButton({
  speaking,
  onToggle,
}: {
  speaking: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={speaking}
      className="inline-flex min-h-6 items-center gap-1 rounded-sm px-1 underline-offset-2 hover:underline"
    >
      {speaking ? (
        <Square className="size-3" aria-hidden="true" />
      ) : (
        <Volume2 className="size-3" aria-hidden="true" />
      )}
      {speaking ? "Stop reading" : "Read aloud"}
    </button>
  );
}

export type MicState = "idle" | "starting" | "recording" | "transcribing";

/**
 * Push-to-talk (ADR-0051). Click to start and click Stop to finish, or hold and let go. Esc
 * throws the recording away. The words go into the message box for the owner to check and send:
 * a transcript is never sent by itself (T-22).
 */
export function MicButton({
  maxSeconds,
  disabled,
  onStart,
  onText,
  onNotice,
  onState,
}: {
  maxSeconds: number;
  disabled: boolean;
  onStart: () => void;
  onText: (text: string) => void;
  onNotice: (message: string | null) => void;
  /** Told when the mic starts, records, turns speech into text, or stops: for the voice orb. */
  onState?: (state: MicState) => void;
}) {
  const [state, setState] = useState<MicState>("idle");
  const [elapsed, setElapsed] = useState(0);
  const recording = useRef<Recording | null>(null);
  const deviceNotice = useRef<string | null>(null);
  const startedAt = useRef(0);
  const pressedAt = useRef(0);
  const finishWhenReady = useRef(false);
  const stateRef = useRef<MicState>("idle");
  const tell = useRef(onState);
  useEffect(() => {
    tell.current = onState;
  }, [onState]);

  const set = (next: MicState) => {
    stateRef.current = next;
    setState(next);
    tell.current?.(next);
  };

  const finish = useCallback(async () => {
    const current = recording.current;
    if (!current) {
      finishWhenReady.current = true;
      return;
    }
    recording.current = null;
    set("transcribing");
    try {
      const wav = await current.finish();
      const { text } = await transcribe(wav);
      // A missing chosen microphone is said again with the result, so it isn't lost.
      const before = deviceNotice.current ? `${deviceNotice.current} ` : "";
      if (text) {
        onText(text);
        onNotice(`${before}Check the words in the message box, then press Send.`);
      } else {
        onNotice(
          `${before}No words were heard. Try again, a little closer to the microphone, or choose another one under Devices.`,
        );
      }
    } catch (error) {
      onNotice(describeVoiceError(error));
    } finally {
      set("idle");
    }
  }, [onNotice, onText]);

  const cancel = useCallback(() => {
    finishWhenReady.current = false;
    recording.current?.cancel();
    recording.current = null;
    set("idle");
    onNotice("Recording cancelled. Nothing was kept.");
  }, [onNotice]);

  const start = useCallback(async () => {
    onStart();
    onNotice(null);
    finishWhenReady.current = false;
    set("starting");
    try {
      const started = await Recording.start();
      if (stateRef.current !== "starting") {
        started.cancel(); // cancelled while the browser was asking
        return;
      }
      recording.current = started;
      deviceNotice.current = started.notice;
      if (started.notice) onNotice(started.notice);
      startedAt.current = Date.now();
      setElapsed(0);
      set("recording");
      if (finishWhenReady.current) void finish();
    } catch (error) {
      set("idle");
      onNotice(describeVoiceError(error));
    }
  }, [finish, onNotice, onStart]);

  // The clock, and the time limit.
  useEffect(() => {
    if (state !== "recording") return;
    const timer = window.setInterval(() => {
      const seconds = (Date.now() - startedAt.current) / 1000;
      setElapsed(seconds);
      if (seconds >= maxSeconds) void finish();
    }, 250);
    return () => window.clearInterval(timer);
  }, [state, maxSeconds, finish]);

  // Esc throws the recording away.
  useEffect(() => {
    if (state !== "recording" && state !== "starting") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") cancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [state, cancel]);

  // Leaving the page releases the microphone.
  useEffect(() => () => recording.current?.cancel(), []);

  // One button for both ways of talking. A press that started the recording is followed by a
  // click, which must not stop it; a hold of HOLD_MS or more stops on release.
  const startedByPress = useRef(false);

  const press = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    startedByPress.current = stateRef.current === "idle";
    if (!startedByPress.current) return;
    pressedAt.current = Date.now();
    event.currentTarget.setPointerCapture(event.pointerId);
    void start();
  };

  const release = () => {
    if (!startedByPress.current || pressedAt.current === 0) return;
    const held = Date.now() - pressedAt.current;
    pressedAt.current = 0;
    if (held >= HOLD_MS) void finish();
  };

  const click = () => {
    if (startedByPress.current) {
      startedByPress.current = false;
      return;
    }
    // The keyboard (Enter, Space) and a second click toggle.
    if (stateRef.current === "idle") void start();
    else if (stateRef.current === "recording" || stateRef.current === "starting") void finish();
  };

  const recordingNow = state === "recording" || state === "starting";
  return (
    <div className="flex flex-col gap-2 sm:self-end">
      {recordingNow && (
        <p role="status" className="flex items-center gap-2 text-sm">
          <span className="size-2.5 animate-pulse rounded-full bg-danger" aria-hidden="true" />
          {state === "starting"
            ? "Starting the microphone…"
            : `Recording ${clock(elapsed)} / ${clock(maxSeconds)}`}
          <span className="text-muted-foreground">(Esc to cancel)</span>
        </p>
      )}
      {state === "transcribing" && (
        <p role="status" className="text-sm text-muted-foreground">
          Turning your words into text…
        </p>
      )}
      <Button
        variant={recordingNow ? "danger" : "outline"}
        disabled={(disabled && !recordingNow) || state === "transcribing"}
        onPointerDown={press}
        onPointerUp={release}
        onClick={click}
        aria-label={recordingNow ? "Stop recording" : "Talk: record a message with the microphone"}
        title={recordingNow ? undefined : "Click to talk, or hold and let go"}
      >
        {recordingNow ? <Square aria-hidden="true" /> : <Mic aria-hidden="true" />}
        {recordingNow ? "Stop recording" : "Talk"}
      </Button>
    </div>
  );
}
