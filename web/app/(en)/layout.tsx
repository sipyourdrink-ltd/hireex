import type { Metadata } from "next";
import type { ReactNode } from "react";

import { t } from "@/i18n";
import { BOOTSTRAP_SCRIPT } from "@/lib/bootstrap";

import "../globals.css";

const LANGUAGES = { en: "/", ru: "/ru", he: "/he" } as const;

export const metadata: Metadata = {
  title: t("en", "app.title"),
  description: t("en", "app.description"),
  alternates: {
    canonical: "/",
    languages: LANGUAGES,
  },
};

export default function EnglishRootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="en" dir="ltr" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: BOOTSTRAP_SCRIPT }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
