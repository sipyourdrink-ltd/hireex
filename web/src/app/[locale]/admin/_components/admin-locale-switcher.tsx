/* MT-960 — admin-shell locale pill (EN / RU / HE).
 *
 * Sits in the admin header next to the "Back to app" link so the
 * operator can flip language without leaving the surface. The persistence
 * model mirrors the user-facing /account language row (MT-327): write
 * the ``hireex-locale`` cookie that next-intl already reads on every
 * request, then re-route to the locale-prefixed (or unprefixed for EN)
 * URL.
 *
 * Auto-RU fallback: ultra-admins typically operate in Russian. If the
 * cookie has not been set yet AND the current user is flagged
 * ``is_ultra_admin``, we set the cookie to ``ru`` once on mount and
 * navigate. Other admins keep next-intl's default English unless they
 * pick a language manually. The fallback is intentionally in-component
 * (vs middleware) so it only fires on the admin surface — flipping the
 * marketing site to RU under a non-Russian-speaking ultra-admin would
 * be wrong.
 */
"use client";

import { useLocale, useTranslations } from "next-intl";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef } from "react";

import { LOCALES, LOCALE_COOKIE, type Locale } from "@/i18n/config";
import { useCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

const COOKIE_MAX_AGE = 60 * 60 * 24 * 365; // 1y — matches routing.ts.

/** Read a cookie by name on the client. Returns null when missing or
 *  when called server-side (defensive — the component is "use client"
 *  but Next can still pre-render server-side during dev). */
function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(
    new RegExp(`(?:^|;\\s*)${name}=([^;]+)`),
  );
  return match ? decodeURIComponent(match[1]) : null;
}

/** Write the locale cookie with the same surface (path/maxAge/sameSite)
 *  as the routing config so next-intl reads it consistently. */
function writeLocaleCookie(value: Locale): void {
  if (typeof document === "undefined") return;
  document.cookie = `${LOCALE_COOKIE}=${value}; Path=/; Max-Age=${COOKIE_MAX_AGE}; SameSite=Lax`;
}

/** Strip a leading ``/<locale>`` (if any) and rebuild a path with the
 *  new locale prefix. ``en`` is unprefixed per the as-needed policy. */
function rebuildPath(pathname: string, next: Locale): string {
  const stripped = pathname.replace(
    new RegExp(`^/(${LOCALES.join("|")})(?=/|$)`),
    "",
  );
  return next === "en" ? stripped || "/" : `/${next}${stripped || ""}`;
}

export function AdminLocaleSwitcher(): React.ReactElement {
  const t = useTranslations("admin.shell");
  const active = useLocale() as Locale;
  const router = useRouter();
  const pathname = usePathname() ?? "/";
  const { user } = useCurrentUser();
  const fallbackTriggered = useRef(false);

  // Auto-RU for ultra-admins on first visit (no cookie yet). Runs at
  // most once per mount. Idempotent against the cookie itself: if the
  // user already saved a preference, we never overwrite it.
  useEffect(() => {
    if (fallbackTriggered.current) return;
    if (!user || !user.is_ultra_admin) return;
    if (readCookie(LOCALE_COOKIE)) return;
    if (active === "ru") {
      // Cookie missing but route already ru (e.g. user visited /ru/admin
      // directly). Persist so the next request honours the choice.
      writeLocaleCookie("ru");
      fallbackTriggered.current = true;
      return;
    }
    fallbackTriggered.current = true;
    writeLocaleCookie("ru");
    router.replace(rebuildPath(pathname, "ru"));
    router.refresh();
  }, [user, active, pathname, router]);

  const onPick = (next: Locale): void => {
    if (next === active) return;
    writeLocaleCookie(next);
    router.replace(rebuildPath(pathname, next));
    router.refresh();
  };

  return (
    <div
      role="group"
      aria-label={t("locale_switcher_label")}
      className="flex items-center gap-1 rounded-full border border-border bg-card p-0.5"
    >
      {LOCALES.map((loc) => (
        <button
          key={loc}
          type="button"
          onClick={() => onPick(loc)}
          aria-pressed={active === loc}
          className={cn(
            "rounded-full px-2 py-0.5 text-xs font-medium transition-colors",
            active === loc
              ? "bg-foreground text-background"
              : "text-muted-foreground hover:text-foreground",
          )}
          data-testid={`admin-locale-${loc}`}
        >
          {t(`locale_${loc}`)}
        </button>
      ))}
    </div>
  );
}
