"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  Bell,
  CircleAlert,
  CircleCheck,
  CloudOff,
  LoaderCircle,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Sun,
  Monitor,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { CommandPalette, type PaletteCommand } from "@/components/command-palette";
import {
  direction as directionFor,
  formatDate,
  formatRelativeTime,
  localeCookie,
  localeFromPath,
  localePath,
  t,
  type Locale,
  type MessageKey,
} from "@/i18n";
import { API_BASE } from "@/lib/api-base";
import { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";
import {
  isActivePath,
  navigationFor,
  navigationShortcuts,
  shortcutTokens,
  type NavigationItem,
  type ShellUser,
} from "@/components/navigation";

export type { Locale } from "@/i18n";

export const THEME_STORAGE_KEY = SHELL_STORAGE_KEYS.theme;
export const RAIL_STORAGE_KEY = SHELL_STORAGE_KEYS.rail;
export const LOCALE_STORAGE_KEY = SHELL_STORAGE_KEYS.locale;

export type Theme = "light" | "dark" | "system";
export type AccountStatus = "loading" | "ready" | "unavailable";

export type AppShellProps = {
  /**
   * Compatibility/display-only prop kept for the published component contract.
   * It does not drive the active locale: AppShell derives the edition from the
   * direct path (localeFromPath) and never applies a stored-root override.
   */
  locale: Locale;
  user: ShellUser | null;
  accountStatus?: AccountStatus;
  currentPath?: string;
  navigate?: (href: string) => void;
  children: ReactNode;
};

const LOCALES: readonly { id: Locale; labelKey: MessageKey }[] = [
  { id: "en", labelKey: "locale.en" },
  { id: "ru", labelKey: "locale.ru" },
  { id: "he", labelKey: "locale.he" },
];

const HEALTH_POLL_MS = 10_000;
const FETCH_TIMEOUT_MS = 8_000;

type HealthState = "checking" | "ready" | "not-ready" | "offline";

const HEALTH_COPY: Record<HealthState, { labelKey: MessageKey; detailKey: MessageKey }> = {
  checking: { labelKey: "health.checking", detailKey: "health.checkingDetail" },
  ready: { labelKey: "health.ready", detailKey: "health.readyDetail" },
  "not-ready": { labelKey: "health.notReady", detailKey: "health.notReadyDetail" },
  offline: { labelKey: "health.offline", detailKey: "health.offlineDetail" },
};

function applyTheme(theme: Theme): void {
  if (typeof document === "undefined") {
    return;
  }
  const dark =
    theme === "dark" ||
    (theme === "system" &&
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.dataset.theme = theme;
}

function applyLocale(locale: Locale): void {
  if (typeof document === "undefined") {
    return;
  }
  document.documentElement.lang = locale;
  document.documentElement.dir = directionFor(locale);
}

function readStored<T extends string>(key: string, allowed: readonly T[]): T | null {
  try {
    const value = localStorage.getItem(key);
    return value && (allowed as readonly string[]).includes(value) ? (value as T) : null;
  } catch {
    return null;
  }
}

function createPreferenceStore<T extends string>(
  key: string,
  allowed: readonly T[],
  fallback: T,
) {
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    get(): T {
      return readStored(key, allowed) ?? fallback;
    },
    set(value: T) {
      try {
        localStorage.setItem(key, value);
      } catch {
        // Storage can be unavailable; the in-memory document state still applies.
      }
      for (const listener of listeners) {
        listener();
      }
    },
  };
}

const themeStore = createPreferenceStore<Theme>(
  THEME_STORAGE_KEY,
  ["light", "dark", "system"] as const,
  "system",
);
const railStore = createPreferenceStore<"expanded" | "collapsed">(
  RAIL_STORAGE_KEY,
  ["expanded", "collapsed"] as const,
  "expanded",
);
const localeStore = createPreferenceStore<Locale>(
  LOCALE_STORAGE_KEY,
  ["en", "ru", "he"] as const,
  "en",
);

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false;
  }
  return (
    target.tagName === "INPUT" ||
    target.tagName === "TEXTAREA" ||
    target.tagName === "SELECT" ||
    target.isContentEditable
  );
}

