// MT-23 — RescoreButton with PLAN-NAMED tiers (no provider brands).
//
// Replaces the static "Re-score" trigger on a job row. The button
// reveals a popover of catalog options (server-resolved via
// `/wallet/models`) but the labels render plan-named tiers — Quick
// (free), Sharper (Plus), Deep (Pro) — never the upstream provider
// names. The catalog model slugs stay the wire contract; only the
// *displayed* label is rebranded. Free users see only the Quick
// option; Sharper / Deep are filtered out of their DOM entirely
// (Apple-grade — "we don't show what they can't have").
//
// The catalog itself remains in `core/billing/pricing.py`; the
// per-tier price labels stay (free / 1¢ / 2¢) so the user knows the
// cost without ever seeing the raw model name.
//
// Drift guard: `tests/snapshot/test_no_model_names_in_ui.py` greps
// the source tree for the brand tokens — this file MUST NOT
// reintroduce any of them.
//
// MT-922: a paid Re-read returning 402 (insufficient funds /
// plan-gated / Pro-taster exhausted) used to be silently swallowed
// — the popover stayed open, no toast surfaced, the user had no
// idea why nothing happened. Now `postRescoreOne` parses the typed
// 402 body and throws a `RescoreError`; the click handler maps the
// `{error}` slug onto a sonner toast with the matching CTA:
//   • insufficient_funds      → "Top up" → /pricing#topup
//   • plan_gated              → "Upgrade to Plus" → /pricing?upgrade=plus
//   • plus_pro_taster_quota   → "Upgrade to Pro" → /pricing?upgrade=pro
//   • anything else           → generic "Re-score didn't go through."

"use client";

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { useCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

type PlanTier = "free" | "plus" | "pro";

interface CatalogEntry {
  model: string;
  display: string;
  tier_min: PlanTier;
  charged_cents: number;
}

interface CatalogResponse {
  options: CatalogEntry[];
}

/**
 * Plan-named tier labels keyed by the catalog row's `tier_min`.
 * The i18n keys are added to `web/messages/<lang>/app.json` under the
 * `model_tier` namespace; the snapshot test asserts they exist in
 * every locale shipped.
 */
const TIER_LABEL_KEY: Record<PlanTier, "model_quick" | "model_sharper" | "model_deep"> = {
  free: "model_quick",
  plus: "model_sharper",
  pro: "model_deep",
};

async function fetchCatalog(): Promise<CatalogResponse | null> {
  const res = await fetch("/api/wallet/models", {
    method: "GET",
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) return null;
  return (await res.json()) as CatalogResponse;
}

/** MT-922: typed 402 / 5xx body so the click handler can resolve a
 *  user-friendly toast + matching CTA. The backend contract
 *  (`api/routes/score.py:155-174`) emits `{error: <slug>, charged_cents?}`
 *  on 402 — slugs: `insufficient_funds`, `plan_gated`, `plus_pro_taster_quota`. */
type RescoreErrorSlug =
  | "insufficient_funds"
  | "plan_gated"
  | "plus_pro_taster_quota"
  | "unknown";

class RescoreError extends Error {
  constructor(
    readonly status: number,
    readonly slug: RescoreErrorSlug,
    readonly chargedCents: number | null,
  ) {
    super(`rescore_failed_${status}_${slug}`);
    this.name = "RescoreError";
  }
}

const KNOWN_SLUGS: ReadonlySet<RescoreErrorSlug> = new Set([
  "insufficient_funds",
  "plan_gated",
  "plus_pro_taster_quota",
]);

async function postRescoreOne(jobId: number, model: string): Promise<true> {
  const res = await fetch("/api/score/rescore-one", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ job_id: jobId, model }),
  });
  if (res.ok) return true;
  let slug: RescoreErrorSlug = "unknown";
  let chargedCents: number | null = null;
  try {
    const body = (await res.json()) as {
      error?: string;
      detail?: { error?: string; charged_cents?: number } | string;
      charged_cents?: number;
    };
    // FastAPI shapes HTTPException(detail={...}) as a top-level
    // ``detail`` object; some proxies flatten it. Read both shapes.
    const inner =
      typeof body.detail === "object" && body.detail !== null
        ? body.detail
        : null;
    const rawSlug =
      inner?.error ?? body.error ?? (typeof body.detail === "string" ? body.detail : undefined);
    if (rawSlug && KNOWN_SLUGS.has(rawSlug as RescoreErrorSlug)) {
      slug = rawSlug as RescoreErrorSlug;
    }
    const cents = inner?.charged_cents ?? body.charged_cents;
    if (typeof cents === "number") chargedCents = cents;
  } catch {
    /* non-JSON body — leave slug as unknown */
  }
  throw new RescoreError(res.status, slug, chargedCents);
}

const formatPrice = (cents: number, freeLabel: string): string =>
  cents === 0 ? freeLabel : `${cents}¢`;

export interface RescoreButtonProps {
  jobId: number;
  /** Optional callback fired after a successful 202 response. */
  onAccepted?: (model: string) => void;
}

/**
 * Model picker for re-scoring a single job — labels are PLAN-named:
 * Quick (free) / Sharper (Plus) / Deep (Pro). Free users only see
 * Quick; Sharper / Deep options are filtered out of the DOM entirely.
 * Plus users see Deep with the "tasters left" footer; when exhausted
 * the option disables with the MT-08 anchor copy.
 */
