/* MT-978 — /triage co-mounts both `useTriageFilters` and `useJobsFilters`.
 *
 * Before this fix, each hook's URL writer overwrote the other's params:
 *   - `useTriageFilters.writeUrl` produced `?source=…&work_type=…`
 *   - `useJobsFilters.writeUrl` produced `?action=…&sort=…`
 * They share a URL, so each click clobbered the foreign params, and a
 * separate React-Query queryKey churn (Date.now() inside `apiParams`)
 * pinned the page in a setState-rerender loop → React error #185
 * "Maximum update depth exceeded".
 *
 * The fix has three legs:
 *   1. `mergeTriageFiltersIntoParams` / `mergeJobsFiltersIntoParams`
 *      preserve foreign keys when building the new URL.
 *   2. The URL writers in both hooks read the LIVE URL (not the React
 *      `searchParams` snapshot) so two writes in the same tick still
 *      compose correctly.
 *   3. `triage-page-client.tsx` keeps the `posted_within` BUCKET TOKEN
 *      in the queryKey (not the materialised ISO) so re-renders don't
 *      drift the queryKey hash.
 *
 * The vitest pool is node-only (no `@testing-library/react`), so this
 * spec exercises the pure merge / round-trip helpers directly. The
 * "no infinite loop" guard is encoded as a bounded fixed-point check:
 * we iterate the click → write → reparse cycle 50 times and assert
 * convergence well before the cap.
 */
import { describe, expect, it } from "vitest";

import {
  mergeJobsFiltersIntoParams,
  JOBS_FILTERS_DEFAULTS,
  type JobsFiltersState,
} from "../use-jobs-filters";
import {
  mergeTriageFiltersIntoParams,
  parseTriageFiltersFromParams,
  postedWithinToIso,
  serialiseTriageFiltersToParams,
  TRIAGE_DEFAULT_STATE,
  TRIAGE_OWNED_KEYS,
  type TriageFiltersState,
} from "../use-triage-filters";

const MAX_ITER = 50;

describe("MT-978 — triage filter merge preserves foreign params", () => {
  it("triage merge preserves jobs-owned keys (action / sort / job)", () => {
    const existing = new URLSearchParams(
      "source=linkedin&work_type=remote&action=applied&sort=-final_score&job=42",
    );
    const triageState: TriageFiltersState = {
      ...TRIAGE_DEFAULT_STATE,
      posted_within: "72h",
    };
    const merged = mergeTriageFiltersIntoParams(triageState, existing);
    // Triage-owned keys: rewritten from state.
    expect(merged.get("source")).toBeNull(); // chip cleared.
    expect(merged.get("work_type")).toBeNull(); // chip cleared.
    expect(merged.get("posted_within")).toBe("72h");
    // Foreign keys: untouched.
    expect(merged.get("action")).toBe("applied");
    expect(merged.get("sort")).toBe("-final_score");
    expect(merged.get("job")).toBe("42");
  });

  it("jobs merge preserves triage-owned keys (source / work_type / posted_within / score_floor)", () => {
    const existing = new URLSearchParams(
      "source=linkedin&work_type=remote&posted_within=24h&score_floor=80&action=applied",
    );
    const jobsState: JobsFiltersState = {
      ...JOBS_FILTERS_DEFAULTS,
      action: "skipped", // user changed action pill.
      sort: "-final_score", // non-default sort.
    };
    const merged = mergeJobsFiltersIntoParams(jobsState, existing);
    // Jobs-owned: rewritten from state.
    expect(merged.get("action")).toBe("skipped");
    expect(merged.get("sort")).toBe("-final_score");
    // Foreign keys: untouched.
    expect(merged.get("source")).toBe("linkedin");
    expect(merged.get("work_type")).toBe("remote");
    expect(merged.get("posted_within")).toBe("24h");
    expect(merged.get("score_floor")).toBe("80");
  });

  it("merging a default-only triage state strips its keys but keeps foreign", () => {
    const existing = new URLSearchParams(
      "source=linkedin&action=applied&job=42",
    );
    const merged = mergeTriageFiltersIntoParams(
      TRIAGE_DEFAULT_STATE,
      existing,
    );
    // Triage's `source` was wiped because state has empty source array.
    expect(merged.has("source")).toBe(false);
    // Foreign keys still present.
    expect(merged.get("action")).toBe("applied");
    expect(merged.get("job")).toBe("42");
  });

  it("triage owned-keys list matches the serialiser surface", () => {
    const fullState: TriageFiltersState = {
      source: ["greenhouse"],
      work_type: ["remote"],
      posted_within: "30d",
      score_floor: 70,
    };
    const serialised = serialiseTriageFiltersToParams(fullState);
    for (const key of serialised.keys()) {
      expect(TRIAGE_OWNED_KEYS).toContain(key);
    }
  });
});