function HealthIndicator({ locale }: { locale: Locale }) {
  const [state, setState] = useState<HealthState>("checking");
  const [checkedAt, setCheckedAt] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;

    const clearTimer = () => {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    };

    const schedule = () => {
      clearTimer();
      if (!cancelled && document.visibilityState === "visible") {
        timer = setTimeout(() => {
          void check();
        }, HEALTH_POLL_MS);
      }
    };

    const markChecked = () => {
      setCheckedAt(Date.now());
    };

    const check = async () => {
      if (cancelled || document.visibilityState !== "visible") {
        return;
      }
      controller?.abort();
      const requestController = new AbortController();
      controller = requestController;
      let timedOut = false;
      const timeoutTimer = setTimeout(() => {
        timedOut = true;
        requestController.abort();
      }, FETCH_TIMEOUT_MS);
      try {
        const response = await fetch(`${API_BASE}/healthz`, {
          cache: "no-store",
          signal: requestController.signal,
        });
        let ready = false;
        try {
          const body: unknown = await response.json();
          ready =
            response.ok &&
            typeof body === "object" &&
            body !== null &&
            (body as { ready?: unknown }).ready === true;
        } catch {
          ready = false;
        }
        if (!cancelled) {
          setState(ready ? "ready" : "not-ready");
          markChecked();
        }
      } catch (error) {
        if (cancelled) {
          return;
        }
        const name = error instanceof Error ? error.name : "";
        if (!timedOut && name === "AbortError") {
          return;
        }
        setState("offline");
        markChecked();
      } finally {
        clearTimeout(timeoutTimer);
        schedule();
      }
    };

    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        void check();
      } else {
        clearTimer();
        controller?.abort();
      }
    };

    if (document.visibilityState === "visible") {
      void check();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);

    return () => {
      cancelled = true;
      clearTimer();
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [locale]);

  const copy = HEALTH_COPY[state];
  const label = t(locale, copy.labelKey);
  const detail = t(locale, copy.detailKey);
  // The relative stamp must reflect this render, not a cached completion time.
  // eslint-disable-next-line react-hooks/purity
  const now = Date.now();
  const relativeTime =
    checkedAt === null
      ? null
      : formatRelativeTime(locale, Math.round((checkedAt - now) / 1000), "second");
  const checkedIso = checkedAt === null ? null : new Date(checkedAt).toISOString();
  const StatusIcon =
    state === "ready"
      ? CircleCheck
      : state === "not-ready"
        ? CircleAlert
        : state === "offline"
          ? CloudOff
          : LoaderCircle;

  return (
    <div
      className="shell-health"
      data-health-state={state}
      role="status"
      aria-live="polite"
      aria-atomic="true"
      aria-busy={state === "checking" ? "true" : undefined}
      title={detail}
    >
      <StatusIcon className={`size-4 shell-health-icon shell-health-icon--${state}`} aria-hidden />
      <span className="shell-health-label">{label}</span>
      {checkedAt !== null && relativeTime !== null && checkedIso !== null ? (
        <span className="shell-health-time">
          ·{" "}
          <time dateTime={checkedIso} title={formatDate(locale, checkedAt)}>
            {t(locale, "health.checkedAt", { relative: relativeTime })}
          </time>
        </span>
      ) : null}
      <span className="sr-only"> — {detail}</span>
    </div>
  );
}

function ThemeControl({
  locale,
  theme,
  onChoose,
}: {
  locale: Locale;
  theme: Theme;
  onChoose: (theme: Theme) => void;
}) {
  const options: {
    id: Theme;
    labelKey: MessageKey;
    titleKey: MessageKey;
    icon: typeof Sun;
  }[] = [
    { id: "light", labelKey: "theme.light", titleKey: "theme.lightTitle", icon: Sun },
    { id: "dark", labelKey: "theme.dark", titleKey: "theme.darkTitle", icon: Moon },
    { id: "system", labelKey: "theme.system", titleKey: "theme.systemTitle", icon: Monitor },
  ];

  return (
    <div className="shell-theme" role="group" aria-label={t(locale, "theme.group")}>
      {options.map(({ id, labelKey, titleKey, icon: Icon }) => {
        const label = t(locale, labelKey);
        return (
          <button
            key={id}
            type="button"
            className="control shell-theme-option"
            aria-label={label}
            aria-pressed={theme === id}
            title={t(locale, titleKey)}
            onClick={() => onChoose(id)}
          >
            <Icon className="size-4" aria-hidden />
            <span className="shell-theme-label">{label}</span>
          </button>
        );
      })}
    </div>
  );
}

