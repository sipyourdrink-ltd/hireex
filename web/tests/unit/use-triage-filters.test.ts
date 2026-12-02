/* MT-801 — unit coverage for the lazy-user triage filter helpers.
 *
 * The hook itself is a thin wrapper around three pure functions that
 * round-trip the URL state (parse / serialise / count). Hitting them
 * directly avoids mounting React or stubbing Next's router and keeps
 * the test fast + deterministic.
 *
 * Run with: `pnpm exec vitest run tests/unit` (vitest is configured at
 * the workspace root once MT-801 lands; until then this file is the
 * authoritative contract for the four-chip URL surface).
 */
import { describe, expect, it } from "vitest";

import {
  countActiveTriageFilters,
  parseTriageFiltersFromParams,
  postedWithinToIso,
  serialiseTriageFiltersToParams,
  TRIAGE_DEFAULT_STATE,
  type TriageFiltersState,
} from "../../src/hooks/use-triage-filters";

describe("parseTriageFiltersFromParams", () => {
  it("returns defaults for an empty URL", () => {
    const out = parseTriageFiltersFromParams(new URLSearchParams());
    expect(out).toEqual(TRIAGE_DEFAULT_STATE);
  });

  it("parses comma-separated source tokens", () => {
    const sp = new URLSearchParams("source=greenhouse,linkedin");
    expect(parseTriageFiltersFromParams(sp).source).toEqual([
      "greenhouse",
      "linkedin",
    ]);
  });

  it("filters unknown work_type tokens", () => {
    const sp = new URLSearchParams("work_type=remote,unicorn,onsite");
    expect(parseTriageFiltersFromParams(sp).work_type).toEqual([
      "remote",
      "onsite",
    ]);
  });

  it("falls back to 'any' for an invalid posted_within", () => {
    const sp = new URLSearchParams("posted_within=fortnight");
    expect(parseTriageFiltersFromParams(sp).posted_within).toBe("any");
  });

  it("snaps unsupported score_floor to null", () => {
    const sp = new URLSearchParams("score_floor=73");
    expect(parseTriageFiltersFromParams(sp).score_floor).toBeNull();
  });

  it("accepts supported score_floor bands", () => {
    for (const band of [60, 70, 80, 90]) {
      const sp = new URLSearchParams(`score_floor=${band}`);
      expect(parseTriageFiltersFromParams(sp).score_floor).toBe(band);
    }
  });
});

describe("serialiseTriageFiltersToParams", () => {
  it("emits an empty string for the default state", () => {
    expect(
      serialiseTriageFiltersToParams({ ...TRIAGE_DEFAULT_STATE }).toString(),
    ).toBe("");
  });

  it("round-trips a fully populated state", () => {
    const state: TriageFiltersState = {
      source: ["greenhouse", "linkedin"],
      work_type: ["remote", "hybrid"],
      posted_within: "72h",
      score_floor: 80,
    };
    const sp = serialiseTriageFiltersToParams(state);
    const parsed = parseTriageFiltersFromParams(sp);
    expect(parsed).toEqual(state);
  });

  it("omits keys at default values", () => {
    const state: TriageFiltersState = {
      ...TRIAGE_DEFAULT_STATE,
      source: ["greenhouse"],
    };
    const qs = serialiseTriageFiltersToParams(state).toString();
    expect(qs).toBe("source=greenhouse");
  });
});

describe("countActiveTriageFilters", () => {
  it("counts zero on the default state", () => {
    expect(countActiveTriageFilters({ ...TRIAGE_DEFAULT_STATE })).toBe(0);
  });

  it("counts each populated dimension exactly once", () => {
    const state: TriageFiltersState = {
      source: ["greenhouse"],
      work_type: ["remote", "hybrid"],
      posted_within: "24h",
      score_floor: 70,
    };
    expect(countActiveTriageFilters(state)).toBe(4);
  });
});

describe("postedWithinToIso", () => {
  it("returns null for 'any'", () => {
    expect(postedWithinToIso("any")).toBeNull();
  });

  it("subtracts the right window for each bucket", () => {
    const now = new Date("2026-04-30T12:00:00Z");
    expect(postedWithinToIso("24h", now)).toBe("2026-04-29T12:00:00.000Z");
    expect(postedWithinToIso("72h", now)).toBe("2026-04-27T12:00:00.000Z");
    expect(postedWithinToIso("week", now)).toBe("2026-04-23T12:00:00.000Z");
    // Date-range regression — the chip used to cap at "week"; the
    // 14d / 30d buckets restore parity with the Nerd-Pack
    // PostedAfterPopover. The runtime contract is covered under
    // ``src/hooks/__tests__/use-triage-filters.spec.ts`` which the
    // workspace vitest config actually picks up.
    expect(postedWithinToIso("14d", now)).toBe("2026-04-16T12:00:00.000Z");
    expect(postedWithinToIso("30d", now)).toBe("2026-03-31T12:00:00.000Z");
  });
});
