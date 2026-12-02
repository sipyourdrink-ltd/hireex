/* Date-range chip regression — keep the lazy-user "Posted within"
 * pill aligned with what `_build_job_filters` (api/routes/jobs.py)
 * understands as `posted_after`. The pre-existing contract file lives
 * under `web/tests/unit/use-triage-filters.test.ts`, but the workspace
 * vitest config only sweeps `src/**\/__tests__/**\/*.spec.ts` — this
 * spec lives where the runner actually looks.
 *
 * Coverage focus: the two new buckets (`14d`, `30d`) the operator
 * asked for after the 7-day cliff regression. The pure helpers
 * round-trip through URL params + ISO conversion, so we exercise both
 * paths to lock the snapshot.
 */
import { describe, expect, it } from "vitest";

import {
  parseTriageFiltersFromParams,
  postedWithinToIso,
  serialiseTriageFiltersToParams,
} from "../use-triage-filters";

describe("postedWithinToIso (regression: 14d / 30d)", () => {
  const now = new Date("2026-04-30T12:00:00Z");

  it("subtracts 14 days for the '14d' bucket", () => {
    expect(postedWithinToIso("14d", now)).toBe("2026-04-16T12:00:00.000Z");
  });

  it("subtracts 30 days for the '30d' bucket", () => {
    expect(postedWithinToIso("30d", now)).toBe("2026-03-31T12:00:00.000Z");
  });

  it("returns null for 'any' (no posted_after applied)", () => {
    expect(postedWithinToIso("any", now)).toBeNull();
  });
});

describe("URL round-trip for the new buckets", () => {
  it("parses ?posted_within=14d", () => {
    const out = parseTriageFiltersFromParams(
      new URLSearchParams("posted_within=14d"),
    );
    expect(out.posted_within).toBe("14d");
  });

  it("parses ?posted_within=30d", () => {
    const out = parseTriageFiltersFromParams(
      new URLSearchParams("posted_within=30d"),
    );
    expect(out.posted_within).toBe("30d");
  });

  it("falls back to 'any' when an unsupported bucket is passed", () => {
    const out = parseTriageFiltersFromParams(
      new URLSearchParams("posted_within=2years"),
    );
    expect(out.posted_within).toBe("any");
  });

  it("serialises 14d / 30d back into the URL", () => {
    const qs14 = serialiseTriageFiltersToParams({
      source: [],
      work_type: [],
      posted_within: "14d",
      score_floor: null,
    }).toString();
    expect(qs14).toBe("posted_within=14d");

    const qs30 = serialiseTriageFiltersToParams({
      source: [],
      work_type: [],
      posted_within: "30d",
      score_floor: null,
    }).toString();
    expect(qs30).toBe("posted_within=30d");
  });
});