function Navigation({
  locale,
  items,
  pathname,
  onNavigate,
}: {
  locale: Locale;
  items: NavigationItem[];
  pathname: string;
  onNavigate: (href: string) => void;
}) {
  return (
    <nav aria-label={t(locale, "nav.primary")} className="shell-nav">
      <ul className="shell-nav-list">
        {items.map((item) => {
          const Icon = item.icon;
          const label = t(locale, item.labelKey);
          if (!item.available) {
            const reason = t(locale, item.reasonKey ?? "nav.unavailable");
            return (
              <li key={item.id} className="shell-nav-item">
                <span
                  className="shell-nav-link shell-nav-link--disabled"
                  aria-disabled="true"
                  title={reason}
                >
                  <Icon className="shell-nav-icon" aria-hidden />
                  <span className="shell-nav-text">
                    <span className="shell-nav-label">{label}</span>
                    <span className="shell-nav-reason">{reason}</span>
                  </span>
                </span>
              </li>
            );
          }
          const href = localePath(locale, item.href);
          const active = isActivePath(item, pathname);
          return (
            <li key={item.id} className="shell-nav-item">
              <Link
                className="shell-nav-link"
                href={href}
                aria-current={active ? "page" : undefined}
                title={label}
                onClick={(event) => {
                  if (
                    event.defaultPrevented ||
                    event.button !== 0 ||
                    event.metaKey ||
                    event.ctrlKey ||
                    event.shiftKey ||
                    event.altKey
                  ) {
                    return;
                  }
                  event.preventDefault();
                  onNavigate(href);
                }}
              >
                <Icon className="shell-nav-icon" aria-hidden />
                <span className="shell-nav-text">
                  <span className="shell-nav-label">{label}</span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function ShortcutHelp({
  locale,
  shortcuts,
}: {
  locale: Locale;
  shortcuts: { chord: string; labelKey: MessageKey }[];
}) {
  const then = t(locale, "shortcuts.then");
  return (
    <ul className="shell-shortcuts" aria-label={t(locale, "shortcuts.list")}>
      {shortcuts.map((shortcut) => {
        const tokens = shortcutTokens(shortcut.chord);
        return (
          <li key={shortcut.chord}>
            {tokens.length > 1 ? (
              <>
                <kbd>{tokens[0].toUpperCase()}</kbd> {then} <kbd>{tokens[1].toUpperCase()}</kbd>
              </>
            ) : (
              <kbd>{tokens[0]?.toUpperCase() ?? ""}</kbd>
            )}
            <span>{t(locale, shortcut.labelKey)}</span>
          </li>
        );
      })}
      <li>
        <kbd>Ctrl/Cmd</kbd> + <kbd>B</kbd>
        <span>{t(locale, "shortcuts.toggleNavigation")}</span>
      </li>
      <li>
        <kbd>Ctrl/Cmd</kbd> + <kbd>K</kbd>
        <span>{t(locale, "palette.title")}</span>
      </li>
    </ul>
  );
}

export function AppShell({
  user,
  accountStatus = "ready",
  currentPath,
  navigate,
  children,
}: AppShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const activePath = currentPath ?? pathname ?? "/";
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const drawerOpenRef = useRef(false);
  const railToggleRef = useRef<HTMLButtonElement>(null);
  const focusRailOnClose = useRef(false);
  const theme = useSyncExternalStore(
    themeStore.subscribe,
    themeStore.get,
    useCallback(() => "system" as Theme, []),
  );
  const railState = useSyncExternalStore(
    railStore.subscribe,
    railStore.get,
    useCallback(() => "expanded" as const, []),
  );
  const collapsed = railState === "collapsed";
  const locale: Locale = localeFromPath(activePath);

  const items = useMemo(() => navigationFor(user), [user]);
  const shortcuts = useMemo(() => navigationShortcuts(user), [user]);
  const go = useCallback(
    (href: string) => {
      if (navigate) {
        navigate(href);
        return;
      }
      router.push(href);
    },
    [navigate, router],
  );

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (theme === "system") {
        applyTheme("system");
      }
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [theme]);

  useEffect(() => {
    drawerOpenRef.current = drawerOpen;
  }, [drawerOpen]);

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 768px)");
    const onChange = (event: MediaQueryListEvent) => {
      if (event.matches && drawerOpenRef.current) {
        focusRailOnClose.current = true;
        setDrawerOpen(false);
      }
    };
    desktop.addEventListener("change", onChange);
    return () => desktop.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    applyTheme(readStored(THEME_STORAGE_KEY, ["light", "dark", "system"] as const) ?? "system");
  }, [theme]);

  useEffect(() => {
    applyLocale(locale);
  }, [locale]);

  const toggleRail = useCallback(() => {
    railStore.set(collapsed ? "expanded" : "collapsed");
  }, [collapsed]);

  const chooseTheme = (next: Theme) => {
    themeStore.set(next);
    applyTheme(next);
  };

  const chooseLocale = (next: Locale) => {
    localeStore.set(next);
    try {
      document.cookie = localeCookie(next);
    } catch {
      // Cookies can be unavailable; the stored preference still applies.
    }
    const search = typeof window === "undefined" ? "" : window.location.search;
    const hash = typeof window === "undefined" ? "" : window.location.hash;
    const current = `${activePath}${search}${hash}`;
    const target = localePath(next, current);
    if (target !== current) {
      go(target);
    }
  };

  const paletteCommands = useMemo<PaletteCommand[]>(
    () =>
      items
        .filter((item) => item.available)
        .map((item) => ({
          id: `nav-${item.id}`,
          label: t(locale, item.labelKey),
          run: () => go(localePath(locale, item.href)),
        })),
    [go, items, locale],
  );

  useEffect(() => {
    let chord: string | null = null;
    let chordTimer: ReturnType<typeof setTimeout> | undefined;

    const handler = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) {
        return;
      }
      const key = event.key.toLowerCase();
      if ((event.metaKey || event.ctrlKey) && !event.altKey && key === "b") {
        event.preventDefault();
        toggleRail();
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (chord === "g") {
        chord = null;
        if (chordTimer !== undefined) {
          clearTimeout(chordTimer);
          chordTimer = undefined;
        }
        const match = shortcuts.find((shortcut) => shortcut.chord === `g ${key}`);
        if (match) {
          event.preventDefault();
          go(localePath(locale, match.href));
        }
        return;
      }
      if (key === "g") {
        chord = "g";
        if (chordTimer !== undefined) {
          clearTimeout(chordTimer);
        }
        chordTimer = setTimeout(() => {
          chord = null;
        }, 1000);
      }
    };

    document.addEventListener("keydown", handler);
    return () => {
      document.removeEventListener("keydown", handler);
      if (chordTimer !== undefined) {
        clearTimeout(chordTimer);
      }
    };
  }, [go, locale, shortcuts, toggleRail]);

  const accountLabel =
    user?.role === "owner"
      ? t(locale, "account.owner")
      : user?.role === "member"
        ? t(locale, "account.member")
        : accountStatus === "loading"
          ? t(locale, "account.loading")
          : t(locale, "account.unavailable");

  const drawerNavigation = (href: string) => {
    setDrawerOpen(false);
    go(href);
  };

  return (
    <div className="shell-root">
      <a className="shell-skip-link" href="#main-content">
        {t(locale, "shell.skip")}
      </a>
      <header className="shell-header">
        <div className="shell-header-inner">
          <div className="shell-header-start">
            <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
              <DialogTrigger asChild>
                <button
                  type="button"
                  className="control shell-icon-button shell-mobile-only"
                  aria-label={t(locale, "shell.openNavigation")}
                  aria-haspopup="dialog"
                  title={t(locale, "shell.openNavigation")}
                >
                  <Menu className="size-4" aria-hidden />
                </button>
              </DialogTrigger>
              <DialogContent
                className="drawer-panel"
                overlayClassName="drawer-overlay"
                showCloseButton={false}
                aria-modal="true"
                data-side="start"
                onCloseAutoFocus={(event) => {
                  if (!focusRailOnClose.current) {
                    return;
                  }
                  focusRailOnClose.current = false;
                  event.preventDefault();
                  railToggleRef.current?.focus();
                }}
              >
                <div className="shell-drawer-header">
                  <DialogTitle>{t(locale, "nav.drawerTitle")}</DialogTitle>
                  <DialogDescription className="sr-only">
                    {t(locale, "nav.drawerDescription")}
                  </DialogDescription>
                  <DialogClose asChild>
                    <button
                      type="button"
                      className="control shell-icon-button"
                      aria-label={t(locale, "shell.closeNavigation")}
                      title={t(locale, "shell.closeNavigation")}
                    >
                      <X className="size-4" aria-hidden />
                    </button>
                  </DialogClose>
                </div>
                <Navigation
                  locale={locale}
                  items={items}
                  pathname={activePath}
                  onNavigate={drawerNavigation}
                />
                <p className="shell-drawer-note">{t(locale, "nav.drawerNote")}</p>
              </DialogContent>
            </Dialog>
            <Link className="shell-brand" href={localePath(locale, "/")}>
              <span className="shell-brand-name">{t(locale, "app.name")}</span>
            </Link>
          </div>
          <div className="shell-header-actions">
            <HealthIndicator locale={locale} />
            <ThemeControl locale={locale} theme={theme} onChoose={chooseTheme} />
            <label className="shell-language">
              <span className="sr-only">{t(locale, "shell.language")}</span>
              <select
                className="control shell-language-select"
                value={locale}
                onChange={(event) => chooseLocale(event.target.value as Locale)}
              >
                {LOCALES.map((option) => (
                  <option key={option.id} value={option.id}>
                    {t(locale, option.labelKey)}
                  </option>
                ))}
              </select>
            </label>
            <span id="notifications-unavailable" className="sr-only">
              {t(locale, "shell.notificationsDetail")}
            </span>
            <button
              type="button"
              className="control shell-icon-button"
              aria-label={t(locale, "shell.notifications")}
              aria-describedby="notifications-unavailable"
              title={t(locale, "shell.notificationsTitle")}
              disabled
            >
              <Bell className="size-4" aria-hidden />
            </button>
            <div
              className="shell-account"
              data-testid="account-role"
              data-role={user?.role ?? "unknown"}
              title={t(locale, "account.title", { label: accountLabel })}
            >
              <span className="shell-account-name">{accountLabel}</span>
            </div>
          </div>
        </div>
      </header>

      <CommandPalette
        locale={locale}
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        commands={paletteCommands}
        context={{ route: activePath }}
      />

      <div className="shell-body">
        <aside className="app-rail shell-desktop-only" data-testid="app-rail" data-collapsed={collapsed}>
          <div className="shell-rail-header">
            <button
              ref={railToggleRef}
              type="button"
              className="control shell-icon-button"
              aria-label={t(
                locale,
                collapsed ? "shell.expandNavigation" : "shell.collapseNavigation",
              )}
              aria-expanded={!collapsed}
              aria-controls="primary-rail-navigation"
              title={t(
                locale,
                collapsed ? "shell.expandNavigation" : "shell.collapseNavigation",
              )}
              onClick={toggleRail}
            >
              {collapsed ? (
                <PanelLeftOpen className="size-4 shell-rail-direction-icon" aria-hidden />
              ) : (
                <PanelLeftClose className="size-4 shell-rail-direction-icon" aria-hidden />
              )}
            </button>
          </div>
          <div id="primary-rail-navigation" className="shell-rail-content">
            <Navigation locale={locale} items={items} pathname={activePath} onNavigate={go} />
          </div>
          <div className="shell-rail-footer">
            <ShortcutHelp locale={locale} shortcuts={shortcuts} />
          </div>
        </aside>

        <main id="main-content" tabIndex={-1} className="shell-main">
          {children}
        </main>
      </div>
    </div>
  );
}
