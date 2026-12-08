"use client";

import { usePathname, useSearchParams } from "next/navigation";

import { JobsWorkbench, type JobView } from "@/components/jobs-page";
import { jobText } from "@/components/job-drawer";
import { localePath, stripLocalePrefix, type Locale } from "@/i18n";

/**
 * The former card-based Applications surface is now the status/history filter
 * views of the one Jobs data-grid workbench: the same JobsTable, the same
 * drawer, plus saved views and private note editing inside the workbench.
 * Legacy aliases (/applied, /skipped, /rejected, /archived, /history) resolve to
 * the same filter views instead of a separate implementation.
 */

export const APPLICATION_STATUSES = [
  "next",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
  "archived",
] as const;

export type ApplicationStatus = (typeof APPLICATION_STATUSES)[number];

const ALIAS_STATUSES = ["applied", "skipped", "rejected", "archived"] as const;
const HISTORY_STATUSES = ["applied", "skipped", "rejected", "archived"] as const;

export function isApplicationStatus(value: unknown): value is ApplicationStatus {
  return (
    typeof value === "string" &&
    (APPLICATION_STATUSES as readonly string[]).includes(value)
  );
}

function isAliasStatus(
  value: string,
): value is "applied" | "skipped" | "rejected" | "archived" {
  return (ALIAS_STATUSES as readonly string[]).includes(value);
}

function isHistoryStatus(
  value: unknown,
): value is "applied" | "skipped" | "rejected" | "archived" {
  return (
    typeof value === "string" &&
    (HISTORY_STATUSES as readonly string[]).includes(value)
  );
}

/**
 * Resolve one of the legal application/history URLs into a status tab.
 *
 * Only `/applied`, `/skipped`, `/rejected`, and `/archived` are path aliases.
 * `next`/`interview`/`offer` are exposed only through `/applications?tab=`.
 * Unknown history statuses fall back to `applied`; an unknown surface falls
 * back to the open `next` queue.
 */
export function resolveApplicationsStatus(pathname: string): ApplicationStatus {
  const url = new URL(String(pathname), "http://localhost");
  const segments = stripLocalePrefix(url.pathname).split("/").filter(Boolean);
  if (segments.length !== 1) {
    return "next";
  }
  const [segment] = segments;
  if (isAliasStatus(segment)) {
    return segment;
  }
  if (segment === "applications") {
    const tab = url.searchParams.get("tab");
    return isApplicationStatus(tab) ? tab : "next";
  }
  if (segment === "history") {
    const status = url.searchParams.get("status");
    return isHistoryStatus(status) ? status : "applied";
  }
  return "next";
}

export function applicationsHref(locale: Locale, status: ApplicationStatus): string {
  return localePath(
    locale,
    status === "next" ? "/applications" : `/applications?tab=${status}`,
  );
}

export type ApplicationsProps = {
  locale: Locale;
  status: ApplicationStatus | string;
  /** Raw URL query (without `?`) supplied by the route; kept for compatibility. */
  query?: string;
  onNavigate?: (href: string) => void;
  pageSize?: number;
};

const EN_COPY = {
  title: "Applications",
  loading: "Loading applications",
  titleKey: "applications.title" as const,
  loadingKey: "applications.loading" as const,
};

/** Retained so the catalog completeness test keeps pinning every legacy key. */
export const APPLICATIONS_MESSAGE_KEYS: Record<string, string> = {
  title: "applications.title",
  lede: "applications.lede",
  statusLabel: "applications.statusLabel",
  tabNext: "applications.tab.next",
  tabApplied: "applications.tab.applied",
  tabInterview: "applications.tab.interview",
  tabOffer: "applications.tab.offer",
  tabRejected: "applications.tab.rejected",
  tabSkipped: "applications.tab.skipped",
  tabArchived: "applications.tab.archived",
  searchLabel: "applications.searchLabel",
  search: "applications.search",
  viewName: "applications.viewName",
  saveView: "applications.saveView",
  savedViews: "applications.savedViews",
  noSavedViews: "applications.noSavedViews",
  apply: "applications.apply",
  deleteView: "applications.deleteView",
  loading: "applications.loading",
  empty: "applications.empty",
  error: "applications.error",
  retry: "applications.retry",
  editNote: "applications.editNote",
  noteLabel: "applications.noteLabel",
  noteHint: "applications.noteHint",
  reasonLabel: "applications.reasonLabel",
  saveNote: "applications.saveNote",
  cancelNote: "applications.cancelNote",
  noteError: "applications.noteError",
  savedViewsError: "applications.savedViewsError",
  saveViewError: "applications.saveViewError",
  deleteViewError: "applications.deleteViewError",
  openOriginal: "applications.openOriginal",
  archivedBadge: "applications.archivedBadge",
  actionOpen: "applications.action.open",
  actionSaved: "applications.action.saved",
};

const STATUS_TO_VIEW: Record<ApplicationStatus, JobView> = {
  next: "review",
  applied: "applied",
  interview: "interview",
  offer: "offer",
  rejected: "rejected",
  skipped: "skipped",
  archived: "archived",
};

export function Applications({
  locale,
  status,
  pageSize = 20,
}: ApplicationsProps) {
  const resolved = isApplicationStatus(status) ? status : "next";
  return (
    <JobsWorkbench
      locale={locale}
      basePath="/applications"
      initialView={STATUS_TO_VIEW[resolved]}
      rootPath="/jobs"
      pageSize={pageSize}
    />
  );
}

/**
 * Loading shell for status surfaces. The heading keeps the legacy
 * "Applications" title; the body reuses the shared jobs loading copy.
 */
export function ApplicationsLoading({ locale }: { locale: Locale }) {
  return (
    <section className="shell-page" aria-busy="true" aria-live="polite">
      <h1>{jobText(locale, EN_COPY.titleKey)}</h1>
      <p role="status">{jobText(locale, EN_COPY.loadingKey)}</p>
    </section>
  );
}

/**
 * Client resolver for thin history/applications wrappers. `useSearchParams`
 * keeps the static page prerenderable inside the wrapper's Suspense boundary.
 * The current path is read at runtime so /applied, /skipped, /rejected,
 * /archived and /history all keep their own URLs while rendering the shared
 * workbench with the matching filter view.
 */
export function ApplicationsRoute({ locale }: { locale: Locale }) {
  const pathname = usePathname() ?? "/applications";
  const searchParams = useSearchParams();
  const suffix = searchParams?.toString() ?? "";
  const status = resolveApplicationsStatus(`${pathname}${suffix ? `?${suffix}` : ""}`);
  return <Applications locale={locale} status={status} query={suffix} />;
}
