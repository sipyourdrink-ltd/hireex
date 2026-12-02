/* MT-327 — Language row on /account.
 *
 * Surfaces the active locale and lets the user switch directly from the
 * account surface (until now locale was buried inside the ThemeSwitcher
 * popover). Persists via the existing `hireex-locale` cookie that
 * next-intl already reads on every request — no backend column yet
 * (v1 is UI-only per ticket Acceptance §UI-only first). */
"use client";

import { useLocale } from "next-intl";
import { usePathname, useRouter } from "next/navigation";
import * as React from "react";

import { LOCALES, LOCALE_COOKIE, type Locale } from "@/i18n/config";

const LOCALE_LABELS: Record<Locale, string> = {
  en: "English",
  ru: "Русский",
  he: "עברית",
};

const COOKIE_MAX_AGE = 60 * 60 * 24 * 365; // 1y — matches routing config.

interface Props {
  label: string;
}

/**
 * Renders the language row + a native `<select>` for switching.
 *
 * Native select keeps the surface zero-JS-dependent and works with iOS
 * VoiceOver / Android TalkBack out of the box; a Radix popover would
 * regress accessibility for a non-essential surface.
 */
export function LanguageRow({ label }: Props) {
  const active = useLocale() as Locale;
  const router = useRouter();
  const pathname = usePathname();

  const onChange = React.useCallback(
    (event: React.ChangeEvent<HTMLSelectElement>) => {
      const next = event.target.value as Locale;
      if (!LOCALES.includes(next) || next === active) return;
      // Persist the selection — next-intl reads the cookie on the
      // server. Lax + 1y matches `routing.ts`.
      document.cookie = `${LOCALE_COOKIE}=${next}; Path=/; Max-Age=${COOKIE_MAX_AGE}; SameSite=Lax`;
      // Strip the active locale prefix (if any) and rebuild the path
      // with the new prefix; "en" is unprefixed per `as-needed` policy.
      const stripped = pathname.replace(
        new RegExp(`^/(${LOCALES.join("|")})(?=/|$)`),
        "",
      );
      const target = next === "en" ? stripped || "/" : `/${next}${stripped || ""}`;
      router.replace(target);
      router.refresh();
    },
    [active, pathname, router],
  );

  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <span className="text-sm text-muted-foreground">{label}</span>
      <label className="flex items-center gap-2 text-sm">
        <span className="sr-only">{label}</span>
        <select
          value={active}
          onChange={onChange}
          className="rounded-md border border-border bg-background px-2 py-1 text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={label}
        >
          {LOCALES.map((loc) => (
            <option key={loc} value={loc}>
              {LOCALE_LABELS[loc]}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
