/* Account card — four rows (email, plan, billing, sign-out) plus a
 * support line. \`PlanTier\` lives in \`web/src/lib/auth.ts\`; the
 * badge defaults to "free" so the page renders meaningfully even when
 * \`/api/auth/me\` is still loading. MT-09 added the Billing row —
 * "Upgrade to Plus / Pro" + "Manage billing" buttons. */
"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { getPersonalization } from "@/lib/api";
import { useCurrentUser } from "@/lib/auth";

import { BillingActions } from "./billing-actions";
import { SignOutButton } from "./sign-out-button";

const PLAN_LABELS: Record<string, string> = {
  free: "Free",
  plus: "Plus",
  pro: "Pro",
};

// Optional operator support address; the footer line is hidden when unset.
const SUPPORT_EMAIL = process.env.NEXT_PUBLIC_SUPPORT_EMAIL?.trim() ?? "";

export function AccountCard() {
  const t = useTranslations("app.account");
  const { user, isLoading } = useCurrentUser();
  const email = user?.email ?? (isLoading ? "…" : "—");
  const plan = user?.plan_tier ?? "free";
  const planLabel = PLAN_LABELS[plan] ?? "Free";
  const hasBillingCustomer = user?.has_billing_customer ?? false;
  const hasNerdPack = Boolean(user?.entitlements?.nerd_pack);

  return (
    <Card className="gap-0 p-0">
      <CardHeader className="pt-6">
        <CardTitle>{t("title")}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col divide-y divide-border">
        <Row label={t("email_label")}>
          <span className="font-mono text-sm text-foreground">{email}</span>
        </Row>
        <Row label={t("plan_label")}>
          <span className="inline-flex items-center rounded-full border border-border bg-muted px-2.5 py-0.5 text-xs font-medium text-foreground">
            {planLabel}
          </span>
        </Row>
        {/* MT-320 + MT-290: discoverable "Update résumé" affordance. The
            actual re-upload flow lives at /onboarding (the single-page
            surface that replaced the wizard); T-508 detects file state
            and resets cleanly when re-entered. The row sits above
            Billing because résumé swap is the second-most-frequent
            action after Apply / Skip and was previously unreachable
            from the consumer surface. */}
        <ResumeRow />
        <div className="flex flex-col gap-2 py-3">
          <span className="text-sm text-muted-foreground">Billing</span>
          <BillingActions
            plan={plan}
            hasBillingCustomer={hasBillingCustomer}
            hasNerdPack={hasNerdPack}
          />
          {/* MT-329: one-tap path to the public /pricing comparison page.
              Lives below the upgrade buttons so users who want the full
              feature matrix can reach it without committing to a plan. */}
          <a
            href="/pricing"
            className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground hover:no-underline"
            aria-label="Compare all plans"
          >
            Compare all plans &rarr;
          </a>
        </div>
        <Row label={t("sign_out")}>

          <SignOutButton />
        </Row>
      </CardContent>
      {SUPPORT_EMAIL ? (
        <div className="border-t border-border px-6 py-3 text-xs text-muted-foreground">
          {t("support_footer", { email: SUPPORT_EMAIL })}
        </div>
      ) : null}
    </Card>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 py-3 first:pt-0 last:pb-0">
      <span className="text-sm text-muted-foreground">{label}</span>
      <div className="flex items-center">{children}</div>
    </div>
  );
}

/** MT-320 — Résumé row.
 *
 * Reads the same `/settings/personalization` payload the header pill
 * polls so we share the cache (no extra network hit on most navs).
 * The CTA's variant flips per ticket spec:
 *   • `summary.status === "default"` → primary "Upload résumé".
 *   • otherwise                      → outline "Update résumé".
 *
 * The "Last updated" sub-line uses the candidate-profile file's
 * `last_modified` if present; falls back to a generic state hint.
 */
function ResumeRow() {
  const { data, isLoading } = useQuery({
    queryKey: ["settings", "personalization"],
    queryFn: getPersonalization,
    // Mirror profile-status-pill cadence so the two surfaces stay in sync.
    staleTime: 15_000,
    refetchInterval: 30_000,
  });

  const status = data?.summary.status;
  const isDefault = !isLoading && status === "default";
  const profileFile = data?.files.find((f) => f.key === "candidate_profile");
  const lastModified = profileFile?.last_modified ?? null;

  const subline = isLoading
    ? "Loading…"
    : isDefault
      ? "Not yet uploaded"
      : status === "partial"
        ? "Set up partly — finish?"
        : lastModified
          ? `Last updated ${formatRelative(lastModified)}`
          : "Already uploaded";

  const ctaLabel = isDefault ? "Upload résumé" : "Update résumé";
  const ctaClassName = isDefault
    ? "inline-flex h-8 items-center justify-center rounded-md bg-primary px-2.5 text-xs font-medium text-primary-foreground hover:bg-primary/80"
    : "inline-flex h-8 items-center justify-center rounded-md border border-border bg-background px-2.5 text-xs font-medium hover:bg-muted hover:text-foreground";

  return (
    <div className="flex items-start justify-between gap-4 py-3">
      <div className="flex flex-col gap-0.5">
        <span className="text-sm text-muted-foreground">Résumé</span>
        <span className="text-xs text-foreground/70">{subline}</span>
      </div>
      <Link
        href="/onboarding"
        className={ctaClassName}
        aria-label={`${ctaLabel} — opens onboarding`}
      >
        {ctaLabel}
      </Link>
    </div>
  );
}

/** Format an ISO8601 timestamp as "X days ago" / "X hours ago" etc. */
function formatRelative(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "recently";
  const diffMs = Date.now() - then;
  const days = Math.floor(diffMs / 86_400_000);
  if (days >= 1) return `${days} day${days === 1 ? "" : "s"} ago`;
  const hours = Math.floor(diffMs / 3_600_000);
  if (hours >= 1) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  return "just now";
}
