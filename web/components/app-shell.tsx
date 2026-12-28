"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
  type ComponentProps,
  type ReactNode,
} from "react";
import {
  Bell,
  CircleAlert,
  ChevronDown,
  CircleCheck,
  CloudOff,
  Download,
  House,
  LoaderCircle,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Sun,
  Monitor,
  UserRound,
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
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { shellCopy } from "@/lib/shell-refinement";
import { useDemoMode } from "@/lib/use-demo-mode";
import { NativeSelect } from "@/components/ui/native-select";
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
import { createDemoSession, getDemoStatus, openDemoPage } from "@/lib/demo-client";
import { demoCopyFor } from "@/lib/demo-copy";
import aboutCopy from "@/messages/lanes/about.json";
import { DemoLocalRegistry } from "@/components/local-registry";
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
  demoLanding?: "demo" | "signed-out";
  showPipeline?: boolean;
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
  const label = state === "ready" ? shellCopy(locale).apiReady : `API · ${t(locale, copy.labelKey)}`;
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
    >
      <Popover>
        <PopoverTrigger asChild>
          <Button type="button" variant="ghost" className="shell-health-button" aria-label={label}>
            <StatusIcon className={`size-4 shell-health-icon shell-health-icon--${state}`} aria-hidden />
            <span className="shell-health-label">{label}</span>
          </Button>
        </PopoverTrigger>
        <PopoverContent className="shell-popover" collisionPadding={12} aria-label={label}>
          <strong>{label}</strong>
          <p>{detail}</p>
          {checkedAt !== null && relativeTime !== null && checkedIso !== null ? (
            <time dateTime={checkedIso} className="shell-checked">
              {t(locale, "health.checkedAt", { relative: relativeTime })} ·{" "}
              {formatDate(locale, checkedAt, { dateStyle: "medium", timeStyle: "medium" })}
            </time>
          ) : null}
        </PopoverContent>
      </Popover>
    </div>
  );
}

type DemoAvailability = "checking" | "available" | "unavailable";

function useDemoAvailability(eligible: boolean): DemoAvailability {
  const [availability, setAvailability] = useState<DemoAvailability>("checking");
  if (!eligible && availability !== "checking") setAvailability("checking");
  useEffect(() => {
    if (!eligible) return;
    const controller = new AbortController();
    getDemoStatus(controller.signal)
      .then((value) => { if (!controller.signal.aborted) setAvailability(value ? "available" : "unavailable"); })
      .catch(() => { if (!controller.signal.aborted) setAvailability("unavailable"); });
    return () => controller.abort();
  }, [eligible]);
  return eligible ? availability : "checking";
}

export function DemoJobCheckLink({ locale }: { locale: Locale }) {
  return (
    <Button asChild variant="link" className="min-h-11 max-w-full whitespace-normal text-start underline">
      <a href={`https://hireex.ai/check/${locale === "en" ? "" : locale}`}>
        {demoCopyFor(locale, "demo.entry.jobCheck")}
      </a>
    </Button>
  );
}

