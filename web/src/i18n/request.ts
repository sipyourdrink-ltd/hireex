/* MT-18 — server-side request config.
 *
 * `next-intl/plugin` reads this file (path wired in `next.config.ts`)
 * and calls `getRequestConfig` per request to load the messages bundle
 * for the resolved locale. The four shipped namespaces
 * (`marketing` / `app` / `email` / `admin` — admin added by MT-19) are
 * merged into a single message tree so `useTranslations('app.account.title')`
 * reads naturally.
 */

import { getRequestConfig } from "next-intl/server";
import { hasLocale } from "next-intl";

import { DEFAULT_LOCALE } from "./config";
import { routing } from "./routing";

type Messages = Record<string, unknown>;

async function loadNamespace(
  locale: string,
  namespace: string,
): Promise<Messages> {
  // Catalog files are committed under `web/messages/<locale>/<ns>.json`.
  // Dynamic import lets Next bundle them per-locale so we ship only the
  // active language's strings to the browser.
  const mod = await import(`../../messages/${locale}/${namespace}.json`);
  return (mod.default ?? mod) as Messages;
}

export default getRequestConfig(async ({ requestLocale }) => {
  const requested = await requestLocale;
  const locale = hasLocale(routing.locales, requested)
    ? requested
    : DEFAULT_LOCALE;

  const [marketing, app, email, admin] = await Promise.all([
    loadNamespace(locale, "marketing"),
    loadNamespace(locale, "app"),
    loadNamespace(locale, "email"),
    loadNamespace(locale, "admin"),
  ]);

  return {
    locale,
    messages: { marketing, app, email, admin },
  };
});
