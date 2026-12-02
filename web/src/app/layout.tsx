import type { Metadata, Viewport } from "next";

import "./globals.css";

// MT-170: the root layout no longer renders the `<html>` shell — that
// moves to `[locale]/layout.tsx` so SSR ships the correct `lang` and
// `dir` for each locale on the first byte (Hebrew RTL on initial paint,
// Cyrillic / Hebrew screen-reader pronunciation, hreflang signals
// preserved for non-JS crawlers).
//
// MT-348: PWA manifest + apple-mobile-web-app metadata so iOS Safari's
// "Add to Home Screen" lands a fullscreen, themed app icon (not a generic
// browser shortcut) and Android Chrome offers an install banner. PNG icons
// live under `/brand/icons/` (SVG can't be installed by iOS); manifest is
// at `/manifest.webmanifest` (Next 16's `metadata.manifest` injects the
// link tag for us). Themed status bar wires `themeColor` per scheme.
// Brand-reframe master.md §1: category positioning string. Rendered as
// the <meta name="description"> default; per-route segments override
// it where a tighter line fits better. The wordmark stays "HireEx" —
// see master §9 for the recontextualised-Ex / executive-function read.
export const metadata: Metadata = {
  title: "HireEx — personal multi-agent AI · career intelligence",
  description:
    "HireEx is a personal multi-agent AI workspace. A research agent "
    + "reads, an analyst scores, a writer drafts, a reviewer pushes "
    + "back — together they hand you a daily Briefing of professional "
    + "opportunities, with citations on every line.",
  manifest: "/manifest.webmanifest",
  applicationName: "HireEx",
  icons: {
    icon: [
      { url: "/brand/favicon.svg", type: "image/svg+xml" },
      { url: "/brand/icons/icon-192.png", type: "image/png", sizes: "192x192" },
      { url: "/brand/icons/icon-512.png", type: "image/png", sizes: "512x512" },
    ],
    // iOS strips alpha and applies its own corner mask — apple-touch-icon
    // is opaque, 180×180. SVG fallback retained for the historical link
    // some crawlers still probe for.
    apple: [
      { url: "/brand/icons/apple-touch-icon.png", sizes: "180x180", type: "image/png" },
    ],
  },
  appleWebApp: {
    capable: true,
    title: "HireEx",
    // `black-translucent` lets the status bar ride on top of the brand
    // canvas; the `viewportFit: "cover"` + safe-area padding below keeps
    // content clear of the notch / home indicator on every iPhone.
    statusBarStyle: "black-translucent",
  },
};

// `viewport-fit: cover` opts into `env(safe-area-inset-*)` on iOS so the
// off-canvas sidebar and the sticky header can pad around the notch/home-bar.
// MT-207: dropped `maximumScale: 1` — it is a WCAG 2.2 violation that
// blocks user pinch-zoom; inputs are 16 px bases so the iOS focus-zoom
// reflow does not happen on supported releases anyway.
//
// MT-348: themeColor is split per `prefers-color-scheme` so the iOS status
// bar / Android URL bar tints match the active theme. Tokens mirror Brand
// System v2 (terracotta paper light, deep ink dark) and `globals.css`.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#fbf6ed" },
    { media: "(prefers-color-scheme: dark)",  color: "#0a0e15" },
  ],
};

/**
 * Root layout — passthrough wrapper.
 *
 * MT-170: the `<html>` element is rendered by `[locale]/layout.tsx` so the
 * SSR byte stream carries the right `lang` and `dir` per locale (Hebrew
 * gets `rtl` on first paint, no inline script needed). Keeping a thin
 * passthrough here means Next.js still has a root segment that owns
 * metadata + viewport globals.
 */
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
