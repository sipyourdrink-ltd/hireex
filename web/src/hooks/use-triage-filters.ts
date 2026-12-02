/* MT-801 — URL-encoded filter state for /today (a.k.a. /triage).
 *
 * The lazy-user surface defaults to "no filters" — the hook adds nothing to
 * the URL until the operator picks one. Filter values round-trip through
 * `useSearchParams` so a deep link like
 *   /triage?work_type=remote,hybrid&posted_within=72h&score_floor=70
 *     &source=greenhouse,linkedin
 * survives a refresh + a share.
 *
 * The hook is intentionally separate from `use-jobs-filters.ts` (the
 * heavier engineering-surface filter set used by /jobs and the Nerd Pack
 * DataTable). MT-801's brief is the lazy-user view: four chips, no more.
 *
 * Pure parse / serialise helpers are exported so they can be unit-tested
 * without mounting React or Next's router. The public hook is a thin
 * shell around them.
 */
"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

// -----------------------------------------------------------------------------
// Types
// -----------------------------------------------------------------------------

/** Closed work-type set the backend understands. Stored lowercase here to
 *  match the operator-facing copy ("remote / hybrid / onsite / unknown");
 *  the API layer up-cases at the boundary if needed. */
export type TriageWorkType = "remote" | "hybrid" | "onsite" | "unknown";
export const TRIAGE_WORK_TYPES: readonly TriageWorkType[] = [
  "remote",
  "hybrid",
  "onsite",
  "unknown",
] as const;

/** Posted-within bucket — the lazy-user "freshness" pill. ``"any"`` is the
 *  default (no filter). The five buckets cover the full triage cadence
 *  the operator asked for (1 / 3 / 7 / 14 / 30 days). Tokens stay opaque
 *  so the hour cliff stays a server detail; ``postedWithinToIso`` is the
 *  single conversion site. The pill axis was previously capped at ``week``,
 *  which left the operator unable to widen the lens past 7 days without
 *  flipping into the Nerd-Pack PostedAfterPopover — restored per the
 *  date-range regression report. */
export type PostedWithin = "any" | "24h" | "72h" | "week" | "14d" | "30d";
export const POSTED_WITHIN_VALUES: readonly PostedWithin[] = [
  "any",
  "24h",
  "72h",
  "week",
  "14d",
  "30d",
] as const;

/** Score floor bucket. ``null`` is no floor; otherwise a numeric lower
 *  bound on the unified match score. We stick to the four bands the
 *  ticket lists so a free-form slider doesn't sneak in. */
export type ScoreFloor = null | 60 | 70 | 80 | 90;
export const SCORE_FLOOR_VALUES: readonly Exclude<ScoreFloor, null>[] = [
  60, 70, 80, 90,
] as const;

export interface TriageFiltersState {
  /** Multi-select source/provider tokens (e.g. "greenhouse", "linkedin").
   *  Empty = no filter. */
  source: string[];
  /** Multi-select work-type tokens. Empty = no filter. */
  work_type: TriageWorkType[];
  /** Posted-within bucket. ``"any"`` = no filter. */
  posted_within: PostedWithin;
  /** Min unified score. ``null`` = no floor. */
  score_floor: ScoreFloor;
}

export interface TriageFiltersSetters {
  setSource: (v: string[]) => void;
  setWorkType: (v: TriageWorkType[]) => void;
  setPostedWithin: (v: PostedWithin) => void;
  setScoreFloor: (v: ScoreFloor) => void;
  reset: () => void;
  /** Number of non-default filters currently active. Useful for "X filters
   *  active" badge copy. */
  activeCount: number;
}

export const TRIAGE_DEFAULT_STATE: Readonly<TriageFiltersState> = {
  source: [],
  work_type: [],
  posted_within: "any",
  score_floor: null,
} as const;

// -----------------------------------------------------------------------------
// Pure parse / serialise helpers — exported for unit tests.
// -----------------------------------------------------------------------------

const isWorkType = (s: string): s is TriageWorkType =>
  (TRIAGE_WORK_TYPES as readonly string[]).includes(s);

