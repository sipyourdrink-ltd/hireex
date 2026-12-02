/* MT-19 — six-tab nav for the admin console.
 *
 * Active-tab styling is keyed off the bare pathname stripped of any
 * locale prefix; next-intl rewrites `/ru/admin/users` to `/admin/users`
 * server-side, but the client `usePathname()` returns the original. */
"use client";

import { useTranslations } from "next-intl";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

const TABS = [
  { slug: "dashboard", path: "/admin/dashboard" },
  // MT-872: growth/drain KPI tab — MAU, paid users, MRR, OR daily
  // spend, drain rate, free→paid conversion + 30-day line charts.
  { slug: "kpis", path: "/admin/kpis" },
  { slug: "users", path: "/admin/users" },
  // MT-806: full ``job_listings`` table for the control-persona admin —
  // the operator's "what's actually in the corpus + who got it scored".
  { slug: "jobs_browser", path: "/admin/jobs-browser" },
  { slug: "invitations", path: "/admin/invitations" },
  { slug: "plans", path: "/admin/plans" },
  { slug: "pricing", path: "/admin/pricing" },
  { slug: "webhooks", path: "/admin/webhooks" },
  { slug: "settings", path: "/admin/settings" },
  { slug: "docs", path: "/admin/docs" },
  { slug: "monitoring", path: "/admin/monitoring" },
  // MT-871: Ops tab — maintenance-job catalogue + manual trigger.
  { slug: "ops", path: "/admin/ops" },
] as const;

function stripLocale(pathname: string): string {
  // Strip a leading `/<locale>` (e.g. `/ru/admin/users` → `/admin/users`).
  // The earlier `pathname.slice(m[1].length + 1)` dropped the leading
  // slash too, so `/ru/admin/users` became `admin/users` and the
  // ``startsWith("/admin/...")`` check below never matched — every
  // non-default locale lost active-tab styling. Replacing the matched
  // `/<locale>` prefix in-place keeps the rest of the path intact.
  const m = pathname.match(/^\/(?:ru|es|pl|he)(?=\/|$)/);
  if (!m) return pathname;
  return pathname.slice(m[0].length) || "/";
}

export function AdminTabs(): React.ReactElement {
  const pathname = stripLocale(usePathname() ?? "/");
  const t = useTranslations("admin.tabs");
  return (
    <nav
      aria-label="Admin sections"
      className="flex flex-wrap gap-1 border-b border-border"
    >
      {TABS.map((tab) => {
        const active = pathname.startsWith(tab.path);
        return (
          <Link
            key={tab.slug}
            href={tab.path}
            className={cn(
              "px-3 py-2 text-sm border-b-2 transition-colors",
              active
                ? "border-foreground text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t(tab.slug)}
          </Link>
        );
      })}
    </nav>
  );
}
