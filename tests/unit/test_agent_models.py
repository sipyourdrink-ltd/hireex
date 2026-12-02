"""Invariant tests for the A-01 agent schema + models + audit helpers.

Pure-logic tests (``canonical_form``, chain verification, validator
behaviour) run without a DB. Schema-invariant tests that need DB
triggers / unique indexes are marked ``@pytest.mark.integration`` and
expect the docker-compose Postgres to be migrated to head.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import os
from typing import Any
import uuid

import asyncpg
from pydantic import ValidationError
import pytest
from sqlmodel import SQLModel

from core.agents.audit import (
    canonical_form,
    compute_entry_hash,
    hmac_secret_from_env,
    verify_chain_entries,
)
from core.agents.models import CompanyStatus, JobPostingStatus
from core.agents.schemas import CompanyDTO

_SECRET = b"unit-test-secret-v1"


# ---------------------------------------------------------------------------
# Pure-logic tests — no DB.
# ---------------------------------------------------------------------------


def test_audit_canonical_form_sorts_keys() -> None:
    """Same data with differently-ordered keys canonicalizes identically."""
    payload_a: dict[str, Any] = {"b": 2, "a": 1, "c": [3, 4]}
    payload_b: dict[str, Any] = {"c": [3, 4], "a": 1, "b": 2}
    assert canonical_form(payload_a) == canonical_form(payload_b)
    # Explicit byte shape: sorted keys + compact separators.
    assert canonical_form(payload_a) == b'{"a":1,"b":2,"c":[3,4]}'


def test_audit_chain_verify_ok() -> None:
    """Three correctly-linked entries verify cleanly."""
    entries: list[dict[str, Any]] = []
    prev: str | None = None
    for i in range(3):
        ref_ids = {"step": i}
        entry_hash = compute_entry_hash(
            prev_hash=prev,
            event=f"evt.{i}",
            inputs_hash="0" * 64,
            outputs_hash=None,
            canonical_inputs=ref_ids,
            secret=_SECRET,
        )
        entries.append(
            {
                "prev_hash": prev,
                "event": f"evt.{i}",
                "inputs_hash": "0" * 64,
                "outputs_hash": None,
                "entry_hash": entry_hash,
                "ref_ids": ref_ids,
            },
        )
        prev = entry_hash
    ok, bad_idx = verify_chain_entries(entries, _SECRET)
    assert ok is True
    assert bad_idx is None


def test_audit_chain_verify_broken() -> None:
    """Corrupting the middle entry trips verification at that index."""
    entries: list[dict[str, Any]] = []
    prev: str | None = None
    for i in range(3):
        ref_ids = {"step": i}
        entry_hash = compute_entry_hash(
            prev_hash=prev,
            event=f"evt.{i}",
            inputs_hash="0" * 64,
            outputs_hash=None,
            canonical_inputs=ref_ids,
            secret=_SECRET,
        )
        entries.append(
            {
                "prev_hash": prev,
                "event": f"evt.{i}",
                "inputs_hash": "0" * 64,
                "outputs_hash": None,
                "entry_hash": entry_hash,
                "ref_ids": ref_ids,
            },
        )
        prev = entry_hash
    # Tamper with entry 1's event label. The stored entry_hash no longer
    # matches — verification should flag index 1.
    entries[1]["event"] = "tampered"
    ok, bad_idx = verify_chain_entries(entries, _SECRET)
    assert ok is False
    assert bad_idx == 1


def test_audit_chain_empty_is_valid() -> None:
    """An empty chain is considered valid by convention."""
    ok, bad_idx = verify_chain_entries([], _SECRET)
    assert ok is True
    assert bad_idx is None


def test_hmac_secret_from_env_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset env raises: there is no built-in default secret."""
    from core.agents.audit import AuditSecretMissingError

    monkeypatch.delenv("AGENT_AUDIT_HMAC_SECRET", raising=False)
    with pytest.raises(AuditSecretMissingError, match="AGENT_AUDIT_HMAC_SECRET"):
        hmac_secret_from_env()


