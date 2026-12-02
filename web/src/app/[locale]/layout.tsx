/* MT-18 / MT-170 — locale-aware shell.
 *
 * As of MT-170 the `<html>` element lives here, NOT in the root layout.
 * That ensures the SSR byte stream ships the right `lang` and `dir` per
 * locale on the first paint:
 *   - Hebrew renders RTL from byte zero (no flicker, no JS required).
 *   - Bingbot / Slack / Telegram crawlers see the correct `lang` even
 *     without executing JavaScript.
 *
 * Responsibilities:
 *   1. Validate the URL segment against the shipped locale list (404
 *      otherwise — `notFound()` keeps the bot crawl honest).
 *   2. Call `setRequestLocale()` so server components downstream can use
 *      `getTranslations()` synchronously.
 *   3. Render the `<html>` shell with the resolved `locale` + `dir`.
 *   4. Wrap children in `NextIntlClientProvider` so every client component
 *      picks up the same dictionary without an extra round trip.
 */

import { setRequestLocale, getMessages } from "next-intl/server";
import { hasLocale, NextIntlClientProvider } from "next-intl";
import { Geist, Instrument_Serif, JetBrains_Mono } from "next/font/google";
import { headers } from "next/headers";
import { notFound } from "next/navigation";
import type { ReactNode } from "react";

import { Providers } from "@/components/providers";
import { ThemePresetBootScript } from "@/components/theme-preset-boot-script";
import { LOCALES, RTL_LOCALES, type Locale } from "@/i18n/config";
import { routing } from "@/i18n/routing";

// MT-207: pin every weight + force `display: "swap"`. Without explicit
// `weight`, `next/font/google` ships every available variant — for
// JetBrains Mono that is ~250 KB of WOFF2 we never use. Capping to the
// weights the design system actually consumes drops the fonts payload
// from ~600 KB to ≤ 100 KB and `display: swap` eliminates the 100 ms
// FOIT window on slow 4G.
const sans = Geist({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-sans-loaded",
  display: "swap",
});

const display = Instrument_Serif({
  subsets: ["latin"],
  weight: "400",
  style: ["normal", "italic"],
  variable: "--font-display-loaded",
  display: "swap",
});

const mono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-mono-loaded",
  display: "swap",
});

/** Pre-render every locale at build time so the as-needed prefix
 *  policy resolves without a per-request branch. */
export function generateStaticParams(): { locale: Locale }[] {
  return routing.locales.map((locale) => ({ locale }));
}

interface LocaleLayoutProps {
  children: ReactNode;
  params: Promise<{ locale: string }>;
}

export default async function LocaleLayout({
  children,
  params,
}: LocaleLayoutProps) {
  const { locale: raw } = await params;
  if (!hasLocale(routing.locales, raw)) notFound();
  const locale = raw as Locale;

  // Inform server-side rendering downstream so `getTranslations()` and
  // `getFormatter()` resolve without re-reading the request headers.
  setRequestLocale(locale);

  const messages = await getMessages();
  const dir: "ltr" | "rtl" = RTL_LOCALES.has(locale) ? "rtl" : "ltr";
  // MT-180: per-request CSP nonce, stamped by `web/middleware.ts`.
  const csp_nonce = (await headers()).get("x-hireex-csp-nonce") ?? undefined;

  return (
    <html
      lang={locale}
      dir={dir}
      data-theme-preset="oat-milk"
      suppressHydrationWarning
      className={`dark ${sans.variable} ${display.variable} ${mono.variable} h-full antialiased`}
    >
      <head>
        {/* Stamp data-theme-preset on <html> before hydration to avoid a
            flash of the default palette when the user previously chose a
            preset. next-themes handles the light/dark class itself. */}
        <ThemePresetBootScript nonce={csp_nonce} />
        {/* SEO hreflang — every shipped locale points back at the canonical
            (default-locale) URL with its prefixed sibling. Crawlers honour
            this even on a partial site so the `/ru/login` variant gets
            indexed without us shipping a sitemap entry per page yet. */}
        {LOCALES.map((loc) => (
          <link
            key={loc}
            rel="alternate"
            hrefLang={loc}
            href={loc === "en" ? "/" : `/${loc}`}
          />
        ))}
      </head>
      <body className="min-h-full font-sans">
        <NextIntlClientProvider locale={locale} messages={messages}>
          <Providers>{children}</Providers>
        </NextIntlClientProvider>
      </body>
    </html>
  );
}
