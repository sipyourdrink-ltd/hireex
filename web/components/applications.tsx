"use client";

import { usePathname, useSearchParams } from "next/navigation";
import { useState } from "react";

import { JobsWorkbench, type JobView } from "@/components/jobs-page";
import { jobText } from "@/components/job-drawer";
import { localePath, stripLocalePrefix, type Locale, type MessageKey } from "@/i18n";
import {
  compareOffers,
  deleteOfferReview,
  emptyOfferReview,
  outcomeSummary,
  readOfferReview,
  writeOfferReview,
  type OfferInput,
  type OfferReviewState,
} from "@/lib/offer-review";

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

function offerText(
  locale: Locale,
  key: MessageKey,
  values: Record<string, string | number> = {},
): string {
  return jobText(locale, key, values);
}

function worksheetDraft(state: OfferReviewState) {
  return {
    offers: state.offers,
    heldThreads: state.heldThreadIds.join(", "),
    acknowledgements: state.autoAcknowledgementIds.join(", "),
    minutes: String(state.activeMinutes),
  };
}

function threadIds(text: string): string[] {
  return text.split(",").map((id) => id.trim()).filter(Boolean);
}

export function OfferReview({ locale }: { locale: Locale }) {
  const [draft, setDraft] = useState(() => {
    const saved = typeof window === "undefined" ? null : readOfferReview(localStorage);
    return worksheetDraft(saved ?? emptyOfferReview());
  });
  const [notice, setNotice] = useState<"saved" | "deleted" | "invalidMinutes" | "invalidGross" | null>(null);
  const activeMinutes = Number(draft.minutes);
  const validMinutes = draft.minutes !== "" && Number.isFinite(activeMinutes) && activeMinutes >= 0;
  const worksheet: OfferReviewState = {
    offers: draft.offers,
    heldThreadIds: threadIds(draft.heldThreads),
    autoAcknowledgementIds: threadIds(draft.acknowledgements),
    activeMinutes: validMinutes ? activeMinutes : 0,
  };
  const comparison = compareOffers(worksheet.offers);
  const summary = outcomeSummary(worksheet);
  const invalidNotice = notice === "invalidMinutes" || notice === "invalidGross";
  const input = "min-h-11 rounded-md border border-border bg-background px-3 py-2";

  function updateOffer(index: number, change: Partial<OfferInput>) {
    setNotice(null);
    setDraft((current) => ({
      ...current,
      offers: current.offers.map((offer, at) => at === index ? { ...offer, ...change } : offer),
    }));
  }

  function updateDraft(change: Partial<Pick<typeof draft, "heldThreads" | "acknowledgements" | "minutes">>) {
    setNotice(null);
    setDraft((current) => ({ ...current, ...change }));
  }

  function save() {
    if (!validMinutes) {
      setNotice("invalidMinutes");
      return;
    }
    if (worksheet.offers.some(({ amount }) => amount !== null && (!Number.isFinite(amount) || amount < 0))) {
      setNotice("invalidGross");
      return;
    }
    writeOfferReview(localStorage, worksheet);
    setNotice("saved");
  }

  function remove() {
    deleteOfferReview(localStorage);
    setDraft(worksheetDraft(emptyOfferReview()));
    setNotice("deleted");
  }

  return (
    <section aria-label={offerText(locale, "offerReview.title")} className="space-y-5 rounded-xl border p-5">
      <div>
        <h2>{offerText(locale, "offerReview.title")}</h2>
        <p>{offerText(locale, "offerReview.lede")}</p>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {worksheet.offers.map((offer, index) => {
          const suffix = index === 0 ? "A" : "B";
          const monthly = comparison.rows[index].monthly;
          return (
            <fieldset key={offer.id} className="space-y-3 rounded-xl border p-4">
              <legend className="px-1 font-medium">{offer.label}</legend>
              <label className="block space-y-1">
                <span>{offerText(locale, `offerReview.amount${suffix}` as MessageKey)}</span>
                <input className={input} type="number" min="0" step="any" value={offer.amount ?? ""}
                  aria-invalid={notice === "invalidGross" && offer.amount !== null && monthly === null}
                  onChange={(event) => updateOffer(index, {
                    amount: event.target.value === "" ? null : Number(event.target.value),
                  })} />
              </label>
              <label className="block space-y-1">
                <span>{offerText(locale, `offerReview.currency${suffix}` as MessageKey)}</span>
                <input className={input} value={offer.currency} maxLength={3}
                  onChange={(event) => updateOffer(index, { currency: event.target.value.toUpperCase() })} />
              </label>
              <label className="block space-y-1">
                <span>{offerText(locale, `offerReview.period${suffix}` as MessageKey)}</span>
                <select className={input} value={offer.period}
                  onChange={(event) => updateOffer(index, { period: event.target.value as OfferInput["period"] })}>
                  <option value="year">{offerText(locale, "offerReview.year")}</option>
                  <option value="month">{offerText(locale, "offerReview.month")}</option>
                </select>
              </label>
              {monthly !== null && (
                <p data-testid={`offer-monthly-${offer.id}`}>
                  {offerText(locale, "offerReview.monthly")}: {monthly} {offer.currency}
                </p>
              )}
            </fieldset>
          );
        })}
      </div>
      {comparison.status === "mixed_currencies" && (
        <p role="alert">{offerText(locale, "offerReview.mixed")}</p>
      )}
      <div className="grid gap-4 md:grid-cols-3">
        <label className="block space-y-1">
          <span>{offerText(locale, "offerReview.held")}</span>
          <input className={input} value={draft.heldThreads}
            onChange={(event) => updateDraft({ heldThreads: event.target.value })} />
        </label>
        <label className="block space-y-1">
          <span>{offerText(locale, "offerReview.auto")}</span>
          <input className={input} value={draft.acknowledgements}
            onChange={(event) => updateDraft({ acknowledgements: event.target.value })} />
        </label>
        <label className="block space-y-1">
          <span>{offerText(locale, "offerReview.minutes")}</span>
          <input className={input} type="number" min="0" step="any" value={draft.minutes}
            aria-invalid={notice === "invalidMinutes"}
            onChange={(event) => updateDraft({ minutes: event.target.value })} />
        </label>
      </div>
      {worksheet.heldThreadIds.length > 0 && (
        <p>
          {offerText(locale, "offerReview.heldCount", { count: summary.heldConversations })}
          {summary.conversationsPerHour !== null && ` · ${summary.conversationsPerHour}/h`}
        </p>
      )}
      {worksheet.heldThreadIds.length > 0 && validMinutes && summary.reason === "zero_time" && (
        <p>{offerText(locale, "offerReview.zeroTime")}</p>
      )}
      <div className="flex flex-wrap gap-3">
        <button className={input} type="button" onClick={save}>{offerText(locale, "offerReview.save")}</button>
        <button className={input} type="button" onClick={remove}>{offerText(locale, "offerReview.delete")}</button>
      </div>
      {notice && (
        <p role={invalidNotice ? "alert" : "status"}>
          {offerText(locale, `offerReview.${notice}` as MessageKey)}
        </p>
      )}
    </section>
  );
}

export function OfferReviewGate({ locale, status, query = "" }: {
  locale: Locale;
  status: ApplicationStatus | string;
  query?: string;
}) {
  const resolved = isApplicationStatus(status) ? status : "next";
  const view = new URLSearchParams(query).get("view");
  const visible = view === null ? resolved === "offer" : view === "offer";
  return visible ? <OfferReview locale={locale} /> : null;
}

export function Applications({
  locale,
  status,
  query = "",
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
    >
      <OfferReviewGate locale={locale} status={resolved} query={query} />
    </JobsWorkbench>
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
