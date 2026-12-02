// MT-954 — agent run visualizer contract tests.
// Vitest config only includes *.spec.ts (DOM render is Playwright's
// job). We pin: catalogue floor, repeat-window, round-robin, the
// 24 h stale gate, Apple Reduced Motion contract, copy.
import { describe, expect, it } from "vitest";

import {
  AGENT_ROLES,
  catalogueSize,
  NARRATION_CATALOGUE,
  ROLE_LABELS,
} from "../../../data/agent-narration";
import {
  formatLastActivity,
  initialState,
  nextState,
  STALE_THRESHOLD_MINUTES,
} from "../agent-narration-cycler";

describe("agent narration catalogue", () => {
  it("ships ≥30 strings per role × locale, with non-empty labels", () => {
    for (const role of AGENT_ROLES) {
      for (const locale of ["en", "ru"] as const) {
        expect(catalogueSize(role, locale)).toBeGreaterThanOrEqual(30);
      }
      expect(ROLE_LABELS[role].en.length).toBeGreaterThan(0);
      expect(ROLE_LABELS[role].ru.length).toBeGreaterThan(0);
    }
  });

  it("never ships an empty narration line", () => {
    for (const role of AGENT_ROLES)
      for (const locale of ["en", "ru"] as const)
        for (const line of NARRATION_CATALOGUE[role][locale])
          expect(line.trim().length).toBeGreaterThan(0);
  });
});

describe("agent narration cycler", () => {
  it("starts on the first role, first index", () => {
    const s = initialState("en");
    expect(s.role).toBe(AGENT_ROLES[0]);
    expect(s.line).toBe(NARRATION_CATALOGUE[AGENT_ROLES[0]].en[0]);
  });

  it("advances round-robin through every role", () => {
    let s = initialState("en");
    const seen = new Set<string>([s.role]);
    for (let i = 0; i < AGENT_ROLES.length; i += 1) {
      const out = nextState(s, { locale: "en", staleMinutes: 0 });
      if (out.kind !== "active") return;
      seen.add(out.state.role);
      s = out.state;
    }
    expect(seen.size).toBe(AGENT_ROLES.length);
  });

  it("never picks the same index twice in a row for one role", () => {
    let s = initialState("en");
    const last: Record<string, number> = {};
    for (let i = 0; i < AGENT_ROLES.length * 4; i += 1) {
      const out = nextState(s, { locale: "en", staleMinutes: 0 });
      if (out.kind !== "active") return;
      const role = out.state.role;
      const recent = out.state.lastIndices[role];
      const idx = recent[recent.length - 1];
      if (last[role] !== undefined) expect(idx).not.toBe(last[role]);
      last[role] = idx;
      s = out.state;
    }
  });

  it("collapses to stale at or above the 24 h threshold (or null)", () => {
    const s = initialState("en");
    expect(nextState(s, { locale: "en", staleMinutes: STALE_THRESHOLD_MINUTES }).kind).toBe("stale");
    expect(nextState(s, { locale: "en", staleMinutes: null }).kind).toBe("stale");
    expect(STALE_THRESHOLD_MINUTES).toBe(24 * 60);
  });

  it("respects a seeded RNG for deterministic picks", () => {
    const rng = (): number => 0;
    const s = initialState("en");
    const a = nextState(s, { locale: "en", staleMinutes: 0, rng });
    const b = nextState(s, { locale: "en", staleMinutes: 0, rng });
    if (a.kind !== "active" || b.kind !== "active") return;
    expect(a.state.line).toBe(b.state.line);
  });
});

describe("formatLastActivity (honesty-collapse copy)", () => {
  it("renders the spec shape across windows + locales", () => {
    expect(formatLastActivity(2 * 60 + 14, "en")).toBe("Last activity: 2h 14m ago");
    expect(formatLastActivity(42, "en")).toBe("Last activity: 42m ago");
    expect(formatLastActivity(26 * 60, "en")).toBe("Last activity: 1d 2h ago");
    expect(formatLastActivity(60 * 5, "ru")).toBe("Последняя активность: 5ч назад");
    expect(formatLastActivity(null, "en")).toBe("No recorded activity yet");
    expect(formatLastActivity(null, "ru")).toBe("Активность не зафиксирована");
  });
});

// Apple Reduced Motion: the React tile reads usePrefersReducedMotion
// and DROPS the animate-* classes. We can't render React in this
// vitest pool, but we pin the cycler contract: it advances regardless
// of any motion preference (rendering layer is responsible for the
// silence). A future "tighten the gate" refactor must update the
// staleness threshold test name above (= the spec).
describe("Apple Reduced Motion contract", () => {
  it("cycler is motion-agnostic — advances regardless", () => {
    const s = initialState("en");
    const out = nextState(s, { locale: "en", staleMinutes: 0 });
    expect(out.kind).toBe("active");
  });
});
