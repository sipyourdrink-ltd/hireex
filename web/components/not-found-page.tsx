import Link from "next/link";

import { localePath, t, type Locale } from "@/i18n";

export default function NotFoundPage({ locale }: { locale: Locale }) {
  return (
    <main className="shell-not-found">
      <h1>{t(locale, "notFound.title")}</h1>
      <p>{t(locale, "notFound.description")}</p>
      <Link href={localePath(locale, "/")}>{t(locale, "notFound.home")}</Link>
    </main>
  );
}
