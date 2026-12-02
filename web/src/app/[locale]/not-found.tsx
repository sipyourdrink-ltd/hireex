/* MT-610 — locale-aware 404 surface.
 *
 * Triggered by `notFound()` in `LocaleLayout` (unsupported locale),
 * or any deep-link to a missing route. Renders branded copy with a
 * shortcut back to triage so a stray paste doesn't dead-end the
 * session.
 */

import { getTranslations } from "next-intl/server";
import Link from "next/link";

export default async function LocaleNotFound() {
  const t = await getTranslations("app.errors.not_found");

  return (
    <main className="flex min-h-[60vh] items-center justify-center px-4 py-16">
      <div className="max-w-md text-center">
        <h1 className="font-display text-2xl tracking-tight">
          {t("title")}
        </h1>
        <p className="mt-3 text-sm text-muted-foreground">
          {t("description")}
        </p>
        <Link
          href="/triage"
          className="mt-6 inline-flex items-center rounded-full bg-foreground px-4 py-2 text-sm font-medium text-background hover:opacity-90"
        >
          {t("home")}
        </Link>
      </div>
    </main>
  );
}
