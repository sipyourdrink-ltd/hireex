/* Horizontal row of 5 axis score chips for the job drawer (T-420).
   Each chip shows a short label and the 0-10 value with a color band:
   green >=7, amber 4-6, rose <4. Null values render as an em-dash in
   muted tone. Hover a chip to see per-axis reasoning in a HoverCard —
   backend hasn't split reasoning per-axis yet, so today's tooltip
   surfaces a consistent fallback plus the shared raw reasoning; the
   API is ready to accept per-axis strings once the scoring prompt
   starts emitting them. */

import type { Job } from "@/lib/api";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { cn } from "@/lib/utils";

type AxisKey = "role_fit" | "stack_match" | "ai_depth" | "salary_potential" | "growth";

interface AxisDef {
  key: AxisKey;
  label: string;
  long: string;
}

const AXES: AxisDef[] = [
  { key: "role_fit", label: "Role", long: "Role fit" },
  { key: "stack_match", label: "Stack", long: "Stack match" },
  { key: "ai_depth", label: "AI", long: "AI depth" },
  { key: "salary_potential", label: "$", long: "Salary potential" },
  { key: "growth", label: "Growth", long: "Growth" },
];

function toneForScore(score: number | null | undefined): string {
  if (score == null) {
    return "bg-muted/40 text-muted-foreground border-border";
  }
  if (score >= 7) {
    return "bg-emerald-50 text-emerald-800 border-emerald-200/60 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/40";
  }
  if (score >= 4) {
    return "bg-amber-50 text-amber-800 border-amber-200/60 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/40";
  }
  return "bg-rose-50 text-rose-800 border-rose-200/60 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800/40";
}

/** Resolve the per-axis reasoning string. Falls back to a shared hint
 *  when the backend hasn't split reasoning yet — matches the job drawer
 *  TODO comment. Once `job.role_fit_reasoning` et al. ship, wire them
 *  here and the fallback drops out automatically. */
function reasoningFor(job: Job, key: AxisKey): string | null {
  const fieldName = `${key}_reasoning` as const;
  const specific = (job as Record<string, unknown>)[fieldName];
  if (typeof specific === "string" && specific.trim().length > 0) {
    return specific;
  }
  return null;
}

export function ScoreBreakdown({ job, className }: { job: Job; className?: string }) {
  return (
    <div
      className={cn("flex flex-wrap items-center gap-1.5", className)}
      role="list"
      aria-label="Score axes"
    >
      {AXES.map(({ key, label, long }) => {
        const value = job[key] ?? null;
        const specific = reasoningFor(job, key);
        return (
          <HoverCard key={key} openDelay={150} closeDelay={80}>
            <HoverCardTrigger asChild>
              <button
                type="button"
                role="listitem"
                aria-label={`${long}: ${value ?? "—"}/10`}
                className={cn(
                  "inline-flex min-w-[3.5rem] items-center justify-between gap-1.5 rounded-md border px-2 py-0.5 text-xs font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                  toneForScore(value),
                )}
              >
                <span className="uppercase tracking-wide opacity-80">{label}</span>
                <span className="tabular-nums">{value ?? "—"}</span>
              </button>
            </HoverCardTrigger>
            <HoverCardContent side="bottom" align="start" className="w-80 text-sm">
              <div className="mb-1 flex items-center justify-between gap-2">
                <span className="font-medium">{long}</span>
                <span
                  className={cn(
                    "rounded-md border px-1.5 py-0.5 text-[11px] tabular-nums",
                    toneForScore(value),
                  )}
                >
                  {value ?? "—"}/10
                </span>
              </div>
              <p className="whitespace-pre-wrap text-muted-foreground">
                {specific ??
                  "Per-axis reasoning not yet provided by backend. See Full reasoning in the drawer below."}
              </p>
            </HoverCardContent>
          </HoverCard>
        );
      })}
    </div>
  );
}
