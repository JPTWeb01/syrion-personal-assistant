"use client";

import { useEffect, useRef } from "react";

import { cn } from "@/lib/utils";
import { speechAnalyser } from "@/lib/voice";

export type OrbState = "idle" | "listening" | "thinking" | "speaking";

const LABELS: Record<OrbState, string> = {
  idle: "Syrion is waiting",
  listening: "Syrion is listening",
  thinking: "Syrion is thinking",
  speaking: "Syrion is speaking",
};

const FRAME_MS = 32;
const GOLD: [number, number, number] = [255, 179, 71];
const CYAN: [number, number, number] = [127, 230, 255];
const WHITE_HOT: [number, number, number] = [255, 244, 222];

const CAPTIONS: Record<OrbState, string> = {
  idle: "Standing by",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
};

type Fragment = {
  th: number;
  phi: number;
  len: number;
  r: number;
  thick: boolean;
  tw: number;
  ph: number;
  react: number;
};
type Ring = {
  u: [number, number, number];
  v: [number, number, number];
  r: number;
  speed: number;
  dash: number;
  gap: number;
};

/** The same orb every time: a small seeded generator, not Math.random. */
function seeded(seed: number) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function cross(a: number[], b: number[]): [number, number, number] {
  return [
    (a[1] ?? 0) * (b[2] ?? 0) - (a[2] ?? 0) * (b[1] ?? 0),
    (a[2] ?? 0) * (b[0] ?? 0) - (a[0] ?? 0) * (b[2] ?? 0),
    (a[0] ?? 0) * (b[1] ?? 0) - (a[1] ?? 0) * (b[0] ?? 0),
  ];
}

function buildOrb(): { fragments: Fragment[]; rings: Ring[] } {
  const rnd = seeded(11);
  const fragments: Fragment[] = [];
  for (let i = 0; i < 420; i++) {
    fragments.push({
      th: rnd() * Math.PI * 2,
      phi: Math.acos(2 * rnd() - 1),
      len: 0.03 + Math.pow(rnd(), 3) * 0.45,
      r: rnd() < 0.7 ? 0.82 + rnd() * 0.2 : 0.45 + rnd() * 0.3,
      thick: rnd() < 0.15,
      tw: 1 + rnd() * 4,
      ph: rnd() * 6.3,
      react: rnd(),
    });
  }
  const rings: Ring[] = [];
  for (let i = 0; i < 7; i++) {
    const a = rnd() * Math.PI;
    const b = rnd() * Math.PI * 2;
    const n = [Math.sin(a) * Math.cos(b), Math.cos(a), Math.sin(a) * Math.sin(b)];
    const u = cross(n, Math.abs(n[1] ?? 0) < 0.9 ? [0, 1, 0] : [1, 0, 0]);
    const length = Math.hypot(...u);
    const unit: [number, number, number] = [u[0] / length, u[1] / length, u[2] / length];
    rings.push({
      u: unit,
      v: cross(n, unit),
      r: 0.6 + rnd() * 0.45,
      speed: (rnd() - 0.5) * 1.2,
      dash: 3 + Math.floor(rnd() * 8),
      gap: 1 + Math.floor(rnd() * 4),
    });
  }
  return { fragments, rings };
}

const ORB = buildOrb();

/**
 * Syrion's voice orb in Chat: gold light that turns slowly, swells with the voice while a reply is
 * read aloud and shows its sound as bars, turns light blue while the microphone records, and spins
 * faster while Syrion is thinking. It only draws; it never records anything. With reduced motion
 * it stays still and only brightens with the voice.
 */
