"""Maintenance jobs on the periodic scheduler.

Covers the schedule table (every maintenance module registered, intervals),
default-on registration and the opt-out environment, the lite single-process
scheduler, one mocked run per job body, and the URL re-verify sweep's
source guards (enabled sources only, honest User-Agent, robots.txt, 403/429
as "source unavailable", no model or Tavily call).

Postgres-backed runs against the migrated schema live in
``tests/integration/test_maintenance_jobs_pg.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
import pkgutil
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.discovery import periodic
from core.discovery.periodic import (
    attach_periodic_tasks,
    load_periodic_tasks,
    start_lite_scheduler,
)
import core.maintenance
from core.utils.user_agent import user_agent

#: task_id -> (period_seconds, scope). Periods come from the job modules.
EXPECTED: dict[str, tuple[int, str]] = {
    "retention_sweep": (86_400, "maintenance"),
    "cap_recycler": (3_600, "maintenance"),
    "billing_reconcile": (86_400, "maintenance"),
    "health_snapshot": (300, "maintenance"),
    "scheduler_heartbeat": (60, "discovery"),
    "alert_email_summaries": (300, "discovery"),
    "tracked_closed_alerts": (900, "discovery"),
    "verify_jobs_sweep": (21_600, "maintenance"),
    "score_lock_sweep": (300, "maintenance"),
    "techmap_resync": (604_800, "maintenance"),
    "alert_dispatcher": (300, "maintenance"),
    "email_outbox": (60, "maintenance"),
    "daily_shortlist_mail": (86_400, "maintenance"),
    "expired_user_purge": (300, "maintenance"),
}
MAINTENANCE = frozenset(
    k for k, (_p, scope) in EXPECTED.items() if scope == "maintenance"
)
DISCOVERY = frozenset(EXPECTED) - MAINTENANCE

#: Modules under core/maintenance that are not periodic jobs.
_NOT_JOBS = frozenset({"run", "log_tap"})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "HIREEX_DISABLE_MAINTENANCE_JOBS",
        "HIREEX_ENABLE_MAINTENANCE_JOBS",
        "HIREEX_LITE",
    ):
        monkeypatch.delenv(name, raising=False)


def _no_session() -> Any:
    raise AssertionError("registration must not open a session")


class _FakeScheduler:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}

    def add_job(self, _fn: Any, **kwargs: Any) -> None:
        self.jobs[str(kwargs["id"]).removeprefix("periodic_")] = kwargs


def _registered(**kwargs: Any) -> dict[str, dict[str, Any]]:
    scheduler = _FakeScheduler()
    attach_periodic_tasks(scheduler, session_factory=_no_session, **kwargs)
    return scheduler.jobs


def _task(task_id: str) -> periodic.PeriodicTask:
    return next(t for t in load_periodic_tasks() if t["task_id"] == task_id)


# ---------------------------------------------------------------------------
# Schedule table
# ---------------------------------------------------------------------------


def test_table_registers_every_task_with_its_interval_and_scope() -> None:
    got = {
        t["task_id"]: (t["period_seconds"], t["scope"]) for t in load_periodic_tasks()
    }
    assert got == EXPECTED


def test_every_maintenance_module_is_in_the_table() -> None:
    package_dir = Path(core.maintenance.__file__).parent
    job_modules = {
        f"core.maintenance.{info.name}"
        for info in pkgutil.iter_modules([str(package_dir)])
        if info.name not in _NOT_JOBS
    }
    table_modules = {entry[2] for entry in periodic._SCHEDULE_TABLE.values()}
    assert job_modules - table_modules == set()


def test_table_entrypoints_exist_and_leases_are_unique() -> None:
    leases = [entry[0] for entry in periodic._SCHEDULE_TABLE.values()]
    assert len(leases) == len(set(leases))
    for (
        _lease,
        _period,
        module_path,
        attr,
        _redis,
        _scope,
    ) in periodic._SCHEDULE_TABLE.values():
        assert callable(getattr(importlib.import_module(module_path), attr))


# ---------------------------------------------------------------------------
# Default on, opt-out, legacy variable, CLI
# ---------------------------------------------------------------------------


def test_default_registers_every_task_with_its_interval() -> None:
    now = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)
    jobs = _registered(now=now)
    assert set(jobs) == set(EXPECTED)
    for task_id, (period, _scope) in EXPECTED.items():
        job = jobs[task_id]
        assert job["trigger"] == "interval"
        assert job["seconds"] == period
        assert job["max_instances"] == 1
        assert job["coalesce"] is True
        assert job["next_run_time"] == now + timedelta(seconds=min(period, 300))


@pytest.mark.parametrize("value", ["1", "true", "YES", "on", "all"])
def test_disable_env_turns_every_maintenance_job_off(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", value)
    assert set(_registered()) == DISCOVERY


def test_disable_env_list_turns_named_jobs_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "HIREEX_DISABLE_MAINTENANCE_JOBS",
        " verify_jobs_sweep, daily_shortlist_mail ,no_such_job",
    )
    assert set(_registered()) == set(EXPECTED) - {
        "verify_jobs_sweep",
        "daily_shortlist_mail",
    }


def test_disable_env_falsy_keeps_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", "0")
    assert set(_registered()) == set(EXPECTED)


@pytest.mark.parametrize(
    ("legacy", "disable", "maintenance_on"),
    [
        ("1", None, True),
        ("true", None, True),
        ("0", None, False),
        ("off", None, False),
        ("1", "1", False),
    ],
)
def test_legacy_enable_env_still_honoured(
    monkeypatch: pytest.MonkeyPatch,
    legacy: str,
    disable: str | None,
    maintenance_on: bool,
) -> None:
    monkeypatch.setenv("HIREEX_ENABLE_MAINTENANCE_JOBS", legacy)
    if disable is not None:
        monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", disable)
    assert set(_registered()) == (set(EXPECTED) if maintenance_on else DISCOVERY)


def test_explicit_include_maintenance_overrides_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert set(_registered(include_maintenance=False)) == DISCOVERY
    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", "1")
    assert set(_registered(include_maintenance=True)) == set(EXPECTED)


def test_cli_accepts_every_task_whatever_the_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.maintenance import run as run_mod

    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", "1")
    assert {t["task_id"] for t in load_periodic_tasks()} == set(EXPECTED)
    assert run_mod._parse_argv(["score_lock_sweep"]).job == "score_lock_sweep"


# ---------------------------------------------------------------------------
# Lite single process
# ---------------------------------------------------------------------------


async def test_lite_scheduler_runs_maintenance_jobs_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_LITE", "1")
    before = datetime.now(UTC)
    scheduler = start_lite_scheduler(session_factory=_no_session)
    assert scheduler is not None
    try:
        jobs = {job.id.removeprefix("periodic_"): job for job in scheduler.get_jobs()}
        assert set(jobs) == MAINTENANCE
        # Nothing runs in the first minute after startup.
        for job in jobs.values():
            assert job.next_run_time >= before + timedelta(seconds=59)
    finally:
        scheduler.shutdown(wait=False)


async def test_lite_scheduler_off_outside_lite_or_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert start_lite_scheduler(session_factory=_no_session) is None
    monkeypatch.setenv("HIREEX_LITE", "1")
    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", "1")
    assert start_lite_scheduler(session_factory=_no_session) is None
    monkeypatch.setenv("HIREEX_DISABLE_MAINTENANCE_JOBS", ",".join(sorted(MAINTENANCE)))
    assert start_lite_scheduler(session_factory=_no_session) is None


# ---------------------------------------------------------------------------
# One mocked run per job body (through the table handler)
# ---------------------------------------------------------------------------


@pytest.fixture
async def sqlite_maker(tmp_path: Path) -> Any:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'maint.sqlite3'}")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE job_scores ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,"
                " job_id INTEGER NOT NULL, is_in_flight BOOLEAN NOT NULL DEFAULT 0,"
                " in_flight_started_at TIMESTAMP, updated_at TIMESTAMP)"
            )
        )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_score_lock_sweep_clears_expired_lock_and_keeps_live_one(
    sqlite_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    async with sqlite_maker() as s:
        for job_id, started in (
            (1, now - timedelta(minutes=30)),
            (2, now - timedelta(minutes=1)),
        ):
            await s.execute(
                text(
                    "INSERT INTO job_scores (user_id, job_id, is_in_flight, in_flight_started_at)"
                    " VALUES ('u1', :j, 1, :t)"
                ),
                {"j": job_id, "t": started},
            )
        await s.commit()

    touched = await periodic.run_periodic_task(sqlite_maker, _task("score_lock_sweep"))

    assert touched == 1
    async with sqlite_maker() as s:
        rows = dict(
            (await s.execute(text("SELECT job_id, is_in_flight FROM job_scores"))).all()
        )
    assert rows == {1: 0, 2: 1}


async def test_health_snapshot_captures_one_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.agents import health

    captured: list[object] = []

    async def _capture(session: object) -> None:
        captured.append(session)

    monkeypatch.setattr(health, "capture_health_snapshot", _capture)
    session = object()
    assert await _task("health_snapshot")["execute"](session) == 1
    assert captured == [session]


async def test_email_outbox_drains_a_pending_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.maintenance.email_outbox_worker as outbox

    sent: list[object] = []

    async def _pending(_s: object) -> list[dict[str, object]]:
        return [
            {
                "id": "r1",
                "to_email": "a@example.com",
                "subject": "s",
                "body_html": "<p>b</p>",
                "body_text": "b",
                "reply_to": None,
                "attempts": 0,
            }
        ]

    async def _not_suppressed(_s: object, _to: str) -> bool:
        return False

    async def _post(_settings: object, **_kw: object) -> SimpleNamespace:
        return SimpleNamespace(ok=True, retryable=False, error=None)

    async def _mark_sent(_s: object, row_id: object) -> None:
        sent.append(row_id)

    monkeypatch.setattr(outbox, "_select_pending", _pending)
    monkeypatch.setattr(outbox, "is_suppressed", _not_suppressed)
    monkeypatch.setattr(outbox, "post_resend", _post)
    monkeypatch.setattr(outbox, "_mark_sent", _mark_sent)

    assert await _task("email_outbox")["execute"](object()) == 1
    assert sent == ["r1"]


async def test_daily_shortlist_skips_without_mail_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.maintenance.daily_shortlist_mail as dsm

    calls: list[str] = []

    async def _send_all_due(_s: object, *, source: str) -> Any:
        calls.append(source)
        return dsm.ShortlistMailStats(rows_touched=2)

    monkeypatch.setattr(dsm, "send_all_due", _send_all_due)
    no_mail = SimpleNamespace(resend=SimpleNamespace(api_key="", from_address=""))
    monkeypatch.setattr(dsm, "get_settings", lambda: no_mail)
    assert await _task("daily_shortlist_mail")["execute"](object()) == 0
    assert calls == []

    mail = SimpleNamespace(
        resend=SimpleNamespace(api_key="k", from_address="jobs@example.com")
    )
    monkeypatch.setattr(dsm, "get_settings", lambda: mail)
    assert await _task("daily_shortlist_mail")["execute"](object()) == 2
    assert calls == ["catch_up_cron"]


async def test_cap_recycler_expires_a_key_without_ttl() -> None:
    class _Redis:
        def __init__(self) -> None:
            self.ttls = {
                "hireex:cap:u:2026-12-03:score": -1,
                "hireex:cap:u:2026-12-03:x": 600,
            }
            self.expired: list[str] = []

        async def scan_iter(self, match: str, count: int) -> Any:
            for key in list(self.ttls):
                yield key

        async def ttl(self, key: str) -> int:
            return self.ttls[key]

        async def expire(self, key: str, _seconds: int) -> None:
            self.expired.append(key)

    client = _Redis()
    assert await _task("cap_recycler")["execute"](object(), client=client) == 1
    assert client.expired == ["hireex:cap:u:2026-12-03:score"]


async def test_techmap_resync_skips_without_source_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("HIREEX_TECHMAP_SRC_DIR", str(tmp_path / "absent"))
    assert await _task("techmap_resync")["execute"](object()) == 0


async def test_billing_reconcile_is_a_no_op_when_billing_is_off() -> None:
    assert await _task("billing_reconcile")["execute"](object()) == 0


# ---------------------------------------------------------------------------
# verify_jobs_sweep: source guards
# ---------------------------------------------------------------------------

_GH = "boards.greenhouse.io"
_LEVER = "jobs.lever.co"


class _SettingsSession:
    """Lease-session stand-in answering the ``user_settings`` read."""

    def __init__(self, *flags: dict[str, object]) -> None:
        self._rows = [(json.dumps(f),) for f in flags]

    async def execute(self, *_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(all=lambda: list(self._rows))


@pytest.fixture
def no_real_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Fail on any request that does not go through the test's MockTransport.

    A model-provider or Tavily client would open its own transport; any
    such call lands here and fails the test.
    """
    real: list[str] = []

    async def _refuse(_self: object, request: httpx.Request) -> httpx.Response:
        real.append(str(request.url))
        raise AssertionError(f"unexpected real request: {request.url}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _refuse)
    yield real
    assert real == []


@pytest.fixture
def verify_env(
    monkeypatch: pytest.MonkeyPatch, real_robots: None
) -> dict[str, list[Any]]:
    """Open the pytest gate, stub the flow's DB helpers, record writes."""
    import core.maintenance.verify_jobs_sweep as sweep
    import flows.verify_jobs as flow

    record: dict[str, list[Any]] = {"loaded": [], "verified": [], "archived": []}
    rows: list[dict[str, Any]] = []
    record["rows"] = rows

    async def _load(batch_size: int, sources: list[str]) -> list[dict[str, Any]]:
        record["loaded"].append(list(sources))
        return [r for r in rows if r["source"] in sources][:batch_size]

    async def _verified(job_id: int) -> None:
        record["verified"].append(job_id)

    async def _archived(job_id: int, _reason: str) -> None:
        record["archived"].append(job_id)

    async def _no_wait(_self: object, _host: str) -> None:
        return None

    monkeypatch.setattr(sweep, "_is_disabled_in_test_env", lambda: False)
    monkeypatch.setattr(flow, "_load_candidates", _load)
    monkeypatch.setattr(flow, "_mark_verified", _verified)
    monkeypatch.setattr(flow, "_mark_archived", _archived)
    monkeypatch.setattr(flow._PerHostLimiter, "acquire", _no_wait)
    return record


def _row(job_id: int, source: str, host: str) -> dict[str, Any]:
    return {
        "id": job_id,
        "source": source,
        "job_posting_url": f"https://{host}/acme/jobs/{job_id}",
        "first_seen": None,
        "last_verified_ts": None,
    }


def _site(
    *,
    robots: dict[str, str] | None = None,
    head: dict[str, int] | None = None,
    get: dict[str, tuple[int, str]] | None = None,
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    """MockTransport for job hosts; records every request."""
    seen: list[httpx.Request] = []
    robots = robots or {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        host = request.url.host
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200, text=robots.get(host, "User-agent: *\nAllow: /\n")
            )
        if request.method == "HEAD":
            return httpx.Response((head or {}).get(str(request.url), 200))
        status, body = (get or {}).get(str(request.url), (200, "<p>Apply now</p>"))
        return httpx.Response(status, text=body)

    return httpx.MockTransport(_handler), seen


async def test_verify_sweep_contacts_only_enabled_shipped_sources(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    from core.maintenance.verify_jobs_sweep import run_verify_jobs_sweep

    verify_env["rows"].extend([_row(1, "greenhouse", _GH), _row(2, "lever", _LEVER)])
    transport, seen = _site()
    session = _SettingsSession(
        # "linkedin" is not a shipped source; a string "true" is not a JSON true.
        {"greenhouse": True, "lever": False, "linkedin": True},
        {"remoteok": "true"},
    )

    stats = await run_verify_jobs_sweep(session, transport=transport)  # type: ignore[arg-type]

    assert verify_env["loaded"] == [["greenhouse"]]
    assert stats.sources == ("greenhouse",)
    assert {r.url.host for r in seen} == {_GH}
    assert verify_env["verified"] == [1]
    assert stats.rows_touched == 1


async def test_verify_sweep_with_every_source_off_makes_no_request(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    from core.maintenance.verify_jobs_sweep import run_verify_jobs_sweep

    verify_env["rows"].append(_row(1, "greenhouse", _GH))
    transport, seen = _site()
    session = _SettingsSession({"greenhouse": False, "lever": False})

    stats = await run_verify_jobs_sweep(session, transport=transport)  # type: ignore[arg-type]

    assert stats.rows_touched == 0
    assert verify_env["loaded"] == []
    assert seen == []


@pytest.mark.parametrize("refusal", [403, 429])
async def test_verify_refusal_marks_source_unavailable_without_retry(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
    refusal: int,
) -> None:
    import flows.verify_jobs as flow

    verify_env["rows"].extend(
        [
            _row(1, "greenhouse", _GH),
            _row(2, "greenhouse", _GH),
            _row(3, "greenhouse", _GH),
            _row(4, "lever", _LEVER),
        ]
    )
    transport, seen = _site(head={f"https://{_GH}/acme/jobs/1": refusal})

    stats = await flow.verify_jobs(
        sources=["greenhouse", "lever"], transport=transport, max_concurrent=1
    )

    gh_requests = [(r.method, r.url.path) for r in seen if r.url.host == _GH]
    assert gh_requests == [("GET", "/robots.txt"), ("HEAD", "/acme/jobs/1")]
    assert stats["unavailable_sources"] == ["greenhouse"]
    assert stats["source_unavailable"] == 3
    # Refused rows are not written; the other source carries on.
    assert verify_env["verified"] == [4]
    assert verify_env["archived"] == []


async def test_verify_refusal_on_body_get_stops_the_source(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    import flows.verify_jobs as flow

    verify_env["rows"].extend([_row(1, "greenhouse", _GH), _row(2, "greenhouse", _GH)])
    transport, seen = _site(get={f"https://{_GH}/acme/jobs/1": (429, "slow down")})

    stats = await flow.verify_jobs(
        sources=["greenhouse"], transport=transport, max_concurrent=1
    )

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/robots.txt"),
        ("HEAD", "/acme/jobs/1"),
        ("GET", "/acme/jobs/1"),
    ]
    assert stats["unavailable_sources"] == ["greenhouse"]
    assert verify_env["verified"] == []


async def test_verify_robots_disallow_means_no_posting_request(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    import flows.verify_jobs as flow

    verify_env["rows"].extend([_row(1, "greenhouse", _GH), _row(2, "lever", _LEVER)])
    transport, seen = _site(robots={_GH: "User-agent: HireEx\nDisallow: /acme/\n"})

    stats = await flow.verify_jobs(
        sources=["greenhouse", "lever"], transport=transport, max_concurrent=1
    )

    assert [(r.method, r.url.path) for r in seen if r.url.host == _GH] == [
        ("GET", "/robots.txt")
    ]
    assert stats["unavailable_sources"] == ["greenhouse"]
    assert verify_env["verified"] == [2]


async def test_verify_sends_honest_user_agent_and_archives_gone_posting(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    import flows.verify_jobs as flow

    verify_env["rows"].extend([_row(1, "greenhouse", _GH), _row(2, "greenhouse", _GH)])
    transport, seen = _site(
        head={f"https://{_GH}/acme/jobs/1": 404},
        get={f"https://{_GH}/acme/jobs/2": (200, "This position has been filled.")},
    )

    stats = await flow.verify_jobs(
        sources=["greenhouse"], transport=transport, max_concurrent=1
    )

    assert stats["closed_404"] == 1
    assert stats["closed_content"] == 1
    assert verify_env["archived"] == [1, 2]
    assert seen
    assert {r.headers["user-agent"] for r in seen} == {user_agent()}
    assert user_agent().startswith("HireEx/")
    assert {urlsplit(str(r.url)).hostname for r in seen} == {_GH}


async def test_verify_explicit_sources_are_narrowed_to_shipped_ones(
    verify_env: dict[str, list[Any]],
    no_real_network: list[str],
) -> None:
    import flows.verify_jobs as flow

    transport, seen = _site()
    stats = await flow.verify_jobs(sources=["linkedin", "tavily"], transport=transport)

    assert stats["sources"] == []
    assert verify_env["loaded"] == []
    assert seen == []
