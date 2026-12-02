"use client";

import { useEffect, useState } from "react";

/**
 * Tracks a CSS media query and re-renders when its match state flips.
 *
 * Server-safe: returns `false` during SSR / before hydration so the
 * initial client paint matches the server markup. The real value lands on
 * the first ``useEffect`` tick.
 *
 * @example
 *   const isDesktop = useMediaQuery("(min-width: 640px)");
 */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(false);
  useEffect(() => {
    if (typeof window === "undefined") return;
    const mql = window.matchMedia(query);
    const onChange = () => setMatches(mql.matches);
    onChange();
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, [query]);
  return matches;
}

/**
 * Convenience wrapper for Tailwind's default breakpoints. Matches when the
 * viewport is at least the named breakpoint wide.
 *
 * @example
 *   const isSm = useBreakpoint("sm"); // >= 640px
 */
export function useBreakpoint(bp: "sm" | "md" | "lg" | "xl" | "2xl"): boolean {
  const widths: Record<typeof bp, number> = {
    sm: 640,
    md: 768,
    lg: 1024,
    xl: 1280,
    "2xl": 1536,
  };
  return useMediaQuery(`(min-width: ${widths[bp]}px)`);
}
