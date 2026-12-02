"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { useConfirmAction } from "@/components/confirm-dialog";
import { StatStrip } from "@/components/procs/stat-strip";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LogViewer } from "@/components/ui/log-viewer";
import { useLogStats } from "@/hooks/use-log-stats";
import { useLogStream } from "@/hooks/use-log-stream";
import { useProcMetrics } from "@/hooks/use-proc-metrics";
import {
  getProc,
  procAction,
  type ProcAction,
  type ProcName,
  type ProcStatus,
} from "@/lib/api";

const DEFAULT_ARGS: Record<ProcName, string> = {
  // Ingest has no pinned --source anymore; the CLI fans out over every
  // provider enabled in /settings. Keep defaults tight: 30 rows per query.
  ingest: "--limit 30",
  // Score defaults to timeout=0 (see __main__.py score_command) so the
  // operator can let it run until they click Stop. Endless flag not
  // needed — the command loops until the queue drains.
  score: "--batch-size 10 --max-concurrent 5",
};

/** Run-mode presets surfaced in the UI. Translated to CLI flags in
 *  `argsForMode`. "one-shot" = one pass and exit (supervisor reschedules
 *  on its own interval). "endless" = keep looping inside the subprocess
 *  forever (adds --endless). */
type RunMode = "one-shot" | "endless";

function argsForMode(base: string, mode: RunMode): string {
  // ``"".split(/\s+/)`` returns ``[""]``, not ``[]`` — drop empties so the
  // joined output for mode="one-shot" with empty base is "", not " ".
  const tokens = base
    .trim()
    .split(/\s+/)
    .filter((t) => t !== "" && t !== "--endless");
  if (mode === "endless") tokens.push("--endless");
  return tokens.join(" ");
}

function modeFromArgs(argsText: string): RunMode {
  // Regex ``/\b--endless\b/`` never matched: ``--`` is non-word so the
  // leading ``\b`` never fired. Token-split is unambiguous and cheap.
  return argsText.split(/\s+/).includes("--endless") ? "endless" : "one-shot";
}

const STATE_VARIANT: Record<
  ProcStatus["state"],
  "default" | "secondary" | "destructive" | "outline"
> = {
  idle: "outline",
  running: "default",
  paused: "secondary",
  exited: "destructive",
};

function splitArgs(raw: string): string[] {
  return raw
    .trim()
    .split(/\s+/)
    .filter((s) => s.length > 0);
}

function formatStarted(ts: number | null): string {
  if (ts == null) return "—";
  return new Date(ts * 1000).toLocaleTimeString();
}

