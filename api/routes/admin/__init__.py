"""Admin console routers (MT-19, MT-40, MT-45).

The package mounts sub-routers — every one gated by
``Depends(require_admin)`` at the app-mount layer in
:mod:`api.main`. The mode toggle and any ultra-destructive endpoints
add ``Depends(require_ultra_admin)`` per-route.

Re-exporting :data:`router` from each module gives :mod:`api.main` a
single import surface — but we expose them individually here too so
ad-hoc tests can mount one router on a clean ``FastAPI`` instance
without dragging the whole admin shell in.
"""

from __future__ import annotations

from fastapi import APIRouter

from api.routes.admin import (
    agent_monitor as agent_monitor_module,
    ai_workbench as ai_workbench_module,
    auth_monitoring as auth_monitoring_module,
    billing as billing_module,
    dashboard as dashboard_module,
    docs as docs_module,
    growth as growth_module,
    invitations as invitations_module,
    jobs as jobs_module,
    kpis as kpis_module,
    maintenance as maintenance_module,
    monitoring as monitoring_module,
    ops as ops_module,
    plans as plans_module,
    pricing as pricing_module,
    settings as settings_module,
    user_pipeline as user_pipeline_module,
    users as users_module,
    webhooks as webhooks_module,
)


def build_admin_router() -> APIRouter:
    """Compose all tab routers under one ``/admin`` prefix.

    Returns:
        Top-level ``APIRouter`` with a ``/admin`` prefix and the
        ``admin`` tag applied to every child route.
    """
    router = APIRouter(prefix="/admin", tags=["admin"])
    router.include_router(dashboard_module.router)
    router.include_router(users_module.router)
    # MT-951: ``/admin/users/{uid}/pipeline`` + per-user agent / scoring
    # action verbs. Same ``/users`` prefix as the users router so URLs
    # nest naturally under the user detail surface; ultra-admin gate
    # lives at the route layer (defence in depth).
    router.include_router(user_pipeline_module.router)
    router.include_router(invitations_module.router)
    router.include_router(webhooks_module.router)
    router.include_router(settings_module.router)
    router.include_router(plans_module.router)
    router.include_router(pricing_module.router)
    router.include_router(docs_module.router)
    router.include_router(monitoring_module.router)
    # MT-806: ``/admin/jobs/browse`` + ``/admin/jobs/{id}/scores`` —
    # full ``job_listings`` table for the control-persona admin, with
    # filters / sort / pagination + per-row score breakdown drawer.
    router.include_router(jobs_module.router)
    # T-509: ``/admin/auth-monitoring`` panel — last-50 traces, outcome
    # rollup, sparkline, alarm state, synthetic replay.
    router.include_router(auth_monitoring_module.router)
    # MT-370: ``/admin/maintenance/test-send`` — direct Resend ping that
    # bypasses GoTrue, so the operator can isolate "GoTrue down" vs
    # "Resend down" vs "free-tier exhausted" without redeploying.
    router.include_router(maintenance_module.router)
    # MT-947 Phase 3: ``/admin/billing/*`` — payment-processor admin.
    # CRUD on ``payment_processors`` + ``payment_processor_products``,
    # parallel health probe, atomic activation flip, signed test-webhook.
    router.include_router(billing_module.router)
    # MT-872: ``/admin/kpis`` — six growth/drain tiles + two 30-day
    # series feeding the admin KPI tab. Read-only, audit-logged.
    router.include_router(kpis_module.router)
    # MT-870: ``/admin/ai/chat`` — admin AI workbench one-shot chat
    # proxy backed by ``OpenRouterBackend.complete_text_chain`` + the
    # worker-maintained free-tier pool. No persistence MVP — every
    # request is independent.
    router.include_router(ai_workbench_module.router)
    # MT-871: ``/admin/ops/*`` — read-only catalogue of in-process
    # maintenance jobs + last-N runs from ``maintenance_runs`` + manual
    # fire-and-forget trigger. Cron editing lives in a follow-up.
    router.include_router(ops_module.router)
    # MT-954: ``/admin/agent-monitor`` — operator-facing TRUTH view of
    # the coordinator (queue depth, last 50 agent_runs, recent errors).
    # Sister surface to the user-facing visualizer on /score, but
    # honest about cache-hit ticks vs real work — no theatrical layer.
    router.include_router(agent_monitor_module.router)
    # MT-927/928/929 (batch V): ``/admin/growth/*`` — operator-facing
    # toggles for the three growth campaigns (referrals, anti-churn,
    # quarterly Pro). Skeleton MVP — turning a flag on flips the gate
    # in the campaign module's body without a redeploy.
    router.include_router(growth_module.router)
    return router


__all__ = ["build_admin_router"]
