/* MT-951 — per-user pipeline admin view component.
 *
 * Renders three cards (Ingest, Scoring, Agent) + a sticky action bar
 * with the four agent control buttons. Each button hits a mutation
 * hook in `@/lib/admin` and the page polls every 30 s so the state
 * pill updates without a manual refresh.
 *
 * No `data-table-primitives` dependency — plain `<table>` only, per
 * the spec's graceful-degradation rule (MT-873 may not have landed in
 * this branch).
 */
"use client";

import { useTranslations } from "next-intl";

import {
  type AgentControlAction,
  useAgentControl,
  useTriggerScoring,
  useUserPipeline,
  type UserPipelineState,
} from "@/lib/admin";

const STATE_BADGE: Record<
  UserPipelineState,
  { label: string; className: string }
> = {
  running: {
    label: "running",
    className:
      "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/40",
  },
  paused: {
    label: "paused",
    className:
      "bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/40",
  },
  quarantined: {
    label: "quarantined 24h",
    className:
      "bg-rose-500/10 text-rose-700 dark:text-rose-400 border-rose-500/40",
  },
  idle: {
    label: "idle",
    className:
      "bg-muted text-muted-foreground border-border",
  },
};

function fmtCents(cents: number): string {
  return `$${(cents / 100).toFixed(2)}`;
}

function fmtDate(iso: string | null): string {
  if (!iso) return "—";
  return iso.slice(0, 19).replace("T", " ");
}

function fmtScore(value: number | null): string {
  if (value == null) return "—";
  return value.toFixed(2);
}

export function PipelineView({ userId }: { userId: string }) {
  const { data, isLoading, isError, error, refetch, isFetching } =
    useUserPipeline(userId);
  const agent = useAgentControl(userId);
  const drain = useTriggerScoring(userId);
  const t = useTranslations("admin.pipeline");

  if (isLoading) {
    return (
      <section className="space-y-4">
        <PipelineHeader userId={userId} />
        <div className="rounded-md border border-border p-4 text-sm text-muted-foreground">
          Loading…
        </div>
      </section>
    );
  }
  if (isError || !data) {
    return (
      <section className="space-y-4">
        <PipelineHeader userId={userId} />
        <div
          role="alert"
          className="flex items-center justify-between rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm"
        >
          <span className="text-destructive">
            Couldn’t load pipeline state.
            {error?.message ? (
              <span className="ml-2 text-xs opacity-70">{error.message}</span>
            ) : null}
          </span>
          <button
            type="button"
            onClick={() => void refetch()}
            disabled={isFetching}
            className="rounded border border-destructive/40 px-2 py-0.5 text-xs text-destructive hover:bg-destructive/10 disabled:opacity-50"
          >
            {isFetching ? "…" : "Retry"}
          </button>
        </div>
      </section>
    );
  }

  const stateBadge = STATE_BADGE[data.agent.state];
  const fireAgent = (action: AgentControlAction) => {
    if (action === "quarantine") {
      const ok = window.confirm(
        `Quarantine ${data.email} for 24h? This disables every signal channel and cancels the running tick.`,
      );
      if (!ok) return;
    }
    agent.mutate({ action });
  };

  return (
    <section className="space-y-6">
      <PipelineHeader userId={userId} email={data.email} plan={data.plan} />

      <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/20 px-3 py-2 text-sm">
        <span className="text-muted-foreground">{t("agent_state")}</span>
        <span
          className={`inline-flex items-center rounded border px-2 py-0.5 text-xs font-medium ${stateBadge.className}`}
        >
          {stateBadge.label}
        </span>
        {data.agent.quarantined_until ? (
          <span className="text-xs text-muted-foreground">
            until {fmtDate(data.agent.quarantined_until)}
          </span>
        ) : null}
        <span className="ml-auto text-xs text-muted-foreground">
          {data.agent.channels_enabled}/{data.agent.channels_total} channels on
        </span>
      </div>

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => fireAgent("pause")}
          disabled={agent.isPending || data.agent.state === "paused"}
          className="rounded border border-border px-3 py-1 text-sm hover:bg-accent disabled:opacity-40"
        >
          Pause agent
        </button>
        <button
          type="button"
          onClick={() => fireAgent("resume")}
          disabled={agent.isPending || data.agent.state === "running"}
          className="rounded border border-border px-3 py-1 text-sm hover:bg-accent disabled:opacity-40"
        >
          Resume
        </button>
        <button
          type="button"
          onClick={() => fireAgent("tick")}
          disabled={agent.isPending}
          className="rounded border border-border px-3 py-1 text-sm hover:bg-accent disabled:opacity-40"
        >
          Trigger tick now
        </button>
        <button
          type="button"
          onClick={() => fireAgent("quarantine")}
          disabled={agent.isPending}
          className="rounded border border-rose-500/40 px-3 py-1 text-sm text-rose-700 hover:bg-rose-500/10 disabled:opacity-40 dark:text-rose-400"
        >
          Quarantine 24h
        </button>
        <button
          type="button"
          onClick={() => drain.mutate({})}
          disabled={drain.isPending}
          className="ml-auto rounded border border-emerald-500/40 px-3 py-1 text-sm text-emerald-700 hover:bg-emerald-500/10 disabled:opacity-40 dark:text-emerald-400"
        >
          Trigger scoring drain
        </button>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <ScoringCard data={data} />
        <AgentCard data={data} />
      </div>

      <IngestCard data={data} />

      <div className="rounded-md border border-border bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
        Wallet balance: {fmtCents(data.wallet_balance_cents)} ·
        plan: <code>{data.plan}</code>
        {data.is_admin ? <span className="ml-2 uppercase">admin</span> : null}
      </div>
    </section>
  );
}

