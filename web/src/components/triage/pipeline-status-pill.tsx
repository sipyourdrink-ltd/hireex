"use client";

/**
 * MT-803 — Pipeline status pill.
 *
 * Three-state user-visible health indicator that lives at the top of
 * ``/today``. Polls ``GET /triage/pipeline-status`` every 30 s and
 * renders one of:
 *
 * * green dot — last cycle ≤ 30 min AND new rows landed in the last 2 h.
 *   Copy: "Last refresh: 12 min ago".
 * * amber dot — pipeline is alive but no fresh rows yet.
 *   Copy: "Refreshing now…".
 * * red dot — pipeline is paused (last cycle > 2 h ago, or never).
 *   Click → POST ``/triage/refresh`` (rate-limited per plan; over-cap
 *   surfaces a friendly retry-tomorrow toast).
 *
 * Server contract is FROZEN — see :mod:`api.routes.triage`. The verdict
 * comes back in ``status.health`` so the pill never has to reason about
 * client-side wall-clock skew.
 *
 * MT-801 will plug this component into the ``/today`` shell. Import as:
 *
 *   import { PipelineStatusPill } from
 *     "@/components/triage/pipeline-status-pill";
 *
 * Props are intentionally minimal — the component owns its own query +
 * mutation so MT-801 only has to drop ``<PipelineStatusPill />`` into
 * the eyebrow row.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import { useCallback } from "react";
import { toast } from "sonner";

import {
  ApiError,
  getPipelineStatus,
  refreshPipeline,
  type PipelineHealth,
  type PipelineStatus,
} from "@/lib/api";
import { track } from "@/lib/analytics";
import { usePlan } from "@/lib/plan";
import { cn } from "@/lib/utils";

const POLL_INTERVAL_MS = 30_000;

const DOT_CLASS: Record<PipelineHealth, string> = {
  green: "bg-emerald-500",
  amber: "bg-amber-400",
  red: "bg-red-500",
};

const PILL_CLASS: Record<PipelineHealth, string> = {
  green:
    "border-emerald-600/30 bg-emerald-600/10 text-emerald-700 dark:text-emerald-400",
  amber:
    "border-amber-400/30 bg-amber-400/10 text-amber-700 dark:text-amber-400",
  red: "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400",
};

const RTF = new Intl.RelativeTimeFormat(undefined, {
  style: "short",
  numeric: "auto",
});

/** Format an ISO timestamp as "12 min ago", "2 h ago", "—". */
function formatAgo(iso: string | null | undefined): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const seconds = (t - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return RTF.format(Math.round(seconds), "second");
  if (abs < 3600) return RTF.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return RTF.format(Math.round(seconds / 3600), "hour");
  return RTF.format(Math.round(seconds / 86400), "day");
}

export interface PipelineStatusPillProps {
  /** Optional class hook so MT-801 can lay it out. */
  className?: string;
}

export function PipelineStatusPill({
  className,
}: PipelineStatusPillProps): React.ReactElement {
  const t = useTranslations("app.pipeline_status");
  const qc = useQueryClient();
  const { plan } = usePlan();
  const router = useRouter();

  const { data, isLoading } = useQuery<PipelineStatus>({
    queryKey: ["triage", "pipeline-status"],
    queryFn: getPipelineStatus,
    refetchInterval: POLL_INTERVAL_MS,
    refetchOnWindowFocus: true,
    staleTime: 0,
  });

  const refresh = useMutation({
    mutationFn: refreshPipeline,
    onSuccess: () => {
      toast.success(t("refresh_queued"));
      // Force a re-poll so amber lights up immediately.
      void qc.invalidateQueries({
        queryKey: ["triage", "pipeline-status"],
      });
    },
    onError: (err: unknown) => {
      if (err instanceof ApiError && err.status === 429) {
        const targetPlan = plan === "plus" ? "pro" : "plus";
        const ctaLabel =
          plan === "plus"
            ? t("refresh_rate_limited_cta_pro")
            : t("refresh_rate_limited_cta_plus");
        track({ name: "pipeline_429_toast_view", props: { plan } });
        toast.error(t("refresh_rate_limited"), {
          action: {
            label: ctaLabel,
            onClick: () =>
              router.push(
                `/pricing?upgrade=${targetPlan}&from=pipeline_429`,
              ),
          },
        });
        return;
      }
      toast.error(t("refresh_failed"));
    },
  });

  const onClick = useCallback(() => {
    if (data?.health !== "red" || refresh.isPending) return;
    refresh.mutate();
  }, [data?.health, refresh]);

  // Default to amber while loading — the spinner is the loud signal.
  const health: PipelineHealth = data?.health ?? "amber";
  const cycleLabel = data?.last_cycle_at ? formatAgo(data.last_cycle_at) : "—";

  const label = (() => {
    if (isLoading || !data) return t("loading");
    if (health === "green") return t("green_label", { ago: cycleLabel });
    if (health === "amber") return t("amber_label");
    return t("red_label");
  })();

  const interactive = health === "red";
  const Tag = interactive ? "button" : "span";

  return (
    <Tag
      type={interactive ? "button" : undefined}
      onClick={interactive ? onClick : undefined}
      disabled={interactive ? refresh.isPending : undefined}
      data-health={health}
      data-pending={refresh.isPending || undefined}
      aria-live="polite"
      aria-label={
        interactive
          ? t("red_aria")
          : t("status_aria", { health: t(`health_${health}` as const) })
      }
      className={cn(
        "inline-flex items-center gap-2 rounded-full border px-3 py-1.5",
        "text-xs font-medium tabular-nums",
        PILL_CLASS[health],
        interactive
          ? "cursor-pointer transition-colors hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-60"
          : "cursor-default",
        className,
      )}
    >
      <span
        className={cn(
          "inline-block h-2 w-2 flex-shrink-0 rounded-full",
          DOT_CLASS[health],
          refresh.isPending && "animate-pulse",
        )}
        aria-hidden
      />
      <span>{label}</span>
    </Tag>
  );
}
