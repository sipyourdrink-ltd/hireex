/* Per-plan editable form with save-on-blur + margin calculator (MT-44).
 *
 * Client component: receives initial plan data + OR prices as props (from
 * the server component parent). Sends PATCH /admin/pricing/{slug} on blur
 * and shows an optimistic "Saved" toast. */
"use client";

import { useTranslations } from "next-intl";
import { useCallback, useState } from "react";

import { MarginCalculator } from "./margin-calculator";
import { InfoChip } from "@/components/admin/InfoChip";
import { type PricingPatch, usePatchPricing } from "@/lib/admin";
import type { ModelPriceMap } from "@/lib/openrouter";
import { cn } from "@/lib/utils";

// Mapping from plan slug to the primary scoring model — used to look up
// OR rack rates. This is a read-only config assumption; the scoring model
// is env-pinned and we just reflect which one applies per tier.
//
// MT-77: OR's canonical slugs use a DOT (``4.5``, ``4.6``). The pre-fix
// dashed values 404'd at OR's price endpoint and the margin panel read
// zeros for every model — every plan looked 100% margin. ``sonnet-4.5``
// is not an OR slug; Plus and Pro both ride Sonnet 4.6 today.
const PLAN_MODELS: Record<string, string> = {
  free: "anthropic/claude-haiku-4.5",
  plus: "anthropic/claude-sonnet-4.6",
  pro:  "anthropic/claude-sonnet-4.6",
};

type PlanData = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: boolean | string;
  retention_days: number;
  monthly_credit_cents: number;
  // MT-133: per-plan editable taster cap.
  plus_pro_taster_quota?: number | null;
};

type Props = {
  slug: string;
  initial: PlanData;
  prices: ModelPriceMap;
  // MT-135: server-side fetch metadata for the OR rate strip.
  lastFetchedAt: string | null;
  upstreamFailed: boolean;
};

type LocalState = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: string;
  retention_days: number;
  monthly_credit_cents: number;
  // MT-133.
  plus_pro_taster_quota: number | null;
};

function toStr(v: boolean | string): string {
  if (v === true || v === "true") return "true";
  if (v === "partial") return "partial";
  return "false";
}

function labelSlug(slug: string): string {
  return slug.charAt(0).toUpperCase() + slug.slice(1);
}

function fmtCents(cents: number): string {
  return cents === 0 ? "$0.00" : `$${(cents / 100).toFixed(2)}`;
}

