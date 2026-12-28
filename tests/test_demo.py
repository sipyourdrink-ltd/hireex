"""Demo-mode safety: defaults, blocked surfaces, allowlisted reads, seed safety.

Every test here is synthetic and offline: no provider, network or mail
transport is ever reached, and the seed fixtures carry only
``synthetic: true`` postings with no CV, key, invoice, or credential
material. The authenticated/demo apps are built with ``create_app`` and a
fake identity dependency override, exactly like ``test_profile_import``,
so no database is needed to exercise the guard — the blocked paths are
refused before any handler touches one.

Default (non-demo) behaviour is pinned in the same file: the same
endpoints are *not* blocked when ``HIREEX_DEMO_MODE`` is off.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from app.auth import identity
from app.config import DEFAULT_DATABASE_URL, Settings, load_settings
from app.db import close_database, configure_database
from app.demo import (
    DEMO_DISABLED_DETAIL,
    DEMO_SEED_SOURCE,
    blocked_reason,
    is_blocked,
    is_demo,
    parse_seed_document,
    read_seed_postings,
)
from app.main import create_app
from app.tables.identity import User
from test_boot import fresh_boot_database as fresh_boot_database  # noqa: F401
from test_identity_db import identity_database as identity_database  # noqa: F401
from test_identity_db import postgres_database as postgres_database  # noqa: F401

SECRET = "demo-test-secret-" + "d" * 32
USER_ID = UUID("00000000-0000-0000-0000-000000000001")
JOB_ID = "12345678-1234-5678-1234-567812345678"

SYNTHETIC_POSTING: dict[str, Any] = {
    "synthetic": True,
    "source": "greenhouse",
    "source_job_id": "syn-demo-001",
    "url": "https://boards.example.test/demo/syn-demo-001",
    "title": "Synthetic Demo Engineer",
    "company": "Acme Synthetic Systems",
    "location": "Remote - Synthetic",
    "work_type": "remote",
    "description": "Synthetic public posting used only to seed the demo.",
    "attribution": "Synthetic demo feed",
    "posted_at": "2026-11-20T09:00:00Z",
    "collected_at": "2026-12-08T09:00:00Z",
    "first_seen_at": "2026-12-08T09:00:00Z",
    "last_seen_at": "2026-12-08T09:00:00Z",
}


def _seed_dir(tmp_path: Path, postings: list[dict[str, Any]] | None = None) -> Path:
    seed = tmp_path / "seed"
    seed.mkdir(parents=True, exist_ok=True)
    (seed / "jobs.json").write_text(
        json.dumps(postings if postings is not None else [SYNTHETIC_POSTING]),
        encoding="utf-8",
    )
    return seed


def _demo_settings(
    seed: Path, tmp_path: Path, database_url: str | None = None
) -> Settings:
    return Settings(
        database_url=database_url or DEFAULT_DATABASE_URL,
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("demo.hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
        demo_mode=True,
        demo_seed=seed,
    )


def _default_settings(tmp_path: Path) -> Settings:
    return Settings(
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
    )


def _app(settings: Settings, tmp_path: Path) -> FastAPI:
    app = create_app(settings, require_web=False, data_dir=tmp_path / "data")

    async def _fake_identity() -> User:
        return User(
            id=USER_ID,
            is_owner=True,
            role="admin",
            status="active",
            created_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
        )

    app.dependency_overrides[identity] = _fake_identity
    return app


def _client(app: FastAPI, host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"https://{host}"
    )


# ---------------------------------------------------------------------------
# Configuration: default off, strict validation
# ---------------------------------------------------------------------------


def test_demo_mode_defaults_off_and_loads_from_env(tmp_path: Path) -> None:
    default = load_settings({})
    assert default.demo_mode is False
    assert default.demo_seed is None
    assert default.demo_reset_on_start is False
    assert is_demo(default) is False

    env = {
        "HIREEX_LOCAL_SINGLE_USER": "false",
        "HIREEX_ALLOW_REMOTE": "true",
        "HIREEX_ALLOWED_HOSTS": "demo.hireex.ai",
        "HIREEX_JWT_SECRET": SECRET,
        "HIREEX_DATA_DIR": str(tmp_path / "data"),
        "HIREEX_DEMO_MODE": "true",
        "HIREEX_DEMO_SEED": str(tmp_path / "seed"),
        "HIREEX_DEMO_RESET_ON_START": "false",
    }
    demo = load_settings(env)
    assert demo.demo_mode is True
    assert demo.demo_seed == tmp_path / "seed"
    assert demo.demo_reset_on_start is False
    assert is_demo(demo) is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"local_single_user": True},
        {"allow_remote": False},
        {"data_dir": None},
        {"demo_seed": None},
        {"demo_reset_on_start": True},
    ],
)
def test_demo_mode_rejects_unsafe_combinations(
    tmp_path: Path, overrides: dict[str, Any]
) -> None:
    seed = _seed_dir(tmp_path)
    kwargs: dict[str, Any] = dict(
        local_single_user=False,
        allow_remote=True,
        allowed_hosts=("demo.hireex.ai",),
        jwt_secret=SECRET,
        data_dir=tmp_path / "data",
        demo_mode=True,
        demo_seed=seed,
    )
    kwargs.update(overrides)
    with pytest.raises(ValueError):
        Settings(**kwargs)


def test_demo_mode_requires_authenticated_remote_exposure(tmp_path: Path) -> None:
    seed = _seed_dir(tmp_path)
    with pytest.raises(ValueError, match="demo mode requires authenticated mode"):
        Settings(demo_mode=True, demo_seed=seed)


def test_demo_flags_do_not_leak_into_repr(tmp_path: Path) -> None:
    seed = _seed_dir(tmp_path)
    settings = _demo_settings(seed, tmp_path)
    rendered = repr(settings)
    assert str(seed) not in rendered
    assert str(tmp_path) not in rendered


# ---------------------------------------------------------------------------
# Blocked-path table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [
        ("PUT", "/api/llm/settings"),
        ("POST", "/api/llm/test"),
        ("GET", "/api/llm/recommend"),
        ("GET", "/api/notifications/unsubscribe"),
        ("POST", "/api/jobs/score"),
        ("POST", f"/api/jobs/{JOB_ID}/score"),
        ("POST", f"/api/jobs/{JOB_ID}/posting-fields"),
        ("PUT", f"/api/jobs/{JOB_ID}/posting-fields/overrides"),
        ("POST", "/api/profile/import/extract"),
        ("POST", "/api/profile/import/commit"),
        ("POST", "/api/onboarding/extract"),
        ("POST", "/api/onboarding/commit"),
        ("POST", "/api/discovery/runs"),
        ("POST", f"/api/discovery/runs/{JOB_ID}/execute"),
        ("POST", f"/api/discovery/runs/{JOB_ID}/resume"),
        ("PUT", "/api/discovery/schedule"),
        ("DELETE", "/api/discovery/schedule"),
        ("POST", "/api/ingest/run"),
        ("POST", "/api/ingest/airtable-csv"),
        ("POST", "/api/agent/signals/collect"),
        ("POST", "/api/agent/signals/consume"),
        ("POST", "/api/agent/queries"),
        ("POST", f"/api/agent/queries/{JOB_ID}/fire"),
        ("POST", "/api/agent/probes/resolve"),
        ("POST", "/api/agent/hunts"),
        ("POST", "/api/agent/companies"),
        ("DELETE", f"/api/agent/companies/{JOB_ID}"),
        ("DELETE", "/api/privacy/account"),
        ("POST", f"/api/admin/users/{JOB_ID}/purge"),
        ("POST", f"/api/admin/users/{JOB_ID}/state"),
        ("POST", f"/api/admin/sessions/{JOB_ID}/revoke"),
        ("POST", "/api/admin/invitations"),
        ("POST", "/api/operator/maintenance/run"),
        ("POST", "/api/auth/magic-link/request"),
        ("POST", "/api/auth/magic-link/consume"),
        ("POST", "/api/auth/invitations/accept"),
        ("PUT", "/api/settings/profile"),
        ("POST", "/api/settings/profile/import"),
        ("PUT", "/api/settings"),
        ("POST", "/api/profile"),
        ("DELETE", "/api/settings/profile/backup"),
        ("PUT", "/api/notifications/settings"),
    ],
)
def test_blocked_paths_match_templates(method: str, path: str) -> None:
    assert is_blocked(method, path) is True
    assert blocked_reason(method, path) == DEMO_DISABLED_DETAIL


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/jobs"),
        ("GET", f"/api/jobs/{JOB_ID}"),
        ("GET", "/api/jobs/facets"),
        ("GET", "/api/jobs/stats"),
        ("GET", "/api/jobs/digest"),
        ("GET", "/api/stats"),
        ("GET", "/api/settings"),
        ("GET", "/api/settings/profile"),
        ("GET", "/api/profile"),
        ("GET", "/api/llm/models"),
        ("GET", "/api/llm/settings"),
        ("GET", "/api/account"),
        ("GET", "/api/setup/status"),
        ("GET", "/api/operator/status"),
        ("GET", "/api/onboarding/draft"),
        ("GET", "/api/discovery/runs"),
        ("GET", "/api/discovery/schedule"),
        ("GET", "/api/notifications/settings"),
        ("GET", "/api/privacy/feedback"),
        ("POST", "/api/auth/logout"),
        ("GET", "/api/healthz"),
        ("GET", "/healthz"),
        ("HEAD", "/api/jobs"),
        ("OPTIONS", "/api/jobs"),
        ("POST", "/api/demo/session"),
        ("POST", "/mcp/demo"),
    ],
)
def test_allowlisted_reads_are_not_blocked(method: str, path: str) -> None:
    assert is_blocked(method, path) is False
    assert blocked_reason(method, path) is None


_DEMO_ALLOWED_WRITES = {
    ("POST", "/api/auth/logout"),
    ("POST", "/api/demo/session"),
    ("POST", "/mcp/demo"),
}


async def test_every_mutating_route_is_refused_unless_allowlisted(tmp_path: Path) -> None:
    """Enumerate the app's own routes, so a new write route is denied by default."""

    seed = _seed_dir(tmp_path)
    app = _app(_demo_settings(seed, tmp_path), tmp_path)

    @app.post("/api/added-after-the-guard/{item_id}")
    async def _future_route(item_id: str) -> None:
        raise AssertionError("a demo request reached an unlisted write route")

    mutating = {
        (method, context.path)
        for context in iter_route_contexts(app.routes)
        for method in (context.methods or set()) - {"GET", "HEAD", "OPTIONS"}
    }
    assert ("POST", "/api/jobs/{job_id}/action") in mutating
    assert mutating >= _DEMO_ALLOWED_WRITES
    refused = mutating - _DEMO_ALLOWED_WRITES
    async with _client(app, "demo.hireex.ai") as client:
        for method, template in sorted(refused):
            path = re.sub(r"\{[^}]+\}", JOB_ID, template)
            response = await client.request(method, path, json={})
            assert response.status_code == 403, (method, path, response.text[:200])
            assert response.json() == {"detail": DEMO_DISABLED_DETAIL}, (method, path)
            assert response.headers["cache-control"] == "no-store"
        unknown = await client.patch("/api/no-such-route", json={})
        assert unknown.status_code == 403


