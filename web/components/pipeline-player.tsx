"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ListChecks, LoaderCircle, Play, Square } from "lucide-react";

import type { Locale, MessageValues } from "@/i18n";
import { listJobs, scoreJobs, MAX_SCORE_BATCH } from "@/lib/jobs-api";
import {
  controlDiscovery,
  getPipelineSnapshot,
  setAutomaticSearch,
  startDiscovery,
  type DiscoveryRun,
  type DiscoverySchedule,
} from "@/lib/pipeline-api";
import laneCopy from "@/messages/lanes/pipeline.json";
import "./pipeline-player.css";

type LaneKey = keyof (typeof laneCopy)["en"];
type MatchState =
  | { kind: "idle" }
  | { kind: "busy" }
  | { kind: "complete"; matched: number; failedIds: string[] }
  | { kind: "empty" }
  | { kind: "error" };

function text(locale: Locale, key: LaneKey, values: MessageValues = {}): string {
  const template = laneCopy[locale][key] ?? laneCopy.en[key];
  return template.replace(/\{(\w+)\}/g, (_match, name: string) => String(values[name] ?? ""));
}

function abortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

async function nextUnscoredIds(signal: AbortSignal): Promise<string[]> {
  const ids: string[] = [];
  for (let page = 1; page <= 5 && ids.length < MAX_SCORE_BATCH; page += 1) {
    const result = await listJobs(
      { sort: "recent", action: "open", archived: false, page, page_size: 50 },
      { signal },
    );
    for (const job of result.items) {
      if (job.score === null && job.action === "open" && !job.archived && !ids.includes(job.id)) {
        ids.push(job.id);
        if (ids.length === MAX_SCORE_BATCH) break;
      }
    }
    if (!result.has_next) break;
  }
  return ids;
}

