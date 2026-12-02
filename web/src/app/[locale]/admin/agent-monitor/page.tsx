/* MT-954 — /admin/agent-monitor — operator transparency view.
 * Sister to the user-facing AgentRunVisualizer; honest about
 * coordinator state. Polls every 5 s. */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";

interface RunRow {
  id: string;
  user_id: string;
  registry_name: string;
  status: string;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  cancel_signaled: boolean;
}
interface Payload {
  queue_depth: number;
  runs_total_24h: number;
  runs_failed_24h: number;
  last_50_runs: RunRow[];
  recent_errors: { ts: string; event: string; notes: string | null }[];
}

const fetchPayload = async (): Promise<Payload> => {
  const res = await fetch("/api/admin/agent-monitor", { cache: "no-store", credentials: "include" });
  if (!res.ok) throw new Error(`agent-monitor: ${res.status}`);
  return (await res.json()) as Payload;
};
const fmt = (iso: string | null): string => {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleString(); } catch { return "—"; }
};
const TONE: Record<string, string> = { queued: "text-amber-700", running: "text-emerald-700", failed: "text-red-700" };

export default function AdminAgentMonitorPage(): React.ReactElement {
  const t = useTranslations("admin.agent_monitor");
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin", "agent-monitor"],
    queryFn: fetchPayload,
    refetchInterval: 5_000,
  });

  const headers = [
    t("header_run"),
    t("header_user"),
    t("header_registry"),
    t("header_status"),
    t("header_started"),
    t("header_finished"),
  ];

  return (
    <div className="space-y-4">
      <header className="flex items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-medium">{t("title")}</h2>
          <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
        </div>
        <button
          type="button"
          onClick={() => void refetch()}
          className="rounded-md border border-[color:var(--brand-border)] px-3 py-1.5 text-xs hover:bg-[color:var(--color-surface)]"
        >
          {t("refresh")}
        </button>
      </header>
      {isLoading && <p className="text-xs text-muted-foreground">{t("loading")}</p>}
      {isError && (
        <p className="text-xs text-red-700">
          {error instanceof Error ? error.message : t("load_failed")}
        </p>
      )}
      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            {[
              [t("tile_queue_depth"), data.queue_depth, ""],
              [t("tile_runs_24h"), data.runs_total_24h, ""],
              [t("tile_failed_24h"), data.runs_failed_24h, data.runs_failed_24h > 0 ? "text-red-700" : ""],
            ].map(([label, value, tone]) => (
              <div
                key={label as string}
                className="rounded-md border border-[color:var(--brand-border)] bg-[color:var(--color-surface)] px-4 py-3"
              >
                <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-[color:var(--color-ink-65)]">{label}</p>
                <p className={`mt-1 text-xl font-medium ${tone as string}`}>{value}</p>
              </div>
            ))}
          </div>
          <section>
            <h3 className="mb-2 font-mono text-[10px] uppercase tracking-[0.16em] text-[color:var(--color-ink-65)]">{t("section_last_runs")}</h3>
            <div className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-left text-muted-foreground">
                    {headers.map((h) => <th key={h} className="pb-1 pr-3 font-medium">{h}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {data.last_50_runs.map((r) => (
                    <tr key={r.id} className="border-t">
                      <td className="py-1 pr-3 font-mono">{r.id.slice(0, 8)}</td>
                      <td className="py-1 pr-3 font-mono">{r.user_id.slice(0, 8)}</td>
                      <td className="py-1 pr-3">{r.registry_name}</td>
                      <td className={`py-1 pr-3 ${TONE[r.status] ?? ""}`}>
                        {r.status}
                        {r.cancel_signaled && <span className="ml-1 text-[10px] text-amber-600">·cancel</span>}
                      </td>
                      <td className="py-1 pr-3">{fmt(r.started_at ?? r.created_at)}</td>
                      <td className="py-1">{fmt(r.finished_at)}</td>
                    </tr>
                  ))}
                  {data.last_50_runs.length === 0 && (
                    <tr><td colSpan={6} className="py-4 text-center text-muted-foreground">{t("no_runs")}</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
          <section>
            <h3 className="mb-2 font-mono text-[10px] uppercase tracking-[0.16em] text-[color:var(--color-ink-65)]">{t("section_recent_errors")}</h3>
            {data.recent_errors.length === 0 ? (
              <p className="text-xs text-muted-foreground">{t("no_errors")}</p>
            ) : (
              <ul className="space-y-1 text-xs">
                {data.recent_errors.map((e, i) => (
                  <li key={`${e.ts}-${i}`} className="rounded border border-[color:var(--brand-border)] bg-[color:var(--color-surface)] px-3 py-2">
                    <span className="font-mono text-[10px] text-muted-foreground">{fmt(e.ts)}</span>
                    <span className="ml-2 font-medium">{e.event}</span>
                    {e.notes && <span className="ml-2 text-muted-foreground">— {e.notes}</span>}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}
