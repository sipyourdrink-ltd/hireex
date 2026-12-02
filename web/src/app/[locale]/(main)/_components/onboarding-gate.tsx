/* First-run redirect gate (T-508 rewrite, MT-93 hardened, MT-290 single-page,
 * MT-367 DB-state parallel bypass).
 *
 * Redirects to /onboarding (single-page surface) only when ALL of the
 * following hold:
 *  1. summary.status === "default" (all five per-user files are unmodified)
 *  2. skipped_onboarding is falsy (user hasn't clicked "Skip")
 *  3. has_user_data is falsy (user has zero ``job_scores`` rows AND a
 *     NULL ``profile_embedding`` — i.e. the DB confirms the brand-new
 *     state). This bypass catches SQL-imported / admin-hydrated /
 *     partner-merged accounts where the user owns rows but never ran
 *     the upload UI that materializes the per-user files (MT-367).
 *  4. the current user is not an ultra-admin (seeded by the operator;
 *     never needs the wizard)
 *  5. the URL does not carry a fresh ``?skipped=1`` one-shot bypass —
 *     wizard's onSkip stamps it during the navigation race window so
 *     this gate stops sending the user back into the wizard while the
 *     server-side flag is still being persisted (MT-93).
 *
 * Fail-open: a 5xx from the backend renders the dashboard rather than
 * locking the user out. The React Query ``retry: false`` plus the falsy
 * default in the effect guard handles this.
 *
 * Render gating: we render null while the probes are in flight so
 * first-run users on /triage don't see a flash of empty-state copy
 * before the gate redirects them. Once both queries resolve we either
 * redirect or render children — no flash either way.
 *
 * T-506's ``hireex_onboarded`` cookie + ``user_settings.json.onboarded``
 * flag are no longer consulted — on-disk files + skipped_onboarding +
 * has_user_data are the truth. */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { type ReactNode, useEffect } from "react";

import { getPersonalization } from "@/lib/api";
import { useCurrentUser } from "@/lib/auth";

export function OnboardingGate({ children }: { children: ReactNode }) {
  const router = useRouter();
  const params = useSearchParams();
  const { user, isLoading: authLoading } = useCurrentUser();

  const { data, isPending, isError } = useQuery({
    queryKey: ["settings", "personalization"],
    queryFn: getPersonalization,
    retry: false,
    staleTime: 60_000,
  });

  // Ultra-admins are seeded by the operator and never need the wizard.
  const isUltraAdmin = user?.is_ultra_admin === true;

  // MT-93: legacy ``?skipped=1`` bypass kept for backwards-compat with
  // any deep-link still carrying the param. The MT-290 single-page
  // surface has no Skip button, so new flows never set this — but a
  // stale browser tab hitting the gate after a Settings-side skip
  // still benefits from the bypass.
  const skipBypass = params?.get("skipped") === "1";

  const shouldRedirect =
    !authLoading &&
    !isPending &&
    !isError &&
    !isUltraAdmin &&
    !skipBypass &&
    !data?.skipped_onboarding &&
    !data?.has_user_data &&
    data?.summary.status === "default";

  useEffect(() => {
    if (shouldRedirect) router.replace("/onboarding");
  }, [shouldRedirect, router]);

  // Hold the surface while the auth or personalization probe is in flight
  // or while the redirect is queued. ``isError`` flips us to fail-open —
  // a backend 5xx shouldn't lock the user out of the dashboard.
  if (shouldRedirect) return null;
  if ((isPending || authLoading) && !isError) return null;
  return <>{children}</>;
}
