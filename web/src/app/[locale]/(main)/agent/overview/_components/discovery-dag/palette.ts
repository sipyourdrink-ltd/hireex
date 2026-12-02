/* Event-kind → particle visual recipe.
 *
 * Every audit event that the viz cares about collapses down to a single
 * `ParticlePalette` plus a `(from, to)` node pair. Keeping the mapping
 * declarative means `use-audit-stream.ts` can stay a thin adapter and
 * the renderer never branches on event strings. */

import {
  CHANNEL_SLUG_TO_NODE,
  nodeById,
} from "./topology";
import type {
  DagEvent,
  DagNodeId,
  DagTone,
  ParticlePalette,
} from "./types";

/** CSS-var reference for a given tone. Tailwind-level `text-*` / `bg-*`
 *  classes are not used for the particle body — we inline an SVG `fill`
 *  so framer-motion can interpolate without recompiling Tailwind. */
export function toneCssVar(tone: DagTone): string {
  switch (tone) {
    case "ink":
      return "var(--primary)";
    case "applied":
      return "var(--tier-applied)";
    case "next":
      return "var(--tier-next)";
    case "maybe":
      return "var(--tier-maybe)";
    case "skip":
      return "var(--tier-skip)";
    case "teal":
      // No dedicated teal token in the oat-milk preset; chart-2 (olive)
      // is cool enough to read as teal next to the warm accents.
      return "var(--chart-2)";
    case "destructive":
      return "var(--destructive)";
  }
}

const SMALL: Omit<ParticlePalette, "tone"> = {
  size: "small",
  lifetimeMs: 2_400,
  batchable: true,
};

const MEDIUM: Omit<ParticlePalette, "tone"> = {
  size: "medium",
  lifetimeMs: 2_800,
  batchable: false,
};

const LARGE: Omit<ParticlePalette, "tone"> = {
  size: "large",
  lifetimeMs: 3_200,
  batchable: false,
};

/** Known audit-event strings. The backend emits more (e.g. `tick_start`,
 *  `boot_complete`) — those are filtered out by `use-audit-stream`. */
type MappedEvent =
  | "signal_consumed"
  | "company_promoted"
  | "company_demoted"
  | "task_completed"
  | "probe_fire"
  | "dedup_hit"
  | "job_posting_new"
  | "probe_all_tiers_exhausted";

/** Shape the caller provides — only the fields the palette reads. */
export interface RawFrame {
  readonly event: string;
  readonly ts: string | null;
  readonly refIds?: Record<string, unknown>;
}

function paletteFor(tone: DagTone, shape: Omit<ParticlePalette, "tone">): ParticlePalette {
  return { tone, ...shape };
}

function strField(refs: Record<string, unknown> | undefined, key: string): string | undefined {
  const v = refs?.[key];
  return typeof v === "string" ? v : undefined;
}

function numField(refs: Record<string, unknown> | undefined, key: string): number | undefined {
  const v = refs?.[key];
  return typeof v === "number" ? v : undefined;
}

/** Translate one audit frame into a `DagEvent`, or `null` if the frame
 *  has no visual representation (boot_complete, tick boundaries, etc). */
