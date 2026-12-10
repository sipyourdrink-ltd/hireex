"use client"

import { usePathname } from "next/navigation"
import { localeFromPath, t } from "@/i18n"

export function CloseLabel() {
  return <>{t(localeFromPath(usePathname() ?? "/"), "triage.close")}</>
}
