/* MT-19 / MT-336 — admin shell.
 *
 * Locale-aware tab nav + a sticky page header. The API's `require_admin`
 * returns 403 for non-admins server-side, but pre-MT-336 the shell
 * still rendered for everyone — leaking the existence of the admin
 * surface (nine-tab list) to any curious user. The layout now checks
 * `useEntitlement("admin")` and triggers `notFound()` so a non-admin
 * URL-bar to `/admin/*` lands on the standard Next.js 404 page,
 * matching what the path "really" looks like to a non-admin.
 *
 * The middleware (web/middleware.ts) carries a defence-in-depth
 * redirect for the same path so the shell never paints even on a
 * race with `useCurrentUser` resolving.
 */
"use client";

import { useTranslations } from "next-intl";
import { notFound } from "next/navigation";
import type { ReactNode } from "react";

import { AdminLocaleSwitcher } from "./_components/admin-locale-switcher";
import { AdminTabs } from "./_components/admin-tabs";
import { useCurrentUser } from "@/lib/auth";
import { useEntitlement } from "@/lib/entitlements";

export default function AdminLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  const { isLoading } = useCurrentUser();
  const isAdmin = useEntitlement("admin");
  const t = useTranslations("admin.shell");
  // Wait for /api/auth/me to resolve before deciding — otherwise a
  // first-paint flash of the admin shell would leak the surface to a
  // non-admin user. ``isLoading=false && !isAdmin`` is the only state
  // that triggers the 404; the loading state renders a tiny placeholder
  // matching the future shell width so the page does not jump.
  if (isLoading) {
    return <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-6" />;
  }
  if (!isAdmin) notFound();
  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-6">
      <header className="mb-6 flex items-baseline justify-between gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
        <div className="flex items-center gap-3">
          <AdminLocaleSwitcher />
          <a
            href="/"
            className="text-sm text-muted-foreground hover:text-foreground"
          >
            {t("back_link")}
          </a>
        </div>
      </header>
      <AdminTabs />
      <main className="mt-6">{children}</main>
    </div>
  );
}
