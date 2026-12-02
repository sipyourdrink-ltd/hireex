/* MT-18 — next-intl routing definition.
 *
 * Locale prefix is `as-needed`: the default locale (`en`) renders at
 * `/login` etc. while `ru` / `he` get their explicit prefix
 * (`/ru/login`, `/he/account`). This keeps existing English bookmarks
 * working and matches the cold-mail funnel that points US/EN traffic at
 * unprefixed URLs. MT-237 follow-up: ES/PL dropped from shipped set.
 */

import { defineRouting } from "next-intl/routing";

import { DEFAULT_LOCALE, LOCALES, LOCALE_COOKIE } from "./config";

export const routing = defineRouting({
  locales: LOCALES,
  defaultLocale: DEFAULT_LOCALE,
  // `as-needed` — default locale stays prefix-free, others get a prefix.
  localePrefix: "as-needed",
  localeCookie: {
    name: LOCALE_COOKIE,
    // 365-day memory matches the operator's expectation that picking a
    // language once should stick across visits.
    maxAge: 60 * 60 * 24 * 365,
    sameSite: "lax",
  },
});

export type AppRouting = typeof routing;
