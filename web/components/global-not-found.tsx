"use client";

import { useEffect } from "react";
import { usePathname } from "next/navigation";

import NotFoundPage from "@/components/not-found-page";
import { localeFromPath } from "@/i18n";

export default function GlobalNotFound() {
  const pathname = usePathname() ?? "/";
  const locale = localeFromPath(pathname);

  useEffect(() => {
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === "he" ? "rtl" : "ltr";
  }, [locale]);

  return (
    <html lang={locale} dir={locale === "he" ? "rtl" : "ltr"} suppressHydrationWarning>
      <body>
        <NotFoundPage locale={locale} />
      </body>
    </html>
  );
}