export function PipelinePlayer({ locale }: { locale: Locale }) {
  const [run, setRun] = useState<DiscoveryRun | null>(null);
  const [schedule, setSchedule] = useState<DiscoverySchedule | null>(null);
  const [autoPipeline, setAutoPipeline] = useState<boolean | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [statusError, setStatusError] = useState(false);
  const [actionError, setActionError] = useState(false);
  const [searchBusy, setSearchBusy] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);
  const [match, setMatch] = useState<MatchState>({ kind: "idle" });
  const [refreshToken, setRefreshToken] = useState(0);
  const sequence = useRef(0);
  const searchBusyRef = useRef(false);
  const autoBusyRef = useRef(false);
  const matchBusyRef = useRef(false);
  const controllers = useRef(new Set<AbortController>());

  const controller = useCallback(() => {
    const next = new AbortController();
    controllers.current.add(next);
    return next;
  }, []);

  const release = useCallback((next: AbortController) => {
    controllers.current.delete(next);
  }, []);

  useEffect(() => {
    if (document.visibilityState === "hidden") return;
    const current = sequence.current + 1;
    sequence.current = current;
    const request = controller();
    getPipelineSnapshot(request.signal)
      .then((snapshot) => {
        if (sequence.current !== current || request.signal.aborted) return;
        setRun(snapshot.run);
        setSchedule(snapshot.schedule);
        setAutoPipeline(snapshot.autoPipeline);
        setLoaded(true);
        setStatusError(false);
      })
      .catch((error: unknown) => {
        if (sequence.current !== current || abortError(error)) return;
        setLoaded(true);
        setStatusError(true);
      })
      .finally(() => release(request));
    return () => {
      request.abort();
    };
  }, [controller, refreshToken, release]);

  useEffect(() => {
    const resume = () => {
      if (document.visibilityState === "visible") {
        setRefreshToken((value) => value + 1);
      }
    };
    document.addEventListener("visibilitychange", resume);
    return () => document.removeEventListener("visibilitychange", resume);
  }, []);

  useEffect(() => {
    if (!run || document.visibilityState === "hidden" || !["queued", "active"].includes(run.status)) return;
    const poll = setTimeout(() => setRefreshToken((value) => value + 1), 2000);
    return () => clearTimeout(poll);
  }, [run]);

  useEffect(() => () => {
    sequence.current += 1;
    for (const request of controllers.current) request.abort();
    controllers.current.clear();
  }, []);

  const searchAction = async () => {
    if (searchBusyRef.current) return;
    searchBusyRef.current = true;
    setSearchBusy(true);
    setActionError(false);
    const current = ++sequence.current;
    const request = controller();
    try {
      const next = run && ["active", "queued", "paused"].includes(run.status)
        ? await controlDiscovery(run.id, run.status === "paused" ? "resume" : "stop", request.signal)
        : await startDiscovery(request.signal);
      if (sequence.current !== current || request.signal.aborted) return;
      setRun(next);
    } catch (error) {
      if (sequence.current === current && !abortError(error)) setActionError(true);
    } finally {
      searchBusyRef.current = false;
      setSearchBusy(false);
      release(request);
    }
  };

  const automaticAction = async () => {
    if (!schedule || autoBusyRef.current) return;
    autoBusyRef.current = true;
    setAutoBusy(true);
    setActionError(false);
    const current = ++sequence.current;
    const request = controller();
    try {
      const next = await setAutomaticSearch(!(schedule.enabled && autoPipeline === true), request.signal);
      if (sequence.current !== current || request.signal.aborted) return;
      setSchedule(next.schedule);
      setAutoPipeline(next.autoPipeline);
    } catch (error) {
      if (sequence.current === current && !abortError(error)) setActionError(true);
    } finally {
      autoBusyRef.current = false;
      setAutoBusy(false);
      release(request);
    }
  };

  const matchAction = async () => {
    if (matchBusyRef.current) return;
    matchBusyRef.current = true;
    setMatch({ kind: "busy" });
    setActionError(false);
    const current = ++sequence.current;
    const request = controller();
    try {
      const ids = match.kind === "complete" && match.failedIds.length > 0
        ? match.failedIds
        : await nextUnscoredIds(request.signal);
      if (ids.length === 0) {
        if (sequence.current === current && !request.signal.aborted) setMatch({ kind: "empty" });
        return;
      }
      const result = await scoreJobs(ids, { signal: request.signal });
      if (sequence.current !== current || request.signal.aborted) return;
      setMatch({
        kind: "complete",
        matched: result.results.length,
        failedIds: result.errors.map((failure) => failure.posting_id),
      });
      if (result.results.length > 0) {
        window.dispatchEvent(new CustomEvent("hireex:scores-updated", {
          detail: { ids: result.results.map((item) => item.posting_id) },
        }));
      }
    } catch (error) {
      if (sequence.current === current && !abortError(error)) setMatch({ kind: "error" });
    } finally {
      matchBusyRef.current = false;
      release(request);
    }
  };

  const searchRunning = run?.status === "active" || run?.status === "queued";
  const searchLabel = searchRunning
    ? text(locale, "pipeline.search.stop")
    : run?.status === "paused"
      ? text(locale, "pipeline.search.resume")
      : text(locale, "pipeline.search.start");
  const searchVisibleLabel = searchRunning
    ? text(locale, "pipeline.search.stopLabel")
    : run?.status === "paused"
      ? text(locale, "pipeline.search.resumeLabel")
      : text(locale, "pipeline.search.label");
  const matchFailures = match.kind === "complete" ? match.failedIds.length : 0;
  const matchLabel = match.kind === "busy"
    ? text(locale, "pipeline.match.busy")
    : matchFailures > 0
      ? text(locale, matchFailures === 1 ? "pipeline.match.retry" : "pipeline.match.retryPlural", { count: matchFailures })
      : text(locale, "pipeline.match.start");

  return (
    <section
      className="pipeline-player"
      aria-label={text(locale, "pipeline.group")}
      aria-busy={!loaded || match.kind === "busy"}
      data-testid="pipeline-player"
    >
      <div className="pipeline-controls">
        <button
          type="button"
          className="pipeline-control"
          aria-label={searchLabel}
          title={searchLabel}
          disabled={!loaded || searchBusy}
          data-search-state={run?.status ?? "unknown"}
          onClick={() => void searchAction()}
        >
          {searchBusy ? <LoaderCircle className="pipeline-icon pipeline-spin" aria-hidden /> : searchRunning ? <Square className="pipeline-icon" aria-hidden /> : <Play className="pipeline-icon" aria-hidden />}
          <span>{searchVisibleLabel}</span>
        </button>
        <button
          type="button"
          className="pipeline-control"
          aria-label={matchLabel}
          title={matchLabel}
          disabled={!loaded || match.kind === "busy"}
          data-match-state={match.kind}
          onClick={() => void matchAction()}
        >
          {match.kind === "busy" ? <LoaderCircle className="pipeline-icon pipeline-spin" aria-hidden /> : <ListChecks className="pipeline-icon" aria-hidden />}
          <span>{match.kind === "busy" ? text(locale, "pipeline.match.busy") : matchFailures > 0 ? text(locale, "pipeline.match.retryLabel") : text(locale, "pipeline.match.label")}</span>
        </button>
        <label className="pipeline-auto" title={text(locale, "pipeline.autoHint")}>
          <input
            type="checkbox"
            checked={(schedule?.enabled ?? false) && autoPipeline === true}
            disabled={!schedule || autoBusy}
            aria-label={text(locale, "pipeline.auto")}
            onChange={() => void automaticAction()}
          />
          <span aria-hidden="true">{text(locale, "pipeline.autoShort")}</span>
        </label>
      </div>
      <span className="sr-only" role="status" data-testid="pipeline-search-status">
        {run ? text(locale, `pipeline.search.${run.status}` as LaneKey) : text(locale, "pipeline.loading")}
      </span>
      {match.kind === "complete" ? (
        <span className="sr-only" role="status" data-testid="pipeline-match-status">
          {text(locale, "pipeline.match.result", { matched: match.matched, failed: match.failedIds.length })}
        </span>
      ) : null}
      {match.kind === "empty" ? <span className="sr-only" role="status">{text(locale, "pipeline.match.empty")}</span> : null}
      {statusError ? <span className="sr-only" role="status" data-testid="pipeline-status-error">{text(locale, "pipeline.unavailable")}</span> : null}
      {actionError || match.kind === "error" ? <span className="sr-only" role="alert">{text(locale, match.kind === "error" ? "pipeline.match.error" : "pipeline.actionFailed")}</span> : null}
    </section>
  );
}
