import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { JobCriterion, JobDrawerDetails } from "@/components/job-drawer";
import { DecisionPanel } from "@/components/job-decision";
import { jobDecision, relevantRoles, similarJobsAtOtherEmployers } from "@/lib/job-decision";
import { getJobDetail } from "@/lib/jobs-api";
import copy from "@/messages/lanes/job-decision.json";
import { posting, evidence, requirement, conflictingRegion, employerRegion } from "./fixtures/review-jobs";
import {
  adjacent, comparisonAnchor, comparisonFilter, comparisonJob, comparisonPool, competitor, sameEmployerJobs,
} from "./fixtures/other-employers";

const c = copy.en;
const detail: JobDrawerDetails = { criteria: [], evidence: [{ id: "q", label: "Posting", section: null, quote: "Actual excerpt" }], tailoring_hint: null };
const criterion = (kind: JobCriterion["kind"], label: string): JobCriterion => ({ kind, label, key: label, met: false, evidence_ids: [] });
afterEach(() => vi.unstubAllGlobals());

it("separates an unknown evidence status from the original posting link", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements: [], links: [] })));
  render(<DecisionPanel job={posting} details={null} locale="en" />);
  const link = await screen.findByRole("link", { name: c.source });
  expect(link).toHaveAttribute("href", posting.url);
  expect(link.previousElementSibling?.tagName).toBe("P");
  expect(link.previousElementSibling).toHaveTextContent(c.unknown);
});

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

it.each([
  ["en", "Remote", "US only"],
  ["ru", "Удалённо", "Applicants must reside in the United States."],
  ["he", "מרחוק", "US only"],
] as const)("asks about the quoted restriction without a competing bare label in %s", async (locale, location, region) => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({ profile_version: 2, requirements: [], links: [] })));
  const source = employerRegion.sources[0];
  const card = {
    ...employerRegion, fields: { hiring_region: region }, conflicts: { hiring_region: [location, region] },
    sources: [{ ...source, quote: location, kind: "listing" as const }, { ...source, quote: region }],
  };
  const job = { ...posting, location };
  render(<DecisionPanel job={job} details={null} locale={locale} publicCheck={card} />);
  const question = screen.getByTestId("decision-question");
  expect(question).toHaveTextContent(copy[locale].regionEligibility);
  expect(question).toHaveTextContent(region);
  expect(question).not.toHaveTextContent(location);
  expect(screen.getByRole("link", { name: region })).toHaveAttribute("href", source.source);
  expect(screen.queryByRole("link", { name: location })).not.toBeInTheDocument();
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
});

it("keeps explicit countries and the full remote denial in separate review questions", () => {
  const job = { ...posting, title: "US only", location: "Remote" };
  const source = employerRegion.sources[0];
  const card = {
    ...employerRegion, fields: {}, conflicts: { hiring_region: ["Canada only", "Remote", "US only"] },
    sources: [source, { ...source, quote: "Remote", kind: "listing" as const }, { ...source, quote: "Canada only" }],
  };
  expect(jobDecision(job, null, new Set(), null, card))
    .toEqual({ question: "location", subject: "Canada only / US only", sourceField: "hiring_region" });
  const conflicts = { work_mode: ["Remote", "This role is not remote."] };
  expect(jobDecision(job, null, new Set(), null, { ...card, conflicts }))
    .toEqual({ question: "workMode", subject: "Remote / This role is not remote.", sourceField: "work_mode" });
  expect(jobDecision(job, null, new Set(), null, { ...card, conflicts: {}, fields: { hiring_region: "Remote" } }))
    .toEqual({ question: "location", subject: null });
});

it.each(["Remote worldwide", "Remote (Canada only)"])("keeps a qualified old claim for review (%s)", async (quote) => {
  const source = employerRegion.sources[0];
  const listing = { ...source, quote, kind: "listing" as const };
  const card = {
    ...employerRegion, conflicts: { hiring_region: ["Remote", "US only"] },
    sources: [source, { ...listing, quote: "Remote" }, { ...listing, value: "Remote" }],
  };
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({
    item: posting, previous_id: null, next_id: null, public_check: card,
  })));
  const { public_check } = await getJobDetail(posting.id, {});
  expect(public_check).toEqual(card);
  const expected = { question: "location", subject: quote + " / US only", sourceField: "hiring_region" };
  expect(jobDecision(posting, null, new Set(), null, public_check)).toEqual(expected);
  const legacy = { ...card, sources: [source, { ...listing, quote: "Remote" }, listing] };
  expect(jobDecision(posting, null, new Set(), null, legacy)).toEqual(expected);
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

