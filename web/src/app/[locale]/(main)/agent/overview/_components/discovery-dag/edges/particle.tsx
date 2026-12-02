/* Motion particle — a single glowing circle that rides an SVG path.
 *
 *  framer-motion interpolates a shared `progress` motion value from 0→1
 *  over the particle's lifetime; two `useTransform` hooks sample the
 *  SVG path's (x, y) at the current progress via `getPointAtLength`.
 *  One <SVGPathElement> per edge is shared by every particle on it, so
 *  emitting N particles on an edge stays O(N) without extra path
 *  re-renders. */
"use client";

import { motion, useMotionValue, useTransform } from "framer-motion";
import { memo, useEffect, useMemo, useState } from "react";

import { toneCssVar } from "../palette";
import type { DagParticle } from "../types";

function radius(size: DagParticle["palette"]["size"]): number {
  switch (size) {
    case "small":
      return 3.5;
    case "medium":
      return 5;
    case "large":
      return 7;
  }
}

export interface ParticleProps {
  readonly particle: DagParticle;
  readonly path: SVGPathElement | null;
  readonly reducedMotion: boolean;
  readonly hidden: boolean;
  readonly paused: boolean;
}

function ParticleInner({
  particle,
  path,
  reducedMotion,
  hidden,
  paused,
}: ParticleProps) {
  const progress = useMotionValue(0);

  const pathLength = useMemo(
    () => (path ? path.getTotalLength() : 0),
    [path],
  );

  const x = useTransform(progress, (t) => {
    if (!path || pathLength <= 0) return 0;
    return path.getPointAtLength(t * pathLength).x;
  });
  const y = useTransform(progress, (t) => {
    if (!path || pathLength <= 0) return 0;
    return path.getPointAtLength(t * pathLength).y;
  });

  const shouldAnimate = !reducedMotion && !hidden && !paused && !!path;
  const lifetimeSec = particle.palette.lifetimeMs / 1000;

  // Single rAF loop per particle drives the shared progress value;
  // tears down on unmount or when animation gating flips.
  useEffect(() => {
    if (!shouldAnimate) {
      progress.set(0);
      return;
    }
    const start = performance.now();
    let frame = requestAnimationFrame(function tick(now) {
      const t = Math.min(1, (now - start) / (lifetimeSec * 1000));
      const eased = t < 0.5 ? 2 * t * t : -1 + (4 - 2 * t) * t;
      progress.set(eased);
      if (t < 1) frame = requestAnimationFrame(tick);
    });
    return () => cancelAnimationFrame(frame);
  }, [shouldAnimate, lifetimeSec, progress]);

  const [initialPoint, setInitialPoint] = useState<
    { x: number; y: number } | null
  >(null);
  useEffect(() => {
    if (!path) return;
    const p = path.getPointAtLength(0);
    setInitialPoint({ x: p.x, y: p.y });
  }, [path]);

  if (!path || !initialPoint) return null;

  const fill = toneCssVar(particle.palette.tone);
  const r = radius(particle.palette.size);

  if (!shouldAnimate) {
    // prefers-reduced-motion / tab-hidden / paused — render a static
    // chip at the source of the edge. Colour semantics preserved.
    return (
      <circle
        cx={initialPoint.x}
        cy={initialPoint.y}
        r={r}
        fill={fill}
        opacity={0.9}
      />
    );
  }

  return (
    <g>
      <motion.circle
        cx={x}
        cy={y}
        r={r}
        fill={fill}
        initial={{ opacity: 0 }}
        animate={{ opacity: [0, 1, 1, 0] }}
        transition={{
          duration: lifetimeSec,
          ease: "easeInOut",
          times: [0, 0.1, 0.85, 1],
        }}
        style={{ filter: `drop-shadow(0 0 ${r * 1.2}px ${fill})` }}
      />
      <motion.circle
        cx={x}
        cy={y}
        r={r * 0.5}
        fill="var(--card)"
        initial={{ opacity: 0 }}
        animate={{ opacity: [0, 0.9, 0.9, 0] }}
        transition={{
          duration: lifetimeSec,
          ease: "easeInOut",
          times: [0, 0.1, 0.85, 1],
        }}
      />
      {particle.batchCount > 1 ? (
        <motion.text
          x={x}
          y={y}
          dy={-r - 4}
          textAnchor="middle"
          fontSize={10}
          fontFamily="var(--font-mono)"
          fill="var(--foreground)"
          initial={{ opacity: 0 }}
          animate={{ opacity: [0, 1, 1, 0] }}
          transition={{
            duration: lifetimeSec,
            ease: "easeInOut",
            times: [0, 0.1, 0.85, 1],
          }}
        >
          ×{particle.batchCount}
        </motion.text>
      ) : null}
    </g>
  );
}

export const Particle = memo(ParticleInner);
