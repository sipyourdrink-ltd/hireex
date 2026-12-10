import {
  Bell,
  Bot,
  BriefcaseBusiness,
  CalendarDays,
  Database,
  ChartNoAxesColumn,
  Settings,
  ShieldCheck,
  UserRound,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import { stripLocalePrefix, type MessageKey } from "@/i18n";

export { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";

export type Role = "owner" | "member";

export type ShellUser = {
  id?: string;
  role: Role;
};

export type NavigationId =
  | "today"
  | "jobs"
  | "discovery"
  | "agent"
  | "insights"
  | "ingest"
  | "score"
  | "notifications"
  | "data"
  | "account"
  | "operator"
  | "settings"
  | "admin";

export type NavigationGroupId = "today" | "work" | "discover" | "insights" | "account";

export type NavigationGroup = {
  id: NavigationGroupId;
  labelKey: MessageKey;
  /** Single destinations are direct links. Multiple destinations can fold together. */
  defaultExpanded: boolean;
};

export type NavigationItem = {
  id: NavigationId;
  href: string;
  labelKey: MessageKey;
  icon: LucideIcon;
  available: boolean;
  reasonKey?: MessageKey;
  adminOnly: boolean;
  shortcut: string;
  group: NavigationGroupId;
};

export const NAVIGATION_GROUPS: readonly NavigationGroup[] = [
  { id: "today", labelKey: "nav.group.today", defaultExpanded: true },
  { id: "work", labelKey: "nav.group.work", defaultExpanded: true },
  { id: "discover", labelKey: "nav.group.discover", defaultExpanded: true },
  { id: "insights", labelKey: "nav.group.insights", defaultExpanded: true },
  { id: "account", labelKey: "nav.group.account", defaultExpanded: true },
];

/**
 * Canonical routes in product order. Only a route that renders a real screen is
 * marked available; everything else stays a visible, disabled item carrying the
 * reason it cannot be opened instead of a link that would 404. Labels are
 * catalog keys so the shell renders them in the active locale.
 */
export const NAVIGATION: readonly NavigationItem[] = [
  {
    id: "today",
    href: "/",
    labelKey: "nav.today",
    icon: CalendarDays,
    available: true,
    adminOnly: false,
    shortcut: "g o",
    group: "today",
  },
  {
    id: "jobs",
    href: "/jobs",
    labelKey: "nav.jobs",
    icon: BriefcaseBusiness,
    available: true,
    adminOnly: false,
    shortcut: "g j",
    group: "work",
  },
  {
    id: "agent",
    href: "/agent",
    labelKey: "nav.agent",
    icon: Bot,
    available: true,
    adminOnly: false,
    shortcut: "g e",
    group: "discover",
  },
  {
    id: "insights",
    href: "/stats",
    labelKey: "nav.insights",
    icon: ChartNoAxesColumn,
    available: true,
    adminOnly: false,
    shortcut: "g i",
    group: "insights",
  },
  {
    id: "notifications",
    href: "/notifications",
    labelKey: "nav.notifications",
    icon: Bell,
    available: true,
    adminOnly: false,
    shortcut: "g b",
    group: "insights",
  },
  {
    id: "settings",
    href: "/settings",
    labelKey: "nav.settings",
    icon: Settings,
    available: true,
    adminOnly: false,
    shortcut: "g s",
    group: "account",
  },
  {
    id: "data",
    href: "/data",
    labelKey: "nav.data",
    icon: Database,
    available: true,
    adminOnly: false,
    shortcut: "g p",
    group: "account",
  },
  {
    id: "account",
    href: "/account",
    labelKey: "nav.account",
    icon: UserRound,
    available: true,
    adminOnly: false,
    shortcut: "g u",
    group: "account",
  },
  {
    id: "operator",
    href: "/operator",
    labelKey: "nav.operator",
    icon: Wrench,
    available: true,
    adminOnly: true,
    shortcut: "g r",
    group: "account",
  },
  {
    id: "admin",
    href: "/admin",
    labelKey: "nav.admin",
    icon: ShieldCheck,
    available: true,
    adminOnly: true,
    shortcut: "g m",
    group: "account",
  },
];

/**
 * Navigation in product order, with administrator items withheld from members.
 * This is presentation only: the server remains the authorization authority.
 */
export function navigationFor(user: ShellUser | null): NavigationItem[] {
  if (!user) {
    return NAVIGATION.filter((item) => !item.adminOnly);
  }
  return NAVIGATION.filter((item) => !item.adminOnly || user.role === "owner");
}

export type NavigationShortcut = {
  chord: string;
  href: string;
  labelKey: MessageKey;
};

/**
 * Legacy page destinations remain keyboard-addressable after consolidating
 * the rail into one Jobs workbench and one Agent center. These targets are
 * merged into the live shortcut map without duplicating its canonical chords.
 */
export const NAVIGATION_SHORTCUT_TARGETS: readonly NavigationShortcut[] = [
  { chord: "g j", href: "/jobs", labelKey: "nav.jobs" },
  { chord: "g t", href: "/triage", labelKey: "nav.triage" },
  { chord: "g a", href: "/applications", labelKey: "nav.applications" },
  { chord: "g d", href: "/discovery", labelKey: "nav.discovery" },
  { chord: "g n", href: "/ingest", labelKey: "nav.ingest" },
  { chord: "g c", href: "/score", labelKey: "nav.score" },
];

/**
 * Keyboard destinations derived from routes that actually render. Shortcut
 * metadata on an unavailable route never becomes a working mapping.
 */
export function navigationShortcuts(user: ShellUser | null): NavigationShortcut[] {
  const canonical = navigationFor(user)
    .filter((item) => item.available)
    .map((item) => ({ chord: item.shortcut, href: item.href, labelKey: item.labelKey }));
  const existing = new Set(canonical.map((item) => item.chord));
  return [
    ...canonical,
    ...NAVIGATION_SHORTCUT_TARGETS.filter((target) => !existing.has(target.chord)),
  ];
}

/** Keyboard chords are labels, not authorization; single-token chords are safe. */
export function shortcutTokens(chord: string): string[] {
  return chord.trim().split(/\s+/).filter(Boolean);
}

export function isActivePath(item: NavigationItem, pathname: string): boolean {
  if (!item.available) {
    return false;
  }
  const path = stripLocalePrefix(pathname);
  if (item.href === "/") {
    return path === "/";
  }
  // Legacy routes render workbench views. Mark one parent link as current.
  if (item.id === "jobs" && ["/triage", "/applications", "/history", "/applied", "/skipped", "/rejected", "/archived"].includes(path)) return true;
  if (item.id === "agent" && ["/discovery", "/ingest", "/score"].includes(path)) return true;
  return path === item.href || path.startsWith(`${item.href}/`);
}
