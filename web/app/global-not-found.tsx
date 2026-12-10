import type { Metadata } from "next";

import GlobalNotFound from "@/components/global-not-found";
import { THEME_BOOTSTRAP_SCRIPT } from "@/lib/bootstrap";

import "./globals.css";

export const metadata: Metadata = {
  robots: { index: false, follow: false },
};

export default function GlobalNotFoundRoute() {
  return (
    <html data-product="hireex" data-theme="light" lang="en" dir="ltr" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOTSTRAP_SCRIPT }} />
      </head>
      <body>
        <GlobalNotFound />
      </body>
    </html>
  );
}
