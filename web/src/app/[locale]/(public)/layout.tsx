/* MT-344 — bare shell for the (public) marketing route group.
 *
 * Pages under this group (e.g. /pricing) are reachable without auth.
 * The middleware ALLOW list whitelists the matching paths so the
 * session cookie probe is skipped. We render no app sidebar / header
 * here so the surface stays marketing-grade for cold visitors and is
 * still readable when an authenticated user follows a link from
 * /account.
 */
import type { ReactNode } from "react";

export default function PublicLayout({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-screen bg-background pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)]">
      {children}
    </div>
  );
}