it("filters employer identity, duplicates and known conflicts from the full pool before the five-card cap", () => {
  const candidates = Array.from({ length: 6 }, (_, i) => comparisonJob(`good-${i}`, `Employer ${i}`));
  const titleMismatch = comparisonJob("unrelated", "Different Industry", { title: "Sales Manager", keywords: ["CRM"] });
  const pool = [...comparisonPool, titleMismatch, ...candidates];
  expect(similarJobsAtOtherEmployers(comparisonAnchor, pool, comparisonFilter).map(({ id }) => id))
    .toEqual([competitor.id, "unconfirmed", "good-0", "good-1", "good-2"]);
  expect(similarJobsAtOtherEmployers(comparisonAnchor, pool, comparisonFilter, true).map(({ id }) => id))
    .toEqual([competitor.id, "unconfirmed", adjacent.id, "good-0", "good-1"]);
  expect(similarJobsAtOtherEmployers({ ...comparisonAnchor, company: "Unknown" }, pool, comparisonFilter)).toEqual([]);
  expect(similarJobsAtOtherEmployers(comparisonAnchor, [...Array(50).fill(sameEmployerJobs[0]), competitor], comparisonFilter))
    .toEqual([]);
});

it("groups duplicate links through the selected posting and a shared off-pool ID", () => {
  const link = (duplicate_of: string) => ({ duplicate_of, similarity: 0.99 });
  const first = comparisonJob("first", "First Employer", { duplicate: link("canonical") });
  const shared = comparisonJob("shared", "Shared Mirror", { duplicate: link("canonical") });
  const anchorCopy = comparisonJob("anchor-copy", "Anchor Mirror", { duplicate: link(comparisonAnchor.id) });
  const trackingCopy = comparisonJob("url-copy", "URL Mirror", { source: "ashby", url: first.url });
  const linkedSelected = { ...comparisonAnchor, duplicate: link("off-page") };
  const throughSelected = comparisonJob("through-selected", "Other Mirror", { duplicate: link("off-page") });
  expect(similarJobsAtOtherEmployers(linkedSelected, [anchorCopy, throughSelected, first, shared, trackingCopy], comparisonFilter))
    .toEqual([first]);
});

it("treats the Airtable missing-company fallback as uncertain on either side", () => {
  const missing = comparisonJob("missing-airtable", "Airtable", { source: "airtable" });
  const known = comparisonJob("known-company", "Airtable", { source: "greenhouse" });
  for (const widen of [false, true]) {
    expect(similarJobsAtOtherEmployers(comparisonAnchor, [missing, known], {}, widen)).toEqual([known]);
    expect(similarJobsAtOtherEmployers(missing, [competitor], {}, widen)).toEqual([]);
  }
});

it("folds full employer labels without conflating distinct accented names", () => {
  const selected = { ...comparisonAnchor, company: "Straße GmbH" };
  const same = comparisonJob("same-label", "  STRASSE　GmbH  ");
  const distinct = comparisonJob("distinct-label", "Strásse GmbH");
  for (const widen of [false, true]) {
    expect(similarJobsAtOtherEmployers(selected, [same, distinct], {}, widen)).toEqual([distinct]);
  }
});

it("ignores boundary BOMs in both employer labels while keeping real names", () => {
  const blank = comparisonJob("bom-only", " \uFEFF ");
  const same = comparisonJob("bom-prefixed", " \uFEFF Synthetic Anchor\uFEFF ");
  const named = comparisonJob("bom-named", "\uFEFF Synthetic Rival ");
  const selected = { ...comparisonAnchor, company: "\uFEFF Synthetic Anchor " };

  for (const widen of [false, true]) {
    expect(similarJobsAtOtherEmployers(selected, [blank, same, named], {}, widen)).toEqual([named]);
    expect(similarJobsAtOtherEmployers(comparisonAnchor, [same, named], {}, widen)).toEqual([named]);
    expect(similarJobsAtOtherEmployers(selected, [comparisonJob("plain", "Synthetic Anchor")], {}, widen))
      .toEqual([]);
    expect(similarJobsAtOtherEmployers(blank, [named], {}, widen)).toEqual([]);
  }
});