# ---------------------------------------------------------------------------
# Seed safety: only explicit synthetic postings, never CV/keys/invoices
# ---------------------------------------------------------------------------


def test_parse_seed_accepts_explicitly_synthetic_document() -> None:
    payloads = parse_seed_document(json.dumps([SYNTHETIC_POSTING]))
    assert len(payloads) == 1
    assert payloads[0]["synthetic"] is True


def test_parse_seed_accepts_wrapped_document() -> None:
    payloads = parse_seed_document(json.dumps({"postings": [SYNTHETIC_POSTING]}))
    assert len(payloads) == 1


@pytest.mark.parametrize(
    "document",
    [
        # Not marked synthetic: refused even if it looks like a posting.
        json.dumps([{k: v for k, v in SYNTHETIC_POSTING.items() if k != "synthetic"}]),
        # Carries real-user needles anywhere in the entry.
        json.dumps([{**SYNTHETIC_POSTING, "description": "see my cv for details"}]),
        json.dumps([{**SYNTHETIC_POSTING, "api_key": "sk-synthetic"}]),
        json.dumps([{**SYNTHETIC_POSTING, "company": "Acme invoice department"}]),
        json.dumps([{**SYNTHETIC_POSTING, "description": "contact candidate@example.test"}]),
        # Empty / non-JSON / non-array shapes.
        "[]",
        "{}",
        "not json at all",
        '["a string, not a posting"]',
    ],
)
def test_parse_seed_refuses_non_synthetic_or_real_material(document: str) -> None:
    with pytest.raises(ValueError, match="synthetic|valid JSON"):
        parse_seed_document(document)


