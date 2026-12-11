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
  ChevronDown,
  CircleCheck,
  CloudOff,
  LoaderCircle,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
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
import { PipelinePlayer } from "@/components/pipeline-player";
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
import { createDemoSession, getDemoStatus } from "@/lib/demo-client";
import { demoCopyFor } from "@/lib/demo-copy";
import { experienceCopy } from "@/lib/experience";
import { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";
import { useExperience } from "@/lib/use-experience";
import {
  isActivePath,
  NAVIGATION_GROUPS,
  navigationFor,
  navigationShortcuts,
  type NavigationGroupId,
  type NavigationItem,
  type ShellUser,
} from "@/components/navigation";

export type { Locale } from "@/i18n";

export const THEME_STORAGE_KEY = SHELL_STORAGE_KEYS.theme;
export const RAIL_STORAGE_KEY = SHELL_STORAGE_KEYS.rail;
export const LOCALE_STORAGE_KEY = SHELL_STORAGE_KEYS.locale;
export const PALETTE_STORAGE_KEY = SHELL_STORAGE_KEYS.palette;

export type Theme = "light" | "dark" | "system";
export type Palette = "oat" | "espresso";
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

function applyPalette(palette: Palette): void {
  if (typeof document === "undefined") { return; }
  document.documentElement.dataset.palette = palette;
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
const paletteStore = createPreferenceStore<Palette>(
  PALETTE_STORAGE_KEY,
  ["oat", "espresso"] as const,
  "oat",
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

type BuildInfo = { version: string; sha: string };
let cachedBuild: BuildInfo | null = null;
const buildListeners = new Set<() => void>();
function setCachedBuild(build: BuildInfo | null): void {
  cachedBuild = build;
  for (const listener of buildListeners) listener();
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
        let body: unknown = null;
        let parsed = false;
        try {
          body = await response.json();
          parsed = true;
        } catch {
          parsed = false;
        }
        if (!cancelled) {
          // Only a well-formed JSON { ready: boolean } is the app's own
          // readiness verdict (e.g. 200 {ready:true} / 503 {ready:false}).
          // Any other outcome — a non-OK proxy/upstream failure, an
          // unparsable body, or a body without a readiness claim — is
          // reported as offline.
          const validVerdict =
            parsed &&
            typeof body === "object" &&
            body !== null &&
            typeof (body as { ready?: unknown }).ready === "boolean";
          if (validVerdict) {
            const ready = (body as { ready: boolean }).ready;
            const rawBuild = (body as { build?: unknown }).build;
            if (typeof rawBuild === "object" && rawBuild !== null) {
              const version = (rawBuild as { version?: unknown }).version;
              const sha = (rawBuild as { sha?: unknown }).sha;
              if (typeof version === "string" && typeof sha === "string" && version.length > 0 && sha.length > 0) {
                setCachedBuild({ version, sha });
              }
            }
            setState(ready && response.ok ? "ready" : "not-ready");
          } else {
            setState("offline");
          }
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
      data-testid="shell-health"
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

export function DemoEntry({
  locale,
  user,
  accountStatus,
  pageEnded,
  refresh,
  go,
}: {
  locale: Locale;
  user: ShellUser | null;
  accountStatus: AccountStatus;
  pageEnded: boolean;
  refresh: () => void;
  go: (href: string) => void;
}) {
  const [available, setAvailable] = useState(false);
  const [entering, setEntering] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (user !== null || pageEnded || accountStatus !== "unavailable") {
      return;
    }
    const controller = new AbortController();
    getDemoStatus(controller.signal)
      .then((isAvailable) => setAvailable(isAvailable))
      .catch(() => setAvailable(false));
    return () => controller.abort();
  }, [user, accountStatus, pageEnded]);

  if (user !== null || pageEnded || accountStatus !== "unavailable" || !available) {
    return null;
  }

  const enter = async () => {
    if (entering) {
      return;
    }
    setFailed(false);
    setEntering(true);
    try {
      await createDemoSession();
      refresh();
      go(localePath(locale, "/"));
    } catch {
      setFailed(true);
      setEntering(false);
    }
  };

  return (
    <div
      data-testid="demo-entry"
      className="grid gap-2 rounded-lg border border-border bg-card p-4"
    >
      <p className="text-sm font-medium">{demoCopyFor(locale, "demo.entry.title")}</p>
      <p className="text-sm text-muted-foreground">{demoCopyFor(locale, "demo.entry.lede")}</p>
      {failed ? (
        <p role="alert" className="text-sm text-destructive">
          {demoCopyFor(locale, "demo.entry.error")}
        </p>
      ) : null}
      <div>
        <button
          type="button"
          className="control"
          disabled={entering}
          onClick={() => {
            void enter();
          }}
        >
          {entering
            ? demoCopyFor(locale, "demo.entry.entering")
            : failed
              ? demoCopyFor(locale, "demo.entry.retry")
              : demoCopyFor(locale, "demo.entry.cta")}
        </button>
      </div>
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


function PaletteControl({ locale, palette, onChoose }: { locale: Locale; palette: Palette; onChoose: (palette: Palette) => void }) {
  const options: { id: Palette; labelKey: MessageKey; titleKey: MessageKey }[] = [
    { id: "oat", labelKey: "theme.oat", titleKey: "theme.oatTitle" },
    { id: "espresso", labelKey: "theme.espresso", titleKey: "theme.espressoTitle" },
  ];
  return (
    <div className="shell-theme" role="group" aria-label={t(locale, "theme.paletteGroup")}>
      {options.map(({ id, labelKey, titleKey }) => {
        const label = t(locale, labelKey);
        return (
          <button key={id} type="button" className="control shell-theme-option" aria-label={label} aria-pressed={palette === id} title={t(locale, titleKey)} onClick={() => onChoose(id)}>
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
  railCollapsed = false,
}: {
  locale: Locale;
  items: NavigationItem[];
  pathname: string;
  onNavigate: (href: string) => void;
  railCollapsed?: boolean;
}) {
  const [folded, setFolded] = useState<Set<NavigationGroupId>>(() => {
    const next = new Set<NavigationGroupId>();
    for (const group of NAVIGATION_GROUPS) {
      const holdsActive = items.some(
        (item) => item.group === group.id && isActivePath(item, pathname),
      );
      if (!group.defaultExpanded && !holdsActive) {
        next.add(group.id);
      }
    }
    return next;
  });

  const toggleGroup = (id: NavigationGroupId) => {
    setFolded((current) => {
      const next = new Set(current);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const groups = NAVIGATION_GROUPS.map((group) => ({
    group,
    items: items.filter((item) => item.group === group.id),
  })).filter((entry) => entry.items.length > 0);

  return (
    <nav aria-label={t(locale, "nav.primary")} className="shell-nav">
      {groups.map(({ group, items: groupItems }) => {
        const expanded = railCollapsed || !folded.has(group.id);
        const label = t(locale, group.labelKey);
        const panelId = `shell-nav-group-${group.id}`;
        return (
          <div key={group.id} className="shell-nav-group" data-collapsed={!expanded}>
            {railCollapsed ? null : (
              <button
                type="button"
                className="control shell-nav-group-header"
                aria-expanded={expanded}
                aria-controls={panelId}
                title={label}
                onClick={() => toggleGroup(group.id)}
              >
                <span className="shell-nav-group-label">{label}</span>
                <ChevronDown className="shell-nav-group-chevron" aria-hidden />
              </button>
            )}
            <ul id={panelId} className="shell-nav-list" hidden={!expanded}>
              {groupItems.map((item) => {
                const Icon = item.icon;
                const itemLabel = t(locale, item.labelKey);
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
                          <span className="shell-nav-label">{itemLabel}</span>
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
                      title={itemLabel}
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
                        <span className="shell-nav-label">{itemLabel}</span>
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
    </nav>
  );
}


function BuildFooter({ locale }: { locale: Locale }) {
  const build = useSyncExternalStore(
    (listener) => {
      buildListeners.add(listener);
      return () => buildListeners.delete(listener);
    },
    () => cachedBuild,
    () => null,
  );

  if (!build) return null;
  const short = build.sha === "dev" ? "dev" : build.sha.slice(0, 7);
  const href = `https://github.com/sipyourdrink-ltd/hireex/tree/${build.sha}`;
  return (
    <a data-testid="shell-build-footer" className="shell-build-footer" href={href} target="_blank" rel="noopener noreferrer" title={t(locale, "shell.build")}>
      GH · {build.version} · {short}
    </a>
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
  const palette = useSyncExternalStore(
    paletteStore.subscribe,
    paletteStore.get,
    useCallback(() => "oat" as Palette, []),
  );
  const railState = useSyncExternalStore(
    railStore.subscribe,
    railStore.get,
    useCallback(() => "expanded" as const, []),
  );
  const collapsed = railState === "collapsed";
  const locale: Locale = localeFromPath(activePath);

  const experience = useExperience();
  const items = useMemo(() => navigationFor(user), [user]);
  const [allToolsOpen, setAllToolsOpen] = useState(false);
  const guidedMode = experience.mode === "guided" && !experience.isError;
  const primaryStepIds = new Set(["today", "ingest", "score", "triage"]);
  const guidedPrimaryItems = items.filter((item) => primaryStepIds.has(item.id));
  const guidedAllToolsItems = items.filter((item) => !primaryStepIds.has(item.id));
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
    applyPalette(readStored(PALETTE_STORAGE_KEY, ["oat", "espresso"] as const) ?? "oat");
  }, [theme, palette]);

  useEffect(() => {
    applyLocale(locale);
  }, [locale]);

  const toggleRail = useCallback(() => {
    railStore.set(collapsed ? "expanded" : "collapsed");
  }, [collapsed]);

  const choosePalette = (next: Palette) => {
    paletteStore.set(next);
    applyPalette(next);
  };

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
                {guidedMode ? (
                  <div className="grid gap-3">
                    <Navigation locale={locale} items={guidedPrimaryItems} pathname={activePath} onNavigate={drawerNavigation} />
                    <section data-testid="all-tools">
                      <button type="button" className="control shell-nav-group-header" aria-expanded={allToolsOpen} aria-controls="all-tools-drawer-panel" onClick={() => setAllToolsOpen((open) => !open)}>
                        <span className="shell-nav-group-label">{experienceCopy(locale, "experience.allTools")}</span>
                      </button>
                      {allToolsOpen ? (
                        <div id="all-tools-drawer-panel" className="grid gap-3">
                          <Navigation locale={locale} items={guidedAllToolsItems} pathname={activePath} onNavigate={drawerNavigation} />
                        </div>
                      ) : null}
                    </section>
                  </div>
                ) : (
                  <Navigation locale={locale} items={items} pathname={activePath} onNavigate={drawerNavigation} />
                )}
                <p className="shell-drawer-note">{t(locale, "nav.drawerNote")}</p>
              </DialogContent>
            </Dialog>
            <Link className="shell-brand" href={localePath(locale, "/")}>
              <span className="shell-brand-name">{t(locale, "app.name")}</span>
            </Link>
          </div>
          <div className="shell-header-pipeline">
            <PipelinePlayer locale={locale} />
          </div>
          <div className="shell-header-actions">
            <HealthIndicator locale={locale} />
            <ThemeControl locale={locale} theme={theme} onChoose={chooseTheme} />
            <PaletteControl locale={locale} palette={palette} onChoose={choosePalette} />
            <button
              type="button"
              className="control shell-icon-button"
              aria-label={t(locale, "palette.search")}
              title={t(locale, "palette.search")}
              onClick={() => setPaletteOpen(true)}
            >
              <Search className="size-4" aria-hidden />
            </button>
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
            <Link
              href={localePath(locale, "/notifications")}
              className="control shell-icon-button"
              aria-label={t(locale, "shell.notifications")}
              title={t(locale, "shell.notificationsTitle")}
            >
              <Bell className="size-4" aria-hidden />
            </Link>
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
        <aside className="app-rail shell-desktop-only" data-testid="app-rail" data-collapsed={collapsed} data-experience-mode={experience.mode}>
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
            {guidedMode ? (
              <div className="grid gap-3">
                <Navigation
                  locale={locale}
                  items={guidedPrimaryItems}
                  pathname={activePath}
                  onNavigate={go}
                  railCollapsed={collapsed}
                />
                <section data-testid="all-tools">
                  <button
                    type="button"
                    className="control shell-nav-group-header"
                    aria-expanded={allToolsOpen}
                    aria-controls="all-tools-panel"
                    onClick={() => setAllToolsOpen((open) => !open)}
                  >
                    <span className="shell-nav-group-label">{experienceCopy(locale, "experience.allTools")}</span>
                  </button>
                  {allToolsOpen ? (
                    <div id="all-tools-panel" className="grid gap-3">
                      <p className="text-xs text-muted-foreground">{experienceCopy(locale, "experience.allToolsLede")}</p>
                      <Navigation
                        locale={locale}
                        items={guidedAllToolsItems}
                        pathname={activePath}
                        onNavigate={go}
                        railCollapsed={collapsed}
                      />
                    </div>
                  ) : null}
                </section>
              </div>
            ) : (
              <Navigation
                locale={locale}
                items={items}
                pathname={activePath}
                onNavigate={go}
                railCollapsed={collapsed}
              />
            )}
          </div>
          {experience.mode === "power" && !experience.isError ? (
            <div data-testid="power-tools" className="grid gap-2">
              <p className="text-sm font-medium">{experienceCopy(locale, "experience.power.title")}</p>
              <p className="text-xs text-muted-foreground">{experienceCopy(locale, "experience.power.lede")}</p>
              <Navigation locale={locale} items={items.filter((item) => ["stats", "operator", "data"].includes(item.id))} pathname={activePath} onNavigate={go} railCollapsed={collapsed} />
            </div>
          ) : null}
          {experience.isError ? (
            <p role="alert" className="text-xs text-destructive">{experienceCopy(locale, "experience.sync.error")}</p>
          ) : null}
          <BuildFooter locale={locale} />
        </aside>

        <main id="main-content" tabIndex={-1} className="shell-main">
          <DemoEntry
            locale={locale}
            user={user}
            accountStatus={accountStatus}
            pageEnded={experience.isError}
            refresh={() => router.refresh()}
            go={go}
          />
          {children}
        </main>
      </div>
    </div>
  );
}
