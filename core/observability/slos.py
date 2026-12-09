"""Codified SLOs (MT-197 / MT-198).

Single source of truth for service-level objectives. The admin
monitoring surface reads these to render "current vs. target" panels;
the alert dispatcher (MT-195) reads the burn-rate windows.

When changing a target:

1. Update the constant here.
2. Update ``dev/runbooks/slos.md`` with the rationale.
3. The next monitoring tick will reflect the new threshold.

References
----------
* Google SRE Workbook ch. 5 (multi-window multi-burn alerting).
* MT-198 — auth/login is the front door, hence the strictest target.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SLO:
    """Single SLO target.

    Attributes:
        name: Stable identifier rendered on the dashboard.
        description: Plain-English explanation operators see when they
            click into the panel.
        target: Numeric threshold. Latency targets are milliseconds;
            availability targets are percent (0..100).
        unit: ``"ms"`` for latencies, ``"pct"`` for availability,
            ``"qps"`` for rate-derived targets.
        window: Window the target applies over (``"5m"`` / ``"1h"`` /
            ``"28d"`` etc.). Used by the burn-rate calculator.
    """

    name: str
    description: str
    target: float
    unit: str
    window: str


# ---------------------------------------------------------------------
# Auth surface (MT-198) — strictest because /auth/login is the only door.
# ---------------------------------------------------------------------
AUTH_LOGIN_AVAILABILITY_28D: SLO = SLO(
    name="auth_login_availability_28d",
    description="Magic-link send returns 2xx for ≥ 99.5% of requests.",
    target=99.5,
    unit="pct",
    window="28d",
)
AUTH_LOGIN_SEND_P95_MS: SLO = SLO(
    name="auth_login_send_p95_ms",
    description="POST /auth/login p95 latency (Resend round-trip dominates).",
    target=1500.0,
    unit="ms",
    window="5m",
)
AUTH_CALLBACK_SUCCESS_RATE_5M: SLO = SLO(
    name="auth_callback_verify_success_rate_5m",
    description="Magic-link click → cookie set ≥ 99% over 5 min.",
    target=99.0,
    unit="pct",
    window="5m",
)


# ---------------------------------------------------------------------
# DB surface — 100 ms p95 for SELECT 1 is the historical floor on staging.
# ---------------------------------------------------------------------
DB_QUERY_P95_MS: SLO = SLO(
    name="db_query_p95_ms",
    description="DB SELECT 1 latency p95 stays below 100 ms.",
    target=100.0,
    unit="ms",
    window="5m",
)


# ---------------------------------------------------------------------
# Aggregate
# ---------------------------------------------------------------------
ALL_SLOS: tuple[SLO, ...] = (
    AUTH_LOGIN_AVAILABILITY_28D,
    AUTH_LOGIN_SEND_P95_MS,
    AUTH_CALLBACK_SUCCESS_RATE_5M,
    DB_QUERY_P95_MS,
)


def slos_as_dicts() -> list[dict[str, str | float]]:
    """Return :data:`ALL_SLOS` as a JSON-friendly list of dicts.

    The admin monitoring route serialises this for the SLO panel; tests
    snapshot the dict shape for regression coverage.
    """
    return [
        {
            "name": s.name,
            "description": s.description,
            "target": s.target,
            "unit": s.unit,
            "window": s.window,
        }
        for s in ALL_SLOS
    ]


__all__ = (
    "ALL_SLOS",
    "AUTH_CALLBACK_SUCCESS_RATE_5M",
    "AUTH_LOGIN_AVAILABILITY_28D",
    "AUTH_LOGIN_SEND_P95_MS",
    "DB_QUERY_P95_MS",
    "SLO",
    "slos_as_dicts",
)
