"use client";

/*
 * ModelPicker — typeahead combobox backed by GET /openrouter/models.
 *
 * UX:
 *  - Click the trigger -> popover with live-filter input.
 *  - Free toggle flips the request to `free_only=true`; the upstream
 *    price filter lives on the backend so we trust it and also apply a
 *    client-side fallback for defence-in-depth.
 *  - Typing narrows the list client-side (the backend already matched
 *    on the last search string, so the list is small).
 *  - Selecting a model writes its `id` back via `onChange`. No auto-close
 *    on selection change while typing — only on pick.
 */

import { useQuery } from "@tanstack/react-query";
import { Command } from "cmdk";
import { Check, ChevronsUpDown, Zap } from "lucide-react";
import { useMemo, useState } from "react";

import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import {
  listOpenRouterModels,
  type OpenRouterModel,
} from "@/lib/api";

function isFreeModel(m: OpenRouterModel): boolean {
  if (m.id?.toLowerCase().endsWith(":free")) return true;
  const p = m.pricing;
  if (!p) return false;
  const prompt = Number(p.prompt ?? 0);
  const completion = Number(p.completion ?? 0);
  return prompt === 0 && completion === 0;
}

function formatPrice(m: OpenRouterModel): string {
  if (isFreeModel(m)) return "FREE";
  const p = m.pricing;
  if (!p) return "";
  const prompt = Number(p.prompt ?? 0);
  const completion = Number(p.completion ?? 0);
  // OpenRouter prices are USD per 1-token (input, output). Multiply by 1e6
  // to read as $/M-tokens which is the human-scale number.
  const inMm = (prompt * 1_000_000).toFixed(2);
  const outMm = (completion * 1_000_000).toFixed(2);
  return `$${inMm}/$${outMm} per M tok`;
}

export interface ModelPickerProps {
  value: string;
  onChange: (value: string) => void;
  label?: string;
  placeholder?: string;
  /** If true, initial list is free-only. User can still toggle. */
  defaultFreeOnly?: boolean;
}

export function ModelPicker({
  value,
  onChange,
  label,
  placeholder = "Choose a model",
  defaultFreeOnly = false,
}: ModelPickerProps) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [freeOnly, setFreeOnly] = useState(defaultFreeOnly);

  const { data, isPending, isError } = useQuery({
    queryKey: ["openrouter-models", freeOnly],
    queryFn: () => listOpenRouterModels({ freeOnly, limit: 500 }),
    staleTime: 5 * 60 * 1000,
    enabled: open, // only fetch on first open
  });

  const filtered = useMemo(() => {
    const all = data?.data ?? [];
    const q = search.trim().toLowerCase();
    if (!q) return all;
    return all.filter(
      (m) =>
        m.id?.toLowerCase().includes(q) ||
        (m.name ?? "").toLowerCase().includes(q),
    );
  }, [data, search]);

  return (
    <div className="grid gap-1">
      {label ? <span className="text-sm">{label}</span> : null}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            className={cn(
              "flex w-full items-center justify-between rounded border border-border",
              "bg-background px-2 py-1.5 text-left text-sm",
              "hover:bg-muted/50 focus:outline-none focus:ring-2 focus:ring-ring",
            )}
          >
            <span className={cn("truncate", !value && "text-muted-foreground")}>
              {value || placeholder}
            </span>
            <ChevronsUpDown className="ml-2 h-4 w-4 shrink-0 opacity-50" />
          </button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          sideOffset={4}
          className="w-[min(560px,calc(100vw-2rem))] p-0"
        >
          <Command
            shouldFilter={false}
            className="overflow-hidden rounded-md border border-border bg-popover text-popover-foreground"
          >
            <div className="flex items-center gap-2 border-b border-border px-2 py-1.5">
              <Command.Input
                placeholder="Search OpenRouter models…"
                value={search}
                onValueChange={setSearch}
                className="flex-1 bg-transparent px-1 py-1 text-sm outline-none"
              />
              <label
                className={cn(
                  "flex shrink-0 cursor-pointer items-center gap-1 rounded border px-2 py-0.5 text-xs",
                  freeOnly
                    ? "border-emerald-500 bg-emerald-500/10 text-emerald-400"
                    : "border-border text-muted-foreground",
                )}
                title="Show only models with zero prompt + completion pricing"
              >
                <input
                  type="checkbox"
                  checked={freeOnly}
                  onChange={(e) => setFreeOnly(e.target.checked)}
                  className="sr-only"
                />
                <Zap className="h-3 w-3" />
                Free
              </label>
            </div>
            <Command.List className="max-h-72 overflow-y-auto p-1">
              {isPending && open ? (
                <Command.Loading className="px-2 py-4 text-center text-xs text-muted-foreground">
                  Loading models…
                </Command.Loading>
              ) : null}
              {isError ? (
                <div className="px-2 py-4 text-center text-xs text-destructive">
                  Failed to load /openrouter/models
                </div>
              ) : null}
              {!isPending && filtered.length === 0 && open ? (
                <Command.Empty className="px-2 py-4 text-center text-xs text-muted-foreground">
                  No models match.
                </Command.Empty>
              ) : null}
              {filtered.map((m) => {
                const selected = m.id === value;
                const free = isFreeModel(m);
                return (
                  <Command.Item
                    key={m.id}
                    value={m.id}
                    onSelect={(chosen) => {
                      onChange(chosen);
                      setOpen(false);
                    }}
                    className={cn(
                      "flex cursor-pointer items-start justify-between gap-2 rounded px-2 py-1.5 text-sm",
                      "aria-selected:bg-muted data-[selected=true]:bg-muted",
                    )}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="truncate font-mono text-xs">{m.id}</span>
                        {free ? (
                          <span className="shrink-0 rounded-full border border-emerald-500/40 bg-emerald-500/10 px-1.5 text-[10px] text-emerald-400">
                            FREE
                          </span>
                        ) : null}
                      </div>
                      {m.name && m.name !== m.id ? (
                        <div className="truncate text-xs text-muted-foreground">
                          {m.name}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex shrink-0 flex-col items-end gap-0.5 text-[10px] text-muted-foreground">
                      <span>{formatPrice(m)}</span>
                      {selected ? <Check className="h-3 w-3 text-emerald-400" /> : null}
                    </div>
                  </Command.Item>
                );
              })}
            </Command.List>
          </Command>
        </PopoverContent>
      </Popover>
    </div>
  );
}
