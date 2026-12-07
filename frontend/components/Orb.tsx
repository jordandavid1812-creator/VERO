"use client";

import { useEffect, useRef, useState } from "react";
import { prefersStill } from "@/lib/prefs";

/**
 * Vero's orb: a sphere of glowing particles with drifting ribbons of light, drawn on a
 * canvas. It breathes slowly when idle and stirs faster while Vero is working.
 * Decorative only (aria-hidden); it draws a single still frame when the reader prefers
 * reduced motion (their Vero setting, else their device's), and stops drawing while it
 * is off screen.
 */
export type OrbState = "idle" | "thinking";

const SURFACE_POINTS = 1500;
const RIBBONS = 4;
const STRANDS = 7;
const RIBBON_POINTS = 200;
const GOLDEN = Math.PI * (3 - Math.sqrt(5));

// Blue to violet, plus a cyan highlight; precomputed so a frame sets few colour strings.
const SURFACE_COLORS = ["#4f7dff", "#5b8cff", "#6d7dff", "#7c6cff", "#8b5cf6", "#a77bff"];
const RIBBON_COLORS = ["#8fd0ff", "#b4c0ff", "#d0b0ff", "#f0c8ff", "#7cf0ff"];

type Vec = [number, number, number];

function surface(): Vec[] {
  const pts: Vec[] = [];
  for (let i = 0; i < SURFACE_POINTS; i++) {
    const y = 1 - (2 * (i + 0.5)) / SURFACE_POINTS;
    const r = Math.sqrt(1 - y * y);
    const phi = i * GOLDEN;
    pts.push([Math.cos(phi) * r, y, Math.sin(phi) * r]);
  }
  return pts;
}

function cross(a: Vec, b: Vec): Vec {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}
function norm(a: Vec): Vec {
  const l = Math.hypot(a[0], a[1], a[2]) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
}

// Each ribbon is a great circle (in a fixed, tilted plane) that ripples along its normal.
const RIBBON_PLANES: Vec[] = [
  [0.3, 1, 0.2],
  [1, 0.25, -0.4],
  [-0.5, 0.6, 1],
  [0.8, -0.7, 0.5],
].map((v) => norm(v as Vec));

