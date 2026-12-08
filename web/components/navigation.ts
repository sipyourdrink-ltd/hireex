import {
  Bell,
  Bot,
  BriefcaseBusiness,
  CalendarDays,
  Database,
  Gauge,
  Inbox,
  ListChecks,
  ChartNoAxesColumn,
  ClipboardList,
  Compass,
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
  role: Role;
};

export type NavigationId =
  | "today"
  | "triage"
  | "jobs"
  | "applications"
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

export type NavigationItem = {
  id: NavigationId;
  href: string;
  labelKey: MessageKey;
  icon: LucideIcon;
  available: boolean;
  reasonKey?: MessageKey;
  adminOnly: boolean;
  shortcut: string;
};

const UNAVAILABLE: MessageKey = "nav.unavailable";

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
  },
  {
    id: "triage",
    href: "/triage",
    labelKey: "nav.triage",
    icon: ListChecks,
    available: true,
    adminOnly: false,
    shortcut: "g t",
  },
  {
    id: "jobs",
    href: "/jobs",
    labelKey: "nav.jobs",
    icon: BriefcaseBusiness,
    available: true,
    adminOnly: false,
    shortcut: "g j",
  },
  {
    id: "applications",
    href: "/applications",
    labelKey: "nav.applications",
    icon: ClipboardList,
    available: true,
    adminOnly: false,
    shortcut: "g a",
  },
  {
    id: "discovery",
    href: "/discovery",
    labelKey: "nav.discovery",
    icon: Compass,
    available: true,
    adminOnly: false,
    shortcut: "g d",
  },
  {
    id: "agent",
    href: "/agent",
    labelKey: "nav.agent",
    icon: Bot,
    available: true,
    adminOnly: false,
    shortcut: "g e",
  },
  {
    id: "insights",
    href: "/stats",
    labelKey: "nav.insights",
    icon: ChartNoAxesColumn,
    available: true,
    adminOnly: false,
    shortcut: "g i",
  },
  {
    id: "ingest",
    href: "/ingest",
    labelKey: "nav.ingest",
    icon: Inbox,
    available: true,
    adminOnly: false,
    shortcut: "g n",
  },
  {
    id: "score",
    href: "/score",
    labelKey: "nav.score",
    icon: Gauge,
    available: true,
    adminOnly: false,
    shortcut: "g c",
  },
  {
    id: "notifications",
    href: "/notifications",
    labelKey: "nav.notifications",
    icon: Bell,
    available: true,
    adminOnly: false,
    shortcut: "g b",
  },
  {
    id: "data",
    href: "/data",
    labelKey: "nav.data",
    icon: Database,
    available: true,
    adminOnly: false,
    shortcut: "g p",
  },
  {
    id: "account",
    href: "/account",
    labelKey: "nav.account",
    icon: UserRound,
    available: true,
    adminOnly: false,
    shortcut: "g u",
  },
  {
    id: "operator",
    href: "/operator",
    labelKey: "nav.operator",
    icon: Wrench,
    available: true,
    adminOnly: true,
    shortcut: "g r",
  },
  {
    id: "settings",
    href: "/settings",
    labelKey: "nav.settings",
    icon: Settings,
    available: true,
    adminOnly: false,
    shortcut: "g s",
  },
  {
    id: "admin",
    href: "/admin",
    labelKey: "nav.admin",
    icon: ShieldCheck,
    available: false,
    reasonKey: UNAVAILABLE,
    adminOnly: true,
    shortcut: "g m",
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
 * Keyboard destinations derived from routes that actually render. Shortcut
 * metadata on an unavailable route never becomes a working mapping.
 */
export function navigationShortcuts(user: ShellUser | null): NavigationShortcut[] {
  return navigationFor(user)
    .filter((item) => item.available)
    .map((item) => ({ chord: item.shortcut, href: item.href, labelKey: item.labelKey }));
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
  return path === item.href || path.startsWith(`${item.href}/`);
}
