"use client";

/* MT-332 — read-only mode for /settings.
 *
 * The Settings surface is gated by ``<NerdPackGate>``: every viewer is
 * either an admin or a paid Nerd Pack subscriber. The two cohorts must
 * see the same chrome (so curiosity-driven Nerd Pack subs get the
 * "look under the hood" payoff) but only admins may mutate — the
 * MT-335 ``engine_room_writes`` entitlement is the single predicate.
 *
 * This context exposes the read-only flag to every section so individual
 * inputs / Save buttons / Monaco editors can disable themselves without
 * each one re-deriving the entitlement (and without coupling the
 * section components to ``useEntitlement`` directly — the parent owns
 * the policy decision; sections are dumb renderers).
 */

import { createContext, useContext, type ReactNode } from "react";

const SettingsReadOnlyContext = createContext<boolean>(false);

export interface SettingsReadOnlyProviderProps {
  /** ``true`` when the caller cannot mutate engine-room state. */
  readOnly: boolean;
  children: ReactNode;
}

export function SettingsReadOnlyProvider({
  readOnly,
  children,
}: SettingsReadOnlyProviderProps) {
  return (
    <SettingsReadOnlyContext.Provider value={readOnly}>
      {children}
    </SettingsReadOnlyContext.Provider>
  );
}

/** Read the read-only flag from the nearest provider. Defaults to
 *  ``false`` (writable) so a section rendered outside the provider
 *  fails open — the API still enforces MT-333. */
export function useSettingsReadOnly(): boolean {
  return useContext(SettingsReadOnlyContext);
}

/** Sticky banner above the tabs when ``readOnly`` is true. */
export function SettingsReadOnlyBanner() {
  return (
    <div
      role="status"
      className="rounded border border-blue-400/40 bg-blue-50 px-3 py-2 text-xs text-blue-900 dark:border-blue-700/40 dark:bg-blue-950/40 dark:text-blue-200"
    >
      Nerd Pack view: this is the live config. Edits are read-only —
      admins write. Drop questions in #engine-room.
    </div>
  );
}
