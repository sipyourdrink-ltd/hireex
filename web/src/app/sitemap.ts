/* MT-18 — per-locale sitemap.
 *
 * Crawler-facing surface for the public marketing pages. Every shipped
 * locale gets its own URL with `alternates.languages` listing every
 * sibling so Google indexes the right variant for each market:
 *
 *   en → cold-mail spillover + HN traffic   (default, prefix-free)
 *   ru → Telegram routing + RU-aliyah       (`/ru/...`)
 *   es → r/devsarg + Cyprus Spanish        (`/es/...`)
 *   pl → Polish dev forums                  (`/pl/...`)
 *   he → Israeli Hebrew SEO                 (`/he/...`)
 *
 * Authenticated routes (`/account`, `/onboarding`, `/login`) are
 * excluded — they are private surfaces gated by the middleware. The
 * marketing list stays small until the Phase-1 landing page lands.
 */

import type { MetadataRoute } from "next";

import { DEFAULT_LOCALE, LOCALES } from "@/i18n/config";

const PUBLIC_PATHS: readonly string[] = [
  "/", // landing / hero
  "/pricing", // MT-344: public Free/Plus/Pro comparison page
];

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL ?? "https://hireex.ai";

function localizedHref(locale: string, path: string): string {
  if (locale === DEFAULT_LOCALE) return `${SITE_URL}${path}`;
  // For non-default locales, prefix the path. Avoid the trailing slash
  // double-up on the bare landing.
  const tail = path === "/" ? "" : path;
  return `${SITE_URL}/${locale}${tail}`;
}

export default function sitemap(): MetadataRoute.Sitemap {
  const now = new Date();
  const entries: MetadataRoute.Sitemap = [];
  // MT-613: emit ONE entry per path (the EN canonical) with
  // ``alternates.languages`` covering every locale + ``x-default``.
  // Crawlers resolve siblings off the canonical entry; emitting one
  // row per (locale × path) was a duplicate-content signal AND a
  // 5× larger sitemap that bingbot was choking on.
  for (const path of PUBLIC_PATHS) {
    const languages = Object.fromEntries(
      LOCALES.map((l) => [l, localizedHref(l, path)]),
    );
    languages["x-default"] = localizedHref(DEFAULT_LOCALE, path);
    entries.push({
      url: localizedHref(DEFAULT_LOCALE, path),
      lastModified: now,
      alternates: { languages },
    });
  }
  return entries;
}
