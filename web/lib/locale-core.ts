export type Locale = "en" | "ru" | "he";
export type Direction = "ltr" | "rtl";

export type LocaleResolutionInput = {
  pathname?: string | null;
  stored?: string | null;
  cookie?: string | null;
  acceptLanguage?: string | null;
  fallback?: Locale;
};

export type LocaleCore = {
  LOCALES: readonly Locale[];
  LOCALE_COOKIE: string;
  EDITION_READY_PATHS: readonly string[];
  isLocale(value: unknown): value is Locale;
  isEditionReadyPath(pathname: string): boolean;
  stripLocalePrefix(pathname: string): string;
  localeFromPath(pathname: string): Locale;
  negotiateLocale(header: string | null | undefined, fallback?: Locale): Locale;
  readLocaleCookie(header: string | null | undefined): Locale | null;
  localePath(locale: Locale, path: string): string;
  resolveLocale(input?: LocaleResolutionInput): Locale;
};

/**
 * The typed locale runtime. The returned functions power the app directly;
 * their source is also serialized once into LOCALE_RUNTIME_SOURCE for the
 * pre-paint bootstrap, so the q-value parser exists in exactly one place.
 */
function createLocaleRuntime(): LocaleCore {
  const LOCALES: readonly Locale[] = ["en", "ru", "he"];
  const LOCALE_COOKIE = "hireex.locale";
  /**
   * Route registration point: a path belongs here only after its localized
   * `/ru` and `/he` pages exist. Until then a stored or negotiated edition must
   * not redirect an unimplemented path such as `/jobs`.
   */
  const EDITION_READY_PATHS: readonly string[] = [
    "/",
    "/onboarding",
    "/triage",
    "/applications",
    "/jobs",
    "/settings",
    "/history",
    "/applied",
    "/skipped",
    "/rejected",
    "/archived",
    "/discovery",
    "/agent",
    "/stats",
    "/ingest",
    "/score",
    "/notifications",
    "/data",
    "/account",
    "/operator",
    "/pricing",
    "/billing",
    "/legal/privacy",
    "/legal/terms",
  ];

  function isLocale(value: unknown): value is Locale {
    return typeof value === "string" && (LOCALES as readonly string[]).includes(value);
  }

  function isEditionReadyPath(pathname: string): boolean {
    const clean = String(pathname).split(/[?#]/)[0] || "/";
    return EDITION_READY_PATHS.includes(clean);
  }

  function stripLocalePrefix(pathname: string): string {
    const clean = String(pathname).split(/[?#]/)[0] || "/";
    if (!clean.startsWith("/")) {
      return clean;
    }
    if (/^\/ru(?=\/|$)/.test(clean) || /^\/he(?=\/|$)/.test(clean)) {
      const rest = clean.slice(3);
      return rest === "" ? "/" : rest;
    }
    return clean;
  }

  function localeFromPath(pathname: string): Locale {
    const clean = String(pathname).split(/[?#]/)[0] || "/";
    if (/^\/ru(?=\/|$)/.test(clean)) {
      return "ru";
    }
    if (/^\/he(?=\/|$)/.test(clean)) {
      return "he";
    }
    return "en";
  }

  function negotiateLocale(
    header: string | null | undefined,
    fallback: Locale = "en",
  ): Locale {
    if (!isLocale(fallback)) {
      throw new Error(`Unknown locale "${fallback}"`);
    }
    if (!header) {
      return fallback;
    }
    const ranked: { locale: Locale | "*"; quality: number; index: number }[] = [];
    String(header)
      .split(",")
      .forEach((part, index) => {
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

  function readLocaleCookie(header: string | null | undefined): Locale | null {
    if (!header) {
      return null;
    }
    for (const part of String(header).split(";")) {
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

  function localePath(locale: Locale, path: string): string {
    if (!isLocale(locale)) {
      throw new Error(`Unknown locale "${locale}"`);
    }
    if (typeof path !== "string" || path.length === 0) {
      throw new Error("localePath requires a non-empty internal path");
    }
    if (path.includes("\\")) {
      throw new Error(`localePath rejects a backslash path "${path}"`);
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

  function resolveLocale(input: LocaleResolutionInput = {}): Locale {
    const fallback = input.fallback ?? "en";
    if (!isLocale(fallback)) {
      throw new Error(`Unknown locale "${fallback}"`);
    }
    const path = input.pathname || "/";
    const pathLocale = localeFromPath(path);
    if (pathLocale !== "en") {
      return pathLocale;
    }
    if (isLocale(input.stored)) {
      return input.stored;
    }
    if (isLocale(input.cookie)) {
      return input.cookie;
    }
    return negotiateLocale(input.acceptLanguage, fallback);
  }

  return {
    LOCALES,
    LOCALE_COOKIE,
    EDITION_READY_PATHS,
    isLocale,
    isEditionReadyPath,
    stripLocalePrefix,
    localeFromPath,
    negotiateLocale,
    readLocaleCookie,
    localePath,
    resolveLocale,
  };
}

export const localeCore: LocaleCore = createLocaleRuntime();
export const LOCALE_RUNTIME_SOURCE = `(${createLocaleRuntime.toString()})()`;

export const LOCALES = localeCore.LOCALES;
export const LOCALE_COOKIE = localeCore.LOCALE_COOKIE;
export const EDITION_READY_PATHS = localeCore.EDITION_READY_PATHS;
export const isLocale = localeCore.isLocale;
export const isEditionReadyPath = localeCore.isEditionReadyPath;
export const stripLocalePrefix = localeCore.stripLocalePrefix;
export const localeFromPath = localeCore.localeFromPath;
export const negotiateLocale = localeCore.negotiateLocale;
export const readLocaleCookie = localeCore.readLocaleCookie;
export const localePath = localeCore.localePath;
export const resolveLocale = localeCore.resolveLocale;
