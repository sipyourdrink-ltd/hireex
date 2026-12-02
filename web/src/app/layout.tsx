import type { Metadata } from "next";
import React from "react";

import "@/app/globals.css";
import { WorkspaceProvider } from "@/lib/workspace-context";

export const metadata: Metadata = {
  title: "Hireex — Self-hosted job search",
  description:
    "Free, open-source software that finds job postings from public boards, explains fit against your profile, and helps you keep track.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body>
        <WorkspaceProvider>{children}</WorkspaceProvider>
      </body>
    </html>
  );
}
