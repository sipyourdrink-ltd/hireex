import enCatalog from "./messages/en.json";
import heCatalog from "./messages/he.json";
import ruCatalog from "./messages/ru.json";

export const LOCALES = ["en", "ru", "he"] as const;
export type Locale = (typeof LOCALES)[number];
export type Direction = "ltr" | "rtl";

export type MessageKey = keyof typeof enCatalog;
type PluralForms = Partial<Record<Intl.LDMLPluralRule, string>>;
export type MessageValue = string | PluralForms;
export type Catalog = Record<string, MessageValue>;
export type MessageValues = Record<string, string | number>;

/**
 * Native endonyms and the brand name are deliberately identical in every
 * catalog: they are proper nouns, not untranslated copy. Keep this list short
 * and explicit so the catalog completeness test can tell them apart.
 */
export const PROPER_NOUN_KEYS: readonly MessageKey[] = [
  "app.name",
  "locale.en",
  "locale.ru",
  "locale.he",
];

export const LOCALE_COOKIE = "hireex.locale";
const LOCALE_COOKIE_MAX_AGE_SECONDS = 31_536_000;

const catalogs: Record<Locale, Catalog> = {
  en: enCatalog as Catalog,
  ru: ruCatalog as Catalog,
  he: heCatalog as Catalog,
};

export { catalogs };

export function isLocale(value: unknown): value is Locale {
  return typeof value === "string" && (LOCALES as readonly string[]).includes(value);
}

function assertLocale(locale: string): asserts locale is Locale {
  if (!isLocale(locale)) {
    throw new Error(`Unknown locale "${locale}"`);
  }
}

export function direction(locale: Locale): Direction {
  assertLocale(locale);
  return locale === "he" ? "rtl" : "ltr";
}

export function t(locale: Locale, key: MessageKey, values: MessageValues = {}): string {
  if (!isLocale(locale)) {
    throw new Error(`Unknown locale "${locale}" for translation "${key}"`);
  }
  const value = catalogs[locale][key];
  if (value === undefined) {
    throw new Error(`Missing translation "${key}" for locale "${locale}"`);
  }
  if (typeof value === "string") {
    return interpolate(value, key, locale, values);
  }
  const count = values.count;
  if (typeof count !== "number" || !Number.isFinite(count)) {
    throw new Error(
      `Missing "count" value for translation "${key}" in locale "${locale}"`,
    );
  }
  const category = new Intl.PluralRules(locale).select(count);
  const template = value[category] ?? value.other;
  if (template === undefined) {
    throw new Error(
      `Missing "${category}" plural form for translation "${key}" in locale "${locale}"`,
    );
  }
  return interpolate(template, key, locale, values);
}

function interpolate(
  template: string,
  key: string,
  locale: Locale,
  values: MessageValues,
): string {
  return template.replace(/\{(\w+)\}/g, (_match, name: string) => {
    const value = values[name];
    if (value === undefined || value === null) {
      throw new Error(
        `Missing value "${name}" for translation "${key}" in locale "${locale}"`,
      );
    }
    return String(value);
  });
}

const LOCALE_PREFIX = /^\/(ru|he)(?=\/|$)/;

