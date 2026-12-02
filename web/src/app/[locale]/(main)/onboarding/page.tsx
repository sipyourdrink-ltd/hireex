/* Single-page onboarding entry (MT-290).
 *
 * Replaces the deleted `/onboarding/wizard` route and its 909-line
 * client. The Suspense boundary mirrors the wizard pattern so client
 * hooks (useSearchParams, useRouter) don't trip the Next 16 static
 * export bailout.
 */
import { Suspense } from "react";

import { OnboardingClient } from "./_components/onboarding-client";

export const metadata = {
  title: "Onboarding — HireEx",
  description: "Drop a résumé, tweak two filters, start the first hunt.",
};

export default function OnboardingPage() {
  return (
    <Suspense fallback={null}>
      <OnboardingClient />
    </Suspense>
  );
}
