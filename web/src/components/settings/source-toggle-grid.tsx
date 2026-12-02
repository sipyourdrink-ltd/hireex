"use client";

/*
 * SourceToggleGrid — per-provider on/off checklist for /settings.
 *
 * Reads GET /sources for the canonical registered-adapter list + their
 * defaults. Mutates ``draft.source_enabled`` on the parent settings
 * form; the parent owns Save (single POST /settings).
 */

import { useQuery } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";

import { listSources, type Settings } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface SourceToggleGridProps {
  draft: Settings;
  setDraft: (next: Settings) => void;
}

export function SourceToggleGrid({ draft, setDraft }: SourceToggleGridProps) {
  const { data, isPending, isError } = useQuery({
    queryKey: ["sources"],
    queryFn: listSources,
    staleTime: 60_000,
  });

  if (isPending) {
    return <p className="text-xs text-muted-foreground">Loading sources…</p>;
  }
  if (isError || !data) {
    return (
      <p className="text-xs text-destructive">
        Failed to load /sources. Is the API running?
      </p>
    );
  }

  const flags = draft.source_enabled ?? {};

  const isChecked = (name: string, defaultOn: boolean): boolean => {
    const v = flags[name];
    if (v === undefined) return defaultOn;
    return Boolean(v);
  };

  const toggle = (name: string, next: boolean) => {
    setDraft({
      ...draft,
      source_enabled: { ...flags, [name]: next },
    });
  };

  const allOn = () => {
    const next: Record<string, boolean> = { ...flags };
    for (const s of data.data) next[s.name] = true;
    setDraft({ ...draft, source_enabled: next });
  };
  const allOff = () => {
    const next: Record<string, boolean> = { ...flags };
    for (const s of data.data) next[s.name] = false;
    setDraft({ ...draft, source_enabled: next });
  };
  const resetDefaults = () => {
    const next: Record<string, boolean> = { ...flags };
    for (const s of data.data) next[s.name] = s.default_on;
    setDraft({ ...draft, source_enabled: next });
  };

  return (
    <div className="grid max-w-xl gap-2">
      <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
        <span>{data.data.length} providers registered</span>
        <div className="flex gap-2">
          <button
            type="button"
            className="rounded border px-1.5 py-0.5 hover:bg-accent"
            onClick={allOn}
          >
            All on
          </button>
          <button
            type="button"
            className="rounded border px-1.5 py-0.5 hover:bg-accent"
            onClick={allOff}
          >
            All off
          </button>
          <button
            type="button"
            className="rounded border px-1.5 py-0.5 hover:bg-accent"
            onClick={resetDefaults}
          >
            Reset defaults
          </button>
        </div>
      </div>

      <ul className="grid gap-1 rounded-md border bg-card p-1">
        {data.data.map((s) => {
          const checked = isChecked(s.name, s.default_on);
          return (
            <li
              key={s.name}
              className={cn(
                "flex items-center justify-between gap-2 rounded px-2 py-1.5",
                "hover:bg-accent",
              )}
            >
              <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  className="accent-primary"
                  checked={checked}
                  onChange={(e) => toggle(s.name, e.target.checked)}
                />
                <span className="min-w-0 flex-1 truncate text-sm">
                  {s.label}
                </span>
                {s.requires_auth && (
                  <span
                    className="inline-flex shrink-0 items-center gap-0.5 rounded-full border border-amber-500/40 bg-amber-500/10 px-1.5 text-[10px] text-amber-700 dark:text-amber-400"
                    title="Requires credentials configured above"
                  >
                    <KeyRound className="size-2.5" />
                    auth
                  </span>
                )}
              </label>
              <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                {s.name}
              </span>
            </li>
          );
        })}
      </ul>

      <p className="text-[11px] text-muted-foreground">
        Disabled sources do not run in the next ingest cycle and do not
        appear in <code>/jobs</code>. Auth-required sources need their
        credentials set above (or in <code>.env</code>).
      </p>
    </div>
  );
}
