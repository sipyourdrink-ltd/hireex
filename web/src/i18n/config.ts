/* MT-18 — locale list + RTL classification.
 *
 * MT-237 (2026-04-27, follow-up): ES + PL fully removed. The earlier
 * feature-flag gate (``HIREEX_I18N_EXPANDED``) shipped them disabled by
 * default; with no paying users on either locale and the eleven
 * MT-164→MT-178 drift bugs all closed, the catalogs themselves are
 * deleted to drop the dead-code surface. Re-introducing a locale is a
 * fresh translation pass + the matching ``web/messages/<lang>/*.json``
 * commit (drift guard: ``tests/snapshot/test_locale_completeness.py``).
 *
 * The shipped locales are: English (master + cold-mail spillover),
 * Russian (operator native + Israeli RU-aliyah), Hebrew (Israel — RTL).
 * Default is English. Hebrew flips ``<html dir>`` to ``rtl``.
 */

export const LOCALES = ["en", "ru", "he"] as const;
export type Locale = (typeof LOCALES)[number];

export const DEFAULT_LOCALE: Locale = "en";

/** Locales whose script reads right-to-left. The root layout flips
 *  `<html dir>` based on this set. */
export const RTL_LOCALES: ReadonlySet<Locale> = new Set(["he"]);

export const LOCALE_COOKIE = "hireex-locale";

/** Type guard for runtime locale strings (middleware, cookie reads). */
export function isLocale(value: string): value is Locale {
  return (LOCALES as readonly string[]).includes(value);
}

/** Pick a locale from a raw `Accept-Language` header. Falls back to
 *  ``DEFAULT_LOCALE`` when no shipped locale matches. */
export function matchAcceptLanguage(header: string | null): Locale {
  if (!header) return DEFAULT_LOCALE;
  const candidates = header
    .split(",")
    .map((entry) => entry.split(";")[0]?.trim().toLowerCase() ?? "")
    .filter(Boolean);
  for (const cand of candidates) {
    const primary = cand.split("-")[0] ?? cand;
    if (isLocale(primary)) return primary;
  }
  return DEFAULT_LOCALE;
}