export function ProcPage({ name }: { name: ProcName }) {
  const qc = useQueryClient();
  const { data, isPending } = useQuery({
    queryKey: ["proc", name],
    queryFn: () => getProc(name),
    refetchInterval: 2000,
  });
  const [argsText, setArgsText] = useState(DEFAULT_ARGS[name]);
  const { lines: streamed, connected, clear: clearStream } = useLogStream(name);
  const stats = useLogStats(streamed);
  // T-505: structured metrics with feature-detection fallback. When the
  // backend returns 404 (proc not yet migrated — e.g. /ingest today) the
  // hook resolves to ``null`` and we render the legacy log-parsed strip.
  const { data: metrics, isAvailable: hasMetrics } = useProcMetrics(name);
  const { confirm, dialog: confirmDialog } = useConfirmAction();

  useEffect(() => {
    if (data?.args && data.args.length > 0) {
      setArgsText(data.args.join(" "));
    }
  }, [data?.args]);

  const action = useMutation({
    mutationFn: (payload: { action: ProcAction; args?: string[] }) =>
      procAction(name, payload.action, payload.args),
    onSuccess: (s) => {
      qc.setQueryData(["proc", name], s);
      qc.invalidateQueries({ queryKey: ["procs"] });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Action failed"),
  });

  const state: ProcStatus["state"] = data?.state ?? "idle";
  const canStart = state === "idle" || state === "exited";
  const canStop = state === "running" || state === "paused";
  const canPause = state === "running";
  const canResume = state === "paused";

  return (
    <div className="grid gap-4">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h1 className="text-lg font-semibold capitalize">{name}</h1>
        <Badge variant={STATE_VARIANT[state]}>{state}</Badge>
        <span className="w-full text-xs text-muted-foreground sm:w-auto">
          pid {data?.pid ?? "—"} · started {formatStarted(data?.started_at ?? null)}
          {data?.exit_code != null ? ` · exit ${data.exit_code}` : ""}
        </span>
        <span className="text-xs text-muted-foreground">
          {connected ? "stream connected" : "stream offline"}
        </span>
      </header>

      <div className="flex flex-wrap items-center gap-2">
        {/* Run mode toggle. Each press rewrites argsText so the change is
            visible in the args field; the actual behaviour is purely
            adding/removing the `--endless` CLI flag. One-shot = single
            pass then exit (the api supervisor reschedules via its own
            interval when auto-pipeline is on); Endless = subprocess
            loops forever until Stop is clicked. Stays inline on every
            viewport — Tailwind `shrink-0` prevents the pill-group from
            being squeezed into oblivion on narrow screens. */}
        <div className="inline-flex shrink-0 items-center rounded-md border bg-muted/30 p-0.5 text-xs">
          {(["one-shot", "endless"] as const).map((m) => {
            const active = modeFromArgs(argsText) === m;
            return (
              <button
                key={m}
                type="button"
                disabled={state === "running" || state === "paused"}
                onClick={() => setArgsText((prev) => argsForMode(prev, m))}
                title={
                  m === "one-shot"
                    ? "Run a single pass, then exit"
                    : "Loop forever inside the subprocess (adds --endless)"
                }
                className={
                  active
                    ? "rounded-[5px] bg-background px-2 py-1 font-medium text-foreground shadow-sm"
                    : "rounded-[5px] px-2 py-1 text-muted-foreground hover:text-foreground disabled:opacity-40"
                }
              >
                {m === "one-shot" ? "One-shot" : "Endless"}
              </button>
            );
          })}
        </div>
        <Input
          value={argsText}
          onChange={(e) => setArgsText(e.target.value)}
          placeholder="CLI args"
          className="w-full font-mono text-xs sm:w-auto sm:max-w-md sm:flex-1"
          disabled={state === "running" || state === "paused"}
        />
        <Button
          onClick={() => action.mutate({ action: "start", args: splitArgs(argsText) })}
          disabled={!canStart || action.isPending}
          className="min-h-11 min-w-11 flex-1 sm:flex-none"
        >
          Start
        </Button>
        <Button
          variant="outline"
          onClick={() =>
            confirm({
              title: `Stop ${name}?`,
              description:
                state === "running"
                  ? `The ${name} process is mid-flight. Stopping will terminate it and any partially-written work may be lost.`
                  : `Stop the paused ${name} process.`,
              confirmLabel: "Stop",
              variant: "destructive",
              action: () => action.mutate({ action: "stop" }),
            })
          }
          disabled={!canStop || action.isPending}
          className="min-h-11 min-w-11 flex-1 sm:flex-none"
        >
          Stop
        </Button>
        <Button
          variant="outline"
          onClick={() => action.mutate({ action: "pause" })}
          disabled={!canPause || action.isPending}
          className="min-h-11 min-w-11 flex-1 sm:flex-none"
        >
          Pause
        </Button>
        <Button
          variant="outline"
          onClick={() => action.mutate({ action: "resume" })}
          disabled={!canResume || action.isPending}
          className="min-h-11 min-w-11 flex-1 sm:flex-none"
        >
          Resume
        </Button>
      </div>

      {isPending ? (
        <p className="text-xs text-muted-foreground">Loading process status…</p>
      ) : null}

      {hasMetrics && metrics ? (
        <StatStrip
          mode="metrics"
          metrics={metrics}
          running={state === "running" || state === "paused"}
        />
      ) : (
        <StatStrip stats={stats} />
      )}

      {/* Log body: h-96-ish under sm so the stream doesn't eat the
          viewport on narrow screens; long lines get overflow-x-auto via
          the inner font-mono block inside LogViewer. The wrapper's
          overflow-x-auto is a belt-and-braces guard for hardware that
          ignores the inner scroller on narrow rows. */}
      <div className="overflow-x-auto font-mono">
        <LogViewer lines={streamed} maxHeight={560} onClear={clearStream} />
      </div>
      {confirmDialog}
    </div>
  );
}
