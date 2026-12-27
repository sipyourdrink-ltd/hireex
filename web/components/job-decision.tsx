"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { localePath, type Locale } from "@/i18n";
import { Button } from "@/components/ui/button";
import type { JobDrawerDetails } from "@/components/job-drawer";
import { readEvidence, type EvidenceSnapshot } from "@/lib/job-evidence";
import { COMPARISON_POOL_SIZE, isBareRemote, jobDecision, relevantRoles, similarJobsAtOtherEmployers } from "@/lib/job-decision";
import { listJobs, type JobFilter, type JobPostingDTO, type PublicJobCard } from "@/lib/jobs-api";
import copy from "@/messages/lanes/job-decision.json";
import { SourceCredit, linkRel, postingLink } from "@/components/source-credit";

export function DecisionPanel({ job, details, locale, originalFilter, publicCheck, onOpenComparedJob }: {
  job: JobPostingDTO; details: JobDrawerDetails | null; locale: Locale; originalFilter?: JobFilter;
  publicCheck?: PublicJobCard | null;
  onOpenComparedJob?: (id: string) => void;
}) {
  const labels = copy[locale];
  const [waived, setWaived] = useState<Set<string>>(new Set());
  const [comparison, setComparison] = useState<{
    kind: "roles" | "offers"; items: JobPostingDTO[]; widened: boolean; otherEmployerPool?: JobPostingDTO[];
  } | null>(null);
  const [otherEmployers, setOtherEmployers] = useState<"related" | "wider" | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const [linked, setLinked] = useState<EvidenceSnapshot | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    readEvidence(job.id, controller.signal).then((value) => {
      if (!controller.signal.aborted) setLinked(value);
    }).catch(() => undefined);
    return () => controller.abort();
  }, [job.id]);
  const decision = jobDecision(job, details, waived, linked, publicCheck);
  const otherEmployerJobs = comparison?.otherEmployerPool && otherEmployers
    ? similarJobsAtOtherEmployers(job, comparison.otherEmployerPool, originalFilter, otherEmployers === "wider")
    : [];
  const sourceRows = publicCheck?.sources.filter((row) =>
    row.fresh && row.field === decision.sourceField && !(row.field === "hiring_region" && isBareRemote(row.quote))) ?? [];
  const criteria = details?.criteria ?? [];
  const requirements = criteria.filter((c) => c.kind === "requirement");
  const preferences = criteria.filter((c) => c.kind === "preference");
  const quote = details?.evidence ?? [];
  const assessment = details?.v2?.assessment;
  const itemStyle = "min-w-0 [overflow-wrap:anywhere]";
  const value = (entry: { label: string; met: boolean | null }) =>
    <><bdi>{entry.label}</bdi> · {entry.met == null ? labels.unknown : entry.met ? labels.met : labels.unmet}</>;
  async function compare(kind: "roles" | "offers", widen = false) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const originalRolePool = comparison?.otherEmployerPool;
    setBusy(true); setFailed(false); setComparison(null); setOtherEmployers(null);
    try {
      // Comparison is requested explicitly. The active search and its saved filters stay in place.
      const filter: JobFilter = { ...originalFilter, page: 1, page_size: COMPARISON_POOL_SIZE };
      if (kind === "offers") {
        filter.action = "offer";
        filter.archived = false;
      } else {
        filter.closed = false;
      }
      if (widen) { delete filter.q; delete filter.role; }
      const result = await listJobs(filter, { signal: controller.signal });
      if (controller.signal.aborted) return;
      const items = relevantRoles(job, result.items, originalFilter?.q ?? originalFilter?.role, widen);
      // Other employers always uses the first roles response, even after the existing widening action.
      const otherEmployerPool = kind === "roles" ? (widen ? originalRolePool : result.items) : undefined;
      setComparison({ kind, items, widened: widen, otherEmployerPool });
    } catch { if (!controller.signal.aborted) setFailed(true); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return (
    <section data-testid="job-decision" aria-label={labels.title} className="min-w-0 space-y-3 rounded-lg border p-3 text-sm">
      <h3 className="font-semibold">{labels.title}</h3>
      <p data-testid="decision-question" className={itemStyle}><strong>{labels[decision.question]}</strong>
        {decision.subject && <> · <bdi>{decision.subject}</bdi></>}
      </p>
      {details?.score != null && <div className={itemStyle}>
        {!details.v2 && details.model_fit != null && details.freshness != null && <p>{labels.formulaV1} · <bdi dir="ltr">0.8 × {details.model_fit} + 0.2 × {details.freshness} ≈ {details.score}</bdi></p>}
        {details.v2 && details.raw_score != null && details.v2.haircut_multiplier != null && details.v2.age_multiplier != null &&
          <p>{labels.formulaV2} · <bdi dir="ltr">{details.raw_score} × {details.v2.haircut_multiplier} × {details.v2.age_multiplier} ≈ {details.score}</bdi></p>}
      </div>}
      <dl className="grid gap-2">
        <div><dt className="font-medium">{labels.feasibility}</dt><dd className={itemStyle}>
          {requirements.length ? requirements.map((c) => <p key={c.key}>{value(c)}</p>) : labels.unknown}
          {job.location && <p><bdi>{job.location}</bdi></p>}
        </dd></div>
        <div><dt className="font-medium">{labels.evidenceAxis}</dt><dd className={itemStyle}>
          {sourceRows.map((row, i) => (
            <p key={i}><a className="underline" href={row.source} target="_blank" rel={linkRel(row.source)}><bdi>{row.quote}</bdi></a>
              {" · "}<bdi>{new URL(row.source).hostname}</bdi></p>
          ))}
          {quote.map((e) => <p key={e.id}><bdi>{e.label}</bdi> · <q dir="auto">{e.quote}</q></p>)}
          {!sourceRows.length && !quote.length && !linked?.links.length && <p>{labels.unknown}</p>}
          {linked?.links.map((link) => <p key={link.id}><bdi>{link.source_label}</bdi> · <q dir="auto">{link.excerpt}</q> · {link.review_reasons.length ? labels.checkAgain : link.verification_status === "verified" ? labels.verified : labels.unverified}</p>)}
          {postingLink(job.source, job.url) && (
            <a className="underline" href={job.url} target="_blank" rel={linkRel(job.url)}>{labels.source}</a>
          )}
        </dd></div>
        <div><dt className="font-medium">{labels.preferences}</dt><dd>
          {preferences.length ? preferences.map((c) => <div key={c.key} className={itemStyle}>
            {value(c)}
            {c.met !== true && <label className="flex min-h-11 items-center gap-2">
              <input type="checkbox" checked={waived.has(c.key)} onChange={(e) => {
                const next = new Set(waived);
                if (e.target.checked) next.add(c.key); else next.delete(c.key);
                setWaived(next);
              }} />{labels.waive} · <bdi>{c.label}</bdi>
            </label>}
          </div>) : labels.unknown}
        </dd></div>
        <div><dt className="font-medium">{labels.friction}</dt><dd>{assessment ? `${assessment.friction}/100` : labels.unknown}</dd></div>
        <div><dt className="font-medium">{labels.risk}</dt><dd>{assessment ? `${assessment.risk}/100` : labels.unknown}</dd></div>
        <div><dt className="font-medium">{labels.unknowns}</dt><dd className={itemStyle}>
          {[...criteria.filter((c) => c.met === null && !waived.has(c.key)).map((c) => c.label),
            ...(!job.location || isBareRemote(job.location) ? [labels.locationField] : []),
            ...((job.salary_min != null || job.salary_max != null) && (!job.salary_currency || !job.salary_period) ? [labels.payField] : []),
            ...(!quote.length && !linked?.links.length ? [labels.evidenceAxis] : []),
            ...(linked?.links.filter((link) => link.gap.trim()).map((link) => link.gap) ?? []),
          ].map((gap, i) => <p key={i}><bdi>{gap}</bdi></p>)}
          {decision.question === "review" && labels.none}
          {(job.salary_min != null || job.salary_max != null) &&
            <p><bdi>{[job.salary_min, job.salary_max].filter((n) => n != null).join("–")} {job.salary_currency ?? "?"} / {job.salary_period ?? "?"}</bdi></p>}
        </dd></div>
      </dl>
      <div className="flex flex-wrap gap-2">
        <Button className="min-h-11" variant="outline" onClick={() => void compare("roles")}>{labels.compareRoles}</Button>
        <Button className="min-h-11" variant="outline" onClick={() => void compare("offers")}>{labels.compareOffers}</Button>
      </div>
      {comparison?.kind === "roles" && !comparison.widened && (
        <Button variant="ghost" className="min-h-11" onClick={() => void compare("roles", true)}>{labels.widen}</Button>
      )}
      <div aria-live="polite" className={itemStyle}>
        {busy ? labels.loading : failed ? labels.error : comparison && (comparison.items.length ?
          <ul>{comparison.items.map((item) => <li key={item.id}>
            <Link className="underline" href={localePath(locale, `/jobs?job=${encodeURIComponent(item.id)}`)}>
              <bdi>{item.title} · {item.company}</bdi>
            </Link>
            <> · <SourceCredit source={item.source} url={item.url} /></>
            {comparison.kind === "offers" && <span> · <bdi>{item.salary_min ?? "?"}–{item.salary_max ?? "?"} {item.salary_currency ?? "?"} / {item.salary_period ?? "?"}</bdi></span>}
          </li>)}</ul> : labels.noComparable)}
      </div>
      {comparison?.otherEmployerPool && onOpenComparedJob && (
        <div className="space-y-2">
          <Button type="button" variant="outline" className="min-h-11 max-w-full whitespace-normal" aria-expanded={otherEmployers !== null}
            onClick={() => setOtherEmployers(otherEmployers ? null : "related")}>
            {labels.otherEmployers}
          </Button>
          {otherEmployers && <div className="space-y-2">
            <Button type="button" variant="ghost" className="min-h-11 max-w-full whitespace-normal" aria-pressed={otherEmployers === "wider"}
              onClick={() => setOtherEmployers(otherEmployers === "related" ? "wider" : "related")}>
              {labels.widenOtherEmployers}
            </Button>
            <div aria-live="polite">
              {otherEmployerJobs.length ? <ul className="space-y-1">
                {otherEmployerJobs.map((item) => <li key={item.id}>
                  <Button type="button" variant="link" className="h-auto min-h-11 max-w-full justify-start whitespace-normal px-0 text-start [overflow-wrap:anywhere]"
                    onClick={() => onOpenComparedJob(item.id)}>
                    <bdi>{item.title} · {item.company}</bdi>
                  </Button>
                  <p className="text-xs text-muted-foreground">{labels.eligibilityUnconfirmed}</p>
                  <p className="text-xs text-muted-foreground"><SourceCredit source={item.source} url={item.url} /></p>
                </li>)}
              </ul> : labels.noOtherEmployers}
            </div>
          </div>}
        </div>
      )}
    </section>
  );
}
