import type { Metadata } from "next";

import GlobalNotFound from "@/components/global-not-found";

import "./globals.css";

export const metadata: Metadata = {
  title: "Hireex — Page not found",
  robots: { index: false, follow: false },
};

export default function GlobalNotFoundRoute() {
  return <GlobalNotFound />;
}
