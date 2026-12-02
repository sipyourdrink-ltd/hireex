/* MT-954 — Tiny client feature-flag registry.
 * Resolution: localStorage["hireex_feat__<flag>"] (`on`/`off`) →
 * window.__HIREEX_FEATURES?.[flag] → DEFAULTS[flag]. SSR-safe: first
 * paint reads DEFAULTS, useEffect picks up overrides + cross-tab
 * `storage` flips (per-user A/B rollback path). */
"use client";

import { useEffect, useState } from "react";

export type FeatureFlag = "enable_agent_visualizer";

const DEFAULTS: Record<FeatureFlag, boolean> = {
  enable_agent_visualizer: true,
};
const STORAGE_PREFIX = "hireex_feat__";

declare global {
  interface Window {
    __HIREEX_FEATURES?: Partial<Record<FeatureFlag, boolean>>;
  }
}

export function readFeature(flag: FeatureFlag): boolean {
  if (typeof window === "undefined") return DEFAULTS[flag];
  try {
    const ls = window.localStorage.getItem(`${STORAGE_PREFIX}${flag}`);
    if (ls === "on") return true;
    if (ls === "off") return false;
  } catch {
    /* private-mode Safari throws on every localStorage access */
  }
  const injected = window.__HIREEX_FEATURES?.[flag];
  return typeof injected === "boolean" ? injected : DEFAULTS[flag];
}

export function useFeature(flag: FeatureFlag): boolean {
  const [v, setV] = useState<boolean>(() => DEFAULTS[flag]);
  useEffect(() => {
    setV(readFeature(flag));
    const onStorage = (e: StorageEvent): void => {
      if (e.key === `${STORAGE_PREFIX}${flag}`) setV(readFeature(flag));
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [flag]);
  return v;
}
