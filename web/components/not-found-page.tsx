import { ArrowLeft, FileQuestion } from "lucide-react";
import { Button } from "@/components/ui/button";
import Link from "next/link";

import { localePath, t, type Locale } from "@/i18n";

export default function NotFoundPage({ locale }: { locale: Locale }) {
  return (
    <main className="shell-not-found">
      <FileQuestion aria-hidden className="size-8 text-muted-foreground" />
      <h1>{t(locale, "notFound.title")}</h1>
      <p>{t(locale, "notFound.description")}</p>
      <Button asChild>
        <Link href={localePath(locale, "/")}>
          <ArrowLeft aria-hidden className="rtl:rotate-180" /> {t(locale, "notFound.home")}
        </Link>
      </Button>
    </main>
  );
}
