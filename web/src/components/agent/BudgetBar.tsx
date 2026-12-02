/* Horizontal usage bar for an agent budget (tokens, http calls, wall).
 *
 *  Three colour bands (under 80% / under 100% / over budget) keep the
 *  status legible at a glance without requiring the operator to read
 *  the numeric label. */
"use client";

import { Card, CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export interface BudgetBarProps {
  label: string;
  spent: number;
  ceiling: number;
  /** Optional unit label appended after the numeric value (e.g. "tok"). */
  unit?: string;
  className?: string;
}

function pct(spent: number, ceiling: number): number {
  if (ceiling <= 0) return 0;
  return Math.min(100, Math.max(0, (spent / ceiling) * 100));
}

function bandClass(ratio: number): string {
  if (ratio >= 1) return "bg-rose-500";
  if (ratio >= 0.8) return "bg-amber-500";
  return "bg-emerald-500";
}

export function BudgetBar({
  label,
  spent,
  ceiling,
  unit,
  className,
}: BudgetBarProps) {
  const ratio = ceiling > 0 ? spent / ceiling : 0;
  const width = pct(spent, ceiling);
  return (
    <Card className={cn("gap-2 py-3", className)}>
      <CardContent className="flex flex-col gap-2 px-4">
        <div className="flex items-baseline justify-between gap-3">
          <span className="text-xs font-medium text-foreground">{label}</span>
          <span className="font-mono text-[11px] text-muted-foreground">
            {spent.toLocaleString()} / {ceiling.toLocaleString()}
            {unit ? ` ${unit}` : ""}
          </span>
        </div>
        <div
          className="h-2 w-full overflow-hidden rounded-full bg-muted"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={ceiling}
          aria-valuenow={spent}
          aria-label={label}
        >
          <div
            className={cn("h-full transition-[width]", bandClass(ratio))}
            style={{ width: `${width}%` }}
          />
        </div>
      </CardContent>
    </Card>
  );
}
