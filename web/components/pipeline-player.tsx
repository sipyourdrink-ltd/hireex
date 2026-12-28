"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CircleHelp, ListChecks, LoaderCircle, Play, RefreshCw, Square } from "lucide-react";

import Link from "next/link";
import { formatDate, localePath, t, type Locale, type MessageValues } from "@/i18n";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { shellCopy } from "@/lib/shell-refinement";
import { readProfileReadiness, type ProfileReadiness } from "@/lib/profile-readiness";
import { listJobs, scoreJobs, MAX_SCORE_BATCH } from "@/lib/jobs-api";
import {
  controlDiscovery,
  executeDiscovery,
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
      { sort: "recent", action: "open", archived: false, closed: false, page, page_size: 50 },
      { signal },
    );
    for (const job of result.items) {
      if (job.score === null && job.action === "open" && !job.archived && !job.closed && !ids.includes(job.id)) {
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
  const [searchError, setSearchError] = useState(false);
  const [autoError, setAutoError] = useState(false);
  const [executeFailedId, setExecuteFailedId] = useState<string | null>(null);
  const [searchBusy, setSearchBusy] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);
  const [match, setMatch] = useState<MatchState>({ kind: "idle" });
  const [refreshToken, setRefreshToken] = useState(0);
  const [profileGate, setProfileGate] = useState<ProfileReadiness>("loading");
  const [profileRetry, setProfileRetry] = useState(0);
  const profileRecovery = useRef<HTMLDivElement>(null);
  const profileFocusPending = useRef(false);
  // Snapshot revisions invalidate stale reads, without cancelling independent
  // Search, Auto or Match commands. Search commands also order their executions.
  const latestRun = useRef<DiscoveryRun | null>(null);
  const sequence = useRef(0);
  const searchSequence = useRef(0);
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
    const request = controller();
    const read = () => {
      if (document.visibilityState === "hidden") return;
      document.removeEventListener("visibilitychange", read);
      void readProfileReadiness(request.signal).then((next) => {
        if (!request.signal.aborted) setProfileGate(next);
      });
    };
    if (document.visibilityState === "hidden") document.addEventListener("visibilitychange", read);
    else read();
    return () => {
      document.removeEventListener("visibilitychange", read);
      request.abort();
      release(request);
    };
  }, [controller, release, profileRetry]);

  useEffect(() => {
    if (!profileFocusPending.current || profileGate === "loading") return;
    const region = profileRecovery.current;
    if (!region) return;
    const active = document.activeElement;
    if (active !== document.body && !region.contains(active)) {
      profileFocusPending.current = false;
      return;
    }
    const target = region.querySelector<HTMLElement>("a[href], button:not(:disabled)");
    if (target) { profileFocusPending.current = false; target.focus(); }
  }, [profileGate, match.kind, loaded]);

  // The header and Today each validate their own response. Only the caller owns focus.
  useEffect(() => {
    const retry = (event: Event) => {
      // A preflight already resolved this surface. Refresh only its peer.
      if (event instanceof CustomEvent && event.detail === "pipeline") return;
      setProfileGate("loading");
      setProfileRetry((value) => value + 1);
    };
    window.addEventListener("hireex:retry-profile", retry);
    return () => window.removeEventListener("hireex:retry-profile", retry);
  }, []);

  const retryProfile = () => {
    profileFocusPending.current = true;
    profileRecovery.current?.focus();
    window.dispatchEvent(new Event("hireex:retry-profile"));
  };

  const acceptRun = useCallback((next: DiscoveryRun | null) => {
    latestRun.current = next;
    setRun(next);
    setExecuteFailedId((previous) =>
      previous && (next?.id !== previous || !["queued", "active"].includes(next.status))
        ? null
        : previous,
    );
  }, []);

  useEffect(() => {
    if (document.visibilityState === "hidden") return;
    const current = sequence.current;
    const request = controller();
    getPipelineSnapshot(request.signal)
      .then((snapshot) => {
        if (
          sequence.current !== current || request.signal.aborted ||
          searchBusyRef.current || autoBusyRef.current
        ) return;
        acceptRun(snapshot.run);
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
  }, [acceptRun, controller, refreshToken, release]);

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
    searchSequence.current += 1;
    for (const request of controllers.current) request.abort();
    controllers.current.clear();
  }, []);

  const executeRun = async (id: string, command: number) => {
    const request = controller();
    try {
      const next = await executeDiscovery(id, request.signal);
      const current = latestRun.current;
      if (
        searchSequence.current !== command || request.signal.aborted ||
        current?.id !== id || !["queued", "active"].includes(current.status)
      ) return;
      sequence.current += 1;
      acceptRun(next);
      setExecuteFailedId(null);
    } catch (error) {
      if (
        searchSequence.current === command && !request.signal.aborted && !abortError(error) &&
        latestRun.current?.id === id && ["queued", "active"].includes(latestRun.current.status)
      ) {
        setExecuteFailedId(id);
      }
    } finally {
      release(request);
    }
  };

  const searchAction = async () => {
    if (searchBusyRef.current) return;
    searchBusyRef.current = true;
    setSearchBusy(true);
    setSearchError(false);
    setExecuteFailedId(null);
    const current = ++searchSequence.current;
    sequence.current += 1;
    const request = controller();
    try {
      const action = run && ["active", "queued", "paused"].includes(run.status)
        ? run.status === "paused" ? "resume" : "stop"
        : "start";
      const next = action !== "start" && run
        ? await controlDiscovery(run.id, action, request.signal)
        : await startDiscovery(request.signal);
      if (searchSequence.current !== current || request.signal.aborted) return;
      sequence.current += 1;
      acceptRun(next);
      // Execution may take minutes. Keep Stop usable once creation/resume has
      // returned, and let a later search command supersede this execution.
      if (action !== "stop" && ["queued", "active"].includes(next.status)) {
        void executeRun(next.id, current);
      }
    } catch (error) {
      if (searchSequence.current === current && !request.signal.aborted && !abortError(error)) {
        setSearchError(true);
        setRefreshToken((value) => value + 1);
      }
    } finally {
      searchBusyRef.current = false;
      setSearchBusy(false);
      release(request);
    }
  };

  const retryExecution = async () => {
    if (!executeFailedId || searchBusyRef.current) return;
    const id = executeFailedId;
    searchBusyRef.current = true;
    setSearchBusy(true);
    const current = ++searchSequence.current;
    sequence.current += 1;
    const request = controller();
    try {
      // A lost HTTP response does not imply that server work stopped. Check its
      // durable state before retrying the same ID; never create a second run.
      const snapshot = await getPipelineSnapshot(request.signal);
      if (searchSequence.current !== current || request.signal.aborted) return;
      sequence.current += 1;
      acceptRun(snapshot.run);
      setStatusError(false);
      setSearchError(false);
      setExecuteFailedId(null);
      if (snapshot.run?.id === id && ["queued", "active"].includes(snapshot.run.status)) {
        void executeRun(id, current);
      }
    } catch (error) {
      if (searchSequence.current === current && !request.signal.aborted && !abortError(error)) {
        setSearchError(true);
      }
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
    setAutoError(false);
    sequence.current += 1;
    const request = controller();
    try {
      const next = await setAutomaticSearch(!(schedule.enabled && autoPipeline === true), request.signal);
      if (request.signal.aborted) return;
      sequence.current += 1;
      setSchedule(next.schedule);
      setAutoPipeline(next.autoPipeline);
    } catch (error) {
      if (!request.signal.aborted && !abortError(error)) {
        setAutoError(true);
        setRefreshToken((value) => value + 1);
      }
    } finally {
      autoBusyRef.current = false;
      setAutoBusy(false);
      release(request);
    }
  };

  const matchAction = async () => {
    if (profileGate !== "ready" || matchBusyRef.current) return;
    const previousMatch = match;
    matchBusyRef.current = true;
    setMatch({ kind: "busy" });
    const request = controller();
    try {
      const ids = match.kind === "complete" && match.failedIds.length > 0
        ? match.failedIds
        : await nextUnscoredIds(request.signal);
      if (ids.length === 0) {
        if (!request.signal.aborted) setMatch({ kind: "empty" });
        return;
      }
      const latestProfile = await readProfileReadiness(request.signal);
      if (request.signal.aborted) return;
      if (latestProfile !== "ready") {
        profileFocusPending.current = true;
        setProfileGate(latestProfile);
        window.dispatchEvent(new CustomEvent("hireex:retry-profile", { detail: "pipeline" }));
        setMatch(previousMatch);
        return;
      }
      const result = await scoreJobs(ids, { signal: request.signal });
      if (request.signal.aborted) return;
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
      if (!request.signal.aborted && !abortError(error)) setMatch({ kind: "error" });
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
  const copy = shellCopy(locale);
  const automatic = Boolean(schedule?.enabled && autoPipeline);
  const nextRun = automatic && schedule?.nextRunAt ? Date.parse(schedule.nextRunAt) : null;
  const status = run ? text(locale, `pipeline.search.${run.status}`) :
    text(locale, loaded ? "pipeline.search.idle" : "pipeline.loading");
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
        <div className="pipeline-run">
          {!statusError ? (
            <span role="status" data-testid="pipeline-search-status" className="pipeline-status"
              data-run-state={run?.status ?? "idle"}>
              {status}
            </span>
          ) : null}
          <Button
            type="button"
            variant="ghost" className="pipeline-control h-auto"
            aria-label={searchLabel}
            title={searchLabel}
            disabled={!loaded || searchBusy}
            data-search-state={run?.status ?? "unknown"}
            onClick={() => void searchAction()}
          >
            {searchBusy ? <LoaderCircle className="pipeline-icon pipeline-spin" aria-hidden /> : searchRunning ? <Square className="pipeline-icon" aria-hidden /> : <Play className="pipeline-icon" aria-hidden />}
            <span>{searchLabel}</span>
          </Button>
        </div>
        <div ref={profileRecovery} tabIndex={-1} className="inline-flex min-w-0 max-w-full" role="group" aria-label={text(locale, "pipeline.match.label")}>
          {profileGate === "missing" ? (
            <Button asChild variant="ghost" className="pipeline-control h-auto min-h-11 whitespace-normal">
              <Link href={localePath(locale, "/onboarding")} aria-label={t(locale, "home.profile.add") + " · " + text(locale, "pipeline.group")}>
                {t(locale, "home.profile.add")}
              </Link>
            </Button>
          ) : profileGate === "unavailable" ? (
            <Button type="button" variant="ghost" className="pipeline-control h-auto min-h-11 whitespace-normal"
              aria-label={t(locale, "home.profile.retry") + " · " + text(locale, "pipeline.group")}
              onClick={retryProfile}>
              {t(locale, "home.profile.retry")}
            </Button>
          ) : (
            <Button
              type="button"
              variant="ghost"
              className="pipeline-control h-auto min-h-11"
              aria-label={matchLabel}
              title={profileGate === "loading" ? t(locale, "home.profile.loading") : matchLabel}
              disabled={!loaded || profileGate !== "ready" || match.kind === "busy"}
              data-match-state={match.kind}
              onClick={() => void matchAction()}
            >
              {match.kind === "busy" || profileGate === "loading" ? <LoaderCircle className="pipeline-icon pipeline-spin" aria-hidden /> : <ListChecks className="pipeline-icon" aria-hidden />}
              <span>{match.kind === "busy" ? text(locale, "pipeline.match.busy") : matchFailures > 0 ? text(locale, "pipeline.match.retryLabel") : text(locale, "pipeline.match.label")}</span>
            </Button>
          )}
        </div>
        <div className="pipeline-schedule">
          <label className="pipeline-auto">
            <Checkbox
              checked={automatic}
              disabled={!schedule || autoBusy}
              aria-label={text(locale, "pipeline.auto")}
              aria-describedby="pipeline-auto-hint"
              onCheckedChange={() => void automaticAction()}
            />
            <span aria-hidden="true">{text(locale, "pipeline.autoShort")}</span>
          </label>
          <span id="pipeline-auto-hint" hidden>{text(locale, "pipeline.autoHint")}</span>
          <Popover>
            <PopoverTrigger asChild>
              <Button variant="ghost" type="button" aria-label={copy.autoHelp} className="pipeline-info">
                <CircleHelp className="size-4" aria-hidden />
              </Button>
            </PopoverTrigger>
            <PopoverContent className="shell-popover" collisionPadding={12} aria-label={copy.autoHelp}>
              <strong>{text(locale, "pipeline.auto")}</strong>
              <p>{text(locale, "pipeline.autoHint")}</p>
              {nextRun !== null && Number.isFinite(nextRun) ? (
                <p>{copy.nextRun} · {formatDate(locale, nextRun, { dateStyle: "medium", timeStyle: "short" })}</p>
              ) : null}
            </PopoverContent>
          </Popover>
        </div>
      </div>
      {match.kind === "complete" ? (
        <span className="pipeline-result" role="status" data-testid="pipeline-match-status">
          {text(locale, "pipeline.match.result", { matched: match.matched, failed: match.failedIds.length })}
        </span>
      ) : null}
      {match.kind === "empty" ? <span className="pipeline-result" role="status">{copy.noBatch}</span> : null}
      {statusError ? (
        <div className="pipeline-feedback">
          <span role="status" data-testid="pipeline-status-error">{text(locale, "pipeline.unavailable")}</span>
          <Button type="button" variant="ghost" className="pipeline-control" disabled={autoBusy || searchBusy}
            onClick={() => setRefreshToken((value) => value + 1)}>
            <RefreshCw className="size-4" aria-hidden />{copy.unknownRun}
          </Button>
        </div>
      ) : null}
      {executeFailedId || searchError || autoError || match.kind === "error" ? (
        <div className="pipeline-feedback" role="alert">
          {executeFailedId ? <span>{text(locale, "pipeline.executionFailed")}</span> : null}
          {searchError || autoError ? <span>{text(locale, "pipeline.actionFailed")}</span> : null}
          {match.kind === "error" ? <span>{text(locale, "pipeline.match.error")}</span> : null}
          {executeFailedId ? (
            <Button type="button" className="pipeline-control" disabled={searchBusy} onClick={() => void retryExecution()}>
              {text(locale, "pipeline.search.retry")}
            </Button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