function PipelineHeader({
  userId,
  email,
  plan,
}: {
  userId: string;
  email?: string;
  plan?: string;
}) {
  return (
    <header className="flex flex-wrap items-baseline gap-3">
      <h2 className="text-lg font-medium">
        Pipeline · {email ?? userId.slice(0, 8) + "…"}
      </h2>
      {plan ? (
        <span className="rounded bg-muted px-2 py-0.5 text-xs uppercase text-muted-foreground">
          {plan}
        </span>
      ) : null}
      <a
        href={`/admin/users`}
        className="ml-auto text-xs text-muted-foreground hover:text-foreground"
      >
        ← back to users
      </a>
    </header>
  );
}

function ScoringCard({
  data,
}: {
  data: ReturnType<typeof useUserPipeline>["data"] & object;
}) {
  const t = useTranslations("admin.pipeline");
  return (
    <article className="space-y-3 rounded-md border border-border p-4">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-semibold">{t("scoring_title")}</h3>
        <span className="text-xs text-muted-foreground">job_scores rows</span>
      </div>
      <div className="grid grid-cols-3 gap-2 text-center">
        <Stat label="24h" value={data.scoring.last_24h} />
        <Stat label="7d" value={data.scoring.last_7d} />
        <Stat label="30d" value={data.scoring.last_30d} />
      </div>
      <div className="overflow-x-auto rounded border border-border">
        <table className="w-full text-xs">
          <thead className="bg-muted/40 text-left text-[10px] uppercase text-muted-foreground">
            <tr>
              <th className="px-2 py-1">{t("col_role")}</th>
              <th className="px-2 py-1">{t("col_company")}</th>
              <th className="px-2 py-1 text-right">{t("col_score")}</th>
              <th className="px-2 py-1">When</th>
            </tr>
          </thead>
          <tbody>
            {data.scoring.latest.length === 0 ? (
              <tr>
                <td
                  colSpan={4}
                  className="px-2 py-3 text-center text-muted-foreground"
                >
                  no scores yet
                </td>
              </tr>
            ) : (
              data.scoring.latest.map((s) => (
                <tr
                  key={s.job_id}
                  className="border-t border-border align-top hover:bg-muted/20"
                  title={s.rationale ?? ""}
                >
                  <td className="px-2 py-1 font-mono">{s.role_title ?? "—"}</td>
                  <td className="px-2 py-1">{s.company_title ?? "—"}</td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {fmtScore(s.unified_score)}
                  </td>
                  <td className="px-2 py-1 text-muted-foreground">
                    {fmtDate(s.scored_at)}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </article>
  );
}

function AgentCard({
  data,
}: {
  data: ReturnType<typeof useUserPipeline>["data"] & object;
}) {
  return (
    <article className="space-y-3 rounded-md border border-border p-4">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-semibold">Agent runs</h3>
        <span className="text-xs text-muted-foreground">
          last 10 (agent_runs)
        </span>
      </div>
      <div className="overflow-x-auto rounded border border-border">
        <table className="w-full text-xs">
          <thead className="bg-muted/40 text-left text-[10px] uppercase text-muted-foreground">
            <tr>
              <th className="px-2 py-1">Registry</th>
              <th className="px-2 py-1">Status</th>
              <th className="px-2 py-1">Created</th>
              <th className="px-2 py-1">Finished</th>
              <th className="px-2 py-1 text-right">Exit</th>
            </tr>
          </thead>
          <tbody>
            {data.agent.runs.length === 0 ? (
              <tr>
                <td
                  colSpan={5}
                  className="px-2 py-3 text-center text-muted-foreground"
                >
                  no runs yet
                </td>
              </tr>
            ) : (
              data.agent.runs.map((r) => (
                <tr
                  key={r.id}
                  className="border-t border-border align-top hover:bg-muted/20"
                >
                  <td className="px-2 py-1 font-mono">{r.registry_name}</td>
                  <td className="px-2 py-1">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] uppercase ${
                        r.status === "running" || r.status === "queued"
                          ? "border-emerald-500/40 text-emerald-700 dark:text-emerald-400"
                          : r.status === "failed"
                            ? "border-rose-500/40 text-rose-700 dark:text-rose-400"
                            : "border-border text-muted-foreground"
                      }`}
                    >
                      {r.status}
                    </span>
                  </td>
                  <td className="px-2 py-1 text-muted-foreground">
                    {fmtDate(r.created_at)}
                  </td>
                  <td className="px-2 py-1 text-muted-foreground">
                    {fmtDate(r.finished_at)}
                  </td>
                  <td className="px-2 py-1 text-right tabular-nums">
                    {r.exit_code ?? "—"}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </article>
  );
}

function IngestCard({
  data,
}: {
  data: ReturnType<typeof useUserPipeline>["data"] & object;
}) {
  return (
    <article className="space-y-3 rounded-md border border-border p-4">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-semibold">Ingest history</h3>
        <span className="text-xs text-muted-foreground">
          onboarding.first_run · last 5
        </span>
      </div>
      {data.ingest.length === 0 ? (
        <p className="rounded border border-border bg-muted/20 px-3 py-3 text-center text-xs text-muted-foreground">
          No first-run ingests for this user. System-wide ingest waves
          continue independently of this surface.
        </p>
      ) : (
        <ul className="space-y-1 text-xs">
          {data.ingest.map((r) => (
            <li
              key={r.id}
              className="flex items-baseline justify-between rounded border border-border px-2 py-1"
            >
              <span className="font-mono">{r.registry_name}</span>
              <span className="text-muted-foreground">
                {r.status} · {fmtDate(r.created_at)} → {fmtDate(r.finished_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded border border-border px-2 py-1">
      <div className="text-2xl font-semibold tabular-nums">{value}</div>
      <div className="text-[10px] uppercase text-muted-foreground">{label}</div>
    </div>
  );
}
