"use client";

import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/runtime";

/** How often an open Chat page on this PC asks whether "Syrion" was just heard (ADR-0058). */
const POLL_MS = 2000;

/**
 * Counts the wakes for this Chat page: once when it was opened by the wake word (`?wake=1`), and
 * again each time the runtime heard "Syrion" while this page was open. Asking also tells the
 * runtime this page is open (so no second window opens) and whether its Hands-free has the
 * microphone (so the runtime's listener stays quiet).
 */
export function useWake(enabled: boolean, handsFree: boolean): number {
  const [wakes, setWakes] = useState(0);
  const handsFreeRef = useRef(handsFree);
  useEffect(() => {
    handsFreeRef.current = handsFree;
  }, [handsFree]);

  useEffect(() => {
    if (!enabled) return;
    // Opened by the wake word: wake once, and drop the mark so a reload doesn't wake again.
    const url = new URL(window.location.href);
    let opened = url.searchParams.get("wake") === "1";
    if (opened) {
      url.searchParams.delete("wake");
      window.history.replaceState(null, "", url);
    }
    let stopped = false;
    let timer = 0;
    const ask = async () => {
      try {
        const { wake } = await api.pollWake(handsFreeRef.current);
        if (!stopped && (wake || opened)) setWakes((n) => n + 1);
        opened = false;
      } catch {
        // The runtime is restarting or the session ended; the page says so elsewhere.
      }
      if (!stopped) timer = window.setTimeout(() => void ask(), POLL_MS);
    };
    void ask();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [enabled]);

  return wakes;
}
