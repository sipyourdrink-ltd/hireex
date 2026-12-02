/* Pricing client shell — fetches plan config, renders one collapsible
 * section per plan (Free / Plus / Pro) each with inline edit. */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import { PlanEditForm } from "./plan-edit-form";
import { useAdminPricing } from "@/lib/admin";

const PLAN_ORDER = ["free", "plus", "pro"] as const;

export function PricingClient(): React.ReactElement {
  const t = useTranslations("admin.pricing");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError } = useAdminPricing();

  if (isLoading) return <p className="text-sm text-muted-foreground">…</p>;
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }

  const slugs = PLAN_ORDER.filter((s) => s in data.plans);

  return (
    <div className="space-y-4">
      {slugs.map((slug) => (
        <PlanSection
          key={slug}
          slug={slug}
          plan={data.plans[slug]}
          sectionLabel={t("section_plan")}
        />
      ))}
    </div>
  );
}

type PlanRow = {
  price_cents: number;
  queries_max: number | null;
  runs_per_day: number;
  ranked_jobs_per_day: number | null;
  agents: boolean;
  advanced_edit: boolean | string;
  retention_days: number;
  updated_at: string | null;
};

function PlanSection({
  slug,
  plan,
  sectionLabel,
}: {
  slug: string;
  plan: PlanRow;
  sectionLabel: string;
}): React.ReactElement {
  const [open, setOpen] = useState(slug !== "free"); // Plus + Pro open by default

  const displayName = slug.charAt(0).toUpperCase() + slug.slice(1);
  const priceDisplay =
    plan.price_cents === 0
      ? "Free"
      : `$${(plan.price_cents / 100).toFixed(2)}/mo`;

  return (
    <details
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      className="group rounded-lg border border-border"
    >
      <summary className="flex cursor-pointer items-center justify-between px-5 py-3 select-none hover:bg-muted/30">
        <span className="flex items-center gap-3">
          <span className="font-semibold">{displayName}</span>
          <span className="rounded-full bg-muted px-2 py-0.5 text-xs font-mono text-muted-foreground">
            {priceDisplay}
          </span>
          {plan.updated_at && (
            <span className="text-xs text-muted-foreground">
              last saved {new Date(plan.updated_at).toLocaleDateString()}
            </span>
          )}
        </span>
        <span
          className="text-muted-foreground transition-transform group-open:rotate-180"
          aria-hidden
        >
          ▾
        </span>
      </summary>
      <div className="border-t border-border px-5 py-5">
        <p className="mb-4 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
          {sectionLabel}
        </p>
        <PlanEditForm slug={slug} initial={plan} />
      </div>
    </details>
  );
}
