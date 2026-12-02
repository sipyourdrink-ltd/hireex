/* Editable plans table — MT-40.
 *
 * Each numeric cell becomes an <input type="number"> on click; the
 * Save button per row fires PUT /admin/plans/{slug}. Optimistic update
 * is intentionally skipped: plan edits are rare enough that a brief
 * spinner is preferable to masking a validation error. */
"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";

import { InfoChip } from "@/components/admin/InfoChip";
import {
  type PlanUpdatePayload,
  useAdminPlans,
  useUpdatePlan,
} from "@/lib/admin";

function fmtCents(cents: number): string {
  return cents === 0 ? "$0.00" : `$${(cents / 100).toFixed(2)}`;
}

function advancedEditLabel(v: boolean | string): string {
  if (v === true || v === "true") return "full";
  if (v === "partial") return "partial";
  return "—";
}

function toAdvancedEditStr(v: boolean | string): string {
  if (v === true || v === "true") return "true";
  if (v === "partial") return "partial";
  return "false";
}

type EditState = PlanUpdatePayload;

export function PlansTable(): React.ReactElement {
  const t = useTranslations("admin.plans");
  const tErr = useTranslations("admin.errors");
  const { data, isLoading, isError } = useAdminPlans();
  const updatePlan = useUpdatePlan();
  const [editing, setEditing] = useState<Record<string, EditState>>({});

  if (isLoading) return <p className="text-sm text-muted-foreground">…</p>;
  if (isError || !data) {
    return <p className="text-sm text-destructive">{tErr("load_failed")}</p>;
  }

  const slugs = Object.keys(data.plans);

  function startEdit(slug: string) {
    if (!data) return;
    const p = data.plans[slug];
    setEditing((prev) => ({
      ...prev,
      [slug]: {
        price_cents: p.price_cents,
        queries_max: p.queries_max,
        runs_per_day: p.runs_per_day,
        ranked_jobs_per_day: p.ranked_jobs_per_day,
        agents: p.agents,
        advanced_edit: toAdvancedEditStr(p.advanced_edit),
        retention_days: p.retention_days,
        monthly_credit_cents: p.monthly_credit_cents,
      },
    }));
  }

  function cancelEdit(slug: string) {
    setEditing((prev) => {
      const next = { ...prev };
      delete next[slug];
      return next;
    });
  }

  function patchEdit(slug: string, patch: Partial<EditState>) {
    setEditing((prev) => ({
      ...prev,
      [slug]: { ...prev[slug], ...patch },
    }));
  }

  function saveEdit(slug: string) {
    const state = editing[slug];
    if (!state) return;
    updatePlan.mutate(
      { slug, ...state },
      {
        onSuccess: () => cancelEdit(slug),
      },
    );
  }

  return (
    <section className="space-y-3">
      <header>
        <h2 className="text-lg font-medium">{t("title")}</h2>
        <p className="text-xs text-muted-foreground">{t("subtitle")}</p>
      </header>
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full text-sm">
          <thead className="bg-muted/40 text-left text-xs uppercase text-muted-foreground">
            <tr>
              <th className="px-3 py-2">{t("column_slug")}</th>
              <th className="px-3 py-2">{t("column_price")}</th>
              <th className="px-3 py-2">
                {t("column_runs_per_day")}
                <InfoChip id="plans.runs_per_day" />
              </th>
              <th className="px-3 py-2">
                {t("column_ranked_jobs_per_day")}
                <InfoChip id="plans.ranked_jobs_per_day" />
              </th>
              <th className="px-3 py-2">{t("column_agents")}</th>
              <th className="px-3 py-2">
                {t("column_advanced_edit")}
                <InfoChip id="plans.advanced_edit" />
              </th>
              <th className="px-3 py-2">
                {t("column_retention_days")}
                <InfoChip id="plans.retention_days" />
              </th>
              <th className="px-3 py-2">
                {t("column_monthly_credit_cents")}
                <InfoChip id="plans.monthly_credit_cents" />
              </th>
              <th className="px-3 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {slugs.map((slug) => {
              const p = data.plans[slug];
              const e = editing[slug];
              const isPending =
                updatePlan.isPending && updatePlan.variables?.slug === slug;

              if (e) {
                return (
                  <tr key={slug} className="border-t border-border bg-muted/10">
                    <td className="px-3 py-2 font-mono text-xs">{slug}</td>
                    <td className="px-3 py-1">
                      <input
                        type="number"
                        min={0}
                        value={e.price_cents}
                        onChange={(ev) =>
                          patchEdit(slug, {
                            price_cents: Number(ev.target.value),
                          })
                        }
                        className="w-20 rounded border border-border bg-background px-1.5 py-0.5 text-xs tabular-nums"
                      />
                    </td>
                    <td className="px-3 py-1">
                      <input
                        type="number"
                        min={1}
                        value={e.runs_per_day}
                        onChange={(ev) =>
                          patchEdit(slug, {
                            runs_per_day: Number(ev.target.value),
                          })
                        }
                        className="w-16 rounded border border-border bg-background px-1.5 py-0.5 text-xs"
                      />
                    </td>
                    <td className="px-3 py-1">
                      <input
                        type="number"
                        min={1}
                        value={e.ranked_jobs_per_day ?? ""}
                        placeholder="∞"
                        onChange={(ev) =>
                          patchEdit(slug, {
                            ranked_jobs_per_day: ev.target.value
                              ? Number(ev.target.value)
                              : null,
                          })
                        }
                        className="w-16 rounded border border-border bg-background px-1.5 py-0.5 text-xs"
                      />
                    </td>
                    <td className="px-3 py-1">
                      <input
                        type="checkbox"
                        checked={e.agents}
                        onChange={(ev) =>
                          patchEdit(slug, { agents: ev.target.checked })
                        }
                      />
                    </td>
                    <td className="px-3 py-1">
                      <select
                        value={e.advanced_edit}
                        onChange={(ev) =>
                          patchEdit(slug, { advanced_edit: ev.target.value })
                        }
                        className="rounded border border-border bg-background px-1.5 py-0.5 text-xs"
                      >
                        <option value="false">—</option>
                        <option value="partial">partial</option>
                        <option value="true">full</option>
                      </select>
                    </td>
                    <td className="px-3 py-1">
                      <input
                        type="number"
                        min={1}
                        value={e.retention_days}
                        onChange={(ev) =>
                          patchEdit(slug, {
                            retention_days: Number(ev.target.value),
                          })
                        }
                        className="w-16 rounded border border-border bg-background px-1.5 py-0.5 text-xs"
                      />
                    </td>
                    <td className="px-3 py-1">
                      <input
                        type="number"
                        min={0}
                        value={e.monthly_credit_cents}
                        onChange={(ev) =>
                          patchEdit(slug, {
                            monthly_credit_cents: Number(ev.target.value),
                          })
                        }
                        className="w-20 rounded border border-border bg-background px-1.5 py-0.5 text-xs tabular-nums"
                      />
                    </td>
                    <td className="px-3 py-1 text-right">
                      <div className="flex justify-end gap-1.5">
                        <button
                          type="button"
                          onClick={() => saveEdit(slug)}
                          disabled={isPending}
                          className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent disabled:opacity-50"
                        >
                          {isPending ? "…" : t("action_save")}
                        </button>
                        <button
                          type="button"
                          onClick={() => cancelEdit(slug)}
                          className="rounded border border-border px-2 py-0.5 text-xs text-muted-foreground hover:bg-accent"
                        >
                          {t("action_cancel")}
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              }

              return (
                <tr
                  key={slug}
                  className="border-t border-border hover:bg-muted/20"
                >
                  <td className="px-3 py-2 font-mono text-xs">{slug}</td>
                  <td className="px-3 py-2 tabular-nums">
                    {fmtCents(p.price_cents)}
                  </td>
                  <td className="px-3 py-2">{p.runs_per_day}</td>
                  <td className="px-3 py-2">
                    {p.ranked_jobs_per_day ?? "∞"}
                  </td>
                  <td className="px-3 py-2">{p.agents ? "✓" : "—"}</td>
                  <td className="px-3 py-2">
                    {advancedEditLabel(p.advanced_edit)}
                  </td>
                  <td className="px-3 py-2">{p.retention_days}</td>
                  <td className="px-3 py-2 tabular-nums">
                    {fmtCents(p.monthly_credit_cents)}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <button
                      type="button"
                      onClick={() => startEdit(slug)}
                      className="rounded border border-border px-2 py-0.5 text-xs hover:bg-accent"
                    >
                      {t("action_edit")}
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
