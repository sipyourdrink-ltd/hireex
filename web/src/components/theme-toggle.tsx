"use client";

import { Moon, Sun } from "lucide-react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);
  // MT-174: pull the aria-label through next-intl so RU/HE/ES/PL screen
  // readers announce the toggle in the active locale.
  const t = useTranslations("app.a11y");

  useEffect(() => setMounted(true), []);

  // MT-341: 44px on mobile (Apple HIG / WCAG 2.5.5), 32px from sm+ so
  // desktop density is unchanged. Same shape during the SSR placeholder
  // so there's no layout shift on hydration.
  if (!mounted) return <div className="size-11 sm:size-8" />;

  const isDark = resolvedTheme === "dark";
  return (
    <button
      type="button"
      aria-label={t("toggle_theme")}
      className="flex size-11 sm:size-8 items-center justify-center rounded-md border border-border hover:bg-accent"
      onClick={() => setTheme(isDark ? "light" : "dark")}
    >
      {isDark ? <Sun className="size-4" /> : <Moon className="size-4" />}
    </button>
  );
}
