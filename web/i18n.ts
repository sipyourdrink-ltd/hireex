import enCatalog from "./messages/en.json";
import heCatalog from "./messages/he.json";
import ruCatalog from "./messages/ru.json";
import wave2Catalogs from "./messages/lanes/wave2.json";
import {
  LOCALE_RUNTIME_SOURCE,
  localeCore,
  type Direction,
  type Locale,
  type LocaleResolutionInput,
} from "./lib/locale-core";

export type { Direction, Locale, LocaleResolutionInput };

export { LOCALE_RUNTIME_SOURCE };
export const LOCALES = localeCore.LOCALES;
export const isLocale = localeCore.isLocale;
export const isEditionReadyPath = localeCore.isEditionReadyPath;
export const stripLocalePrefix = localeCore.stripLocalePrefix;
export const localeFromPath = localeCore.localeFromPath;
export const negotiateLocale = localeCore.negotiateLocale;
export const readLocaleCookie = localeCore.readLocaleCookie;
export const localePath = localeCore.localePath;
export const resolveLocale = localeCore.resolveLocale;

export type MessageKey = keyof typeof enCatalog | keyof typeof wave2Catalogs.en;
type PluralForms = Partial<Record<Intl.LDMLPluralRule, string>>;
export type MessageValue = string | PluralForms;
export type Catalog = Record<string, MessageValue>;
export type MessageValues = Record<string, string | number>;

type CatalogEntries = { [K in MessageKey]: MessageValue };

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
  "onboarding.source.greenhouse",
  "onboarding.source.lever",
  "onboarding.source.ashby",
  "onboarding.source.remoteok",
  "onboarding.provider.openai",
  "onboarding.provider.anthropic",
  "onboarding.provider.google",
  "onboarding.storedModel.provider.huggingface",
  "onboarding.storedModel.provider.cloudflare_workers_ai",
  "onboarding.fileSize",
];

export const LOCALE_COOKIE = localeCore.LOCALE_COOKIE;
const LOCALE_COOKIE_MAX_AGE_SECONDS = 31_536_000;

const catalogs = {
  en: { ...enCatalog, ...wave2Catalogs.en },
  ru: { ...ruCatalog, ...wave2Catalogs.ru },
  he: { ...heCatalog, ...wave2Catalogs.he },
} satisfies Record<Locale, CatalogEntries>;

export { catalogs };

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
  const value: MessageValue | undefined = catalogs[locale][key];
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
  return interpolate(template, key, locale, {
    ...values,
    count: formatNumber(locale, count),
  });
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

export function localeCookie(locale: Locale): string {
  assertLocale(locale);
  return `${LOCALE_COOKIE}=${locale}; Path=/; Max-Age=${LOCALE_COOKIE_MAX_AGE_SECONDS}; SameSite=Lax`;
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
