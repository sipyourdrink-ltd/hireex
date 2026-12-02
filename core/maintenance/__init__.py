"""In-process scheduled-maintenance package (MT-13).

Owns the APScheduler booted alongside the RQ worker (`api-worker`)
process. Five idempotent jobs:

* :mod:`core.maintenance.retention`        — per-tier DB retention sweep.
* :mod:`core.maintenance.caps`             — Redis daily-cap TTL recycler.
* :mod:`core.maintenance.billing_reconcile`— daily billing-provider drift.
* :mod:`core.maintenance.monthly_credit`   — wallet credit refill cron.
* :mod:`core.maintenance.health_snapshot`  — 5 min per-user health writer.

The scheduler glue lives in :mod:`core.maintenance.scheduler`. Every job
acquires a Postgres advisory lock keyed on ``hashtext('maint:' || name)``
so multi-replica ``api-worker`` deploys do not double-fire.

The package never imports from ``api/`` (per coding rules: lower-layer
modules cannot pull from the higher layer).
"""

from __future__ import annotations

__all__ = ()