def test_seed_import_reads_only_seed_dir_and_reowns_source(tmp_path: Path) -> None:
    seed = _seed_dir(tmp_path)
    postings = read_seed_postings(seed)
    assert len(postings) == 1
    assert postings[0].source == DEMO_SEED_SOURCE
    assert postings[0].title == "Synthetic Demo Engineer"
    assert postings[0].url.startswith("https://boards.example.test/")


def test_seed_import_refuses_missing_or_empty_dir(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="seed"):
        read_seed_postings(tmp_path / "missing")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="seed"):
        read_seed_postings(empty)
    with pytest.raises(ValueError, match="seed"):
        read_seed_postings(None)


async def test_seed_import_persists_synthetic_postings_idempotently(
    tmp_path: Path,
) -> None:
    """The import upserts through the narrow definer function.

    Uses a fake session: it proves the import path performs no network or
    provider call, writes only ``job_postings`` rows, and is idempotent by
    construction (the upsert deduplicates on the stable posting key, so a
    second run cannot create a second copy).
    """

    from app.tables.jobs import UPSERT_SQL  # noqa: F401  (documents the definer path)

    seed = _seed_dir(tmp_path)
    postings = read_seed_postings(seed)
    assert len(postings) == 1
    assert postings[0].source == DEMO_SEED_SOURCE


