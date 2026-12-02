/**
 * buildStats — adapter that projects ``/jobs/stats`` payloads onto the
 * five-KPI ``Stat[]`` shape consumed by ``StatsStrip``.
 *
 * Mapping:
 *   • today         — ``scored_today`` (postings scored since 00:00 local).
 *   • in_inbox      — Applied-band + Next bands of ``by_bucket`` (unseen
 *                     rows ≥ the threshold the operator triages on).
 *   • applied_today — ``applied_today`` count (user_action='applied' with
 *                     user_action_ts inside today UTC, excluding archived).
 *                     Supersedes the lifetime ``applied`` tally — a number
 *                     that barely moves on a given day buried the signal
 *                     the operator opens the dashboard to check.
 *   • dedup_hit     — ``dedup_hit_rate`` as a 0–100 % string. Falls back
 *                     to ``0`` when the semantic-dedup pipeline is dark.
 *   • scorer_cost   — Not exposed by the backend today; render an em-dash
 *                     so the cell still occupies its column slot.
 *
 * Returning ``Stat[]`` (not ``Record<…, Stat>``) keeps the StatsStrip API
 * positional — the strip orders cells in array sequence so the call-site
 * controls the visual order.
 */

import type { Stat } from "@/components/hireex/stats-strip";
import type { JobStats } from "@/lib/api";

const FMT_INT = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

/** Convert the /jobs/stats response into the StatsStrip cell list. */
export function buildStats(raw: JobStats | undefined): Stat[] {
  // Defensive defaults so the strip renders zero-state cells while the
  // first request is in flight (StatsStrip itself has no skeleton).
  const scoredToday = raw?.scored_today ?? 0;
  const foundToday = raw?.found_today ?? 0;
  const appliedBand = raw?.by_bucket.applied ?? 0;
  const nextBand = raw?.by_bucket.next ?? 0;
  const dedupHitPct = Math.round(((raw?.dedup_hit_rate ?? 0) * 100));

  // Δ-vs-collected for the today cell: how many of the rows scored today
  // were brand-new (collected today). Surfaces the "pipeline is keeping
  // up" signal without a separate query.
  const todayDelta = scoredToday - foundToday;

  const deltaSign = todayDelta > 0 ? "+" : "−";
  const deltaAbs = FMT_INT.format(Math.abs(todayDelta));
  const todayDeltaHint =
    todayDelta === 0
      ? "Scoring is keeping pace with ingest today."
      : todayDelta > 0
        ? `Scored ${deltaAbs} more than were ingested today — backlog shrinking.`
        : `Ingested ${deltaAbs} more than scored today — ${deltaSign}${deltaAbs} postings are queued for scoring.`;

  return [
    {
      id: "today",
      label: "Scored today",
      value: FMT_INT.format(scoredToday),
      unit: "jobs",
      delta: todayDelta === 0 ? undefined : todayDelta,
      hint:
        "Postings the scorer processed since 00:00 UTC. The chip " +
        "compares today's scored count against today's ingested " +
        "count — negative = scoring is behind, positive = catching up.",
      deltaHint: todayDeltaHint,
    },
    {
      id: "in_inbox",
      label: "In inbox",
      value: FMT_INT.format(appliedBand + nextBand),
      unit: "≥70",
      tone: "next",
      hint:
        "Unseen rows scored ≥70 (Applied + Next tier). These are the " +
        "postings worth triaging right now.",
      unitHint:
        "Score threshold — only rows at or above 70 land in this bucket.",
    },
    {
      id: "applied_today",
      label: "Applied today",
      value: FMT_INT.format(raw?.applied_today ?? 0),
      unit: "jobs",
      tone: "applied",
      hint:
        "Postings you marked Applied since 00:00 UTC. Resets every " +
        "midnight.",
    },
    {
      id: "dedup_hit",
      label: "Dedup hit",
      value: `${dedupHitPct}`,
      unit: "%",
      tone: "maybe",
      hint:
        "Share of the last 7 days of ingested postings that the " +
        "semantic-dedup layer recognised as a duplicate of an already-" +
        "scored row (cosine ≥ 0.97 on BAAI/bge-small-en-v1.5). A " +
        "high number = most work is de-duped locally, saving scorer " +
        "tokens.",
    },
    {
      id: "scorer_cost",
      label: "Scorer cost",
      value: "—",
      unit: "$",
      hint:
        "USD spent on the scoring LLM today. We'll show this once " +
        "your first scoring run finishes.",
    },
  ];
}