function DemoEntry({ locale, standalone = false }: { locale: Locale; standalone?: boolean }) {
  const [entering, setEntering] = useState(false);
  const [failed, setFailed] = useState(false);
  const Heading = standalone ? "h1" : "h2";

  const enter = async () => {
    if (entering) {
      return;
    }
    setFailed(false);
    setEntering(true);
    try {
      await createDemoSession();
      openDemoPage(localePath(locale, "/jobs"));
    } catch {
      setFailed(true);
      setEntering(false);
    }
  };

  return (
    <div
      data-testid={standalone ? "home-demo-entry" : "demo-entry"}
      className="grid gap-2 rounded-lg border border-border bg-card p-4"
    >
      <Heading className="text-lg font-semibold">{demoCopyFor(locale, "demo.entry.title")}</Heading>
      <p className="text-sm text-muted-foreground">{demoCopyFor(locale, "demo.entry.lede")}</p>
      <Link href={localePath(locale, "/legal/demo")} className="w-fit text-sm underline">
        {demoCopyFor(locale, "demo.entry.notice")}
      </Link>
      {failed ? (
        <p role="alert" className="text-sm text-destructive">
          {demoCopyFor(locale, "demo.entry.error")}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-2">
        <Button variant="outline"
          type="button"
          className="min-h-11"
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
        </Button>
        {failed ? <DemoJobCheckLink locale={locale} /> : null}
      </div>
    </div>
  );
}

function AboutLink({ locale, ...props }: { locale: Locale } & Omit<ComponentProps<typeof Link>, "href">) {
  return (
    <Link {...props} href={localePath(locale, "/about")}>
      {aboutCopy[locale].link}
    </Link>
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
          <Button variant="ghost"
            key={id}
            type="button"
            className="shell-theme-option aria-pressed:border-border aria-pressed:bg-background aria-pressed:text-foreground"
            aria-label={label}
            aria-pressed={theme === id}
            title={t(locale, titleKey)}
            onClick={() => onChoose(id)}
          >
            <Icon className="size-4" aria-hidden />
            <span className="shell-theme-label">{label}</span>
          </Button>
        );
      })}
    </div>
  );
}


