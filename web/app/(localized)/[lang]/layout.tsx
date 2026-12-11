import type { Metadata } from "next";
import { Geist, Instrument_Serif, JetBrains_Mono } from "next/font/google";
import type { ReactNode } from "react";
import { notFound } from "next/navigation";

import { direction, isLocale, t } from "@/i18n";
import { BOOTSTRAP_SCRIPT } from "@/lib/bootstrap";
import { ExperienceProvider } from "@/lib/use-experience";

import "../../globals.css";

const geistSans = Geist({
  subsets: ["latin"],
  variable: "--font-geist-sans",
  display: "swap",
});

const instrumentSerif = Instrument_Serif({
  weight: "400",
  subsets: ["latin"],
  variable: "--font-instrument-serif",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains-mono",
  display: "swap",
});

const fontVariables = `${geistSans.variable} ${instrumentSerif.variable} ${jetbrainsMono.variable}`;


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
    icons: { icon: [{ url: "/favicon-local.svg", type: "image/svg+xml" }] },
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
    <html data-product="hireex" data-theme="light" lang={lang} dir={direction(lang)} className={fontVariables} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: BOOTSTRAP_SCRIPT }} />
      </head>
      <body><ExperienceProvider>{children}</ExperienceProvider></body>
    </html>
  );
}