export function mapFrameToDagEvent(
  frame: RawFrame,
  index: number,
): DagEvent | null {
  if (!isMapped(frame.event)) return null;

  const id = frame.ts
    ? `${frame.ts}#${index}`
    : `idx-${index}-${Math.random().toString(36).slice(2, 8)}`;

  switch (frame.event as MappedEvent) {
    case "signal_consumed": {
      const channel = strField(frame.refIds, "channel");
      const from =
        channelToNode(channel) ??
        pickChannelByHash(
          strField(frame.refIds, "target_id") ?? frame.ts ?? id,
        );
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from,
        to: "bk:companies_tracked",
        palette: paletteFor("next", SMALL),
        refIds: frame.refIds,
      };
    }
    case "company_promoted": {
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from: "bk:companies_tracked",
        to: "bk:companies_tracked",
        palette: paletteFor("applied", MEDIUM),
        refIds: frame.refIds,
      };
    }
    case "company_demoted": {
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from: "bk:companies_tracked",
        to: "bk:companies_dormant",
        palette: paletteFor("skip", SMALL),
        refIds: frame.refIds,
      };
    }
    case "task_completed": {
      const kind = strField(frame.refIds, "kind") ?? "";
      if (kind === "poll_ats") {
        return {
          id,
          ts: frame.ts,
          event: frame.event,
          from: "bk:companies_tracked",
          to: "bk:path_a_ats",
          palette: paletteFor("ink", SMALL),
          refIds: frame.refIds,
        };
      }
      if (kind === "probe_careers_page") {
        return {
          id,
          ts: frame.ts,
          event: frame.event,
          from: "bk:companies_tracked",
          // Default to Path B (Schema.org JSON-LD) when the audit frame
          // lacks an explicit outcome tier — same fallback the planner uses.
          to: "bk:path_b_schema_org",
          palette: paletteFor("skip", SMALL),
          refIds: frame.refIds,
        };
      }
      if (kind === "fire_query") {
        return {
          id,
          ts: frame.ts,
          event: frame.event,
          from: "bk:seed_queries",
          to: "bk:path_a_ats",
          palette: paletteFor("next", SMALL),
          refIds: frame.refIds,
        };
      }
      if (kind === "crawl_signal_channel") {
        const channel = strField(frame.refIds, "channel");
        const targetId = strField(frame.refIds, "target_id");
        const from =
          channelToNode(channel) ??
          pickChannelByHash(targetId ?? frame.ts ?? id);
        return {
          id,
          ts: frame.ts,
          event: frame.event,
          from,
          to: "bk:companies_tracked",
          palette: paletteFor("next", SMALL),
          refIds: frame.refIds,
        };
      }
      return null;
    }
    case "probe_fire": {
      const kind = strField(frame.refIds, "kind") ?? "";
      if (kind === "extract_custom_html") {
        return {
          id,
          ts: frame.ts,
          event: frame.event,
          from: "bk:path_d_llm",
          to: "bk:path_d_llm",
          palette: paletteFor("maybe", LARGE),
          refIds: frame.refIds,
        };
      }
      // Generic probe pulse lands on Path B as a minor spark.
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from: "bk:path_b_schema_org",
        to: "bk:path_b_schema_org",
        palette: paletteFor("skip", SMALL),
        refIds: frame.refIds,
      };
    }
    case "dedup_hit": {
      const layer = numField(frame.refIds, "layer") ?? 1;
      const target: DagNodeId =
        layer >= 3 ? "bk:dedup_l3" : layer === 2 ? "bk:dedup_l2" : "bk:dedup_l1";
      // We don't know which extraction path produced the candidate; use
      // Path A as the upstream default (LinkedIn/ATS is the hot path).
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from: "bk:path_a_ats",
        to: target,
        palette: paletteFor(layer >= 3 ? "teal" : "skip", SMALL),
        refIds: frame.refIds,
      };
    }
    case "job_posting_new": {
      return {
        id,
        ts: frame.ts,
        event: frame.event,
        from: "bk:dedup_l1",
        to: "sink:agent_postings",
        palette: paletteFor("applied", MEDIUM),
        refIds: frame.refIds,
      };
    }
    case "probe_all_tiers_exhausted": {
      // No particle — the root component listens for this event and
      // flashes the canvas border. Returning null keeps the queue lean.
      return null;
    }
  }
}

function isMapped(event: string): boolean {
  switch (event) {
    case "signal_consumed":
    case "company_promoted":
    case "company_demoted":
    case "task_completed":
    case "probe_fire":
    case "dedup_hit":
    case "job_posting_new":
    case "probe_all_tiers_exhausted":
      return true;
    default:
      return false;
  }
}

function channelToNode(channel: string | undefined): DagNodeId | null {
  if (!channel) return null;
  const hit = CHANNEL_SLUG_TO_NODE[channel];
  if (!hit) return null;
  // Confirm the node actually exists in our topology (cheap sanity).
  return nodeById(hit) ? hit : null;
}

/** Deterministic channel fallback — when the audit frame omits the
 *  human-readable slug (current coordinator emits UUID `target_id`
 *  only) we spread particles across all channel nodes so the viz
 *  still reads as "signals arriving from everywhere". */
const CHANNEL_FALLBACK_ORDER: readonly DagNodeId[] = [
  "ch:yc_batch",
  "ch:funding_rss",
  "ch:hn",
  "ch:conf_speaker",
  "ch:x_post",
  "ch:github_contrib",
  "ch:employee_update",
] as const;

function pickChannelByHash(seed: string): DagNodeId {
  let hash = 0;
  for (let i = 0; i < seed.length; i++) {
    hash = (hash * 31 + seed.charCodeAt(i)) | 0;
  }
  const idx = Math.abs(hash) % CHANNEL_FALLBACK_ORDER.length;
  return CHANNEL_FALLBACK_ORDER[idx]!;
}

export const PARTICLE_BUDGET = 40;
