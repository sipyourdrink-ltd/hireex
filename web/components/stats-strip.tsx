import { cn } from "cn";

export interface Stat {
  id: string;
  label: string;
  value: string;
  delta?: number;
  unit?: string;
  tone?: "ink" | "applied" | "next" | "maybe";
  hint?: string;
}

const TONE_TEXT: Record<NonNullable<Stat["tone"]>, string> = {
  ink: "text-foreground",
  applied: "text-[color:hsl(var(--tier-applied))]",
  next: "text-[color:hsl(var(--tier-next))]",
  maybe: "text-[color:hsl(var(--tier-maybe))]",
};

export function StatsStrip({ stats, className }: { stats: Stat[]; className?: string }) {
  return (
    <div
      className={cn(
        "grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-border bg-border",
        "md:grid-cols-4",
        className,
      )}
    >
      {stats.map((stat) => (
        <StatCell key={stat.id} {...stat} />
      ))}
    </div>
  );
}

function StatCell({ label, value, delta, unit, tone = "ink", hint }: Stat) {
  return (
    <div
      className="flex min-h-[72px] min-w-0 flex-col bg-card px-4 py-3 sm:px-5 sm:py-4"
      title={hint}
    >
      <div className="truncate font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-muted-foreground">
        {label}
      </div>
      <div className="mt-2 flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
        <span className={cn("font-mono text-2xl tracking-tight tabular-nums sm:text-3xl", TONE_TEXT[tone])}>
          {value}
        </span>
        {unit ? (
          <span className="font-mono text-sm text-muted-foreground">{unit}</span>
        ) : null}
        {typeof delta === "number" && delta !== 0 ? (
          <span
            className={cn(
              "ml-1 rounded-full px-1.5 py-0.5 font-mono text-[10px]",
              delta > 0
                ? "bg-[color:hsl(var(--tier-applied))]/10 text-[color:hsl(var(--tier-applied))]"
                : "bg-destructive/10 text-destructive",
            )}
          >
            {delta > 0 ? "+" : "−"}
            {Math.abs(delta)}
          </span>
        ) : null}
      </div>
    </div>
  );
}
