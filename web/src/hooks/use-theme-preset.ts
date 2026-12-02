/* useThemePreset — minimal persistence for the preset chosen in the header
 * gear popover.
 *
 * Writes the slug to `localStorage["jobs.theme_preset"]` and mirrors it as
 * `data-theme-preset` on `<html>`. Setting the preset to `"default"` removes
 * both the attribute and the localStorage entry so the base tokens in
 * globals.css take over (there is no `default.css`).
 *
 * Zustand would be overkill for a single string — this hook is plain
 * `useState` + a `useEffect` sync back to the DOM + storage. `next-themes`
 * continues to drive light/dark mode via its own `class` attribute on the
 * same element.
 *
 * The initial state is read from the DOM (the boot script populates
 * `data-theme-preset` before hydration) to keep this agnostic to whether a
 * blocking <script> is wired up yet. If neither the attribute nor
 * localStorage have a value, fallback is `"default"`. */
"use client";

import { useCallback, useEffect, useState } from "react";

import {
  THEME_PRESET_BARE,
  THEME_PRESET_DEFAULT,
  THEME_PRESET_VALUES,
  type ThemePreset,
} from "@/lib/preferences/theme";

export const THEME_PRESET_STORAGE_KEY = "jobs.theme_preset";

function readInitialPreset(): ThemePreset {
  if (typeof document === "undefined") return THEME_PRESET_DEFAULT;

  const domValue = document.documentElement.getAttribute("data-theme-preset");
  if (domValue && THEME_PRESET_VALUES.includes(domValue as ThemePreset)) {
    return domValue as ThemePreset;
  }

  try {
    const stored = window.localStorage.getItem(THEME_PRESET_STORAGE_KEY);
    if (stored && THEME_PRESET_VALUES.includes(stored as ThemePreset)) {
      return stored as ThemePreset;
    }
  } catch {
    // localStorage may be unavailable (Safari privacy mode, SSR edge). Fall
    // through to the default — the boot script handles persistence for the
    // next load.
  }

  return THEME_PRESET_DEFAULT;
}

function applyPresetToDom(preset: ThemePreset) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (preset === THEME_PRESET_BARE) {
    // Remove the attribute entirely so the base :root tokens in globals.css
    // win without a cascade fight against a `[data-theme-preset="default"]`
    // selector (which would not match any preset CSS anyway, but being tidy
    // here makes DevTools easier to read).
    root.removeAttribute("data-theme-preset");
  } else {
    root.setAttribute("data-theme-preset", preset);
  }
}

function persistPreset(preset: ThemePreset) {
  try {
    if (preset === THEME_PRESET_DEFAULT) {
      // Storing the default would be redundant — readInitialPreset() falls
      // back to it when no entry exists. Skipping the write keeps localStorage
      // tidy and lets us change the default later without stale overrides.
      window.localStorage.removeItem(THEME_PRESET_STORAGE_KEY);
    } else {
      window.localStorage.setItem(THEME_PRESET_STORAGE_KEY, preset);
    }
  } catch {
    // non-fatal — the preset still applies for this session.
  }
}

export type UseThemePresetResult = {
  preset: ThemePreset;
  setPreset: (next: ThemePreset) => void;
  reset: () => void;
  /** False during SSR and the first client render. Use to gate UI that
   * depends on the current preset so the server-rendered markup can match
   * what `next-themes` does for its `mounted` flag. */
  mounted: boolean;
};

export function useThemePreset(): UseThemePresetResult {
  const [preset, setPresetState] = useState<ThemePreset>(THEME_PRESET_DEFAULT);
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    const initial = readInitialPreset();
    setPresetState(initial);
    applyPresetToDom(initial);
    setMounted(true);
  }, []);

  const setPreset = useCallback((next: ThemePreset) => {
    setPresetState(next);
    applyPresetToDom(next);
    persistPreset(next);
  }, []);

  const reset = useCallback(() => {
    setPresetState(THEME_PRESET_DEFAULT);
    applyPresetToDom(THEME_PRESET_DEFAULT);
    persistPreset(THEME_PRESET_DEFAULT);
  }, []);

  return { preset, setPreset, reset, mounted };
}
