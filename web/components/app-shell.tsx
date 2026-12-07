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

export const THEME_STORAGE_KEY = SHELL_STORAGE_KEYS.theme;
export const RAIL_STORAGE_KEY = SHELL_STORAGE_KEYS.rail;
export const LOCALE_STORAGE_KEY = SHELL_STORAGE_KEYS.locale;

export type Locale = "en" | "ru" | "he";
export type Theme = "light" | "dark" | "system";
export type AccountStatus = "loading" | "ready" | "unavailable";

export type AppShellProps = {
  locale: Locale;
  user: ShellUser | null;
  accountStatus?: AccountStatus;
  currentPath?: string;
  navigate?: (href: string) => void;
  children: ReactNode;
};

const LOCALES: readonly { id: Locale; label: string }[] = [
  { id: "en", label: "English" },
  { id: "ru", label: "Русский" },
  { id: "he", label: "עברית" },
];

const HEALTH_POLL_MS = 10_000;
const FETCH_TIMEOUT_MS = 8_000;

type HealthState = "checking" | "ready" | "not-ready" | "offline";

const HEALTH_COPY: Record<HealthState, { label: string; detail: string }> = {
  checking: { label: "Checking", detail: "Waiting for the first readiness response" },
  ready: { label: "Ready", detail: "The API answered that it is ready" },
  "not-ready": { label: "Not ready", detail: "The API is reachable but reports it is not ready" },
  offline: { label: "Offline", detail: "The API did not answer" },
};

function directionFor(locale: Locale): "ltr" | "rtl" {
  return locale === "he" ? "rtl" : "ltr";
}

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

function HealthIndicator() {
  const [state, setState] = useState<HealthState>("checking");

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
  }, []);

  const copy = HEALTH_COPY[state];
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
      title={copy.detail}
    >
      <StatusIcon className={`size-4 shell-health-icon shell-health-icon--${state}`} aria-hidden />
      <span className="shell-health-label">{copy.label}</span>
      <span className="sr-only"> — {copy.detail}</span>
    </div>
  );
}

function ThemeControl({ theme, onChoose }: { theme: Theme; onChoose: (theme: Theme) => void }) {
  const options: { id: Theme; label: string; icon: typeof Sun }[] = [
    { id: "light", label: "Light", icon: Sun },
    { id: "dark", label: "Dark", icon: Moon },
    { id: "system", label: "System", icon: Monitor },
  ];

  return (
    <div className="shell-theme" role="group" aria-label="Theme">
      {options.map(({ id, label, icon: Icon }) => (
        <button
          key={id}
          type="button"
          className="control shell-theme-option"
          aria-label={label}
          aria-pressed={theme === id}
          title={`${label} theme`}
          onClick={() => onChoose(id)}
        >
          <Icon className="size-4" aria-hidden />
          <span className="shell-theme-label">{label}</span>
        </button>
      ))}
    </div>
  );
}

