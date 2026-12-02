/* Static DAG topology for the Discovery-agent Overview viz.
 *
 * Six columns left-to-right: Signal Channels · Seed Queries · Companies ·
 * Extraction · Dedup · Job Postings. Nodes inside each column are
 * auto-y-spaced around a shared midline so the canvas stays balanced
 * regardless of which column is currently tallest.
 *
 * Edges are fixed — the story is told by particles, not by the graph
 * topology. Edges exist between every sensible column pair (channels →
 * companies, channels → queries, queries → extraction, companies →
 * extraction, extraction → dedup, dedup → sinks, sinks → sinks), so a
 * particle mapper always has a canonical path to travel along. */

import type { DagColumn, DagEdgeSpec, DagNodeId, DagNodeSpec } from "./types";

/** Column x-positions. ReactFlow treats these as viewport pixels before
 *  fitView; after fitView the proportions are what matter. */
const COLUMN_X: Record<DagColumn, number> = {
  channels: 0,
  queries: 220,
  companies: 440,
  extraction: 660,
  dedup: 880,
  sinks: 1100,
};

/** Vertical spacing between nodes inside a column, in px. */
const ROW_STEP = 86;

/** Static node roster. Order per column is preserved for the y-layout. */
const NODE_SPECS: readonly DagNodeSpec[] = [
  // --- Signal Channels ---
  {
    id: "ch:yc_batch",
    kind: "channel",
    column: "channels",
    label: "Y Combinator batch",
    sublabel: "Latest YC-backed startups",
    tone: "next",
    deepLink: "/agent/signals?channel=yc_batch",
  },
  {
    id: "ch:funding_rss",
    kind: "channel",
    column: "channels",
    label: "Funding news",
    sublabel: "Companies that just raised",
    tone: "next",
    deepLink: "/agent/signals?channel=funding_rss",
  },
  {
    id: "ch:hn",
    kind: "channel",
    column: "channels",
    label: "Hacker News \"Who's Hiring\"",
    sublabel: "Monthly HN thread",
    tone: "next",
    deepLink: "/agent/signals?channel=hn_who_hiring",
  },
  {
    id: "ch:conf_speaker",
    kind: "channel",
    column: "channels",
    label: "Conference speakers",
    sublabel: "AI/tech conf line-ups",
    tone: "next",
    deepLink: "/agent/signals?channel=conf_speaker",
  },
  {
    id: "ch:x_post",
    kind: "channel",
    column: "channels",
    label: "X / Twitter posts",
    sublabel: "Job-hiring tweets",
    tone: "next",
    deepLink: "/agent/signals?channel=x_post",
  },
  {
    id: "ch:github_contrib",
    kind: "channel",
    column: "channels",
    label: "GitHub contributors",
    sublabel: "Active open-source",
    tone: "next",
    deepLink: "/agent/signals?channel=github_contrib",
  },
  {
    id: "ch:employee_update",
    kind: "channel",
    column: "channels",
    label: "Employee job updates",
    sublabel: "LinkedIn / handles",
    tone: "next",
    deepLink: "/agent/signals?channel=employee_update",
  },
  // --- Seed Queries ---
  {
    id: "bk:seed_queries",
    kind: "bucket",
    column: "queries",
    label: "Search queries",
    sublabel: "LinkedIn / ATS searches",
    tone: "ink",
    deepLink: "/agent/queries",
  },
  // --- Companies ---
  {
    id: "bk:companies_tracked",
    kind: "bucket",
    column: "companies",
    label: "Tracked companies",
    sublabel: "Actively hunting",
    tone: "applied",
    deepLink: "/agent/companies?status=tracked",
  },
  {
    id: "bk:companies_dormant",
    kind: "bucket",
    column: "companies",
    label: "Dormant companies",
    sublabel: "Waiting to verify",
    tone: "skip",
    deepLink: "/agent/companies?status=dormant",
  },
  // --- Extraction ---
  {
    id: "bk:path_a_ats",
    kind: "bucket",
    column: "extraction",
    label: "ATS direct",
    sublabel: "Greenhouse / Lever / etc.",
    tone: "ink",
    deepLink: "/agent/probes?kind=poll_ats",
  },
  {
    id: "bk:path_b_schema_org",
    kind: "bucket",
    column: "extraction",
    label: "Structured metadata",
    sublabel: "schema.org on careers pages",
    tone: "skip",
    deepLink: "/agent/probes?kind=probe_careers_page",
  },
  {
    id: "bk:path_c_html",
    kind: "bucket",
    column: "extraction",
    label: "HTML scraper",
    sublabel: "Parse careers pages",
    tone: "skip",
    deepLink: "/agent/probes?kind=probe_careers_page",
  },
  {
    id: "bk:path_d_llm",
    kind: "bucket",
    column: "extraction",
    label: "AI extractor",
    sublabel: "LLM parses custom HTML",
    tone: "maybe",
    deepLink: "/agent/probes?kind=extract_custom_html",
  },
  // --- Dedup ---
  {
    id: "bk:dedup_l1",
    kind: "bucket",
    column: "dedup",
    label: "Exact duplicates",
    sublabel: "By external_id",
    tone: "skip",
  },
  {
    id: "bk:dedup_l2",
    kind: "bucket",
    column: "dedup",
    label: "Fuzzy duplicates",
    sublabel: "Title + company match",
    tone: "skip",
  },
  {
    id: "bk:dedup_l3",
    kind: "bucket",
    column: "dedup",
    label: "Semantic duplicates",
    sublabel: "Embedding similarity",
    tone: "teal",
  },
  // --- Sinks ---
  {
    id: "sink:agent_postings",
    kind: "sink",
    column: "sinks",
    label: "Staging buffer",
    sublabel: "Before promotion",
    tone: "applied",
  },
  {
    id: "sink:job_listings",
    kind: "sink",
    column: "sinks",
    label: "Live jobs",
    sublabel: "Promoted to the triage inbox",
    tone: "applied",
    deepLink: "/",
  },
] as const;