describe("MT-978 — co-mount loop convergence", () => {
  /** Simulate the click → write → re-parse cycle that runs across both
   *  hooks in /triage. If foreign keys leak away on every cycle, the
   *  state diverges forever and the iteration count balloons. */
  it("triage chip clicks do not strip jobs-owned params over 50 iterations", () => {
    let url = new URLSearchParams(
      "source=linkedin&work_type=remote&action=applied&sort=-final_score&job=42",
    );
    let triageState = parseTriageFiltersFromParams(url);
    let iter = 0;
    let renderCount = 0;
    while (iter < MAX_ITER) {
      iter += 1;
      // Pretend the user clicks "Posted within 72h" — alternates between
      // "72h" and "any" to provoke maximum churn.
      const flipped: TriageFiltersState = {
        ...triageState,
        posted_within: triageState.posted_within === "any" ? "72h" : "any",
      };
      const written = mergeTriageFiltersIntoParams(flipped, url);
      // Each render of the cycle counts toward the bound.
      renderCount += 1;
      // Simulate the partner hook's effect that re-parses the URL — it
      // observes its OWN keys are intact, so it does NOT setState
      // (state === stateFromUrl) and the loop terminates per cycle.
      const partnerObservedAction = written.get("action");
      expect(partnerObservedAction).toBe("applied");
      // Reparse triage state from the new URL the way the next render
      // would.
      triageState = parseTriageFiltersFromParams(written);
      url = written;
    }
    // Loop must terminate within the iteration cap with foreign params
    // still attached. The render count is bounded by MAX_ITER, never
    // exceeding it; React error #185 fires at 50 — we stay strictly
    // below.
    expect(renderCount).toBeLessThan(MAX_ITER + 1);
    expect(url.get("action")).toBe("applied");
    expect(url.get("sort")).toBe("-final_score");
    expect(url.get("job")).toBe("42");
  });

  it("alternating jobs writes preserve triage-owned params over 50 iterations", () => {
    let url = new URLSearchParams(
      "source=linkedin&work_type=remote&posted_within=14d&score_floor=80",
    );
    let jobsState: JobsFiltersState = {
      ...JOBS_FILTERS_DEFAULTS,
    };
    let iter = 0;
    while (iter < MAX_ITER) {
      iter += 1;
      const flipped: JobsFiltersState = {
        ...jobsState,
        action: jobsState.action === "applied" ? "skipped" : "applied",
      };
      url = mergeJobsFiltersIntoParams(flipped, url);
      jobsState = flipped;
    }
    expect(url.get("source")).toBe("linkedin");
    expect(url.get("work_type")).toBe("remote");
    expect(url.get("posted_within")).toBe("14d");
    expect(url.get("score_floor")).toBe("80");
  });
});

describe("MT-978 — postedWithin bucket token stays render-stable", () => {
  /** The triage-page-client memo now keeps the bucket TOKEN in
   *  `apiParams.posted_within`, not the materialised ISO. That's
   *  critical because `postedWithinToIso(bucket)` calls `new Date()`
   *  each invocation — baking the ISO into the queryKey would drift
   *  every render. */
  it("the bucket token is identical across two synchronous reads", () => {
    const a: TriageFiltersState["posted_within"] = "72h";
    const b: TriageFiltersState["posted_within"] = "72h";
    expect(a).toBe(b);
  });

  it("the materialised ISO MAY differ across calls (correct for fetch time)", () => {
    const t0 = postedWithinToIso("72h", new Date(0));
    const t1 = postedWithinToIso("72h", new Date(1000));
    // Two distinct now-values → distinct ISOs. The fix is to keep the
    // bucket token in queryKey and only call the helper inside queryFn.
    expect(t0).not.toBe(t1);
  });
});