/** Remove a `/ru` or `/he` edition prefix; English is prefix-free. */
export function stripLocalePrefix(pathname: string): string {
  const clean = (pathname.split(/[?#]/)[0] || "/");
  if (!clean.startsWith("/")) {
    return clean;
  }
  if (LOCALE_PREFIX.test(clean)) {
    const rest = clean.slice(3);
    return rest === "" ? "/" : rest;
  }
  return clean;
}

export function localeFromPath(pathname: string): Locale {
  const clean = (pathname.split(/[?#]/)[0] || "/");
  if (/^\/ru(?=\/|$)/.test(clean)) {
    return "ru";
  }
  if (/^\/he(?=\/|$)/.test(clean)) {
    return "he";
  }
  return "en";
}

/**
 * Build the edition path for a locale. The input must be an internal absolute
 * path; query strings and hashes are preserved. External URLs are rejected so a
 * negotiated path can never send someone off-site.
 */
export function localePath(locale: Locale, path: string): string {
  assertLocale(locale);
  if (typeof path !== "string" || path.length === 0) {
    throw new Error("localePath requires a non-empty internal path");
  }
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(path) || path.startsWith("//")) {
    throw new Error(`localePath rejects external URL "${path}"`);
  }
  if (!path.startsWith("/")) {
    throw new Error(`localePath requires an internal absolute path, received "${path}"`);
  }
  const hashIndex = path.indexOf("#");
  const hash = hashIndex >= 0 ? path.slice(hashIndex) : "";
  const withoutHash = hashIndex >= 0 ? path.slice(0, hashIndex) : path;
  const queryIndex = withoutHash.indexOf("?");
  const query = queryIndex >= 0 ? withoutHash.slice(queryIndex) : "";
  const pathname = queryIndex >= 0 ? withoutHash.slice(0, queryIndex) : withoutHash;
  const stripped = stripLocalePrefix(pathname) || "/";
  if (locale === "en") {
    return `${stripped}${query}${hash}`;
  }
  return `${stripped === "/" ? `/${locale}` : `/${locale}${stripped}`}${query}${hash}`;
}

/**
 * Accept-Language negotiation. Entries are ranked by q-value, unknown languages
 * are ignored, and q=0 excludes a language. Ties keep header order.
 */
export function negotiateLocale(
  header: string | null | undefined,
  fallback: Locale = "en",
): Locale {
  assertLocale(fallback);
  if (!header) {
    return fallback;
  }
  const ranked: { locale: Locale | "*"; quality: number; index: number }[] = [];
  header.split(",").forEach((part, index) => {
    const [rawTag, ...params] = part.trim().split(";");
    const tag = rawTag?.trim().toLowerCase();
    if (!tag) {
      return;
    }
    let quality = 1;
    for (const param of params) {
      const [name, rawValue] = param.trim().split("=");
      if (name?.trim().toLowerCase() === "q") {
        const parsed = Number.parseFloat(rawValue ?? "");
        quality = Number.isFinite(parsed) ? Math.min(Math.max(parsed, 0), 1) : 0;
      }
    }
    if (quality <= 0) {
      return;
    }
    const primary = tag.split("-")[0];
    const locale = primary === "*" ? "*" : isLocale(primary) ? primary : null;
    if (locale !== null) {
      ranked.push({ locale, quality, index });
    }
  });
  ranked.sort((a, b) => b.quality - a.quality || a.index - b.index);
  for (const entry of ranked) {
    if (entry.locale !== "*") {
      return entry.locale;
    }
  }
  return fallback;
}

export function readLocaleCookie(header: string | null | undefined): Locale | null {
  if (!header) {
    return null;
  }
  for (const part of header.split(";")) {
    const separator = part.indexOf("=");
    if (separator < 0) {
      continue;
    }
    if (part.slice(0, separator).trim() !== LOCALE_COOKIE) {
      continue;
    }
    const value = part.slice(separator + 1).trim();
    return isLocale(value) ? value : null;
  }
  return null;
}

export function localeCookie(locale: Locale): string {
  assertLocale(locale);
  return `${LOCALE_COOKIE}=${locale}; Path=/; Max-Age=${LOCALE_COOKIE_MAX_AGE_SECONDS}; SameSite=Lax`;
}

export type LocaleResolutionInput = {
  pathname?: string | null;
  stored?: string | null;
  cookie?: string | null;
  acceptLanguage?: string | null;
  fallback?: Locale;
};

/**
 * Resolve the active edition. A direct `/ru` or `/he` path always wins; the
 * prefix-free English path falls back to the stored preference, then a cookie,
 * then Accept-Language.
 */
export function resolveLocale({
  pathname,
  stored,
  cookie,
  acceptLanguage,
  fallback = "en",
}: LocaleResolutionInput): Locale {
  assertLocale(fallback);
  const path = pathname ?? "/";
  const pathLocale = localeFromPath(path);
  if (pathLocale !== "en") {
    return pathLocale;
  }
  if (isLocale(stored)) {
    return stored;
  }
  if (isLocale(cookie)) {
    return cookie;
  }
  return negotiateLocale(acceptLanguage, fallback);
}

export function formatNumber(
  locale: Locale,
  value: number,
  options?: Intl.NumberFormatOptions,
): string {
  assertLocale(locale);
  return new Intl.NumberFormat(locale, options).format(value);
}

export function formatDate(
  locale: Locale,
  date: Date | number,
  options: Intl.DateTimeFormatOptions = {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  },
): string {
  assertLocale(locale);
  return new Intl.DateTimeFormat(locale, options).format(date);
}

export function formatRelativeTime(
  locale: Locale,
  value: number,
  unit: Intl.RelativeTimeFormatUnit,
  options: Intl.RelativeTimeFormatOptions = { numeric: "auto" },
): string {
  assertLocale(locale);
  return new Intl.RelativeTimeFormat(locale, options).format(value, unit);
}