export function RescoreButton({ jobId, onAccepted }: RescoreButtonProps) {
  const t = useTranslations("model_tier");
  const router = useRouter();
  const { user } = useCurrentUser();
  const { data } = useQuery<CatalogResponse | null>({
    queryKey: ["wallet", "models", "v2"],
    queryFn: fetchCatalog,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });
  const [pending, setPending] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState(false);

  const proRemaining = user?.pro_taster_remaining ?? null;
  const plan: PlanTier = (user?.plan_tier ?? "free") as PlanTier;

  const onPick = React.useCallback(
    async (model: string) => {
      setPending(model);
      try {
        await postRescoreOne(jobId, model);
        setPending(null);
        setOpen(false);
        if (onAccepted) onAccepted(model);
      } catch (err) {
        setPending(null);
        // MT-922: keep the popover OPEN on failure so the user can
        // retry / pick a cheaper tier without re-clicking the trigger.
        if (!(err instanceof RescoreError)) {
          // Network / transport — generic toast, no CTA.
          // eslint-disable-next-line no-console -- ops-only signal
          console.warn("[rescore] transport error", err);
          toast.error(t("error_generic"));
          return;
        }
        // eslint-disable-next-line no-console -- ops-only signal
        console.warn(
          `[rescore] ${err.status} slug=${err.slug} model=${model}`,
        );
        if (err.slug === "insufficient_funds") {
          toast.error(t("error_insufficient_funds"), {
            action: {
              label: t("action_top_up"),
              // ``/pricing#topup`` is the canonical top-up surface; the
              // hash anchors the wallet-style preset row in the pricing
              // page once the topup affordance lands there.
              onClick: () => router.push("/pricing#topup"),
            },
          });
        } else if (err.slug === "plan_gated") {
          toast.error(t("error_plan_gated"), {
            action: {
              label: t("action_upgrade_plus"),
              onClick: () =>
                router.push("/pricing?upgrade=plus&from=rescore_402"),
            },
          });
        } else if (err.slug === "plus_pro_taster_quota") {
          toast.error(t("error_pro_taster_exhausted"), {
            action: {
              label: t("action_upgrade_pro"),
              onClick: () =>
                router.push("/pricing?upgrade=pro&from=rescore_402"),
            },
          });
        } else {
          toast.error(t("error_generic"));
        }
      }
    },
    [jobId, onAccepted, router, t],
  );

  const disabledReason = (entry: CatalogEntry): string | null => {
    if (plan === "free" && entry.tier_min !== "free") {
      // Free users never see paid options — they're filtered below.
      // This branch is a defence-in-depth guard for pre-MT-23
      // catalog rows that might leak in.
      return t("locked_free_to_plus");
    }
    if (
      plan === "plus" &&
      entry.tier_min === "pro" &&
      proRemaining !== null &&
      proRemaining <= 0
    ) {
      return t("locked_plus_to_pro_taster");
    }
    return null;
  };

  // L1 enforcement: Free users see only Quick — Sharper and Deep are
  // dropped from the DOM, not just visually disabled. The server-side
  // L2 plan gate is the real fence; this is the UX-side mirror.
  const visibleOptions = (data?.options ?? []).filter((entry) =>
    plan === "free" ? entry.tier_min === "free" : true,
  );

  // Group catalog rows by tier so each plan-named bucket renders once,
  // collapsing multiple OR slugs (e.g. several Plus models) under the
  // single user-facing label. The first entry per tier wins on price.
  const grouped = new Map<PlanTier, CatalogEntry>();
  for (const entry of visibleOptions) {
    if (!grouped.has(entry.tier_min)) {
      grouped.set(entry.tier_min, entry);
    }
  }
  const orderedTiers: PlanTier[] = ["free", "plus", "pro"];
  const renderRows = orderedTiers
    .map((tier) => grouped.get(tier))
    .filter((entry): entry is CatalogEntry => entry !== undefined);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button size="sm" variant="outline">
          {t("trigger")}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 p-1">
        {renderRows.map((entry) => {
          const disabled = disabledReason(entry);
          const showProTasters =
            plan === "plus" &&
            entry.tier_min === "pro" &&
            proRemaining !== null;
          const tierLabelKey = TIER_LABEL_KEY[entry.tier_min];
          return (
            <button
              key={entry.tier_min}
              type="button"
              disabled={!!disabled || pending !== null}
              onClick={() => {
                if (disabled) return;
                void onPick(entry.model);
              }}
              className={cn(
                "flex w-full flex-col items-start gap-0.5 rounded px-3 py-2 text-left",
                "hover:bg-accent disabled:cursor-not-allowed disabled:opacity-60",
              )}
              data-pending={pending === entry.model || undefined}
              data-tier={entry.tier_min}
            >
              <div className="flex w-full items-center justify-between text-sm">
                <span>{t(tierLabelKey)}</span>
                <span className="text-muted-foreground">
                  {formatPrice(entry.charged_cents, t("free_label"))}
                </span>
              </div>
              {showProTasters ? (
                <span className="text-xs text-muted-foreground">
                  {t("tasters_left", { remaining: proRemaining ?? 0 })}
                </span>
              ) : null}
              {disabled ? (
                <span className="text-xs text-muted-foreground">
                  {disabled}
                </span>
              ) : null}
            </button>
          );
        })}
      </PopoverContent>
    </Popover>
  );
}