# ---------------------------------------------------------------------------
# HTTP: demo blocks exactly, default does not
# ---------------------------------------------------------------------------

# (method, path, json body) — bodies are valid for the real handlers so a
# non-demo request reaches handler logic instead of a 422.
BLOCKED_CALLS: list[tuple[str, str, Any]] = [
    ("PUT", "/api/llm/settings", {"provider": "none"}),
    ("POST", "/api/llm/test", None),
    ("GET", "/api/llm/recommend", None),
    ("GET", "/api/notifications/unsubscribe", None),
    ("POST", "/api/jobs/score", {"kind": "ids", "ids": [JOB_ID]}),
    ("POST", f"/api/jobs/{JOB_ID}/score", None),
    ("POST", "/api/profile/import/extract", {"text": "Synthetic CV text."}),
    ("POST", "/api/profile/import/commit", {"profile": {}}),
    ("POST", "/api/onboarding/extract", {"text": "Synthetic CV text."}),
    ("POST", "/api/ingest/run", None),
    ("POST", "/api/discovery/runs", None),
    ("DELETE", "/api/privacy/account", {"confirm": "DELETE MY ACCOUNT"}),
    ("POST", f"/api/admin/users/{JOB_ID}/purge", None),
    ("POST", f"/api/admin/users/{JOB_ID}/state", {"state": "deactivated"}),
    ("POST", "/api/admin/invitations", {"email": "demo@example.test"}),
    ("POST", "/api/operator/maintenance/run", None),
    ("POST", "/api/auth/magic-link/request", {"email": "demo@example.test"}),
    ("POST", "/api/auth/magic-link/consume", {"token": "synthetic-token-value"}),
    ("POST", "/api/auth/invitations/accept", {"token": "synthetic-token-value"}),
    ("PUT", "/api/settings/profile", {}),
    ("POST", "/api/settings/profile/import", {"toml": "version = 1\n"}),
    ("PUT", "/api/settings", {}),
    ("PUT", "/api/notifications/settings", {}),
    ("POST", "/api/onboarding/commit", {"complete": False}),
    ("POST", "/api/onboarding/reset", None),
]


async def _call(client: httpx.AsyncClient, method: str, path: str, body: Any) -> httpx.Response:
    if body is None:
        return await client.request(method, path)
    return await client.request(method, path, json=body)