def test_hmac_secret_from_env_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set env is read verbatim."""
    monkeypatch.setenv("AGENT_AUDIT_HMAC_SECRET", "custom-secret-xyz")
    assert hmac_secret_from_env() == b"custom-secret-xyz"


def test_company_dto_domain_lowercased() -> None:
    """``CompanyDTO`` canonicalizes ``domain`` for dedup invariant §1.3.1."""
    dto = CompanyDTO(
        uuid=uuid.uuid4(),
        name_canonical="Acme",
        domain="Foo.COM",
        aliases=[],
        ats={},
        careers_url=None,
        discovered_via=None,
        hiring_probability=0.5,
        status=CompanyStatus.TRACKED,
        first_seen_ts=datetime.now(UTC),
        last_probed_ts=None,
        metadata={},
    )
    assert dto.domain == "foo.com"


def test_hiring_probability_check() -> None:
    """Pydantic bound rejects ``hiring_probability`` > 1.0."""
    with pytest.raises(ValidationError):
        CompanyDTO(
            uuid=uuid.uuid4(),
            name_canonical="Acme",
            domain="acme.com",
            aliases=[],
            ats={},
            careers_url=None,
            discovered_via=None,
            hiring_probability=1.01,
            status=CompanyStatus.TRACKED,
            first_seen_ts=datetime.now(UTC),
            last_probed_ts=None,
            metadata={},
        )


def test_status_check() -> None:
    """``CompanyDTO.status`` rejects values outside the allow-list."""
    with pytest.raises(ValidationError):
        CompanyDTO(
            uuid=uuid.uuid4(),
            name_canonical="Acme",
            domain="acme.com",
            aliases=[],
            ats={},
            careers_url=None,
            discovered_via=None,
            hiring_probability=0.5,
            status="retired",  # type: ignore[arg-type]
            first_seen_ts=datetime.now(UTC),
            last_probed_ts=None,
            metadata={},
        )


def test_jobposting_status_enum() -> None:
    """``JobPostingStatus`` carries the expected allow-list."""
    assert JobPostingStatus.LIVE.value == "live"
    assert JobPostingStatus.NOT_FOUND.value == "404"


def test_sqlmodel_metadata_registered() -> None:
    """Every agent_* table is discoverable via the shared SQLModel metadata."""
    registered = {t for t in SQLModel.metadata.tables if t.startswith("agent_")}
    assert registered == {
        "agent_audit_entries",
        "agent_companies",
        "agent_health_snapshots",
        "agent_job_postings",
        "agent_probes",
        "agent_queries",
        "agent_signal_channels",
        "agent_signals",
    }


# ---------------------------------------------------------------------------
# Integration — docker Postgres required. Skipped unless the compose DB is
# reachable from asyncpg. All integration tests share one event loop and
# share connection setup via the ``db_conn`` fixture.
# ---------------------------------------------------------------------------


def _dsn() -> str:
    """Return an asyncpg DSN derived from runtime env.

    Prefers ``HIREEX_TEST_DB_DSN``; otherwise strips the ``+asyncpg``
    prefix off ``HIREEX_DATABASE__URL`` so the same credentials the API
    uses work here. Falls back to a compose-local default.
    """
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        return explicit
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        return url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return "postgresql://postgres:postgres@db:5432/postgres"


async def _connect() -> asyncpg.Connection:
    """Return a fresh asyncpg connection to the compose DB."""
    return await asyncpg.connect(dsn=_dsn())


def _db_available() -> bool:
    """Return True iff the compose Postgres is reachable."""

    async def _probe() -> bool:
        try:
            conn = await _connect()
        except Exception:
            return False
        try:
            await conn.fetchval("SELECT 1")
        finally:
            await conn.close()
        return True

    try:
        return asyncio.get_event_loop().run_until_complete(_probe())
    except RuntimeError:
        return asyncio.run(_probe())


_DB_UP = _db_available()


@pytest.mark.integration
@pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable")
@pytest.mark.asyncio
async def test_domain_unique() -> None:
    """Two rows with the same domain raise ``UniqueViolationError``."""
    conn = await _connect()
    try:
        d = f"dup-{uuid.uuid4().hex}.example.com"
        await conn.execute(
            "INSERT INTO agent_companies (uuid, name_canonical, domain) "
            "VALUES ($1, 'Acme', $2)",
            uuid.uuid4(),
            d,
        )
        with pytest.raises(asyncpg.exceptions.UniqueViolationError):
            await conn.execute(
                "INSERT INTO agent_companies (uuid, name_canonical, domain) "
                "VALUES ($1, 'Acme2', $2)",
                uuid.uuid4(),
                d,
            )
    finally:
        await conn.close()


@pytest.mark.integration
@pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable")
@pytest.mark.asyncio
async def test_job_posting_source_external_id_unique() -> None:
    """``UNIQUE(source_channel, external_id)`` enforces §1.3.2."""
    conn = await _connect()
    try:
        external = f"ext-{uuid.uuid4().hex}"
        company_id = await conn.fetchval(
            "INSERT INTO agent_companies (uuid, name_canonical, domain) "
            "VALUES ($1, 'Acme', $2) RETURNING id",
            uuid.uuid4(),
            f"comp-{uuid.uuid4().hex}.example.com",
        )
        await conn.execute(
            "INSERT INTO agent_job_postings "
            "(uuid, company_id, external_id, source_channel, role_title, "
            " apply_url) "
            "VALUES ($1, $2, $3, 'greenhouse', 'Engineer', "
            " 'https://example.com/apply')",
            uuid.uuid4(),
            company_id,
            external,
        )
        with pytest.raises(asyncpg.exceptions.UniqueViolationError):
            await conn.execute(
                "INSERT INTO agent_job_postings "
                "(uuid, company_id, external_id, source_channel, role_title, "
                " apply_url) "
                "VALUES ($1, $2, $3, 'greenhouse', 'Engineer2', "
                " 'https://example.com/apply')",
                uuid.uuid4(),
                company_id,
                external,
            )
    finally:
        await conn.close()


@pytest.mark.integration
@pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable")
@pytest.mark.asyncio
async def test_signals_immutable() -> None:
    """Trigger rejects updates to append-only columns; ``consumed_ts`` is OK."""
    conn = await _connect()
    try:
        sig_id = await conn.fetchval(
            "INSERT INTO agent_signals (uuid, source_channel, raw_text) "
            "VALUES ($1, 'hn', 'hiring post') RETURNING id",
            uuid.uuid4(),
        )
        # Allowed: consumed_ts update.
        await conn.execute(
            "UPDATE agent_signals SET consumed_ts = now() WHERE id = $1",
            sig_id,
        )
        # Blocked by trigger.
        with pytest.raises(asyncpg.exceptions.RaiseError):
            await conn.execute(
                "UPDATE agent_signals SET raw_text = 'tampered' WHERE id = $1",
                sig_id,
            )
    finally:
        await conn.close()


@pytest.mark.integration
@pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable")
@pytest.mark.asyncio
async def test_hiring_probability_check_db_level() -> None:
    """CHECK fires when pydantic is bypassed via raw SQL."""
    conn = await _connect()
    try:
        with pytest.raises(asyncpg.exceptions.CheckViolationError):
            await conn.execute(
                "INSERT INTO agent_companies "
                "(uuid, name_canonical, domain, hiring_probability) "
                "VALUES ($1, 'Acme', $2, 1.5)",
                uuid.uuid4(),
                f"bad-{uuid.uuid4().hex}.example.com",
            )
    finally:
        await conn.close()


@pytest.mark.integration
@pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable")
@pytest.mark.asyncio
async def test_status_check_db_level() -> None:
    """CHECK on ``status`` rejects values outside the allow-list."""
    conn = await _connect()
    try:
        with pytest.raises(asyncpg.exceptions.CheckViolationError):
            await conn.execute(
                "INSERT INTO agent_companies "
                "(uuid, name_canonical, domain, status) "
                "VALUES ($1, 'Acme', $2, 'retired')",
                uuid.uuid4(),
                f"bad-{uuid.uuid4().hex}.example.com",
            )
    finally:
        await conn.close()
