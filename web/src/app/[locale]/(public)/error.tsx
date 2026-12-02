/* MT-615 — error boundary for the (public) marketing route group.
 *
 * Sits below the locale-level boundary in MT-610 so a checkout
 * crash on /pricing renders a brand card with the localised
 * "Try again" + "Back to pricing" CTAs instead of bouncing to the
 * framework default. The cohort that lands on /pricing is already
 * considering payment — they cannot be allowed to fall off the
 * page on a single fetch crash.
 */
"use client";

import { useTranslations } from "next-intl";
import { useEffect } from "react";
import Link from "next/link";

interface PublicErrorProps {
  error: Error & { digest?: string };
  reset: () => void;
}

export default function PublicError({ error, reset }: PublicErrorProps) {
  const t = useTranslations("app.errors.boundary");
  useEffect(() => {
    // eslint-disable-next-line no-console
    console.error("hireex.public_error", {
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
            href="/pricing"
            className="inline-flex items-center rounded-full bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90"
          >
            {t("home")}
          </Link>
        </div>
      </div>
    </main>
  );
}