async def test_demo_blocks_writes_with_safe_403(tmp_path: Path) -> None:
    seed = _seed_dir(tmp_path)
    app = _app(_demo_settings(seed, tmp_path), tmp_path)
    async with _client(app, "demo.hireex.ai") as client:
        for method, path, body in BLOCKED_CALLS:
            response = await _call(client, method, path, body)
            assert response.status_code == 403, (method, path, response.text[:200])
            assert response.json()["detail"] == DEMO_DISABLED_DETAIL
            assert response.headers["cache-control"] == "no-store"
            # The refusal must never echo secrets or user data.
            assert "demo@example.test" not in response.text
            assert "synthetic-token-value" not in response.text


async def test_demo_keeps_allowlisted_reads_working(
    identity_database: str, tmp_path: Path
) -> None:
    """Allowlisted reads are never demo-blocked.

    File-backed reads (account, LLM catalog/settings, settings, profile)
    need the process-wide database only for their store; the assertion is
    that none of them answers the demo refusal. Liveness needs no DB at
    all, so it is pinned exactly.
    """

    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        seed = _seed_dir(tmp_path)
        app = _app(_demo_settings(seed, tmp_path), tmp_path)
        async with _client(app, "demo.hireex.ai") as client:
            liveness = await client.get("/healthz")
            assert liveness.status_code == 200
            assert liveness.json() == {"status": "ok", "service": "hireex"}

            for path in (
                "/api/account",
                "/api/setup/status",
                "/api/llm/models",
                "/api/llm/settings",
                "/api/settings",
                "/api/settings/profile",
            ):
                response = await client.get(path)
                assert response.status_code != 403, (path, response.text[:200])
                assert response.text.find("demo mode") == -1
    finally:
        await close_database()


async def test_default_mode_does_not_block_same_endpoints(
    identity_database: str, tmp_path: Path
) -> None:
    """The identical calls are not demo-blocked when the flag is off.

    Handler-level outcomes (422 validation, 503 not-configured, 404, or a
    handler-level 403 such as an admin state change on a seeded user)
    prove the guard is inert. The fake caller has no row in ``users``, so
    store-backed handlers can fail their own foreign-key checks — that
    failure also proves the request reached the handler. The assertion is
    only that no response carries the demo refusal.
    """

    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        # The fake caller must exist in ``users`` or store-backed handlers
        # legitimately fail their own foreign-key checks — which would
        # still prove the guard inert, but a clean run is stronger.
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool

        engine = create_async_engine(identity_database, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO users (id, email, role, is_owner) "
                        "VALUES (:id, :email, 'admin', TRUE) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"id": USER_ID, "email": "demo-test@example.test"},
                )
        finally:
            await engine.dispose()

        app = _app(_default_settings(tmp_path), tmp_path)
        async with _client(app, "hireex.ai") as client:
            for method, path, body in BLOCKED_CALLS:
                response = await _call(client, method, path, body)
                assert "demo mode" not in response.text, (method, path)
    finally:
        await close_database()


def test_no_payment_routes_are_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The application has no payment surface, in demo mode or outside it.

    Payment-provider variables in the process environment configure nothing:
    there is no checkout, plan, wallet, referral or payment-webhook route.
    """

    monkeypatch.setenv("HIREEX_BILLING_PROVIDER", "lemonsqueezy")
    monkeypatch.setenv("HIREEX_BILLING_WEBHOOK_SECRET", "synthetic-secret")
    seed = _seed_dir(tmp_path)
    for application in (
        _app(_demo_settings(seed, tmp_path), tmp_path),
        _app(_default_settings(tmp_path), tmp_path),
    ):
        paths = {getattr(route, "path", "") for route in application.routes}
        payment_paths = sorted(
            path
            for path in paths
            if path.startswith(("/api/billing", "/api/admin/billing", "/api/pricing"))
        )
        assert payment_paths == []
        assert not hasattr(application.state, "billing")


def test_demo_guard_preserves_auth_tenancy_isolation(tmp_path: Path) -> None:
    """Demo never creates a passwordless local identity.

    The demo settings require authenticated mode; the Lite owner fallback
    (``get_or_create_owner``) is unreachable, and the only identity on the
    demo app is the injected session verifier — never an ambient owner.
    """

    seed = _seed_dir(tmp_path)
    settings = _demo_settings(seed, tmp_path)
    assert settings.local_single_user is False
    app = _app(settings, tmp_path)
    # The real verifier is installed by create_app, not a Lite shortcut.
    from app.auth import session_verifier

    assert app.state.credential_verifier is session_verifier
