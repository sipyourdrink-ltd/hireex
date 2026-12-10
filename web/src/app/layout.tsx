import type { Metadata } from "next";
import React from "react";

import "@/app/globals.css";
import { WorkspaceProvider } from "@/lib/workspace-context";

export const metadata: Metadata = {
  title: "Hireex — Self-hosted job search",
  description:
    "Free, source-available software that finds job postings from public boards, explains fit against your profile, and helps you keep track.",
};

const MOTION_INIT_SCRIPT = `(function(){try{var q=window.matchMedia("(prefers-reduced-motion: reduce)");document.documentElement.dataset.motion=q.matches?"reduced":"normal";}catch(e){document.documentElement.dataset.motion="normal";}})();`;

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" data-motion="normal" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: MOTION_INIT_SCRIPT }} />
      </head>
      <body>
        <WorkspaceProvider>{children}</WorkspaceProvider>
      </body>
    </html>
  );
}