export function PlanEditForm({
  slug,
  initial,
  prices,
  lastFetchedAt,
  upstreamFailed,
}: Props): React.ReactElement {
  const t = useTranslations("admin.pricing");
  const tErr = useTranslations("admin.errors");
  const patch = usePatchPricing();

  const [local, setLocal] = useState<LocalState>({
    price_cents: initial.price_cents,
    queries_max: initial.queries_max,
    runs_per_day: initial.runs_per_day,
    ranked_jobs_per_day: initial.ranked_jobs_per_day,
    agents: initial.agents,
    advanced_edit: toStr(initial.advanced_edit),
    retention_days: initial.retention_days,
    monthly_credit_cents: initial.monthly_credit_cents,
    // MT-133.
    plus_pro_taster_quota: initial.plus_pro_taster_quota ?? null,
  });
  const [savedKey, setSavedKey] = useState(0);
  const [saveError, setSaveError] = useState(false);

  const save = useCallback(
    (updates: PricingPatch) => {
      patch.mutate(
        { slug, ...updates },
        {
          onSuccess: () => {
            setSavedKey((k) => k + 1);
            setSaveError(false);
          },
          onError: () => setSaveError(true),
        },
      );
    },
    [patch, slug],
  );

  function blurNum(
    field: keyof LocalState,
    value: number | null,
  ) {
    setLocal((p) => ({ ...p, [field]: value }));
    save({ [field]: value });
  }

  function blurBool(field: keyof LocalState, value: boolean) {
    setLocal((p) => ({ ...p, [field]: value }));
    save({ [field]: value });
  }

  function blurStr(field: keyof LocalState, value: string) {
    setLocal((p) => ({ ...p, [field]: value }));
    save({ [field]: value });
  }

  const modelId = PLAN_MODELS[slug] ?? "";

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
      {/* Left: plan form */}
      <section className="space-y-4">
        <header className="flex items-baseline justify-between">
          <h3 className="text-base font-semibold">
            {labelSlug(slug)}
            <span className="ml-2 text-xs font-mono text-muted-foreground">
              {fmtCents(local.price_cents)}/mo
            </span>
          </h3>
          <span
            key={savedKey}
            className={cn(
              "text-xs font-medium transition-opacity",
              savedKey > 0 ? "text-emerald-600 animate-pulse" : "opacity-0",
            )}
          >
            {saveError ? tErr("action_failed") : savedKey > 0 ? t("saved") : ""}
          </span>
        </header>

        <div className="grid grid-cols-2 gap-3">
          <NumField
            label={t("label_price")}
            value={local.price_cents}
            min={0}
            onBlur={(v) => blurNum("price_cents", v)}
            infoChipId="pricing.charged_cents"
          />
          <NumField
            label={t("label_monthly_credit")}
            value={local.monthly_credit_cents}
            min={0}
            onBlur={(v) => blurNum("monthly_credit_cents", v)}
            infoChipId="plans.monthly_credit_cents"
          />
          <NumField
            label={t("label_runs_per_day")}
            value={local.runs_per_day}
            min={1}
            onBlur={(v) => blurNum("runs_per_day", v ?? 1)}
            infoChipId="plans.runs_per_day"
          />
          <NumField
            label={t("label_ranked_jobs")}
            value={local.ranked_jobs_per_day}
            min={1}
            nullable
            onBlur={(v) => blurNum("ranked_jobs_per_day", v)}
            infoChipId="plans.ranked_jobs_per_day"
          />
          <NumField
            label={t("label_retention_days")}
            value={local.retention_days}
            min={1}
            onBlur={(v) => blurNum("retention_days", v ?? 1)}
            infoChipId="plans.retention_days"
          />
          <NumField
            label={t("label_queries_max")}
            value={local.queries_max}
            min={1}
            nullable
            onBlur={(v) => blurNum("queries_max", v)}
          />
          <div className="flex items-center gap-2 pt-1">
            <input
              id={`${slug}-agents`}
              type="checkbox"
              checked={local.agents}
              onChange={(e) => blurBool("agents", e.target.checked)}
              className="h-4 w-4 rounded border-border"
            />
            <label htmlFor={`${slug}-agents`} className="text-sm">
              {t("label_agents")}
            </label>
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">
              {t("label_advanced_edit")}
              <InfoChip id="plans.advanced_edit" />
            </label>
            <select
              value={local.advanced_edit}
              onChange={(e) => blurStr("advanced_edit", e.target.value)}
              onBlur={(e) => blurStr("advanced_edit", e.target.value)}
              className="w-full rounded border border-border bg-background px-2 py-1 text-sm"
            >
              <option value="false">—</option>
              <option value="partial">partial</option>
              <option value="true">full</option>
            </select>
          </div>
          {/* MT-133: editable Plus → Pro taster cap. Plus only — Free
              has no Pro tier, Pro is itself the upper tier. */}
          {slug === "plus" && (
            <NumField
              label={t("label_plus_pro_taster_quota")}
              value={local.plus_pro_taster_quota}
              min={0}
              nullable
              onBlur={(v) => blurNum("plus_pro_taster_quota", v)}
            />
          )}
        </div>

        {/* Model badge */}
        <p className="text-xs text-muted-foreground">
          Scoring model:{" "}
          <span className="font-mono">{modelId || "—"}</span>
        </p>
      </section>

      {/* Right: sticky calculator */}
      <div className="lg:sticky lg:top-6 self-start">
        <MarginCalculator
          slug={slug}
          priceCents={local.price_cents}
          monthlyCreditCents={local.monthly_credit_cents}
          modelId={modelId}
          prices={prices}
          lastFetchedAt={lastFetchedAt}
          upstreamFailed={upstreamFailed}
        />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// NumField helper
// ---------------------------------------------------------------------------

type NumFieldProps = {
  label: string;
  value: number | null;
  min?: number;
  nullable?: boolean;
  onBlur: (v: number | null) => void;
  /** Optional id from web/src/data/admin-info-chips.json — renders a
   *  trailing (i) glyph with locale-aware explainer copy. */
  infoChipId?: string;
};

function NumField({
  label,
  value,
  min = 0,
  nullable = false,
  onBlur,
  infoChipId,
}: NumFieldProps): React.ReactElement {
  const [draft, setDraft] = useState(value?.toString() ?? "");

  function handleBlur() {
    if (nullable && draft.trim() === "") {
      onBlur(null);
      return;
    }
    const n = parseInt(draft, 10);
    if (!Number.isFinite(n)) {
      setDraft(value?.toString() ?? "");
      return;
    }
    const clamped = Math.max(min, n);
    setDraft(clamped.toString());
    onBlur(clamped);
  }

  return (
    <div className="space-y-1">
      <label className="text-xs text-muted-foreground">
        {label}
        {infoChipId ? <InfoChip id={infoChipId} /> : null}
      </label>
      <input
        type="number"
        min={min}
        value={draft}
        placeholder={nullable ? "∞" : ""}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={handleBlur}
        className="w-full rounded border border-border bg-background px-2 py-1 text-sm font-mono tabular-nums"
      />
    </div>
  );
}
