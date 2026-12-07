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
  isLocale(value: unknown): value is Locale;
  stripLocalePrefix(pathname: string): string;
  localeFromPath(pathname: string): Locale;
  negotiateLocale(header: string | null | undefined, fallback?: Locale): Locale;
  readLocaleCookie(header: string | null | undefined): Locale | null;
  localePath(locale: Locale, path: string): string;
  resolveLocale(input?: LocaleResolutionInput): Locale;
};

/**
 * The one implementation of locale path, cookie, q-value and edition
 * resolution. It is evaluated here for the app and embedded verbatim into the
 * pre-paint bootstrap so the browser can make the same decision without a
 * duplicated q-value parser.
 */
export const LOCALE_RUNTIME_SOURCE = String.raw`
var LOCALES = ["en", "ru", "he"];
function isLocale(value) {
  return typeof value === "string" && LOCALES.indexOf(value) !== -1;
}
function stripLocalePrefix(pathname) {
  var clean = (String(pathname).split(/[?#]/)[0] || "/");
  if (clean.charAt(0) !== "/") {
    return clean;
  }
  if (/^\/ru(?=\/|$)/.test(clean) || /^\/he(?=\/|$)/.test(clean)) {
    var rest = clean.slice(3);
    return rest === "" ? "/" : rest;
  }
  return clean;
}
function localeFromPath(pathname) {
  var clean = (String(pathname).split(/[?#]/)[0] || "/");
  if (/^\/ru(?=\/|$)/.test(clean)) {
    return "ru";
  }
  if (/^\/he(?=\/|$)/.test(clean)) {
    return "he";
  }
  return "en";
}
function negotiateLocale(header, fallback) {
  fallback = fallback || "en";
  if (!isLocale(fallback)) {
    throw new Error('Unknown locale "' + fallback + '"');
  }
  if (!header) {
    return fallback;
  }
  var ranked = [];
  String(header).split(",").forEach(function (part, index) {
    var pieces = part.trim().split(";");
    var tag = (pieces.shift() || "").trim().toLowerCase();
    if (!tag) {
      return;
    }
    var quality = 1;
    pieces.forEach(function (param) {
      var pair = param.trim().split("=");
      if ((pair[0] || "").trim().toLowerCase() === "q") {
        var parsed = parseFloat(pair[1]);
        quality = isFinite(parsed) ? Math.min(Math.max(parsed, 0), 1) : 0;
      }
    });
    if (quality <= 0) {
      return;
    }
    var primary = tag.split("-")[0];
    var locale = primary === "*" ? "*" : (isLocale(primary) ? primary : null);
    if (locale !== null) {
      ranked.push({ locale: locale, quality: quality, index: index });
    }
  });
  ranked.sort(function (a, b) {
    return b.quality - a.quality || a.index - b.index;
  });
  for (var index = 0; index < ranked.length; index += 1) {
    if (ranked[index].locale !== "*") {
      return ranked[index].locale;
    }
  }
  return fallback;
}
function readLocaleCookie(header) {
  if (!header) {
    return null;
  }
  var parts = String(header).split(";");
  for (var index = 0; index < parts.length; index += 1) {
    var separator = parts[index].indexOf("=");
    if (separator < 0) {
      continue;
    }
    if (parts[index].slice(0, separator).trim() !== "hireex.locale") {
      continue;
    }
    var value = parts[index].slice(separator + 1).trim();
    return isLocale(value) ? value : null;
  }
  return null;
}
function localePath(locale, path) {
  if (!isLocale(locale)) {
    throw new Error('Unknown locale "' + locale + '"');
  }
  if (typeof path !== "string" || path.length === 0) {
    throw new Error("localePath requires a non-empty internal path");
  }
  if (path.indexOf("\\") !== -1) {
    throw new Error('localePath rejects a backslash path "' + path + '"');
  }
  if (/^[A-Za-z][A-Za-z0-9+.-]*:/.test(path) || path.slice(0, 2) === "//") {
    throw new Error('localePath rejects external URL "' + path + '"');
  }
  if (path.charAt(0) !== "/") {
    throw new Error('localePath requires an internal absolute path, received "' + path + '"');
  }
  var hashIndex = path.indexOf("#");
  var hash = hashIndex >= 0 ? path.slice(hashIndex) : "";
  var withoutHash = hashIndex >= 0 ? path.slice(0, hashIndex) : path;
  var queryIndex = withoutHash.indexOf("?");
  var query = queryIndex >= 0 ? withoutHash.slice(queryIndex) : "";
  var pathname = queryIndex >= 0 ? withoutHash.slice(0, queryIndex) : withoutHash;
  var stripped = stripLocalePrefix(pathname) || "/";
  if (locale === "en") {
    return stripped + query + hash;
  }
  return (stripped === "/" ? "/" + locale : "/" + locale + stripped) + query + hash;
}
function resolveLocale(input) {
  input = input || {};
  var fallback = input.fallback || "en";
  if (!isLocale(fallback)) {
    throw new Error('Unknown locale "' + fallback + '"');
  }
  var path = input.pathname || "/";
  var pathLocale = localeFromPath(path);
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
`;

const factory = new Function(
  `${LOCALE_RUNTIME_SOURCE}\nreturn { LOCALES, isLocale, stripLocalePrefix, localeFromPath, negotiateLocale, readLocaleCookie, localePath, resolveLocale };`,
) as () => LocaleCore;

export const localeCore: LocaleCore = factory();
