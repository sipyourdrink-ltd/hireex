/* MT-962 — signed-in home page wiring contract.
 *
 * Vitest pool is node-only (see web/vitest.config.ts), so we can't
 * mount the React tree. Instead we snapshot the source of the home
 * page module: the only contract we care about is that `/` keeps
 * mounting `<AgentRunVisualizer />` with the always-on
 * `staleMinutes={0}` (the marketing-grade variant per the ticket — no
 * 24 h honesty fallback on the homepage), and that it exposes the
 * triage CTA so the legacy MT-32 entry-point intent stays addressable.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const PAGE_PATH = fileURLToPath(
  new URL("../page.tsx", import.meta.url),
);

const SOURCE = readFileSync(PAGE_PATH, "utf8");

describe("MT-962 — signed-in home (`/`) mounts the agent visualizer", () => {
  it("imports AgentRunVisualizer from the MT-954 component", () => {
    expect(SOURCE).toMatch(
      /from\s+"@\/components\/agent\/AgentRunVisualizer"/,
    );
  });

  it("renders <AgentRunVisualizer /> with always-on staleMinutes={0}", () => {
    expect(SOURCE).toMatch(/<AgentRunVisualizer\s+staleMinutes=\{0\}\s*\/>/);
  });

  it("exposes the legacy /triage CTA so MT-32's bookmark intent stays live", () => {
    expect(SOURCE).toMatch(/href="\/triage"/);
  });

  it("ships the marketing copy line in EN + RU", () => {
    expect(SOURCE).toContain("Your team of agents is already at work.");
    expect(SOURCE).toContain("Ваша команда агентов уже в работе.");
  });

  it("stays a client component (next-intl useLocale needs CSR)", () => {
    expect(SOURCE.startsWith('/* MT-962')).toBe(true);
    expect(SOURCE).toMatch(/^"use client";$/m);
  });
});
