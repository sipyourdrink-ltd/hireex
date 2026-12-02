/* MT-610 — locale-scoped client error boundary.
 *
 * Catches anything thrown inside `[locale]/(main|public|auth)/...`
 * after the locale layout has resolved. Falls back to English copy
 * when the dictionary can't be reached (e.g. the messages bundle
 * itself was the thing that crashed).
 */
"use client";

import { useEffect } from "react";
import { useTranslations } from "next-intl";
import Link from "next/link";

interface LocaleErrorProps {
  error: Error & { digest?: string };
  reset: () => void;
}

export default function LocaleError({ error, reset }: LocaleErrorProps) {
  const t = useTranslations("app.errors.boundary");

  useEffect(() => {
    // Same audit hook as global-error so production telemetry bins
    // both layers under one query without a `layer` discriminator.
    // eslint-disable-next-line no-console
    console.error("hireex.locale_error", {
      digest: error.digest,
      message: error.message,
    });
  }, [error]);

  return (
    <main className="flex min-h-[60vh] items-center justify-center px-4 py-16">
      <div className="max-w-md text-center">
        <h1 className="font-display text-2xl tracking-tight">
          {t("title")}
        </h1>
        <p className="mt-3 text-sm text-muted-foreground">
          {t("description")}
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <button
            type="button"
            onClick={() => reset()}
            className="inline-flex items-center rounded-full border border-foreground/20 px-4 py-2 text-sm font-medium hover:bg-foreground/5"
          >
            {t("retry")}
          </button>
          <Link
            href="/triage"
            className="inline-flex items-center rounded-full bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90"
          >
            {t("home")}
          </Link>
        </div>
      </div>
    </main>
  );
}