export function VoiceOrb({ state, size = 200 }: { state: OrbState; size?: number }) {
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  useEffect(() => {
    const element = canvas.current;
    const g = element?.getContext("2d");
    if (!element || !g) return;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)");
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    element.width = Math.round(size * dpr);
    element.height = Math.round(size * dpr);

    let samples: Float32Array<ArrayBuffer> | null = null;
    let freq: Uint8Array<ArrayBuffer> | null = null;
    let pulse = 0;
    let angle = 0;
    let spin = 1;
    let last = performance.now();
    let frame = 0;

    const rgba = (c: [number, number, number], a: number) =>
      `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, Math.min(1, a))})`;

    const draw = (now: number) => {
      frame = requestAnimationFrame(draw);
      // About 30 frames a second is smooth enough for a glow and leaves the processor to the
      // microphone and the voice.
      if (now - last < FRAME_MS) return;
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      const current = stateRef.current;
      const speaking = current === "speaking";
      const listening = current === "listening";
      const time = still.matches ? 0 : now / 1000;

      // How loud the voice is right now, from the reply that is playing.
      let level = 0;
      const analyser = speaking ? speechAnalyser() : null;
      if (analyser) {
        if (samples?.length !== analyser.fftSize) samples = new Float32Array(analyser.fftSize);
        if (freq?.length !== analyser.frequencyBinCount)
          freq = new Uint8Array(analyser.frequencyBinCount);
        analyser.getFloatTimeDomainData(samples);
        analyser.getByteFrequencyData(freq);
        let sum = 0;
        for (const x of samples) sum += x * x;
        level = Math.min(1, Math.sqrt(sum / samples.length) * 7);
      }
      // While it isn't speaking the orb breathes slowly, so it always looks alive.
      if (!speaking && !still.matches) level = 0.1 + 0.08 * Math.sin(time * 1.3);
      pulse += (level - pulse) * Math.min(1, dt * 18);
      const want = current === "thinking" ? 3 : speaking ? 1.4 + pulse : 1;
      spin += (want - spin) * Math.min(1, dt * 3);
      if (!still.matches) angle += dt * 0.16 * spin;

      const W = element.width;
      const cx = W / 2;
      const cy = W / 2;
      const R = W * 0.3;
      const px = dpr;
      const hud = listening ? CYAN : GOLD;
      const breathe = listening && !still.matches ? 0.5 + 0.5 * Math.sin(time * 4) : 0;
      const grow = 1 + pulse * 0.07 + breathe * 0.02;
      const tilt = 0.38 + Math.sin(time * 0.27) * 0.1;
      const cyw = Math.cos(angle);
      const syw = Math.sin(angle);
      const ct = Math.cos(tilt);
      const st = Math.sin(tilt);
      const project = (x: number, y: number, z: number): [number, number, number] => {
        const X = x * cyw + z * syw;
        const Z1 = -x * syw + z * cyw;
        const Y = y * ct - Z1 * st;
        const Z = y * st + Z1 * ct;
        const f = 3 / (3 - Z * 0.7);
        return [cx + X * R * f * grow, cy - Y * R * f * grow, Z];
      };

      g.clearRect(0, 0, W, W);
      g.globalCompositeOperation = "lighter";
      g.lineCap = "round";

      // A soft halo behind everything.
      const haloR = R * 1.75;
      const halo = g.createRadialGradient(cx, cy, R * 0.4, cx, cy, haloR);
      halo.addColorStop(0, rgba(hud, 0.1 + pulse * 0.15 + breathe * 0.08));
      halo.addColorStop(0.6, rgba(hud, 0.03 + pulse * 0.05));
      halo.addColorStop(1, rgba(hud, 0));
      g.fillStyle = halo;
      g.beginPath();
      g.arc(cx, cy, haloR, 0, Math.PI * 2);
      g.fill();

      // The core, white-hot in the middle.
      const coreR = R * (0.55 + pulse * 0.25);
      const core = g.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      core.addColorStop(0, rgba(WHITE_HOT, 0.5 + pulse * 0.4));
      core.addColorStop(0.12, rgba(GOLD, 0.55 + pulse * 0.35));
      core.addColorStop(0.35, rgba(GOLD, 0.16 + pulse * 0.15));
      core.addColorStop(1, rgba(GOLD, 0));
      g.fillStyle = core;
      g.beginPath();
      g.arc(cx, cy, coreR, 0, Math.PI * 2);
      g.fill();

      // The shell of light fragments, drawn in a few brightness groups.
      const groups: [number, number][][] = [[], [], [], [], []];
      const thickGroups: [number, number][][] = [[], [], [], [], []];
      for (const f of ORB.fragments) {
        const r = f.r * (1 + pulse * 0.1 * f.react);
        const sp = Math.sin(f.phi);
        const cp = Math.cos(f.phi);
        const a = project(r * sp * Math.cos(f.th), r * cp, r * sp * Math.sin(f.th));
        const b = project(r * sp * Math.cos(f.th + f.len), r * cp, r * sp * Math.sin(f.th + f.len));
        const depth = (a[2] + 1) / 2;
        const twinkle = 0.55 + 0.45 * Math.sin(time * f.tw + f.ph);
        const alpha = (0.12 + 0.88 * depth) * twinkle * (0.65 + 0.7 * pulse * f.react);
        const n = Math.max(0, Math.min(4, Math.floor(alpha * 4)));
        (f.thick ? thickGroups : groups)[n]?.push([a[0], a[1]], [b[0], b[1]]);
      }
      const alphas = [0.08, 0.22, 0.42, 0.7, 0.95];
      for (const [list, scale] of [
        [groups, 1],
        [thickGroups, 2],
      ] as const) {
        list.forEach((segments, n) => {
          const a = alphas[n] ?? 1;
          for (const [width, alpha] of [
            [3.5, a * 0.16],
            [1.2, a],
          ] as const) {
            g.lineWidth = width * scale * px;
            g.strokeStyle = rgba(GOLD, alpha);
            g.beginPath();
            for (let s = 0; s + 1 < segments.length; s += 2) {
              const p = segments[s];
              const q = segments[s + 1];
              if (!p || !q) continue;
              g.moveTo(p[0], p[1]);
              g.lineTo(q[0], q[1]);
            }
            g.stroke();
          }
        });
      }

      // Dashed orbits.
      g.lineWidth = 1.2 * px;
      for (const ring of ORB.rings) {
        const r = ring.r * (1 + pulse * 0.06);
        const offset = time * ring.speed * spin;
        let previous: [number, number, number] | null = null;
        for (let k = 0; k <= 90; k++) {
          const t = offset + (Math.PI * 2 * k) / 90;
          const c = Math.cos(t) * r;
          const s = Math.sin(t) * r;
          const q = project(
            c * ring.u[0] + s * ring.v[0],
            c * ring.u[1] + s * ring.v[1],
            c * ring.u[2] + s * ring.v[2],
          );
          if (previous && k % (ring.dash + ring.gap) < ring.dash) {
            const depth = ((previous[2] + q[2]) / 2 + 1) / 2;
            g.strokeStyle = rgba(GOLD, (0.1 + 0.6 * depth) * (0.7 + 0.5 * pulse));
            g.beginPath();
            g.moveTo(previous[0], previous[1]);
            g.lineTo(q[0], q[1]);
            g.stroke();
          }
          previous = q;
        }
        // A spark of light travelling along the orbit.
        const t = offset * 1.6 + ring.dash;
        const c = Math.cos(t) * r;
        const s = Math.sin(t) * r;
        const spark = project(
          c * ring.u[0] + s * ring.v[0],
          c * ring.u[1] + s * ring.v[1],
          c * ring.u[2] + s * ring.v[2],
        );
        const near = (spark[2] + 1) / 2;
        g.fillStyle = rgba(GOLD, 0.15 * near);
        g.beginPath();
        g.arc(spark[0], spark[1], 6 * px, 0, Math.PI * 2);
        g.fill();
        g.fillStyle = rgba(WHITE_HOT, 0.35 + 0.65 * near);
        g.beginPath();
        g.arc(spark[0], spark[1], (1.2 + near) * px, 0, Math.PI * 2);
        g.fill();
      }

      // The voice's sound as a ring of bars around the core.
      const bars = 64;
      const r0 = R * 0.34;
      g.lineWidth = 2 * px;
      for (let i = 0; i < bars; i++) {
        let v: number;
        if (speaking && freq) {
          const bin = 2 + Math.floor(Math.pow(((i * 7) % bars) / bars, 1.6) * 120);
          v = (freq[bin] ?? 0) / 255;
        } else v = 0.06 + 0.04 * Math.sin(time * 2 + i * 0.7) + 0.08 * breathe;
        const a = time * 0.4 + (Math.PI * 2 * i) / bars;
        const length = R * (0.03 + v * 0.26);
        g.strokeStyle = rgba(GOLD, 0.35 + v * 0.65);
        g.beginPath();
        g.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
        g.lineTo(cx + Math.cos(a) * (r0 + length), cy + Math.sin(a) * (r0 + length));
        g.stroke();
      }

      // Spinning arcs in the middle.
      for (let i = 0; i < 4; i++) {
        const direction = i % 2 ? -1 : 1;
        const a = time * (1.1 + i * 0.35) * direction * spin;
        const r = R * (0.12 + i * 0.05);
        g.lineWidth = (2.5 - i * 0.4) * px;
        g.strokeStyle = rgba(GOLD, 0.5 + pulse * 0.5);
        g.beginPath();
        g.arc(cx, cy, r, a, a + 1.4 + pulse * 1.6);
        g.stroke();
        g.beginPath();
        g.arc(cx, cy, r, a + Math.PI, a + Math.PI + 0.6 + pulse);
        g.stroke();
      }

      // The outer rings: light blue while listening, two sweeping arcs while thinking.
      const hudA = 0.35 + breathe * 0.4 + pulse * 0.4;
      const r1 = R * 1.22 * grow;
      const r2 = R * 1.34 * grow;
      const r3 = R * 1.46 * grow;
      for (let i = 0; i < 72; i++) {
        const a = -time * 0.08 + (Math.PI * 2 * i) / 72;
        const long = i % 6 === 0;
        const tick = (long ? 7 : 3.5) * px;
        g.lineWidth = (long ? 1.5 : 1) * px;
        g.strokeStyle = rgba(hud, hudA * (long ? 1 : 0.6));
        g.beginPath();
        g.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
        g.lineTo(cx + Math.cos(a) * (r1 + tick), cy + Math.sin(a) * (r1 + tick));
        g.stroke();
      }
      g.lineWidth = 2.5 * px;
      for (let i = 0; i < 3; i++) {
        const a = time * 0.22 * spin + i * 2.09;
        g.strokeStyle = rgba(hud, hudA + 0.2);
        g.beginPath();
        g.arc(cx, cy, r2, a, a + 0.9 + 0.3 * Math.sin(time + i));
        g.stroke();
      }
      g.lineWidth = 0.8 * px;
      g.strokeStyle = rgba(hud, hudA * 0.5);
      g.beginPath();
      g.arc(cx, cy, r3, 0, Math.PI * 2);
      g.stroke();
      if (current === "thinking") {
        const a = still.matches ? 0 : (now / 1000) * 3;
        g.lineWidth = 3 * px;
        g.strokeStyle = rgba(hud, 0.85);
        g.beginPath();
        g.arc(cx, cy, r3, a, a + 0.5);
        g.stroke();
        g.beginPath();
        g.arc(cx, cy, r3, a + Math.PI, a + Math.PI + 0.5);
        g.stroke();
      }
      g.globalCompositeOperation = "source-over";
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [size]);

  const listening = state === "listening";
  return (
    // Always dark: the orb's light is drawn by adding colour, which needs a dark backdrop.
    <div
      className={cn(
        "relative isolate flex flex-col items-center justify-center overflow-hidden rounded-2xl border bg-[radial-gradient(circle_at_50%_45%,#1a1408_0%,#0a0d12_55%,#04070c_85%)] pt-4 pb-3 transition-[border-color,box-shadow] duration-500",
        listening
          ? "border-cyan-300/40 shadow-[0_0_40px_-12px_rgb(127_230_255/0.6)]"
          : "border-amber-300/25 shadow-[0_0_40px_-14px_rgb(255_179_71/0.55)]",
      )}
    >
      {/* A breathing glow and a slow scan line, behind the canvas. */}
      <div
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute top-1/2 left-1/2 -z-10 -translate-x-1/2 -translate-y-1/2 rounded-full blur-3xl motion-safe:animate-[holo-breathe_4s_ease-in-out_infinite]",
          listening ? "bg-cyan-400/25" : "bg-amber-400/20",
        )}
        style={{ width: size * 0.9, height: size * 0.9 }}
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 -z-10 overflow-hidden opacity-40 motion-reduce:hidden"
      >
        <div className="h-1/3 w-full bg-gradient-to-b from-transparent via-amber-200/10 to-transparent motion-safe:animate-[holo-scan_6s_linear_infinite]" />
      </div>
      <canvas
        ref={canvas}
        role="img"
        aria-label={LABELS[state]}
        className="max-w-full"
        style={{ width: size, height: size }}
      />
      <p
        aria-hidden="true"
        className={cn(
          "mt-1 flex items-center gap-2 font-mono text-[0.6875rem] font-medium tracking-[0.25em] uppercase",
          listening ? "text-cyan-200" : "text-amber-200",
        )}
      >
        <span
          className={cn(
            "size-1.5 rounded-full motion-safe:animate-pulse",
            listening ? "bg-cyan-300" : "bg-amber-300",
          )}
        />
        {CAPTIONS[state]}
      </p>
    </div>
  );
}
