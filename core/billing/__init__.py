"""Tier gating + feature matrix for HireEx (MT-08).

Three modules form a single source of truth:

* :mod:`core.billing.plans` — plan slugs (`free`/`plus`/`pro`), the
  ``DEFAULT_PLANS`` constant table, and the ``at_least`` ordering helper.
* :mod:`core.billing.features` — the ``feature_key`` → gating-row map.
* :mod:`core.billing.caps` — Redis daily-cap counters (atomic
  ``INCR`` + ``EXPIRE`` via pipeline; key shape
  ``hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}``).

The FastAPI deps in :mod:`api.deps.plans` consume all three; the
frontend's ``usePlan()`` hook reads the same plan slug surfaced via
``GET /auth/session``.
"""
