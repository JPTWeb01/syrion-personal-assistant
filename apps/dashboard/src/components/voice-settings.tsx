"use client";

import { useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardTitle } from "@/components/ui/card";
import { VoiceDevices } from "@/components/voice-devices";
import { useMode } from "@/lib/mode";
import { api, describeError, type VoiceStatus } from "@/lib/runtime";
import {
  Reader,
  PAUSES,
  describeVoiceError,
  saveChoices,
  useVoiceChoices,
  type Replies,
} from "@/lib/voice";

const REPLY_OPTIONS: { value: Replies; label: string; help: string }[] = [
  { value: "off", label: "Off", help: "Replies are only shown, never spoken." },
  {
    value: "button",
    label: "Read aloud button",
    help: "Each reply gets a Read aloud button. Nothing plays until you press it.",
  },
  {
    value: "after-voice",
    label: "Speak after I use voice",
    help: "When you sent the message with the mic, the reply is read aloud by itself. The button is there too.",
  },
];

const SAMPLE = "Hello. This is how Syrion sounds when it reads a reply aloud.";

/**
 * Settings -> Voice (ADR-0051). Choices kept in this browser, like the theme: whether Chat shows
 * the mic buttons, how long Hands-free waits before sending, and whether replies are spoken. None
 * needs a passkey: a message sent by voice can only get a reply, every action still needs its own
 * approval, and spoken replies only read what is on screen.
 */
export function VoiceSettings() {
  const remote = useMode() === "remote";
  const choices = useVoiceChoices();
  const [status, setStatus] = useState<VoiceStatus | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const reader = useRef<Reader | null>(null);

  useEffect(() => {
    api
      .voiceStatus()
      .then(setStatus)
      .catch((error: unknown) => setNotice(describeError(error)));
    return () => reader.current?.stop();
  }, []);

  function sample() {
    if (playing) {
      reader.current?.stop();
      setPlaying(false);
      return;
    }
    setNotice(null);
    setPlaying(true);
    const current = new Reader(
      (error) => {
        setPlaying(false);
        if (error) setNotice(describeVoiceError(error));
      },
      (message) => setNotice(message),
    );
    reader.current = current;
    void current.read(SAMPLE);
  }

  const notSetUp = status !== null && (!status.listen || !status.speak);
  return (
    <Card className="space-y-4" aria-labelledby="voice-heading">
      <CardTitle id="voice-heading">Voice</CardTitle>
      <CardDescription>
        Talk to Chat with your microphone and hear replies read aloud.{" "}
        {remote
          ? "This phone's microphone and speaker, your PC's voice: speech travels end-to-end encrypted through the relay, is turned into text on your PC, and no recording is kept."
          : "Speech is turned into text on this PC and no recording is kept."}{" "}
        With Talk you see the words before they are sent; with Hands-free they are sent after you
        pause, and anything Syrion would do still needs your approval. These choices are kept in
        this browser.
      </CardDescription>

      {status === null ? (
        !notice && <p className="text-sm text-muted-foreground">Loading…</p>
      ) : (
        <div className="space-y-2 rounded-md border p-3 text-sm">
          <p className="flex flex-wrap items-center gap-2">
            Speech to text ({status.model})
            <Badge tone={status.listen ? "success" : "neutral"}>
              {status.listen ? "Ready" : "Not set up"}
            </Badge>
          </p>
          <p className="flex flex-wrap items-center gap-2">
            Spoken replies
            <Badge tone={status.speak ? "success" : "neutral"}>
              {status.speak ? "Ready" : "Not set up"}
            </Badge>
          </p>
          {notSetUp && (
            <div className="space-y-1 text-muted-foreground">
              <p>
                To set up voice on {remote ? "your PC" : "this PC"} (a one-time download of about
                260 MB):
              </p>
              <ol className="list-decimal space-y-1 pl-5">
                <li>
                  Open a terminal in the <code>services\runtime</code> folder.
                </li>
                <li>
                  Run <code>uv run syrion voice setup</code> and wait for &quot;Voice is
                  ready.&quot;
                </li>
                <li>
                  {remote ? "Restart Syrion on your PC" : "Restart Syrion"}, then reload this page.
                </li>
              </ol>
            </div>
          )}
        </div>
      )}

      <div className="flex items-start gap-2 text-sm">
        <input
          id="voice-mic"
          type="checkbox"
          className="mt-0.5 size-4 shrink-0"
          checked={choices.mic}
          onChange={(event) => saveChoices({ ...choices, mic: event.target.checked })}
        />
        <label htmlFor="voice-mic">
          Talk with the mic
          <span className="block text-muted-foreground">
            Shows the Talk and Hands-free buttons next to Send in Chat. The browser asks once for
            permission to use your microphone. Recordings stop after {status?.max_seconds ?? 60}{" "}
            seconds.
          </span>
        </label>
      </div>

      <div className="flex items-start gap-2 text-sm">
        <input
          id="voice-orb"
          type="checkbox"
          className="mt-0.5 size-4 shrink-0"
          checked={choices.orb}
          onChange={(event) => saveChoices({ ...choices, orb: event.target.checked })}
        />
        <label htmlFor="voice-orb">
          Voice orb in Chat
          <span className="block text-muted-foreground">
            A gold orb above the messages that moves with Syrion&apos;s voice, turns light blue
            while the mic records, and spins while Syrion is thinking.
          </span>
        </label>
      </div>

      <fieldset className="space-y-2 text-sm">
        <legend className="font-medium">Hands-free: send after a pause of</legend>
        <p className="text-muted-foreground">
          With Hands-free on in Chat, say &quot;Syrion&quot; and then your message. It is sent when
          you have been quiet this long. A longer pause gives you time to think mid-sentence.
        </p>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {PAUSES.map((seconds) => (
            <div key={seconds} className="flex items-center gap-2">
              <input
                id={`voice-pause-${seconds}`}
                type="radio"
                name="voice-pause"
                className="size-4 shrink-0"
                checked={choices.pause === seconds}
                onChange={() => saveChoices({ ...choices, pause: seconds })}
              />
              <label htmlFor={`voice-pause-${seconds}`}>
                {seconds} {seconds === 1 ? "second" : "seconds"}
              </label>
            </div>
          ))}
        </div>
      </fieldset>

      <fieldset className="space-y-2 text-sm">
        <legend className="font-medium">Spoken replies</legend>
        {REPLY_OPTIONS.map((option) => (
          <div key={option.value} className="flex items-start gap-2">
            <input
              id={`voice-replies-${option.value}`}
              type="radio"
              name="voice-replies"
              className="mt-0.5 size-4 shrink-0"
              checked={choices.replies === option.value}
              onChange={() => saveChoices({ ...choices, replies: option.value })}
            />
            <label htmlFor={`voice-replies-${option.value}`}>
              {option.label}
              <span className="block text-muted-foreground">{option.help}</span>
            </label>
          </div>
        ))}
      </fieldset>

      {(status?.listen || status?.speak) && (
        <fieldset className="space-y-2 text-sm">
          <legend className="font-medium">Devices</legend>
          <VoiceDevices speaker={status.speak} />
        </fieldset>
      )}

      {status?.speak && (
        <Button variant="outline" onClick={sample}>
          {playing ? "Stop the sample" : "Play a sample"}
        </Button>
      )}
      {notice && (
        <p role="alert" className="text-sm text-danger-foreground">
          {notice}
        </p>
      )}
    </Card>
  );
}
