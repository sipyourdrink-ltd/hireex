/* MT-951 — per-user pipeline admin page.
 *
 * Surfaces three cards (Ingest / Scoring / Agent) plus four control
 * buttons (pause, resume, tick, quarantine). Reads through TanStack
 * Query's auto-refetch (30 s background poll) so an operator who
 * clicks a button sees the new state without a manual reload.
 *
 * Renders plain `<table>` markup — `data-table-primitives` (MT-873)
 * lives in a sibling agent's worktree and may not have landed in this
 * branch; the spec calls out the graceful-degradation path explicitly.
 */
"use client";

import { use } from "react";

import { PipelineView } from "./_components/pipeline-view";

export default function AdminUserPipelinePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  return <PipelineView userId={id} />;
}