function Navigation({
  items,
  pathname,
  onNavigate,
}: {
  items: NavigationItem[];
  pathname: string;
  onNavigate: (href: string) => void;
}) {
  return (
    <nav aria-label="Primary" className="shell-nav">
      <ul className="shell-nav-list">
        {items.map((item) => {
          const Icon = item.icon;
          if (!item.available) {
            return (
              <li key={item.id} className="shell-nav-item">
                <span
                  className="shell-nav-link shell-nav-link--disabled"
                  aria-disabled="true"
                  title={item.unavailableReason}
                >
                  <Icon className="shell-nav-icon" aria-hidden />
                  <span className="shell-nav-text">
                    <span className="shell-nav-label">{item.label}</span>
                    <span className="shell-nav-reason">{item.unavailableReason}</span>
                  </span>
                </span>
              </li>
            );
          }
          const active = isActivePath(item, pathname);
          return (
            <li key={item.id} className="shell-nav-item">
              <Link
                className="shell-nav-link"
                href={item.href}
                aria-current={active ? "page" : undefined}
                title={item.label}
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
                  onNavigate(item.href);
                }}
              >
                <Icon className="shell-nav-icon" aria-hidden />
                <span className="shell-nav-text">
                  <span className="shell-nav-label">{item.label}</span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

function ShortcutHelp({ shortcuts }: { shortcuts: { chord: string; label: string }[] }) {
  return (
    <ul className="shell-shortcuts" aria-label="Keyboard shortcuts">
      {shortcuts.map((shortcut) => {
        const tokens = shortcutTokens(shortcut.chord);
        return (
          <li key={shortcut.chord}>
            {tokens.length > 1 ? (
              <>
                <kbd>{tokens[0].toUpperCase()}</kbd> then <kbd>{tokens[1].toUpperCase()}</kbd>
              </>
            ) : (
              <kbd>{tokens[0]?.toUpperCase() ?? ""}</kbd>
            )}
            <span>{shortcut.label}</span>
          </li>
        );
      })}
      <li>
        <kbd>Ctrl/Cmd</kbd> + <kbd>B</kbd>
        <span>Toggle navigation</span>
      </li>
    </ul>
  );
}

export function AppShell({
  locale: localeProp,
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
  const readLocale = useCallback(
    () => readStored(LOCALE_STORAGE_KEY, ["en", "ru", "he"] as const) ?? localeProp,
    [localeProp],
  );
  const locale = useSyncExternalStore(
    localeStore.subscribe,
    readLocale,
    useCallback(() => localeProp, [localeProp]),
  );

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
    applyLocale(readStored(LOCALE_STORAGE_KEY, ["en", "ru", "he"] as const) ?? localeProp);
  }, [locale, localeProp]);

  const toggleRail = useCallback(() => {
    railStore.set(collapsed ? "expanded" : "collapsed");
  }, [collapsed]);

  const chooseTheme = (next: Theme) => {
    themeStore.set(next);
    applyTheme(next);
  };

  const chooseLocale = (next: Locale) => {
    localeStore.set(next);
    applyLocale(next);
  };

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
          go(match.href);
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
  }, [go, shortcuts, toggleRail]);

  const accountLabel =
    user?.role === "owner"
      ? "Owner · Administrator"
      : user?.role === "member"
        ? "Member"
        : accountStatus === "loading"
          ? "Role loading"
          : "Role unavailable";

  const drawerNavigation = (href: string) => {
    setDrawerOpen(false);
    go(href);
  };

  return (
    <div className="shell-root">
      <a className="shell-skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="shell-header">
        <div className="shell-header-inner">
          <div className="shell-header-start">
            <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
              <DialogTrigger asChild>
                <button
                  type="button"
                  className="control shell-icon-button shell-mobile-only"
                  aria-label="Open navigation"
                  aria-haspopup="dialog"
                  title="Open navigation"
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
                  <DialogTitle>Navigation</DialogTitle>
                  <DialogDescription className="sr-only">
                    Primary navigation. Press Escape to close and return to the menu button.
                  </DialogDescription>
                  <DialogClose asChild>
                    <button
                      type="button"
                      className="control shell-icon-button"
                      aria-label="Close navigation"
                      title="Close navigation"
                    >
                      <X className="size-4" aria-hidden />
                    </button>
                  </DialogClose>
                </div>
                <Navigation items={items} pathname={activePath} onNavigate={drawerNavigation} />
                <p className="shell-drawer-note">Unavailable items explain why they cannot open.</p>
              </DialogContent>
            </Dialog>
            <Link className="shell-brand" href="/">
              <span className="shell-brand-name">Hireex</span>
            </Link>
          </div>
          <div className="shell-header-actions">
            <HealthIndicator />
            <ThemeControl theme={theme} onChoose={chooseTheme} />
            <label className="shell-language">
              <span className="sr-only">Language</span>
              <select
                className="control shell-language-select"
                value={locale}
                onChange={(event) => chooseLocale(event.target.value as Locale)}
              >
                {LOCALES.map((option) => (
                  <option key={option.id} value={option.id}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <span id="notifications-unavailable" className="sr-only">
              Email notifications are not configured yet and arrive in a later task.
            </span>
            <button
              type="button"
              className="control shell-icon-button"
              aria-label="Notifications unavailable"
              aria-describedby="notifications-unavailable"
              title="Notifications are not configured yet; email notifications arrive in a later task."
              disabled
            >
              <Bell className="size-4" aria-hidden />
            </button>
            <div
              className="shell-account"
              data-testid="account-role"
              data-role={user?.role ?? "unknown"}
              title={`Account: ${accountLabel}`}
            >
              <span className="shell-account-name">{accountLabel}</span>
            </div>
          </div>
        </div>
      </header>

      <div className="shell-body">
        <aside className="app-rail shell-desktop-only" data-testid="app-rail" data-collapsed={collapsed}>
          <div className="shell-rail-header">
            <button
              ref={railToggleRef}
              type="button"
              className="control shell-icon-button"
              aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
              aria-expanded={!collapsed}
              aria-controls="primary-rail-navigation"
              title={collapsed ? "Expand navigation" : "Collapse navigation"}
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
            <Navigation items={items} pathname={activePath} onNavigate={go} />
          </div>
          <div className="shell-rail-footer">
            <ShortcutHelp shortcuts={shortcuts} />
          </div>
        </aside>

        <main id="main-content" tabIndex={-1} className="shell-main">
          {children}
        </main>
      </div>
    </div>
  );
}