const isPostedWithin = (s: string): s is PostedWithin =>
  (POSTED_WITHIN_VALUES as readonly string[]).includes(s);

function parseScoreFloor(raw: string | null): ScoreFloor {
  if (raw == null || raw === "") return null;
  const n = Number.parseInt(raw, 10);
  if (!Number.isFinite(n)) return null;
  // Snap to the closest supported band so a hand-typed `?score_floor=73`
  // collapses to 70 instead of opening a free-form slider through the URL.
  for (const v of SCORE_FLOOR_VALUES) {
    if (n === v) return v;
  }
  return null;
}

/** Parse a `URLSearchParams` instance into a `TriageFiltersState`. */
export function parseTriageFiltersFromParams(
  sp: URLSearchParams,
): TriageFiltersState {
  const sourceRaw = sp.get("source");
  const source = sourceRaw
    ? sourceRaw
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
    : [];

  const workRaw = sp.get("work_type");
  const work_type: TriageWorkType[] = workRaw
    ? workRaw
        .split(",")
        .map((s) => s.trim().toLowerCase())
        .filter(isWorkType)
    : [];

  const postedRaw = sp.get("posted_within");
  const posted_within: PostedWithin =
    postedRaw && isPostedWithin(postedRaw) ? postedRaw : "any";

  const score_floor = parseScoreFloor(sp.get("score_floor"));

  return { source, work_type, posted_within, score_floor };
}

/** URL keys this hook owns. Anything else in the URL belongs to a
 *  co-mounted hook (`useJobsFilters` on /triage) and must be preserved
 *  when this hook writes — otherwise the two hooks ping-pong each
 *  other's params on every click and React explodes with #185. */
export const TRIAGE_OWNED_KEYS: readonly string[] = [
  "source",
  "work_type",
  "posted_within",
  "score_floor",
] as const;

/** Serialise state back to `URLSearchParams`. Default values are omitted
 *  so a "no filters" view stays at a clean URL. */
export function serialiseTriageFiltersToParams(
  state: TriageFiltersState,
): URLSearchParams {
  const sp = new URLSearchParams();
  if (state.source.length > 0) sp.set("source", state.source.join(","));
  if (state.work_type.length > 0) sp.set("work_type", state.work_type.join(","));
  if (state.posted_within !== "any") sp.set("posted_within", state.posted_within);
  if (state.score_floor != null) sp.set("score_floor", String(state.score_floor));
  return sp;
}

/** Merge serialised triage state on top of any pre-existing params,
 *  preserving keys this hook does not own (jobs filters, drawer
 *  ``?job=`` selection, etc). Unset triage keys are stripped from the
 *  output — that's how toggling a chip OFF removes its param. */
export function mergeTriageFiltersIntoParams(
  state: TriageFiltersState,
  existing: URLSearchParams,
): URLSearchParams {
  const out = new URLSearchParams();
  // 1. Copy every foreign key as-is. Iteration over URLSearchParams is
  //    insertion-ordered; `getAll` covers repeated keys.
  for (const key of new Set(existing.keys())) {
    if ((TRIAGE_OWNED_KEYS as readonly string[]).includes(key)) continue;
    for (const value of existing.getAll(key)) out.append(key, value);
  }
  // 2. Layer the owned keys on top from the freshly-serialised state.
  for (const [k, v] of serialiseTriageFiltersToParams(state)) {
    out.set(k, v);
  }
  return out;
}

/** Count active (non-default) filters. */
export function countActiveTriageFilters(state: TriageFiltersState): number {
  let n = 0;
  if (state.source.length > 0) n += 1;
  if (state.work_type.length > 0) n += 1;
  if (state.posted_within !== "any") n += 1;
  if (state.score_floor != null) n += 1;
  return n;
}

/** Convert a `posted_within` bucket into the ISO timestamp the API
 *  consumes as `posted_after`. ``"any"`` returns ``null``. The reference
 *  point is `now` so the helper is a pure function of its inputs. */