function PaletteControl({
  locale,
  palette,
  onChoose,
}: {
  locale: Locale;
  palette: Palette;
  onChoose: (palette: Palette) => void;
}) {
  const options: { id: Palette; labelKey: MessageKey; titleKey: MessageKey }[] = [
    { id: "oat", labelKey: "theme.oat", titleKey: "theme.oatTitle" },
    { id: "espresso", labelKey: "theme.espresso", titleKey: "theme.espressoTitle" },
  ];

  return (
    <div className="shell-theme" role="group" aria-label={t(locale, "theme.paletteGroup")}>
      {options.map(({ id, labelKey, titleKey }) => {
        const label = t(locale, labelKey);
        return (
          <Button variant="ghost"
            key={id}
            type="button"
            className="shell-theme-option aria-pressed:border-border aria-pressed:bg-background aria-pressed:text-foreground"
            aria-label={label}
            aria-pressed={palette === id}
            title={t(locale, titleKey)}
            onClick={() => onChoose(id)}
          >
            <span className="shell-theme-label">{label}</span>
          </Button>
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
  const idPrefix = useId();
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
        const single = groupItems.length === 1;
        const expanded = single || railCollapsed || !folded.has(group.id);
        const label = t(locale, group.labelKey);
        const panelId = `${idPrefix}-group-${group.id}`;
        return (
          <div key={group.id} className="shell-nav-group" data-single={single} data-collapsed={!expanded}>
            {single || railCollapsed ? null : (
              <Button variant="ghost"
                type="button"
                className="shell-nav-group-header justify-between text-xs"
                aria-expanded={expanded}
                aria-controls={panelId}
                title={label}
                onClick={() => toggleGroup(group.id)}
              >
                <span className="shell-nav-group-label">{label}</span>
                <ChevronDown className="shell-nav-group-chevron" aria-hidden />
              </Button>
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
                const link = (
                  <Link
                    className="shell-nav-link"
                    href={href}
                    aria-current={active ? "page" : undefined}
                    title={railCollapsed ? undefined : itemLabel}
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
                    {!railCollapsed ? <kbd className="shell-shortcut" dir="ltr" aria-hidden>{item.shortcut}</kbd> : null}
                  </Link>
                );
                return (
                  <li key={item.id} className="shell-nav-item">
                    {railCollapsed ? (
                      <Tooltip>
                        <TooltipTrigger asChild>{link}</TooltipTrigger>
                        <TooltipContent side={locale === "he" ? "left" : "right"} sideOffset={8}>
                          {itemLabel} <kbd dir="ltr">{item.shortcut}</kbd>
                        </TooltipContent>
                      </Tooltip>
                    ) : link}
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


// A static export serves both local installs and the demo. The host is fixed for
// the document, unlike signed-out demo availability, which disappears on entry.
const subscribeToHost = () => () => undefined;

function DemoLinks({ locale, mobile = false }: { locale: Locale; mobile?: boolean }) {
  const publicDemo = useSyncExternalStore(
    subscribeToHost,
    () => window.location.hostname === "demo.hireex.ai",
    () => false,
  );
  if (!publicDemo) return null;

  const home = demoCopyFor(locale, "demo.links.home");
  const install = demoCopyFor(locale, "demo.links.install");
  const hint = demoCopyFor(locale, "demo.links.hint");
  const side = mobile ? "top" : locale === "he" ? "left" : "right";
  return (
    <div className="shell-demo-links">
      <Tooltip>
        <TooltipTrigger asChild>
          <a className="shell-nav-link" href="https://hireex.ai/">
            <House className="shell-nav-icon" aria-hidden />
            <span className="shell-nav-text">{home}</span>
          </a>
        </TooltipTrigger>
        <TooltipContent side={side}>{home}</TooltipContent>
      </Tooltip>
      <Tooltip>
        <TooltipTrigger asChild>
          <a className="shell-nav-link" href="https://hireex.ai/#setup">
            <Download className="shell-nav-icon" aria-hidden />
            <span className="shell-nav-text">
              <span>{install}</span>
              <span className="shell-demo-hint" aria-hidden>{hint}</span>
            </span>
          </a>
        </TooltipTrigger>
        <TooltipContent side={side} collisionPadding={12}>{hint}</TooltipContent>
      </Tooltip>
      {mobile ? <BuildFooter locale={locale} /> : null}
    </div>
  );
}

function BuildFooter({ locale, collapsed = false }: { locale: Locale; collapsed?: boolean }) {
  const build = useSyncExternalStore(
    (listener) => {
      buildListeners.add(listener);
      return () => buildListeners.delete(listener);
    },
    () => cachedBuild,
    () => null,
  );

  // An operator running a changed version points this at their own source.
  const [configured, setConfigured] = useState<string | null>(null);
  const known = build !== null;
  useEffect(() => {
    if (!known) return;
    let live = true;
    fetch(`${API_BASE}/about`, { cache: "no-store", credentials: "same-origin" })
      .then((response) => (response.ok ? response.json() : null))
      .then((about: { source_url?: string; source_url_configured?: boolean } | null) => {
        if (live && about?.source_url_configured && about.source_url) setConfigured(about.source_url);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [known]);

  if (!build) return null;
  const short = build.sha === "dev" ? "dev" : build.sha.slice(0, 7);
  const href = configured ?? (build.sha === "dev"
    ? "https://github.com/sipyourdrink-ltd/hireex"
    : `https://github.com/sipyourdrink-ltd/hireex/tree/${build.sha}`);
  const label = `GH · ${build.version} · ${short}`;
  return (
    <a data-testid="shell-build-footer" className="shell-build-footer" href={href} target="_blank" rel="noopener noreferrer" aria-label={label} title={`${t(locale, "shell.build")}: ${label}`}>
      {collapsed ? "GH" : label}
    </a>
  );
}

export function AppShell({
  user,
  accountStatus = "ready",
  demoLanding,
  showPipeline = true,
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
  const shellRootRef = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLElement>(null);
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
  const demoMode = useDemoMode();
  const publicDemo = useSyncExternalStore(subscribeToHost, () => window.location.hostname === "demo.hireex.ai", () => false);
  const setupPage = /^\/(?:ru\/|he\/)?(?:settings|agent)\/?$/.test(activePath);
  // Signed-out visitors receive 401 from settings even when demo entry is available.
  const demoAvailability = useDemoAvailability(user === null && accountStatus === "unavailable");
  const demoAvailable = demoAvailability === "available";
  const demoChecking = demoLanding === "demo" && demoAvailability === "checking";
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

  // Header groups wrap at their intrinsic width in every locale. Keep the
  // sticky rail below the actual header, including zoom and late font loads.
  useEffect(() => {
    const root = shellRootRef.current;
    const header = headerRef.current;
    if (!root || !header) return;
    const measure = () => {
      root.style.setProperty(
        "--shell-header-height",
        `${Math.ceil(header.getBoundingClientRect().height)}px`,
      );
    };
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(header);
    window.addEventListener("resize", measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, []);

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
      shortcuts.map((item) => ({
        id: `nav-${item.chord}`,
        shortcut: item.chord,
        icon: items.find((route) => route.href === item.href)?.icon,
        label: t(locale, item.labelKey),
        run: () => go(localePath(locale, item.href)),
      })),
    [go, items, locale, shortcuts],
  );

  useEffect(() => {
    let chord: string | null = null;
    let chordTimer: ReturnType<typeof setTimeout> | undefined;

    const handler = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || isEditableTarget(event.target) ||
          (event.target instanceof Element && event.target.closest('[role="dialog"], [role="menu"]'))) {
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

  // On a recognized demo host, give the availability probe time to finish.
  if (demoLanding && (demoAvailable || demoChecking)) {
    return (
      <main id="main-content" className="mx-auto grid min-h-dvh max-w-lg content-center gap-4 p-5">
        <div className="shell-brand-name">{t(locale, "app.name")}</div>
        {demoChecking ? (
          <p role="status" className="text-sm text-muted-foreground">{demoCopyFor(locale, "demo.entry.checking")}</p>
        ) : (
          <>
            <DemoEntry locale={locale} standalone />
            <DemoLocalRegistry locale={locale} />
            <AboutLink locale={locale} className="text-sm underline" />
          </>
        )}
      </main>
    );
  }

  return (
    <TooltipProvider delayDuration={400}>
    <div ref={shellRootRef} className="shell-root">
      <a className="shell-skip-link" href="#main-content">
        {t(locale, "shell.skip")}
      </a>
      <header ref={headerRef} className="shell-header">
        <div className="shell-header-inner">
          <div className="shell-header-start">
            <Dialog open={drawerOpen} onOpenChange={setDrawerOpen}>
              <DialogTrigger asChild>
                <Button variant="outline"
                  type="button"
                  className="shell-icon-button shell-mobile-only"
                  aria-label={t(locale, "shell.openNavigation")}
                  aria-haspopup="dialog"
                  title={t(locale, "shell.openNavigation")}
                >
                  <Menu className="size-4" aria-hidden />
                </Button>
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
                    <Button variant="outline"
                      type="button"
                      className="shell-icon-button"
                      aria-label={t(locale, "shell.closeNavigation")}
                      title={t(locale, "shell.closeNavigation")}
                    >
                      <X className="size-4" aria-hidden />
                    </Button>
                  </DialogClose>
                </div>
                <Navigation key={activePath} locale={locale} items={items} pathname={activePath} onNavigate={drawerNavigation} />
                {items.some((item) => !item.available) ? (
                  <p className="shell-drawer-note">{t(locale, "nav.drawerNote")}</p>
                ) : null}
                <DemoLinks locale={locale} mobile />
              </DialogContent>
            </Dialog>
            <Link className="shell-brand" href={localePath(locale, "/")}>
              <span className="shell-brand-name">{t(locale, "app.name")}</span>
            </Link>
          </div>
          <div className="shell-header-pipeline">
            {showPipeline && demoMode === "regular" && <PipelinePlayer locale={locale} />}
          </div>
          <div className="shell-header-actions">
            <HealthIndicator locale={locale} />
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" type="button" className="shell-icon-button"
                  aria-label={t(locale, "palette.search")}
                  aria-keyshortcuts="Control+K Meta+K"
                  onClick={() => setPaletteOpen(true)}
                >
                  <Search className="size-[18px]" aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent sideOffset={6}>
                {t(locale, "palette.search")} <kbd dir="ltr">{shellCopy(locale).commands}</kbd>
              </TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button asChild variant="ghost" className="shell-icon-button">
                  <Link href={localePath(locale, "/notifications")} aria-label={t(locale, "shell.notifications")}>
                    <Bell className="size-[18px]" aria-hidden />
                  </Link>
                </Button>
              </TooltipTrigger>
              <TooltipContent sideOffset={6}>{t(locale, "shell.notifications")}</TooltipContent>
            </Tooltip>
            <Popover>
              <PopoverTrigger asChild>
                <Button variant="ghost" type="button"
                  className="shell-icon-button shell-profile-button"
                  aria-label={shellCopy(locale).preferences}
                  aria-describedby={experience.isError ? "shell-sync-note" : undefined}
                  title={t(locale, "account.title", { label: accountLabel })}
                  data-testid="account-role"
                  data-role={user?.role ?? "unknown"}
                >
                  <UserRound className="size-[18px]" aria-hidden />
                  <span className="sr-only">{accountLabel}</span>
                  {experience.isError ? <CircleAlert className="shell-sync-icon" aria-hidden /> : null}
                </Button>
              </PopoverTrigger>
              {experience.isError ? (
                <span id="shell-sync-note" hidden>{experienceCopy(locale, "experience.sync.error")}</span>
              ) : null}
              <PopoverContent className="shell-popover shell-preferences" collisionPadding={12}
                align={locale === "he" ? "start" : "end"} aria-label={shellCopy(locale).preferences}>
                <div>
                  <strong>{t(locale, "nav.account")}</strong>
                  <p>{accountLabel}</p>
                </div>
                <label className="shell-language">
                  <span>{t(locale, "shell.language")}</span>
                  <span className="shell-language-field">
                    <NativeSelect
                      className="control shell-language-select"
                      value={locale}
                      onChange={(event) => chooseLocale(event.target.value as Locale)}
                    >
                      {LOCALES.map((option) => (
                        <option key={option.id} value={option.id} lang={option.id}>
                          {t(locale, option.labelKey)}
                        </option>
                      ))}
                    </NativeSelect>
                  </span>
                </label>
                <div>
                  <p>{t(locale, "theme.group")}</p>
                  <ThemeControl locale={locale} theme={theme} onChoose={chooseTheme} />
                  <p>{t(locale, "theme.paletteGroup")}</p>
                  <PaletteControl locale={locale} palette={palette} onChoose={choosePalette} />
                </div>
                {experience.isError ? (
                  <div className="shell-sync-notice">
                    <p role="alert">{experienceCopy(locale, "experience.sync.error")}</p>
                    <Button type="button" variant="ghost" onClick={() => void experience.retry()}>
                      {t(locale, "home.retry")}
                    </Button>
                  </div>
                ) : null}
                <Button asChild variant="ghost" className="justify-start">
                  <Link href={localePath(locale, "/account")}>
                    <UserRound className="size-4" aria-hidden />
                    {t(locale, "nav.account")}
                  </Link>
                </Button>
                <Button asChild variant="ghost" className="justify-start">
                  <AboutLink locale={locale} />
                </Button>
              </PopoverContent>
            </Popover>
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
            <Button variant="outline"
              ref={railToggleRef}
              type="button"
              className="shell-icon-button"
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
            </Button>
          </div>
          <div id="primary-rail-navigation" className="shell-rail-content">
            <Navigation
              key={activePath}
              locale={locale}
              items={items}
              pathname={activePath}
              onNavigate={go}
              railCollapsed={collapsed}
            />
          </div>
          <DemoLinks locale={locale} />
          <BuildFooter locale={locale} collapsed={collapsed} />
        </aside>

        <main id="main-content" tabIndex={-1} className="shell-main">
          {demoAvailable ? <DemoEntry locale={locale} /> : null}
          {setupPage && (publicDemo || demoMode === "demo") ? (
            <section className="shell-page grid gap-4" data-testid="demo-workspace-notice">
              <h1>{demoCopyFor(locale, "demo.entry.title")}</h1>
              <p>{demoCopyFor(locale, "demo.jobs.readOnly")}</p>
              <Link className="underline" href={localePath(locale, "/jobs")}>{t(locale, "nav.jobs")}</Link>
            </section>
          ) : children}
        </main>
      </div>
    </div>
    </TooltipProvider>
  );
}
