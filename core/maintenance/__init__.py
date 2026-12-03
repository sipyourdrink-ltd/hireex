"""Scheduled-maintenance job bodies (MT-13).

not-available-in-this-version: the APScheduler that ran these jobs inside the
RQ worker (`api-worker`) process is removed, together with its glue
module ``core.maintenance.scheduler``. Idempotent jobs include:

* :mod:`core.maintenance.retention`        — per-tier DB retention sweep.
* :mod:`core.maintenance.caps`             — Redis daily-cap TTL recycler.
* :mod:`core.maintenance.billing_reconcile`— daily billing-provider drift.
* :mod:`core.maintenance.health_snapshot`  — 5 min per-user health writer.

The removed scheduler glue acquired a Postgres advisory lock per job,
keyed on ``hashtext('maint:' || name)``, so multi-replica deploys did not
double-fire; any scheduler that runs these jobs must keep that guard.

The package never imports from ``api/`` (per coding rules: lower-layer
modules cannot pull from the higher layer).
"""

from __future__ import annotations

__all__ = ()
