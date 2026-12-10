"use client";

import { useEffect, useSyncExternalStore } from "react";

import NotFoundPage from "@/components/not-found-page";
import { direction, localeFromPath, t } from "@/i18n";

const subscribe = () => () => undefined;

/**
 * The export produces a single 404.html, so its first byte is English. The
 * server and the hydrated first render both use the English server snapshot;
 * once hydration completes the external path snapshot applies the edition and
 * updates title, lang, dir and content. This avoids React hydration mismatch
 * #418 from rendering `<html lang>` differently at build and request time.
 */
export default function GlobalNotFound() {
  const pathname = useSyncExternalStore(
    subscribe,
    () => window.location.pathname,
    () => "/",
  );
  const locale = localeFromPath(pathname);

  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = direction(locale);
  }, [locale]);

  return (
    <>
      <title>{t(locale, "notFound.metaTitle")}</title>
      <NotFoundPage locale={locale} />
    </>
  );
}
