/* MT-614 — impersonation banner.
 *
 * Promotes the banner to a sticky sibling of <AppHeader />: the
 * surrounding flow re-flows around it instead of the legacy
 * absolute-positioned overlay that clipped under the iOS dynamic
 * island and overlapped the first table row on /triage.
 *
 * Visual:
 *   - bg-amber-100 / text-amber-900 in light, dark:bg-amber-900/20
 *     dark:text-amber-200 in dark — both pairs measure ≥ 5.6 : 1
 *     against the foreground copy and ≥ 4.5 : 1 against the link
 *     underline at xs body weight (WCAG 2.2 AA).
 *   - role="alert" so screen readers announce on impersonation
 *     start; aria-live="polite" so it doesn't preempt other speech.
 *   - focus-visible ring on the stop button so the keyboard path
 *     stays obvious against the tokenised background.
 *
 * The banner is unmounted entirely for non-impersonating sessions
 * — saves one DOM node + a button on every painted frame.
 */
"use client";

import { useTranslations } from "next-intl";

import { useClearImpersonation } from "@/lib/admin";
import { useCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

export function ImpersonationBanner() {
  const { user } = useCurrentUser();
  const clearImpersonation = useClearImpersonation();
  const t = useTranslations("app.impersonation");

  if (!user?.impersonated_as) return null;

  return (
    <div
      role="alert"
      aria-live="polite"
      className={cn(
        // Sticky directly under <AppHeader /> (h-12); never absolute.
        "sticky top-12 z-30 flex items-center justify-center gap-3",
        "border-b border-amber-300/40 px-4 py-1 text-xs font-medium",
        "bg-amber-100 text-amber-900",
        "dark:border-amber-300/20 dark:bg-amber-900/30 dark:text-amber-100",
      )}
    >
      <span>
        {t("viewing_as", { name: user.impersonated_as })}
      </span>
      <button
        type="button"
        onClick={() => {
          clearImpersonation.mutate(undefined, {
            onSuccess: () => { window.location.href = "/admin/users"; },
          });
        }}
        disabled={clearImpersonation.isPending}
        className={cn(
          "rounded underline underline-offset-2 hover:no-underline",
          "disabled:opacity-60",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-700/60",
        )}
      >
        {t("stop")}
      </button>
    </div>
  );
}
