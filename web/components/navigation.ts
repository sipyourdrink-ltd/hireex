import {
  BriefcaseBusiness,
  CalendarDays,
  ChartNoAxesColumn,
  ClipboardList,
  Compass,
  Settings,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

export { SHELL_STORAGE_KEYS } from "@/lib/shell-storage";

export type Role = "owner" | "member";

export type ShellUser = {
  role: Role;
};

export type NavigationId =
  | "today"
  | "jobs"
  | "applications"
  | "discovery"
  | "insights"
  | "settings"
  | "admin";

export type NavigationItem = {
  id: NavigationId;
  href: string;
  label: string;
  icon: LucideIcon;
  available: boolean;
  unavailableReason?: string;
  adminOnly: boolean;
  shortcut: string;
};

const UNAVAILABLE = "Not available in this build";

/**
 * Canonical routes in product order. Only a route that renders a real screen is
 * marked available; everything else stays a visible, disabled item carrying the
 * reason it cannot be opened instead of a link that would 404.
 */
export const NAVIGATION: readonly NavigationItem[] = [
  {
    id: "today",
    href: "/",
    label: "Today",
    icon: CalendarDays,
    available: true,
    adminOnly: false,
    shortcut: "g o",
  },
  {
    id: "jobs",
    href: "/jobs",
    label: "Jobs",
    icon: BriefcaseBusiness,
    available: false,
    unavailableReason: UNAVAILABLE,
    adminOnly: false,
    shortcut: "g j",
  },
  {
    id: "applications",
    href: "/applications",
    label: "Applications",
    icon: ClipboardList,
    available: false,
    unavailableReason: UNAVAILABLE,
    adminOnly: false,
    shortcut: "g a",
  },
  {
    id: "discovery",
    href: "/discovery",
    label: "Discovery",
    icon: Compass,
    available: false,
    unavailableReason: UNAVAILABLE,
    adminOnly: false,
    shortcut: "g d",
  },
  {
    id: "insights",
    href: "/insights",
    label: "Insights",
    icon: ChartNoAxesColumn,
    available: false,
    unavailableReason: UNAVAILABLE,
    adminOnly: false,
    shortcut: "g i",
  },
  {
    id: "settings",
    href: "/settings",
    label: "Settings",
    icon: Settings,
    available: false,
    unavailableReason: UNAVAILABLE,
    adminOnly: false,
    shortcut: "g s",
  },
  {
    id: "admin",
    href: "/admin",
    label: "Administration",
    icon: ShieldCheck,
    available: false,
    unavailableReason: UNAVAILABLE,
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
  label: string;
};

/**
 * Keyboard destinations derived from routes that actually render. Shortcut
 * metadata on an unavailable route never becomes a working mapping.
 */
export function navigationShortcuts(user: ShellUser | null): NavigationShortcut[] {
  return navigationFor(user)
    .filter((item) => item.available)
    .map((item) => ({ chord: item.shortcut, href: item.href, label: item.label }));
}

/** Keyboard chords are labels, not authorization; single-token chords are safe. */
export function shortcutTokens(chord: string): string[] {
  return chord.trim().split(/\s+/).filter(Boolean);
}

export function isActivePath(item: NavigationItem, pathname: string): boolean {
  if (!item.available) {
    return false;
  }
  if (item.href === "/") {
    return pathname === "/";
  }
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}
