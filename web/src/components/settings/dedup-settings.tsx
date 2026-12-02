"use client";

/*
 * DedupSettings — sliders + live telemetry for the semantic-dedup
 * pipeline (T-414). Binds to ``draft.dedup_cosine_threshold`` and
 * ``draft.dedup_similar_threshold`` on the parent settings form;
 * the parent owns Save (single POST /settings). Telemetry numbers
 * stream from GET /jobs/stats which already surfaces dedup counters.
 */

import { useQuery } from "@tanstack/react-query";

import { getJobStats, type Settings } from "@/lib/api";

/** Ingest-time code defaults; match ``core/semantic`` so the sliders
 *  show a concrete number even when the user has never saved. */
const DEFAULT_COSINE = 0.95;
const DEFAULT_SIMILAR = 0.85;

export interface DedupSettingsProps {
  draft: Settings;
  setDraft: (next: Settings) => void;
}

export function DedupSettings({ draft, setDraft }: DedupSettingsProps) {
  const { data: stats } = useQuery({
    queryKey: ["jobs", "stats", "dedup-panel"],
    queryFn: () => getJobStats(),
    staleTime: 10_000,
    refetchInterval: 30_000,
  });

  const cosine = draft.dedup_cosine_threshold ?? DEFAULT_COSINE;
  const similar = draft.dedup_similar_threshold ?? DEFAULT_SIMILAR;

  const hitRate = stats?.dedup_hit_rate ?? 0;
  const tokensSaved = stats?.tokens_saved_est ?? 0;

  return (
    <section>
      <h2 className="mb-2 text-lg font-semibold">Semantic dedup</h2>
      <p className="mb-3 max-w-xl text-xs text-muted-foreground">
        Ingest-time near-duplicate detection. The cosine threshold
        gates when a new JD is folded into an existing row (its score
        is copied instead of re-running the LLM); the similar
        threshold tags related-but-distinct listings. Leave untouched
        to inherit the code defaults ({DEFAULT_COSINE.toFixed(2)} /{" "}
        {DEFAULT_SIMILAR.toFixed(2)}).
      </p>

      <div className="mb-4 grid max-w-xl grid-cols-2 gap-3 rounded border border-border bg-muted/30 px-3 py-2 text-xs">
        <div>
          <div className="text-muted-foreground">Hit rate</div>
          <div className="text-sm font-medium tabular-nums">
            {(hitRate * 100).toFixed(1)}%
          </div>
        </div>
        <div>
          <div className="text-muted-foreground">Tokens saved</div>
          <div className="text-sm font-medium tabular-nums">
            {tokensSaved.toLocaleString()}
          </div>
        </div>
      </div>

      <div className="grid max-w-xl gap-4">
        <ThresholdSlider
          label="Exact-dup cosine threshold"
          hint="Score copied when similarity ≥ this."
          value={cosine}
          min={0.8}
          max={1.0}
          onChange={(v) =>
            setDraft({ ...draft, dedup_cosine_threshold: v })
          }
          onReset={() =>
            setDraft({ ...draft, dedup_cosine_threshold: null })
          }
          isCustom={draft.dedup_cosine_threshold != null}
        />
        <ThresholdSlider
          label="Similar-but-distinct threshold"
          hint="Tagged as related when similarity ≥ this."
          value={similar}
          min={0.5}
          max={0.95}
          onChange={(v) =>
            setDraft({ ...draft, dedup_similar_threshold: v })
          }
          onReset={() =>
            setDraft({ ...draft, dedup_similar_threshold: null })
          }
          isCustom={draft.dedup_similar_threshold != null}
        />
      </div>
    </section>
  );
}

interface ThresholdSliderProps {
  label: string;
  hint: string;
  value: number;
  min: number;
  max: number;
  onChange: (v: number) => void;
  onReset: () => void;
  isCustom: boolean;
}

function ThresholdSlider({
  label,
  hint,
  value,
  min,
  max,
  onChange,
  onReset,
  isCustom,
}: ThresholdSliderProps) {
  return (
    <label className="grid gap-1">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm">{label}</span>
        <span className="text-xs tabular-nums text-muted-foreground">
          {value.toFixed(2)}
          {!isCustom && (
            <span className="ml-1 rounded bg-muted px-1 py-0.5 text-[10px]">
              default
            </span>
          )}
        </span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={0.01}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="w-full"
      />
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{hint}</span>
        {isCustom && (
          <button
            type="button"
            onClick={onReset}
            className="text-xs text-sky-600 hover:underline"
          >
            Reset to default
          </button>
        )}
      </div>
    </label>
  );
}
