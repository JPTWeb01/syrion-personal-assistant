"use client";

import { AudioLines, MicOff } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { HandsFree, chime, type HandsFreeState } from "@/lib/hands-free";
import { describeVoiceError } from "@/lib/voice";
import { missingMicMessage } from "@/lib/voice-devices";

/** After a reply, a follow-up needs no wake word for this long. */
export const FOLLOW_UP_SECONDS = 8;

const STATUS: Record<HandsFreeState, string> = {
  starting: "Starting the microphone…",
  waiting: 'Hands-free is on. Say "Syrion", then your message.',
  "follow-up": "Go ahead, Syrion is listening.",
  listening: "Listening…",
  transcribing: "Turning your words into text…",
  paused: "Hands-free waits while Syrion replies.",
};

/**
 * Hands-free (ADR-0051 amendment): say "Syrion" and then the message, which is sent after the
 * owner's pause. A separate choice from Talk, which still fills the box for checking. The
 * microphone is open only while this is on, and released when it is turned off or the page closes.
 */
export function HandsFreeButton({
  pauseSeconds,
  paused,
  followUp,
  wake = 0,
  disabled,
  onMessage,
  onWake,
  onNotice,
  onState,
}: {
  pauseSeconds: number;
  /** Syrion is replying, speaking or waiting for an approval: the microphone is not heard. */
  paused: boolean;
  /** Changes each time a reply to a hands-free message has finished: listen for a follow-up. */
  followUp: number;
  /**
   * Changes each time "Syrion" was heard by the runtime's wake listener (ADR-0058): turn on if
   * off, then greet and listen for the message, as if this page had heard the name itself.
   */
  wake?: number;
  disabled: boolean;
  onMessage: (text: string) => void;
  /** "Syrion" alone was heard: greet the owner (ADR-0053). Without it, a chime plays. */
  onWake?: (() => void) | undefined;
  onNotice: (message: string | null) => void;
  /** The state while on, or null when off: for the voice orb and the Talk button. */
  onState: (state: HandsFreeState | null) => void;
}) {
  const [state, setState] = useState<HandsFreeState | null>(null);
  const [pauseLeft, setPauseLeft] = useState(0);
  const listener = useRef<HandsFree | null>(null);
  const callbacks = useRef({ onMessage, onWake, onNotice, onState });
  useEffect(() => {
    callbacks.current = { onMessage, onWake, onNotice, onState };
  }, [onMessage, onWake, onNotice, onState]);

  const show = (next: HandsFreeState | null) => {
    if (next === "follow-up") setPauseLeft(FOLLOW_UP_SECONDS);
    setState(next);
    callbacks.current.onState(next);
  };

  const turnOff = (message: string | null) => {
    listener.current?.stop();
    listener.current = null;
    show(null);
    callbacks.current.onNotice(message);
  };

  const turnOn = async () => {
    callbacks.current.onNotice(null);
    const current = new HandsFree(pauseSeconds, {
      onState: (next) => {
        if (listener.current === current) show(next);
      },
      onMessage: (text) => callbacks.current.onMessage(text),
      onWake: () => (callbacks.current.onWake ?? chime)(),
      onError: (error) => {
        if (listener.current === current) turnOff(describeVoiceError(error));
      },
      onNotice: (message) => callbacks.current.onNotice(message),
    });
    listener.current = current;
    current.setPaused(paused);
    try {
      await current.start(missingMicMessage);
    } catch (error) {
      if (listener.current === current) turnOff(describeVoiceError(error));
    }
  };

  const start = useRef(turnOn);
  useEffect(() => {
    start.current = turnOn;
  });

  useEffect(() => {
    if (wake === 0) return;
    const woken = () => {
      (callbacks.current.onWake ?? chime)();
      listener.current?.followUp(FOLLOW_UP_SECONDS);
    };
    if (listener.current) woken();
    else
      void start.current().then(() => {
        if (listener.current) woken();
      });
  }, [wake]);

  useEffect(() => {
    listener.current?.setPause(pauseSeconds);
  }, [pauseSeconds]);

  useEffect(() => {
    listener.current?.setPaused(paused);
  }, [paused]);

  useEffect(() => {
    if (followUp === 0) return;
    listener.current?.followUp(FOLLOW_UP_SECONDS);
  }, [followUp]);

  // The seconds left to start a follow-up, shown while listening without the wake word.
  useEffect(() => {
    if (state !== "follow-up" || pauseLeft <= 0) return;
    const timer = window.setTimeout(() => setPauseLeft((left) => left - 1), 1000);
    return () => window.clearTimeout(timer);
  }, [state, pauseLeft]);

  // Leaving the page releases the microphone.
  useEffect(() => () => listener.current?.stop(), []);

  const on = state !== null;
  let status = state === null ? null : STATUS[state];
  if (state === "follow-up" && pauseLeft > 0)
    status = `Go ahead, Syrion is listening (${pauseLeft} s).`;
  if (state === "listening")
    status = `Listening… It is sent ${pauseSeconds} s after you stop talking.`;
  return (
    <div className="flex flex-col gap-2 sm:self-end">
      {status && (
        <p role="status" className="flex items-center gap-2 text-sm">
          <span
            className={`size-2.5 rounded-full ${state === "listening" || state === "follow-up" ? "animate-pulse bg-danger" : "bg-success"}`}
            aria-hidden="true"
          />
          {status}
        </p>
      )}
      <Button
        variant={on ? "danger" : "outline"}
        disabled={disabled && !on}
        aria-pressed={on}
        onClick={() =>
          on ? turnOff("Hands-free is off. The microphone is closed.") : void turnOn()
        }
        title={
          on
            ? undefined
            : 'Say "Syrion", then your message. It is sent when you pause. The microphone stays on until you turn this off.'
        }
      >
        {on ? <MicOff aria-hidden="true" /> : <AudioLines aria-hidden="true" />}
        {on ? "Hands-free off" : "Hands-free"}
      </Button>
    </div>
  );
}