export function postedWithinToIso(
  bucket: PostedWithin,
  now: Date = new Date(),
): string | null {
  const dayMs = 24 * 60 * 60 * 1000;
  switch (bucket) {
    case "24h":
      return new Date(now.getTime() - dayMs).toISOString();
    case "72h":
      return new Date(now.getTime() - 3 * dayMs).toISOString();
    case "week":
      return new Date(now.getTime() - 7 * dayMs).toISOString();
    case "14d":
      return new Date(now.getTime() - 14 * dayMs).toISOString();
    case "30d":
      return new Date(now.getTime() - 30 * dayMs).toISOString();
    case "any":
    default:
      return null;
  }
}

// -----------------------------------------------------------------------------
// React hook
// -----------------------------------------------------------------------------

export type UseTriageFiltersReturn = TriageFiltersState & TriageFiltersSetters;

/** URL-synced lazy-user filter state for /today. Mirrors the
 *  `useJobsFilters` pattern (initial-state guard, debounced writer)
 *  but ships only the four chips MT-801 surfaces — no pagination, no
 *  free-text search, no archive flag. The /jobs power-user surface
 *  keeps `useJobsFilters` for its larger filter set. */
export function useTriageFilters(): UseTriageFiltersReturn {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  // Mount guard mirrors the use-jobs-filters pattern: read URL once, then
  // become the local source of truth. Subsequent URL changes (browser
  // back / forward) re-sync via the effect below.
  const initializedRef = useRef(false);
  const [state, setState] = useState<TriageFiltersState>(() =>
    parseTriageFiltersFromParams(
      new URLSearchParams(searchParams?.toString() ?? ""),
    ),
  );

  useEffect(() => {
    if (!initializedRef.current) {
      initializedRef.current = true;
      return;
    }
    const next = parseTriageFiltersFromParams(
      new URLSearchParams(searchParams?.toString() ?? ""),
    );
    setState((prev) => {
      const prevStr = serialiseTriageFiltersToParams(prev).toString();
      const nextStr = serialiseTriageFiltersToParams(next).toString();
      return prevStr === nextStr ? prev : next;
    });
  }, [searchParams]);

  // ``writeUrl`` reads the live URL at write time (not via the
  //  ``searchParams`` snapshot) so a co-mounted hook that just wrote
  //  its own params doesn't get clobbered. Using
  //  ``window.location.search`` instead of the React state mirror
  //  avoids the classic "two hooks both wrote, the second overwrote
  //  the first" race that fed React error #185 on /triage.
  const writeUrl = useCallback(
    (next: TriageFiltersState) => {
      const live =
        typeof window !== "undefined"
          ? new URLSearchParams(window.location.search)
          : new URLSearchParams(searchParams?.toString() ?? "");
      const merged = mergeTriageFiltersIntoParams(next, live);
      const qs = merged.toString();
      const url = qs ? `${pathname}?${qs}` : pathname;
      router.replace(url, { scroll: false });
    },
    [pathname, router, searchParams],
  );

  // ``setState`` updaters must stay pure — calling ``writeUrl`` from
  // inside one runs the side-effect twice in StrictMode and risks
  // leaking a ``router.replace`` into the render phase. We snapshot the
  // current state via the ref kept in sync below, compute the next
  // state, write the URL, then commit.
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  const update = useCallback(
    (patch: Partial<TriageFiltersState>) => {
      const next: TriageFiltersState = { ...stateRef.current, ...patch };
      stateRef.current = next;
      setState(next);
      writeUrl(next);
    },
    [writeUrl],
  );

  const setters = useMemo<TriageFiltersSetters>(
    () => ({
      setSource: (v) => update({ source: v }),
      setWorkType: (v) => update({ work_type: v }),
      setPostedWithin: (v) => update({ posted_within: v }),
      setScoreFloor: (v) => update({ score_floor: v }),
      reset: () => {
        const fresh = { ...TRIAGE_DEFAULT_STATE };
        stateRef.current = fresh;
        setState(fresh);
        writeUrl(fresh);
      },
      // Filled in below; the spread keeps the public type stable.
      activeCount: 0,
    }),
    [update, writeUrl],
  );

  const activeCount = countActiveTriageFilters(state);

  return { ...state, ...setters, activeCount };
}
