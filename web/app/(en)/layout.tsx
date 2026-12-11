import type { Metadata } from "next";
import { Geist, Instrument_Serif, JetBrains_Mono } from "next/font/google";
import type { ReactNode } from "react";

import { t } from "@/i18n";
import { BOOTSTRAP_SCRIPT } from "@/lib/bootstrap";
import { ExperienceProvider } from "@/lib/use-experience";

import "../globals.css";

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


const LANGUAGES = { en: "/", ru: "/ru", he: "/he" } as const;

export const metadata: Metadata = {
  title: t("en", "app.title"),
  description: t("en", "app.description"),
  icons: { icon: [{ url: "/favicon-local.svg", type: "image/svg+xml" }] },
  alternates: {
    canonical: "/",
    languages: LANGUAGES,
  },
};

export default function EnglishRootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html data-product="hireex" data-theme="light" lang="en" dir="ltr" className={fontVariables} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: BOOTSTRAP_SCRIPT }} />
      </head>
      <body><ExperienceProvider>{children}</ExperienceProvider></body>
    </html>
  );
}
