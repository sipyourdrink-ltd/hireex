"""Scheduled-maintenance job bodies (MT-13).

Every job here is an entry in the periodic table
(:mod:`core.discovery.periodic`), which the ``api-worker`` process and the
lite single process run on their schedulers, on by default (opt-out:
``HIREEX_DISABLE_MAINTENANCE_JOBS``). ``python -m core.maintenance.run
<task_id>`` runs one job ad hoc. Each run holds a Postgres advisory lease
keyed on the task, so replicas never double-fire. Idempotent jobs:

* :mod:`core.maintenance.retention`           — per-tier DB retention sweep.
* :mod:`core.maintenance.caps`                — Redis daily-cap TTL recycler.
* :mod:`core.maintenance.billing_reconcile`   — daily billing-provider drift.
* :mod:`core.maintenance.health_snapshot`     — 5 min health-snapshot writer.
* :mod:`core.maintenance.scheduler_heartbeat` — 1 min scheduler liveness row.
* :mod:`core.maintenance.verify_jobs_sweep`   — 6 h URL re-verify (enabled sources).
* :mod:`core.maintenance.score_locks`         — 5 min stale score-claim release.
* :mod:`core.maintenance.techmap_resync`      — weekly techmap re-import.
* :mod:`core.maintenance.alert_dispatcher`    — 5 min cron-failure alerter.
* :mod:`core.maintenance.email_outbox_worker` — 1 min email outbox drain.
* :mod:`core.maintenance.daily_shortlist_mail`— daily digest backstop.

:mod:`core.maintenance.log_tap` is a helper, not a job. No job calls a
model provider or Tavily.

The package never imports from ``api/`` (per coding rules: lower-layer
modules cannot pull from the higher layer).
"""

from __future__ import annotations

__all__ = ()
