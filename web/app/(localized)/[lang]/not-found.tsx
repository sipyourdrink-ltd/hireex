"use client";

import { usePathname } from "next/navigation";

import NotFoundPage from "@/components/not-found-page";
import { localeFromPath } from "@/i18n";

export default function LocalizedNotFound() {
  const pathname = usePathname() ?? "/";
  return <NotFoundPage locale={localeFromPath(pathname)} />;
}
