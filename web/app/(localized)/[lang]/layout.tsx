import type { Metadata } from "next";
import type { ReactNode } from "react";
import { notFound } from "next/navigation";

import { direction, isLocale, t } from "@/i18n";
import { BOOTSTRAP_SCRIPT } from "@/lib/bootstrap";

import "../../globals.css";

type LocaleLayoutProps = {
  children: ReactNode;
  params: Promise<{ lang: string }>;
};

export function generateStaticParams() {
  return [{ lang: "ru" }, { lang: "he" }];
}

export async function generateMetadata({ params }: LocaleLayoutProps): Promise<Metadata> {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return {
    title: t(lang, "app.title"),
    description: t(lang, "app.description"),
    alternates: {
      canonical: `/${lang}`,
      languages: { en: "/", ru: "/ru", he: "/he" },
    },
  };
}

export default async function LocaleRootLayout({ children, params }: LocaleLayoutProps) {
  const { lang } = await params;
  if (!isLocale(lang) || lang === "en") {
    notFound();
  }
  return (
    <html lang={lang} dir={direction(lang)} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: BOOTSTRAP_SCRIPT }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