export default function Orb({
  state = "idle",
  className = "h-48 w-48",
}: {
  state?: OrbState;
  className?: string;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<OrbState>(state);
  // Redrawn from scratch when the motion setting changes.
  const [motionKey, setMotionKey] = useState(0);
  useEffect(() => {
    const bump = () => setMotionKey((k) => k + 1);
    window.addEventListener("vero-motion", bump);
    return () => window.removeEventListener("vero-motion", bump);
  }, []);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const pts = surface();
    const bases = RIBBON_PLANES.map((n) => {
      const e1 = norm(cross(n, Math.abs(n[1]) < 0.9 ? [0, 1, 0] : [1, 0, 0]));
      return { n, e1, e2: cross(n, e1) };
    });
    const reduce = prefersStill();
    let raf = 0;
    let visible = true;
    let w = 0;
    let h = 0;
    let energy = 0; // eases between idle (0) and thinking (1)
    let clock = 0;
    let last = performance.now();

    function resize() {
      const rect = canvas!.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = Math.max(1, Math.round(rect.width * dpr));
      h = Math.max(1, Math.round(rect.height * dpr));
      canvas!.width = w;
      canvas!.height = h;
    }

    function draw(now: number) {
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const target = stateRef.current === "thinking" ? 1 : 0;
      energy += (target - energy) * Math.min(1, dt * 3);
      clock += dt * (0.55 + energy * 1.4);
      const t = clock;
      const c = ctx!;
      c.clearRect(0, 0, w, h);
      const cx = w / 2;
      const cy = h / 2;
      const R = Math.min(w, h) * 0.36;

      // Halo behind the sphere.
      const halo = c.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 1.45);
      halo.addColorStop(0, `rgba(76, 60, 220, ${0.22 + energy * 0.12})`);
      halo.addColorStop(0.55, "rgba(37, 99, 235, 0.10)");
      halo.addColorStop(1, "rgba(0, 0, 0, 0)");
      c.fillStyle = halo;
      c.fillRect(0, 0, w, h);

      // Inner fog and a glowing rim, like light caught at the edge of glass.
      const fog = c.createRadialGradient(cx - R * 0.2, cy - R * 0.25, 0, cx, cy, R);
      fog.addColorStop(0, `rgba(124, 58, 237, ${0.16 + energy * 0.1})`);
      fog.addColorStop(1, "rgba(30, 64, 175, 0.04)");
      c.fillStyle = fog;
      c.beginPath();
      c.arc(cx, cy, R, 0, Math.PI * 2);
      c.fill();
      const rim = c.createRadialGradient(cx, cy, R * 0.82, cx, cy, R * 1.12);
      rim.addColorStop(0, "rgba(59, 130, 246, 0)");
      rim.addColorStop(0.62, `rgba(96, 165, 250, ${0.32 + energy * 0.18})`);
      rim.addColorStop(1, "rgba(59, 130, 246, 0)");
      c.fillStyle = rim;
      c.fillRect(0, 0, w, h);

      c.globalCompositeOperation = "lighter";
      const rotY = t * 0.35;
      const tilt = 0.38 + Math.sin(t * 0.2) * 0.08;
      const cosY = Math.cos(rotY);
      const sinY = Math.sin(rotY);
      const cosX = Math.cos(tilt);
      const sinX = Math.sin(tilt);
      const amp = 0.045 + energy * 0.06;
      const dot = Math.max(1.2, R / 80);

      const plot = (x: number, y: number, z: number, size: number, color: string, boost: number) => {
        // Rotate around Y, then tilt around X; z > 0 faces the viewer.
        const x1 = x * cosY + z * sinY;
        const z1 = -x * sinY + z * cosY;
        const y2 = y * cosX - z1 * sinX;
        const z2 = y * sinX + z1 * cosX;
        const f = 2.8 / (2.8 - z2);
        const depth = (z2 + 1) / 2;
        c.globalAlpha = Math.min(1, (0.22 + 0.78 * depth * depth) * boost);
        c.fillStyle = color;
        const s = size * (0.6 + depth * 0.7);
        c.fillRect(cx + x1 * R * f - s / 2, cy + y2 * R * f - s / 2, s, s);
      };

      for (let i = 0; i < pts.length; i++) {
        const [x, y, z] = pts[i];
        const wave = Math.sin(3 * x + 2 * y + t * 1.3) * Math.cos(2.5 * z - t * 0.9);
        const d = 1 + amp * wave;
        const ci = Math.min(SURFACE_COLORS.length - 1, Math.max(0, Math.floor(((y + 1) / 2 + wave * 0.25) * SURFACE_COLORS.length)));
        plot(x * d, y * d, z * d, dot, SURFACE_COLORS[ci], 1);
      }

      for (let k = 0; k < RIBBONS; k++) {
        const { n, e1, e2 } = bases[k];
        for (let s = 0; s < STRANDS; s++) {
          const color = RIBBON_COLORS[(k + s) % RIBBON_COLORS.length];
          for (let j = 0; j < RIBBON_POINTS; j++) {
            const u = (j / RIBBON_POINTS) * Math.PI * 2;
            const off =
              0.28 * Math.sin(2 * u + t * (0.7 + k * 0.13) + k * 1.7) +
              0.09 * Math.sin(5 * u - t * 1.2 + k) +
              (s - STRANDS / 2) * 0.022;
            const bx = Math.cos(u) * e1[0] + Math.sin(u) * e2[0] + n[0] * off;
            const by = Math.cos(u) * e1[1] + Math.sin(u) * e2[1] + n[1] * off;
            const bz = Math.cos(u) * e1[2] + Math.sin(u) * e2[2] + n[2] * off;
            const l = Math.hypot(bx, by, bz) || 1;
            const r = 1.03 + 0.04 * Math.sin(3 * u + t);
            // Ribbons fade in and out along their length, like wisps.
            const wisp = Math.max(0, Math.sin(u * 2 + t * 0.6 + k * 2.1));
            if (wisp < 0.05) continue;
            plot((bx / l) * r, (by / l) * r, (bz / l) * r, dot * 0.85, color, wisp * (1 + energy * 0.5));
          }
        }
      }
      c.globalAlpha = 1;
      c.globalCompositeOperation = "source-over";
    }

    function loop(now: number) {
      draw(now);
      if (visible) raf = requestAnimationFrame(loop);
    }

    resize();
    const ro = new ResizeObserver(() => {
      resize();
      if (reduce) draw(performance.now());
    });
    ro.observe(canvas);
    const io = new IntersectionObserver(([entry]) => {
      const was = visible;
      visible = entry.isIntersecting;
      if (visible && !was && !reduce) {
        last = performance.now();
        raf = requestAnimationFrame(loop);
      }
    });
    io.observe(canvas);

    if (reduce) {
      clock = 2;
      draw(performance.now());
    } else {
      raf = requestAnimationFrame(loop);
    }
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      io.disconnect();
    };
  }, [motionKey]);

  return <canvas ref={canvasRef} aria-hidden="true" className={className} data-testid="orb" data-state={state} />;
}