/** Static edge roster — one entry per visible connection. Keeping the
 *  edges stable makes particle IDs readable and the layout predictable. */
const EDGE_SPECS: readonly DagEdgeSpec[] = [
  // channels → companies
  ...(
    [
      "ch:yc_batch",
      "ch:funding_rss",
      "ch:hn",
      "ch:conf_speaker",
      "ch:x_post",
      "ch:github_contrib",
      "ch:employee_update",
    ] as const
  ).map((id) => ({
    id: `${id}->bk:companies_tracked`,
    source: id,
    target: "bk:companies_tracked" as DagNodeId,
  })),
  // queries → extraction (LinkedIn / ATS primarily)
  {
    id: "bk:seed_queries->bk:path_a_ats",
    source: "bk:seed_queries",
    target: "bk:path_a_ats",
  },
  {
    id: "bk:seed_queries->bk:path_b_schema_org",
    source: "bk:seed_queries",
    target: "bk:path_b_schema_org",
  },
  // companies → extraction
  {
    id: "bk:companies_tracked->bk:path_a_ats",
    source: "bk:companies_tracked",
    target: "bk:path_a_ats",
  },
  {
    id: "bk:companies_tracked->bk:path_b_schema_org",
    source: "bk:companies_tracked",
    target: "bk:path_b_schema_org",
  },
  {
    id: "bk:companies_tracked->bk:path_c_html",
    source: "bk:companies_tracked",
    target: "bk:path_c_html",
  },
  {
    id: "bk:companies_tracked->bk:path_d_llm",
    source: "bk:companies_tracked",
    target: "bk:path_d_llm",
  },
  {
    id: "bk:companies_tracked->bk:companies_dormant",
    source: "bk:companies_tracked",
    target: "bk:companies_dormant",
  },
  // extraction → dedup
  {
    id: "bk:path_a_ats->bk:dedup_l1",
    source: "bk:path_a_ats",
    target: "bk:dedup_l1",
  },
  {
    id: "bk:path_b_schema_org->bk:dedup_l1",
    source: "bk:path_b_schema_org",
    target: "bk:dedup_l1",
  },
  {
    id: "bk:path_c_html->bk:dedup_l2",
    source: "bk:path_c_html",
    target: "bk:dedup_l2",
  },
  {
    id: "bk:path_d_llm->bk:dedup_l3",
    source: "bk:path_d_llm",
    target: "bk:dedup_l3",
  },
  {
    id: "bk:path_a_ats->bk:dedup_l2",
    source: "bk:path_a_ats",
    target: "bk:dedup_l2",
  },
  {
    id: "bk:path_a_ats->bk:dedup_l3",
    source: "bk:path_a_ats",
    target: "bk:dedup_l3",
  },
  // dedup → sinks
  {
    id: "bk:dedup_l1->sink:agent_postings",
    source: "bk:dedup_l1",
    target: "sink:agent_postings",
  },
  {
    id: "bk:dedup_l2->sink:agent_postings",
    source: "bk:dedup_l2",
    target: "sink:agent_postings",
  },
  {
    id: "bk:dedup_l3->sink:agent_postings",
    source: "bk:dedup_l3",
    target: "sink:agent_postings",
  },
  // staging → promoted
  {
    id: "sink:agent_postings->sink:job_listings",
    source: "sink:agent_postings",
    target: "sink:job_listings",
  },
] as const;

export function nodePositions(): Map<DagNodeId, { x: number; y: number }> {
  const byColumn = new Map<DagColumn, DagNodeSpec[]>();
  for (const spec of NODE_SPECS) {
    const bucket = byColumn.get(spec.column) ?? [];
    bucket.push(spec);
    byColumn.set(spec.column, bucket);
  }
  const positions = new Map<DagNodeId, { x: number; y: number }>();
  for (const [col, items] of byColumn) {
    const midY = ((items.length - 1) * ROW_STEP) / 2;
    items.forEach((spec, idx) => {
      positions.set(spec.id, {
        x: COLUMN_X[col],
        y: idx * ROW_STEP - midY,
      });
    });
  }
  return positions;
}

export function nodeById(id: DagNodeId): DagNodeSpec | undefined {
  return NODE_SPECS.find((n) => n.id === id);
}

/** Lookup table from channel slug (SSE `ref_ids.channel` value) to the
 *  matching channel node. The SSE stream uses the audit `signal_consumed`
 *  convention of lowercase_with_underscores. */
export const CHANNEL_SLUG_TO_NODE: Readonly<Record<string, DagNodeId>> = {
  yc_batch: "ch:yc_batch",
  funding_rss: "ch:funding_rss",
  hn: "ch:hn",
  hn_who_hiring: "ch:hn",
  conf_speaker: "ch:conf_speaker",
  x_post: "ch:x_post",
  github_contrib: "ch:github_contrib",
  employee_update: "ch:employee_update",
};

export { COLUMN_X, EDGE_SPECS, NODE_SPECS, ROW_STEP };
