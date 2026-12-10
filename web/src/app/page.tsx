"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  ExternalLink,
  Search,
  Sparkles,
  ThumbsDown,
} from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { PostingFieldsPanel } from "@/components/posting-fields-panel";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import {
  fetchJobs,
  fetchSources,
  getActionLabel,
  getSourceAttribution,
  postBulkJobAction,
  postFitFeedback,
  postJobAction,
} from "@/lib/api-client";
import { SAMPLE_SOURCES } from "@/lib/sample-data";
import type { JobRow, SourceDescriptor, UserAction } from "@/lib/types";
import { useWorkspace } from "@/lib/workspace-context";

const PAGE_SIZE = 4;

const ACTION_OPTIONS: { value: UserAction; label: string }[] = [
  { value: "next", label: "Shortlisted" },
  { value: "applied", label: "Applied" },
  { value: "interview", label: "Interviewing" },
  { value: "offer", label: "Offer" },
  { value: "rejected", label: "Closed" },
  { value: "skipped", label: "Skipped" },
];

export default function PostingsPage() {
  const {
    filters,
    setFilters,
    hideScores,
    lastVisitIso,
    markVisitedNow,
    jobOverrides,
    updateJobOverride,
    replaceJobOverrides,
    showUndo,
    aiConfigured,
  } = useWorkspace();

  const [rawJobs, setRawJobs] = useState<JobRow[]>([]);
  const [sources, setSources] = useState<SourceDescriptor[]>(SAMPLE_SOURCES);
  const [isSample, setIsSample] = useState(false);
  const [loading, setLoading] = useState(true);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [bulkAction, setBulkAction] = useState<UserAction>("next");
  const [bulkNote, setBulkNote] = useState("");
  const [showFitDetails, setShowFitDetails] = useState(false);
  const [disagreeOpen, setDisagreeOpen] = useState(false);
  const [disagreeText, setDisagreeText] = useState("");
  const [noteDrafts, setNoteDrafts] = useState<Record<number, string>>({});
  const [mountNowMs] = useState(() => Date.now());

  useEffect(() => {
    let active = true;
    Promise.all([fetchJobs(), fetchSources()])
      .then(([jobsRes, srcRes]) => {
        if (!active) return;
        setRawJobs(jobsRes.items);
        setIsSample(Boolean(jobsRes.is_sample));
        setSources(srcRes.sources);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const mergedJobs = useMemo(() => {
    return rawJobs
      .map((job) => {
        const ov = jobOverrides[job.id];
        if (!ov) return job;
        return {
          ...job,
          user_action:
            ov.user_action !== undefined ? ov.user_action : job.user_action,
          user_action_reason:
            ov.user_action_reason !== undefined
              ? ov.user_action_reason
              : job.user_action_reason,
          is_archived:
            ov.is_archived !== undefined ? ov.is_archived : job.is_archived,
        };
      })
      .filter((j) => !j.is_archived);
  }, [rawJobs, jobOverrides]);

  const filteredJobs = useMemo(() => {
    const q = filters.q.trim().toLowerCase();
    const minScore = Number(filters.minScore) || 0;
    const postedDays =
      filters.postedDays === "all" ? null : Number(filters.postedDays);
    const nowMs = mountNowMs;

    const list = mergedJobs.filter((job) => {
      if (q) {
        const hay = `${job.role_title} ${job.company_title} ${job.role_location ?? ""} ${job.role_description ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (filters.source !== "all" && (job.source ?? "") !== filters.source) {
        return false;
      }
      if (
        filters.workType !== "all" &&
        (job.work_type ?? "").toLowerCase() !== filters.workType
      ) {
        return false;
      }
      if (filters.status !== "all") {
        if (filters.status === "none" && job.user_action !== null) return false;
        if (filters.status !== "none" && job.user_action !== filters.status) {
          return false;
        }
      }
      if (minScore > 0) {
        const score = job.final_score_adjusted ?? job.final_score ?? 0;
        if (score < minScore) return false;
      }
      if (postedDays !== null && job.posting_date) {
        const ageDays =
          (nowMs - new Date(job.posting_date).getTime()) / (1000 * 3600 * 24);
        if (ageDays > postedDays) return false;
      }
      return true;
    });

    return [...list].sort((a, b) => {
      if (filters.sort === "newest") {
        const ta = new Date(a.posting_date ?? a.collection_date ?? 0).getTime();
        const tb = new Date(b.posting_date ?? b.collection_date ?? 0).getTime();
        return tb - ta;
      }
      const sa = a.final_score_adjusted ?? a.final_score ?? -1;
      const sb = b.final_score_adjusted ?? b.final_score ?? -1;
      return sb - sa;
    });
  }, [mergedJobs, filters, mountNowMs]);

  const totalPages = Math.max(1, Math.ceil(filteredJobs.length / PAGE_SIZE));
  const safePage = Math.min(filters.page, totalPages);
  const pageItems = filteredJobs.slice(
    (safePage - 1) * PAGE_SIZE,
    safePage * PAGE_SIZE,
  );

  const selectedJob = useMemo(() => {
    if (filters.selectedId !== null) {
      const found = mergedJobs.find((j) => j.id === filters.selectedId);
      if (found) return found;
    }
    return pageItems[0] ?? null;
  }, [filters.selectedId, mergedJobs, pageItems]);

  const currentNoteDraft = selectedJob
    ? (noteDrafts[selectedJob.id] ?? selectedJob.user_action_reason ?? "")
    : "";

  const selectJob = (jobId: number) => {
    setFilters((f) => ({ ...f, selectedId: jobId }));
    setShowFitDetails(false);
    setDisagreeOpen(false);
    setDisagreeText("");
  };

  const isNewSinceVisit = (job: JobRow): boolean => {
    const ts = job.collection_date ?? job.posting_date;
    if (!ts) return false;
    return new Date(ts).getTime() > new Date(lastVisitIso).getTime();
  };

  const newCount = useMemo(
    () => mergedJobs.filter(isNewSinceVisit).length,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mergedJobs, lastVisitIso],
  );

  const handleSingleStatus = async (
    job: JobRow,
    action: UserAction,
    reason?: string | null,
  ) => {
    const prevSnapshot = { ...jobOverrides };
    updateJobOverride(job.id, {
      user_action: action,
      user_action_reason:
        reason !== undefined ? reason : job.user_action_reason,
    });
    await postJobAction(
      job.id,
      action,
      reason !== undefined ? reason : job.user_action_reason,
    );
    showUndo(
      `Marked "${job.role_title}" as ${getActionLabel(action)}.`,
      () => replaceJobOverrides(prevSnapshot),
    );
  };

  const handleBulkApply = async () => {
    if (selectedIds.length === 0) return;
    const prevSnapshot = { ...jobOverrides };
    const next = { ...jobOverrides };
    for (const id of selectedIds) {
      next[id] = {
        ...(next[id] ?? {}),
        user_action: bulkAction,
        ...(bulkNote.trim() ? { user_action_reason: bulkNote.trim() } : {}),
      };
    }
    replaceJobOverrides(next);
    await postBulkJobAction(
      selectedIds,
      bulkAction,
      bulkNote.trim() || null,
    );
    const count = selectedIds.length;
    setSelectedIds([]);
    setBulkNote("");
    showUndo(
      `Updated ${count} posting(s) to ${getActionLabel(bulkAction)}.`,
      () => replaceJobOverrides(prevSnapshot),
    );
  };

  const handleSaveNote = async () => {
    if (!selectedJob) return;
    const prevSnapshot = { ...jobOverrides };
    const cleanNote = currentNoteDraft.trim() || null;
    updateJobOverride(selectedJob.id, {
      user_action_reason: cleanNote,
    });
    if (selectedJob.user_action) {
      await postJobAction(selectedJob.id, selectedJob.user_action, cleanNote);
    }
    showUndo(
      `Saved private note for "${selectedJob.role_title}" without changing its status.`,
      () => replaceJobOverrides(prevSnapshot),
    );
  };

  const handleDisagree = async () => {
    if (!selectedJob) return;
    const prevSnapshot = { ...jobOverrides };
    const note =
      disagreeText.trim() || "Marked as not a fit for my preferences.";
    updateJobOverride(selectedJob.id, {
      disagreed: true,
      disagreement_note: note,
    });
    const res = await postFitFeedback(
      selectedJob.id,
      selectedJob.role_title,
      note,
    );
    setDisagreeOpen(false);
    setDisagreeText("");
    showUndo(
      res.ok
        ? `Saved your feedback for "${selectedJob.role_title}" to your account.`
        : `Recorded your feedback for "${selectedJob.role_title}" locally (connect the API to sync it).`,
      () => replaceJobOverrides(prevSnapshot),
    );
  };

  const toggleSelected = (id: number, checked: boolean) => {
    setSelectedIds((prev) =>
      checked ? [...new Set([...prev, id])] : prev.filter((x) => x !== id),
    );
  };

  return (
    <AppShell
      title="Postings"
      description="Best fit first, with direct links to each original job posting."
      isSample={isSample}
      primaryAction={
        <Link href="/discovery" className={buttonVariants({ size: "sm" })}>
          <Sparkles className="mr-1.5 h-4 w-4" aria-hidden={true} />
          Run discovery
        </Link>
      }
    >
      {/* Filters and search */}
      <Card>
        <CardContent className="hx-card-pad space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1 sm:col-span-2">
              <Label htmlFor="postings-search">Search postings</Label>
              <div className="relative">
                <Search
                  className="pointer-events-none absolute top-2.5 left-2.5 h-4 w-4 text-muted-foreground"
                  aria-hidden={true}
                />
                <Input
                  id="postings-search"
                  value={filters.q}
                  onChange={(e) =>
                    setFilters((f) => ({ ...f, q: e.target.value, page: 1 }))
                  }
                  placeholder="Title, company, or location"
                  className="pl-8"
                />
              </div>
            </div>

            <div className="space-y-1">
              <Label htmlFor="filter-work-type">Work mode</Label>
              <select
                id="filter-work-type"
                value={filters.workType}
                onChange={(e) =>
                  setFilters((f) => ({
                    ...f,
                    workType: e.target.value,
                    page: 1,
                  }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="all">All modes</option>
                <option value="remote">Remote</option>
                <option value="hybrid">Hybrid</option>
                <option value="onsite">On-site</option>
              </select>
            </div>

            <div className="space-y-1">
              <Label htmlFor="filter-source">Source</Label>
              <select
                id="filter-source"
                value={filters.source}
                onChange={(e) =>
                  setFilters((f) => ({ ...f, source: e.target.value, page: 1 }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="all">All sources</option>
                {sources.map((src) => (
                  <option key={src.name} value={src.name}>
                    {src.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1">
              <Label htmlFor="filter-status">Your status</Label>
              <select
                id="filter-status"
                value={filters.status}
                onChange={(e) =>
                  setFilters((f) => ({ ...f, status: e.target.value, page: 1 }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="all">Any status</option>
                <option value="none">Unreviewed</option>
                {ACTION_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <Label htmlFor="filter-min-fit">Minimum fit</Label>
              <select
                id="filter-min-fit"
                value={filters.minScore}
                onChange={(e) =>
                  setFilters((f) => ({
                    ...f,
                    minScore: e.target.value,
                    page: 1,
                  }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="0">Any fit</option>
                <option value="70">70+ good fit</option>
                <option value="80">80+ strong fit</option>
                <option value="85">85+ very strong fit</option>
              </select>
            </div>

            <div className="space-y-1">
              <Label htmlFor="filter-date">Posted date</Label>
              <select
                id="filter-date"
                value={filters.postedDays}
                onChange={(e) =>
                  setFilters((f) => ({
                    ...f,
                    postedDays: e.target.value,
                    page: 1,
                  }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="all">Any time</option>
                <option value="2">Last 48 hours</option>
                <option value="7">Last 7 days</option>
                <option value="30">Last 30 days</option>
              </select>
            </div>

            <div className="space-y-1">
              <Label htmlFor="filter-sort">Sort order</Label>
              <select
                id="filter-sort"
                value={filters.sort}
                onChange={(e) =>
                  setFilters((f) => ({
                    ...f,
                    sort: e.target.value as "fit" | "newest",
                    page: 1,
                  }))
                }
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
              >
                <option value="fit">Best fit first</option>
                <option value="newest">Newest first</option>
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-sm text-muted-foreground">
            <span>
              Showing {pageItems.length} of {filteredJobs.length} posting(s).{" "}
              {newCount > 0 && (
                <span className="font-medium text-foreground">
                  {newCount} new since your last visit.
                </span>
              )}
            </span>
            {newCount > 0 && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={markVisitedNow}
              >
                Mark current list as seen
              </Button>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Bulk action bar */}
      {selectedIds.length > 0 && (
        <section
          aria-label="Bulk update selected postings"
          className="flex flex-wrap items-end gap-3 rounded-lg border border-border bg-card p-4"
        >
          <span className="text-sm font-medium">
            {selectedIds.length} selected
          </span>
          <div className="space-y-1">
            <Label htmlFor="bulk-status-select" className="text-xs">
              Set status
            </Label>
            <select
              id="bulk-status-select"
              value={bulkAction}
              onChange={(e) => setBulkAction(e.target.value as UserAction)}
              className="flex h-9 rounded-md border border-input bg-background px-3 py-1 text-sm text-foreground"
            >
              {ACTION_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-48 flex-1 space-y-1">
            <Label htmlFor="bulk-note-input" className="text-xs">
              Private note (optional)
            </Label>
            <Input
              id="bulk-note-input"
              value={bulkNote}
              onChange={(e) => setBulkNote(e.target.value)}
              placeholder="Add a note for these postings"
            />
          </div>
          <Button type="button" size="sm" onClick={handleBulkApply}>
            Apply to selected
          </Button>
        </section>
      )}

      {/* Main split: list + selected posting detail */}
      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-3 lg:col-span-6">
          {loading ? (
            <div className="space-y-3" aria-label="Loading postings">
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-24 w-full" />
            </div>
          ) : pageItems.length === 0 ? (
            <Card>
              <CardContent className="hx-card-pad space-y-2 text-sm">
                <p className="font-medium text-foreground">
                  No postings match your current filters.
                </p>
                <p className="text-muted-foreground">
                  Clear one or more filters, or start a discovery run to fetch
                  fresh postings from your enabled job boards.
                </p>
              </CardContent>
            </Card>
          ) : (
            pageItems.map((job) => {
              const attr = getSourceAttribution(job.source, job.url);
              const isSelected = selectedJob?.id === job.id;
              const isNew = isNewSinceVisit(job);
              const fitValue = job.final_score_adjusted ?? job.final_score;

              return (
                <Card
                  key={job.id}
                  className={
                    isSelected ? "border-primary ring-1 ring-primary" : ""
                  }
                >
                  <CardContent className="hx-card-pad space-y-2">
                    <div className="flex items-start gap-3">
                      <Checkbox
                        aria-label={`Select ${job.role_title} at ${job.company_title}`}
                        checked={selectedIds.includes(job.id)}
                        onCheckedChange={(checked) =>
                          toggleSelected(job.id, Boolean(checked))
                        }
                        className="mt-1"
                      />

                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => selectJob(job.id)}
                            className="text-left text-base font-semibold text-foreground hover:text-primary"
                          >
                            {job.role_title}
                          </button>

                          {!hideScores && fitValue !== null && (
                            <span className="rounded-md bg-accent px-2 py-0.5 text-xs font-medium text-accent-foreground">
                              Fit {Math.round(fitValue)}
                            </span>
                          )}
                        </div>

                        <p className="text-sm text-muted-foreground">
                          {job.company_title}
                          {job.role_location ? ` · ${job.role_location}` : ""}
                          {job.salary ? ` · ${job.salary}` : ""}
                        </p>

                        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                          <span>Status: {getActionLabel(job.user_action)}</span>
                          {isNew && (
                            <span className="font-medium text-primary">
                              New since last visit
                            </span>
                          )}
                          {job.is_sample && (
                            <span className="rounded border border-border px-1.5 py-0.5">
                              Sample
                            </span>
                          )}
                          {attr.href ? (
                            <a
                              href={attr.href}
                              target="_blank"
                              rel={attr.rel}
                              className="inline-flex items-center gap-1 text-foreground underline underline-offset-4 hover:text-primary"
                            >
                              <span>{attr.label}</span>
                              <ExternalLink
                                className="h-3 w-3"
                                aria-hidden={true}
                              />
                            </a>
                          ) : (
                            <span>{attr.label}</span>
                          )}
                        </div>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              );
            })
          )}

          {/* Paging controls (never infinite scroll) */}
          <nav
            aria-label="Postings pagination"
            className="flex items-center justify-between pt-2"
          >
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={safePage <= 1}
              onClick={() =>
                setFilters((f) => ({ ...f, page: Math.max(1, safePage - 1) }))
              }
            >
              <ChevronLeft className="mr-1 h-4 w-4" aria-hidden={true} />
              Previous
            </Button>
            <span className="text-sm text-muted-foreground">
              Page {safePage} of {totalPages}
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={safePage >= totalPages}
              onClick={() =>
                setFilters((f) => ({
                  ...f,
                  page: Math.min(totalPages, safePage + 1),
                }))
              }
            >
              Next
              <ChevronRight className="ml-1 h-4 w-4" aria-hidden={true} />
            </Button>
          </nav>
        </div>

        {/* Selected posting detail (Item 5 & Item 6) */}
        <div className="lg:col-span-6">
          {selectedJob ? (
            <Card>
              <CardHeader className="space-y-2">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <CardTitle className="text-lg">
                      {selectedJob.role_title}
                    </CardTitle>
                    <p className="mt-1 text-sm text-muted-foreground">
                      {selectedJob.company_title}
                      {selectedJob.role_location
                        ? ` · ${selectedJob.role_location}`
                        : ""}
                      {selectedJob.salary ? ` · ${selectedJob.salary}` : ""}
                    </p>
                  </div>

                  {selectedJob.url && (
                    <a
                      href={selectedJob.url}
                      target="_blank"
                      rel={
                        getSourceAttribution(
                          selectedJob.source,
                          selectedJob.url,
                        ).rel
                      }
                      className={buttonVariants({ size: "sm" })}
                    >
                      Apply on original site
                      <ExternalLink
                        className="ml-1.5 h-4 w-4"
                        aria-hidden={true}
                      />
                    </a>
                  )}
                </div>

                <div className="text-xs text-muted-foreground">
                  Source:{" "}
                  {selectedJob.url ? (
                    <a
                      href={selectedJob.url}
                      target="_blank"
                      rel={
                        getSourceAttribution(
                          selectedJob.source,
                          selectedJob.url,
                        ).rel
                      }
                      className="text-foreground underline underline-offset-4 hover:text-primary"
                    >
                      {
                        getSourceAttribution(
                          selectedJob.source,
                          selectedJob.url,
                        ).label
                      }
                    </a>
                  ) : (
                    getSourceAttribution(selectedJob.source, selectedJob.url)
                      .label
                  )}
                </div>
              </CardHeader>

              <CardContent className="space-y-5">
                {/* Full description (unchanged for TechCrunch and all sources) */}
                <section aria-label="Posting description" className="space-y-1">
                  <h2 className="text-sm font-semibold text-foreground">
                    Description
                  </h2>
                  <p className="text-sm leading-relaxed text-foreground">
                    {selectedJob.role_description ||
                      "Open the original posting link above to read the full description."}
                  </p>
                </section>

                {/* Structured fields extracted from posting text only (Part C2) */}
                <PostingFieldsPanel
                  postingId={selectedJob.id}
                  postingText={selectedJob.role_description ?? ""}
                />

                {/* Fit explanation (progressive disclosure: collapsed by default) */}
                {!hideScores && (
                  <section
                    aria-label="Why this fit was suggested"
                    className="rounded-lg border border-border bg-muted/40 p-4"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div>
                        <h2 className="text-sm font-semibold text-foreground">
                          Fit explanation
                        </h2>
                        <p className="text-sm text-muted-foreground">
                          {selectedJob.reasoning_summary ||
                            (aiConfigured
                              ? "This posting has not been scored yet."
                              : "No AI model is configured. Add a local model or your own API key in Sources & AI to generate fit reasons.")}
                        </p>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        aria-expanded={showFitDetails}
                        onClick={() => setShowFitDetails((v) => !v)}
                      >
                        {showFitDetails ? (
                          <>
                            Hide details
                            <ChevronUp
                              className="ml-1 h-4 w-4"
                              aria-hidden={true}
                            />
                          </>
                        ) : (
                          <>
                            Show criteria
                            <ChevronDown
                              className="ml-1 h-4 w-4"
                              aria-hidden={true}
                            />
                          </>
                        )}
                      </Button>
                    </div>

                    {showFitDetails && (
                      <div className="mt-4 space-y-3 border-t border-border pt-3 text-sm">
                        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                          {selectedJob.role_fit !== null && (
                            <div>
                              <dt className="text-xs text-muted-foreground">
                                Role alignment
                              </dt>
                              <dd className="font-medium">
                                {selectedJob.role_fit} / 10
                              </dd>
                            </div>
                          )}
                          {selectedJob.stack_match !== null && (
                            <div>
                              <dt className="text-xs text-muted-foreground">
                                Tools &amp; stack
                              </dt>
                              <dd className="font-medium">
                                {selectedJob.stack_match} / 10
                              </dd>
                            </div>
                          )}
                          {selectedJob.salary_potential !== null && (
                            <div>
                              <dt className="text-xs text-muted-foreground">
                                Compensation fit
                              </dt>
                              <dd className="font-medium">
                                {selectedJob.salary_potential} / 10
                              </dd>
                            </div>
                          )}
                          {selectedJob.growth !== null && (
                            <div>
                              <dt className="text-xs text-muted-foreground">
                                Growth scope
                              </dt>
                              <dd className="font-medium">
                                {selectedJob.growth} / 10
                              </dd>
                            </div>
                          )}
                        </dl>

                        {selectedJob.match_evidence?.matched &&
                          selectedJob.match_evidence.matched.length > 0 && (
                            <div>
                              <h3 className="text-xs font-semibold text-muted-foreground">
                                What aligned
                              </h3>
                              <ul className="mt-1 list-disc space-y-1 pl-5">
                                {selectedJob.match_evidence.matched.map((m) => (
                                  <li key={m}>{m}</li>
                                ))}
                              </ul>
                            </div>
                          )}

                        {selectedJob.match_evidence?.missing &&
                          selectedJob.match_evidence.missing.length > 0 && (
                            <div>
                              <h3 className="text-xs font-semibold text-muted-foreground">
                                Gaps to consider
                              </h3>
                              <ul className="mt-1 list-disc space-y-1 pl-5">
                                {selectedJob.match_evidence.missing.map((m) => (
                                  <li key={m}>{m}</li>
                                ))}
                              </ul>
                            </div>
                          )}

                        <div className="pt-1">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setDisagreeOpen((v) => !v)}
                          >
                            <ThumbsDown
                              className="mr-1.5 h-4 w-4"
                              aria-hidden={true}
                            />
                            Disagree with this fit
                          </Button>
                        </div>

                        {disagreeOpen && (
                          <div className="space-y-2 rounded-md border border-border bg-card p-3">
                            <Label htmlFor="disagree-reason">
                              Tell Hireex what felt off (updates your
                              preferences)
                            </Label>
                            <Input
                              id="disagree-reason"
                              value={disagreeText}
                              onChange={(e) => setDisagreeText(e.target.value)}
                              placeholder="For example: role is more DevOps than backend"
                            />
                            <Button
                              type="button"
                              size="sm"
                              onClick={handleDisagree}
                            >
                              Save feedback
                            </Button>
                          </div>
                        )}
                      </div>
                    )}
                  </section>
                )}

                {/* Status and private note */}
                <section
                  aria-label="Track this posting"
                  className="space-y-3 border-t border-border pt-4"
                >
                  <h2 className="text-sm font-semibold text-foreground">
                    Your status and private note
                  </h2>
                  <div className="flex flex-wrap gap-2">
                    {ACTION_OPTIONS.map((opt) => (
                      <Button
                        key={opt.value}
                        type="button"
                        size="sm"
                        variant={
                          selectedJob.user_action === opt.value
                            ? "default"
                            : "outline"
                        }
                        onClick={() =>
                          handleSingleStatus(selectedJob, opt.value)
                        }
                      >
                        {opt.label}
                      </Button>
                    ))}
                  </div>

                  <div className="space-y-1.5">
                    <Label htmlFor="posting-private-note">Private note</Label>
                    <Textarea
                      id="posting-private-note"
                      rows={2}
                      value={currentNoteDraft}
                      onChange={(e) =>
                        setNoteDrafts((prev) => ({
                          ...prev,
                          [selectedJob.id]: e.target.value,
                        }))
                      }
                      placeholder="Stored privately for your own tracking only."
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={handleSaveNote}
                    >
                      Save note
                    </Button>
                  </div>
                </section>
              </CardContent>
            </Card>
          ) : (
            <Card>
              <CardContent className="hx-card-pad text-sm text-muted-foreground">
                Select a posting from the list to inspect its full description
                and fit reasons.
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </AppShell>
  );
}