it("joins URL, source ID and persisted duplicate links before excluding or capping matches", () => {
  const bridge = comparisonJob("bridge", "Confidential", {
    url: comparisonAnchor.url, source: "lever", source_job_id: "shared-lever-id",
  });
  const sameSourceId = comparisonJob("same-source-id", "Confidential", {
    source: bridge.source, source_job_id: bridge.source_job_id,
  });
  const copy = comparisonJob("copy", "Synthetic Different Label", {
    source: "ashby", duplicate: { duplicate_of: sameSourceId.id, similarity: 0.99 },
  });
  const rivalCopy = comparisonJob("rival-copy", "Synthetic Rival Copy", {
    source: "ashby", duplicate: { duplicate_of: "excluded-twin", similarity: 0.99 },
  });
  const rivalTwin = comparisonJob("excluded-twin", "Confidential", { url: competitor.url });
  const otherSource = comparisonJob("other-source", "Synthetic Other Source", {
    source: "ashby", source_job_id: bridge.source_job_id,
  });
  for (const widen of [false, true]) {
    for (const copies of [[bridge, sameSourceId, copy], [copy, sameSourceId, bridge]]) {
      expect(similarJobsAtOtherEmployers(
        comparisonAnchor, [...copies, competitor, rivalCopy, rivalTwin, otherSource], {}, widen,
      )).toEqual([competitor, otherSource]);
    }
  }
});

function compareResponse(items = comparisonPool) {
  return vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://localhost");
    return Response.json(url.pathname.endsWith("/jobs")
      ? { items, total: items.length, page: 1, page_size: 50, has_next: true }
      : { profile_version: 2, requirements: [], links: [] });
  });
}

it("keeps the default comparison and reuses one request for the separate keyboard-invoked alternatives", async () => {
  const fetchMock = compareResponse();
  const open = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  render(<DecisionPanel job={comparisonAnchor} details={detail} locale="en" originalFilter={comparisonFilter} onOpenComparedJob={open} />);
  const user = userEvent.setup();
  expect(screen.queryByRole("button", { name: c.otherEmployers })).not.toBeInTheDocument();
  const compare = screen.getByRole("button", { name: c.compareRoles });
  compare.focus();
  await user.keyboard("{Enter}");
  for (const row of sameEmployerJobs) {
    expect(await screen.findByRole("link", { name: new RegExp(row.title) })).toBeVisible();
  }
  const alternatives = screen.getByRole("button", { name: c.otherEmployers });
  alternatives.focus();
  await user.keyboard("{Enter}");
  expect(alternatives).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("button", { name: /Synthetic Competitor/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /Cross-board Mirror|Location Conflict|Work Type Conflict|Status Conflict|Score Conflict|Archive Conflict|Without Employer|Platform Neighbors/ })).not.toBeInTheDocument();
  const uncertain = screen.getByRole("button", { name: /Synthetic Unconfirmed/ });
  expect(within(uncertain.closest("li")!).getByText(c.eligibilityUnconfirmed)).toBeVisible();
  const widen = screen.getByRole("button", { name: c.widenOtherEmployers });
  await user.click(widen);
  expect(widen).toHaveAttribute("aria-pressed", "true");
  const target = screen.getByRole("button", { name: /Platform Neighbors/ });
  target.focus();
  await user.keyboard("{Enter}");
  expect(open).toHaveBeenCalledExactlyOnceWith(adjacent.id);
  const calls = fetchMock.mock.calls.map(([input]) => new URL(String(input), "http://localhost"));
  const list = calls.filter((url) => url.pathname.endsWith("/jobs"));
  expect(list).toHaveLength(1);
  expect(Object.fromEntries(list[0].searchParams.entries())).toMatchObject({
    q: "Platform", location: "Haifa", work_type: "hybrid", action: "applied", archived: "false",
    sort: "posted", direction: "asc", min_score: "80", page_size: "50",
  });
});

it("keeps an explicit archive filter in the sole comparable list request", async () => {
  const anchor = { ...comparisonAnchor, archived: true };
  const rival = { ...competitor, archived: true };
  const fetchMock = compareResponse([rival]);
  vi.stubGlobal("fetch", fetchMock);
  render(<DecisionPanel job={anchor} details={detail} locale="en" originalFilter={{ archived: true }} onOpenComparedJob={vi.fn()} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: c.compareRoles }));
  await user.click(await screen.findByRole("button", { name: c.otherEmployers }));
  await user.click(screen.getByRole("button", { name: c.widenOtherEmployers }));
  expect(screen.getByRole("button", { name: /Synthetic Competitor/ })).toBeVisible();
  const list = fetchMock.mock.calls.map(([input]) => new URL(String(input), "http://localhost"))
    .filter((url) => url.pathname.endsWith("/jobs"));
  expect(list).toHaveLength(1);
  expect(list[0].searchParams.get("archived")).toBe("true");
  expect(list[0].searchParams.get("page_size")).toBe("50");
});

it("states that no other employers were found in the results checked", async () => {
  vi.stubGlobal("fetch", compareResponse(sameEmployerJobs));
  render(<DecisionPanel job={comparisonAnchor} details={detail} locale="en" originalFilter={comparisonFilter} onOpenComparedJob={vi.fn()} />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: c.compareRoles }));
  await user.click(await screen.findByRole("button", { name: c.otherEmployers }));
  expect(screen.getByText("None in the results checked")).toBeVisible();
});
