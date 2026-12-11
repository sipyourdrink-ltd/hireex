import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { JobCriterion, JobDrawerDetails } from "@/components/job-drawer";
import { DecisionPanel } from "@/components/job-decision";
import { jobDecision, relevantRoles } from "@/lib/job-decision";
import copy from "@/messages/lanes/job-decision.json";
import { posting, evidence, requirement, conflictingRegion, employerRegion } from "./fixtures/review-jobs";

const c = copy.en;
const detail: JobDrawerDetails = { criteria: [], evidence: [{ id: "q", label: "Posting", section: null, quote: "Actual excerpt" }], tailoring_hint: null };
const criterion = (kind: JobCriterion["kind"], label: string): JobCriterion => ({ kind, label, key: label, met: false, evidence_ids: [] });
afterEach(() => vi.unstubAllGlobals());

it("puts an incompatible location above a high numeric score and an ambiguous salary", () => {
  const high = { ...posting, salary_period: null };
  expect(jobDecision(high, { ...detail, criteria: [criterion("preference","Hybrid"),criterion("requirement","US residency")] }))
    .toEqual({ question: "requirement", subject: "US residency" });
  expect(jobDecision(high, detail).question).toBe("pay");
  expect(jobDecision(posting, null).question).toBe("evidence");
  expect(jobDecision({ ...posting, location: "Remote" }, detail).question).toBe("location");
});

it("surfaces a changed evidence source before an optional preference", () => {
  const details = { ...detail, criteria: [criterion("preference","Hybrid")] };
  const snapshot = { profile_version: 2, requirements: [requirement], links: [evidence] };
  expect(jobDecision(posting, details, new Set(), snapshot)).toEqual({ question: "evidence", subject: "Review sample" });
});

it("supports an explicit preference exception and preserves the evidence, source and numerical score", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements: [], links: [] })));
  render(<DecisionPanel job={posting} details={{ ...detail, criteria: [criterion("preference","Hybrid")] }} locale="en" />);
  const user = userEvent.setup();
  expect(screen.getByTestId("decision-question")).toHaveTextContent(c.preference);
  await user.click(screen.getByRole("checkbox"));
  expect(screen.getByTestId("decision-question")).toHaveTextContent(c.review);
  expect(screen.getByRole("link", { name: c.source })).toHaveAttribute("href", posting.url);
  expect(screen.getByText("Actual excerpt")).toBeVisible();
  expect(posting.score).toBe(97);
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
});

it("keeps adjacent roles opt-in and filters out irrelevant same-level roles", () => {
  const near = { ...posting, id: "near", title: "Staff Platform Engineer" };
  const adjacent = { ...posting, id: "analytics", title: "Data Services Engineer" };
  const unrelated = { ...posting, id: "sales", title: "Senior Sales Manager", keywords: ["CRM"] };
  expect(relevantRoles(posting,[posting,near,adjacent,unrelated],"platform")).toEqual([near]);
  expect(relevantRoles(posting,[posting,near,adjacent,unrelated],"platform",true)).toEqual([near,adjacent]);
});

it.each([undefined, null, "", "  "])("uses the selected title until widening an empty search (%s)", (query) => {
  const near = { ...posting, id: "near", title: "Staff Platform Engineer" };
  const adjacent = { ...posting, id: "adjacent", title: "Data Services Engineer" };
  const pool = [posting, near, adjacent];
  expect(relevantRoles(posting, pool, query)).toEqual([near]);
  expect(relevantRoles(posting, pool, query, true)).toEqual([near, adjacent]);
});

it("shows the current location conflict and both sources beside an older favorable score", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements: [], links: [] })));
  render(<DecisionPanel job={posting} details={{ ...detail, score: 97 }} locale="en" publicCheck={conflictingRegion} />);
  const question = screen.getByTestId("decision-question");
  expect(question).toHaveTextContent(c.location);
  expect(question).toHaveTextContent("US only");
  for (const source of conflictingRegion.sources) {
    expect(screen.getByRole("link", { name: source.quote })).toHaveAttribute("href", source.source);
  }
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
});

it("shows a single employer restriction and its source when a saved location check says met", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements: [], links: [] })));
  const saved = {
    ...detail, score: 97, evaluated_at: "2026-11-30T12:00:00Z",
    criteria: [{ ...criterion("requirement", "Location eligibility"), met: true }],
    evidence: [{ ...detail.evidence[0], quote: "Remote worldwide" }],
  };
  render(<DecisionPanel job={{ ...posting, location: "US only" }} details={saved} locale="en" publicCheck={employerRegion} />);
  const question = screen.getByTestId("decision-question");
  expect(question).toHaveTextContent("Does the employer’s hiring region include where you will work?");
  expect(question).toHaveTextContent("US only");
  expect(screen.getByRole("link", { name: "US only" })).toHaveAttribute("href", posting.url);
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
});

it("does not reopen a cited employer restriction or treat an expired or copied claim as authoritative", () => {
  const job = { ...posting, location: "Remote worldwide" };
  const [source] = employerRegion.sources;
  const saved = { ...detail, evaluated_at: "2026-11-30T12:00:00Z" };
  const cited = { ...saved, evidence: [{ ...detail.evidence[0], source: "posting" as const, quote: source.quote }] };
  expect(jobDecision(job, cited, new Set(), null, employerRegion).question).toBe("review");
  const profile = { ...saved, evidence: [{ ...detail.evidence[0], source: "profile" as const, quote: source.quote }] };
  expect(jobDecision(job, profile, new Set(), null, employerRegion).question).toBe("regionEligibility");
  for (const row of [{ ...source, fresh: false }, { ...source, kind: "syndicated" as const }]) {
    expect(jobDecision(job, saved, new Set(), null, { ...employerRegion, sources: [row] }).question).toBe("review");
  }
});
