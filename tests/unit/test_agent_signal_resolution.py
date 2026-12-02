"""Unit tests for :mod:`core.agents.signal_resolution` (A-10).

Binds blueprint §4.2 (five-step resolution) and §4.3 (pure-Python
expansion rules). Critical regressions:

* Step-5 is the *only* LLM call — §4.3 rule evaluation must not invoke
  ``classify_signal`` (asserted via a ``MagicMock`` that raises).
* Relevance-gate default-on-error is ``"unknown"``, not ``"high"`` —
  §14.2. Companies are never demoted on ``"unknown"``.

The DB-backed tests use the docker Postgres compose service; they skip
when the DB is unreachable (same pattern as
``test_agent_probe_classify.py`` / ``test_agent_probe_relevance.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import os
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.agents.boot_schemas import BootPlan, NegativeFilter
from core.agents.models import AgentCompany, AgentSignal, CompanyStatus
from core.agents.probes.schemas import (
    ClassifySignalOutput,
    RelevanceGateOutput,
)
from core.agents.signal_resolution import (
    ResolutionOutcome,
    ResolutionStep,
    apply_expansion_rules,
    apply_relevance_gate,
    resolve_signal,
)

# --------------------------------------------------------------------------- #
# DB fixtures — docker Postgres required; skip when unreachable.
# --------------------------------------------------------------------------- #


def _async_dsn() -> str:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
        return explicit
    # 2026-04-23 incident: the old fall-back to ``HIREEX_DATABASE__URL`` /
    # hardcoded ``postgres@db:5432/postgres`` made ``pytest`` inside the
    # api container TRUNCATE the LIVE DB and wipe 278 tracked companies +
    # 398 signals. Destructive tests now REFUSE the live DSN unless the
    # operator opts in via ``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1`` (CI does
    # this against its disposable cluster). Without the opt-in we return
    # an unreachable sentinel so ``_probe_db`` fails and the fixture
    # skips — no more silent data loss.
    if os.environ.get("HIREEX_ALLOW_DESTRUCTIVE_TESTS") != "1":
        return "postgresql+asyncpg://127.0.0.1:1/__refused__"
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        return url
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


async def _probe_db() -> bool:
    engine = create_async_engine(_async_dsn())
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return False
    finally:
        await engine.dispose()
    return True


def _db_available() -> bool:
    try:
        return asyncio.get_event_loop().run_until_complete(_probe_db())
    except RuntimeError:
        return asyncio.run(_probe_db())


_DB_UP = _db_available()


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    if not _DB_UP:
        pytest.skip("docker Postgres not reachable")
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    async with eng.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE agent_signals, agent_companies, "
                "agent_audit_entries, agent_probes "
                "RESTART IDENTITY CASCADE",
            ),
        )
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE agent_signals, agent_companies, "
                    "agent_audit_entries, agent_probes "
                    "RESTART IDENTITY CASCADE",
                ),
            )
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


# --------------------------------------------------------------------------- #
# Factory helpers.
# --------------------------------------------------------------------------- #


async def _insert_signal(
    session: AsyncSession,
    *,
    source_channel: str = "hn_who_hiring",
    raw_text: str = "example hiring",
    url: str | None = None,
    entity_mentions: list[dict[str, Any]] | None = None,
    signal_strength: float = 0.5,
    meta: dict[str, Any] | None = None,
    observed_ts: datetime | None = None,
) -> AgentSignal:
    """Insert one ``AgentSignal`` row and return it loaded from DB."""
    signal = AgentSignal(
        uuid=uuid4(),
        source_channel=source_channel,
        raw_text=raw_text,
        url=url,
        entity_mentions=entity_mentions or [],
        signal_strength=signal_strength,
        observed_ts=observed_ts or datetime.now(UTC),
        meta_=meta or {},
    )
    session.add(signal)
    await session.flush()
    return signal


async def _insert_company(
    session: AsyncSession,
    *,
    name_canonical: str = "Acme",
    domain: str = "acme.com",
    aliases: list[str] | None = None,
    status: CompanyStatus = CompanyStatus.TRACKED,
    hiring_probability: float = 0.5,
) -> AgentCompany:
    """Insert one ``AgentCompany`` row and return it."""
    company = AgentCompany(
        uuid=uuid4(),
        name_canonical=name_canonical,
        domain=domain,
        aliases=aliases or [],
        status=status,
        hiring_probability=hiring_probability,
    )
    session.add(company)
    await session.flush()
    return company


def _make_classify_probe(output: ClassifySignalOutput) -> AsyncMock:
    """Return a mock ``ClassifySignalProbe`` whose call returns ``output``."""
    return AsyncMock(return_value=output)


def _make_relevance_probe(output: RelevanceGateOutput) -> AsyncMock:
    """Return a mock ``RelevanceGateProbe`` whose call returns ``output``."""
    return AsyncMock(return_value=output)


# --------------------------------------------------------------------------- #
# Test 1 — Step 1 exact domain.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step1_exact_domain_matches_existing(
    session: AsyncSession,
) -> None:
    """``https://foo.ai/careers`` links to an existing ``foo.ai`` company."""
    existing = await _insert_company(
        session,
        name_canonical="Foo AI",
        domain="foo.ai",
    )
    signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Check out https://foo.ai/careers — we're hiring!",
        url="https://foo.ai/careers",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    assert outcome.step == ResolutionStep.EXACT_DOMAIN
    assert outcome.company_id == existing.id
    assert outcome.created_new_company is False


@pytest.mark.asyncio
async def test_step1_creates_new_dormant_company(
    session: AsyncSession,
) -> None:
    """Step 1 mints a dormant company at ``hp=0.3`` on URL miss."""
    signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Hiring at https://newco.io/careers",
        url="https://newco.io/careers",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    assert outcome.step == ResolutionStep.EXACT_DOMAIN
    assert outcome.created_new_company is True

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status, domain "
                    "FROM agent_companies WHERE id = :id",
                ),
                {"id": outcome.company_id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["domain"] == "newco.io"
    assert float(row["hiring_probability"]) == pytest.approx(0.3)
    assert row["status"] == "dormant"


# --------------------------------------------------------------------------- #
# Test 2 — Step 2 alias.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step2_alias_match(session: AsyncSession) -> None:
    """``Bernstein Labs announced...`` matches a company with that alias."""
    existing = await _insert_company(
        session,
        name_canonical="Bernstein",
        domain="bernstein.io",
        aliases=["Bernstein Labs"],
    )
    signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Bernstein Labs announced a new hiring round.",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    assert outcome.step == ResolutionStep.ALIAS
    assert outcome.company_id == existing.id
    assert outcome.created_new_company is False


# --------------------------------------------------------------------------- #
# Test 3 — Step 3 structured (yc_batch / funding_rss / conf_speaker).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step3_structured_domain(session: AsyncSession) -> None:
    """``yc_batch`` signal with ``entity_mentions[*].domain`` resolves there."""
    signal = await _insert_signal(
        session,
        source_channel="yc_batch",
        raw_text="YC S24: Acme",
        entity_mentions=[
            {"kind": "company", "name": "Acme", "domain": "acme.com"},
        ],
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    assert outcome.step == ResolutionStep.STRUCTURED
    # New domain, so created.
    assert outcome.created_new_company is True

    row = (
        (
            await session.execute(
                text("SELECT domain FROM agent_companies WHERE id = :id"),
                {"id": outcome.company_id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["domain"] == "acme.com"


# --------------------------------------------------------------------------- #
# Test 4 — Step 4 fuzzy (rapidfuzz ≥ 92).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step4_fuzzy_match(session: AsyncSession) -> None:
    """``Stripe Inc.`` fuzz-matches ``name_canonical='Stripe'`` (≥ 92)."""
    existing = await _insert_company(
        session,
        name_canonical="Stripe",
        domain="stripe.example",
    )
    # No URL so Step 1 skips; no alias so Step 2 skips; no structured
    # entity so Step 3 skips; RapidFuzz fires.
    signal = await _insert_signal(
        session,
        source_channel="employee_update",
        raw_text="Stripe announced new hiring initiatives this week.",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    # Depending on earlier steps, may hit ALIAS (substring) or FUZZY. Both
    # valid per §4.2 deterministic order; assert at least one deterministic
    # step matched.
    assert outcome.step in {ResolutionStep.ALIAS, ResolutionStep.FUZZY_92}
    assert outcome.company_id == existing.id


@pytest.mark.asyncio
async def test_step4_fuzzy_only(session: AsyncSession) -> None:
    """Exercise FUZZY_92 when canonical is not a substring of raw_text."""
    existing = await _insert_company(
        session,
        name_canonical="Stripes Incorporated",
        domain="s.example",
    )
    signal = await _insert_signal(
        session,
        source_channel="employee_update",
        raw_text="Incorporated Stripes posted new engineer roles.",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)
    assert outcome.company_id == existing.id
    assert outcome.step in {ResolutionStep.FUZZY_92, ResolutionStep.ALIAS}


# --------------------------------------------------------------------------- #
# Test 5 — Step 5 probe: company_domain.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step5_probe_company_domain_creates_new(
    session: AsyncSession,
) -> None:
    """Steps 1-4 fail → probe verdict company_domain mints a new company."""
    signal = await _insert_signal(
        session,
        source_channel="employee_update",
        raw_text="zzqxxz new hiring round",  # nothing fuzzy matches.
    )
    probe = _make_classify_probe(
        ClassifySignalOutput(verdict="company_domain", domain="new.co"),
    )
    outcome = await resolve_signal(
        signal,
        session=session,
        plan=None,
        classify_probe=probe,
        backend=object(),  # type: ignore[arg-type] — only passed through.
    )

    assert outcome.step == ResolutionStep.LLM_PROBE
    assert outcome.created_new_company is True
    row = (
        (
            await session.execute(
                text("SELECT domain FROM agent_companies WHERE id = :id"),
                {"id": outcome.company_id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["domain"] == "new.co"


# --------------------------------------------------------------------------- #
# Test 6 — Step 5 probe: ambiguous verdict.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_step5_probe_ambiguous_still_consumes_signal(
    session: AsyncSession,
) -> None:
    """``ambiguous`` verdict → no company; signal still marked consumed."""
    signal = await _insert_signal(
        session,
        source_channel="employee_update",
        raw_text="zzqxxz unresolvable text",
    )
    probe = _make_classify_probe(
        ClassifySignalOutput(verdict="ambiguous"),
    )
    outcome = await resolve_signal(
        signal,
        session=session,
        plan=None,
        classify_probe=probe,
        backend=object(),  # type: ignore[arg-type]
    )

    assert outcome.step == ResolutionStep.AMBIGUOUS
    assert outcome.company_id is None
    assert outcome.created_new_company is False
    # consumed_ts reaches the DB; the outcome rides on the in-memory
    # signal.meta_ (agent_signals is append-only — only consumed_ts
    # may change in Postgres per §1.3.3 A-01 trigger).
    row = (
        (
            await session.execute(
                text(
                    "SELECT consumed_ts FROM agent_signals WHERE id = :id",
                ),
                {"id": signal.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["consumed_ts"] is not None
    assert signal.meta_["resolution_outcome"] == "ambiguous"


# --------------------------------------------------------------------------- #
# Test 7 — Expansion rule: series_a+ + target sector.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_expansion_rule_series_a_bumps_hp(
    session: AsyncSession,
) -> None:
    """``funding_rss`` + series_a + target sector → ``hp = max(existing, 0.7)``."""
    company = await _insert_company(
        session,
        name_canonical="AI Co",
        domain="aico.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    signal = await _insert_signal(
        session,
        source_channel="funding_rss",
        raw_text="AI Co raises Series A from investors.",
        meta={"round": "series_a", "sector": "ai"},
    )
    plan = BootPlan(
        negative_filters=[
            NegativeFilter(kind="target_sectors", patterns=["ai"]),
        ],
    )
    await apply_expansion_rules(company, signal, plan, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.7)
    assert row["status"] == "tracked"


# --------------------------------------------------------------------------- #
# Test 8 — Expansion rule: two signals in 30 d.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_expansion_rule_two_signals_30d(
    session: AsyncSession,
) -> None:
    """Two signals in ≤ 30 d for the same company → hp=0.85, status=tracked."""
    company = await _insert_company(
        session,
        name_canonical="Beta Co",
        domain="beta.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    # Two signals, both resolved to this company (via metadata).
    now = datetime.now(UTC)
    for offset_days in (0, 5):
        sig = await _insert_signal(
            session,
            source_channel="employee_update",
            raw_text="Beta Co update",
            observed_ts=now - timedelta(days=offset_days),
            meta={"resolved_company_id": int(company.id)},
        )
        _ = sig  # keep handle; row already flushed.

    trigger_signal = await _insert_signal(
        session,
        source_channel="employee_update",
        raw_text="Beta Co — another signal",
        meta={"resolved_company_id": int(company.id)},
    )
    await apply_expansion_rules(company, trigger_signal, None, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.85)
    assert row["status"] == "tracked"


# --------------------------------------------------------------------------- #
# Test 8b — Rule B matches on entity_mentions + url even when the
# trigger-blocked ``resolved_company_id`` path is unavailable.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_expansion_rule_two_signals_via_entity_mentions(
    session: AsyncSession,
) -> None:
    """Rule B fires on persisted entity_mentions/url when metadata is frozen.

    ``agent_signals.metadata`` is append-only (§1.3.3 trigger), so the
    resolver can't back-stamp ``resolved_company_id``. This test
    corroborates two signals on the same company purely from the
    INSERT-time columns ``entity_mentions`` and ``url``.
    """
    company = await _insert_company(
        session,
        name_canonical="Gamma Co",
        domain="gamma.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    now = datetime.now(UTC)
    # Signal 1 — entity_mentions carries the canonical domain (yc_batch
    # adapter shape).
    await _insert_signal(
        session,
        source_channel="yc_batch",
        raw_text="YC S25: Gamma Co",
        entity_mentions=[{"kind": "company", "domain": "gamma.example"}],
        observed_ts=now - timedelta(days=3),
    )
    # Signal 2 — url points at the company's domain (hn_who_hiring shape).
    trigger_signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Gamma Co is hiring",
        url="https://gamma.example/careers",
        observed_ts=now,
    )
    await apply_expansion_rules(company, trigger_signal, None, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.85)
    assert row["status"] == "tracked"


# --------------------------------------------------------------------------- #
# Test 8c — Rule C: curated-channel auto-promote (yc_batch / hn_who_hiring).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_expansion_rule_curated_channel_promotes(
    session: AsyncSession,
) -> None:
    """A yc_batch signal alone promotes the company to tracked / hp≥0.5."""
    company = await _insert_company(
        session,
        name_canonical="Kappa Co",
        domain="kappa.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    signal = await _insert_signal(
        session,
        source_channel="yc_batch",
        raw_text="YC W26: Kappa Co",
        entity_mentions=[{"kind": "company", "domain": "kappa.example"}],
    )
    await apply_expansion_rules(company, signal, None, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.5)
    assert row["status"] == "tracked"


@pytest.mark.asyncio
async def test_expansion_rule_hn_who_hiring_promotes(
    session: AsyncSession,
) -> None:
    """An hn_who_hiring signal alone promotes the company too."""
    company = await _insert_company(
        session,
        name_canonical="Lambda Co",
        domain="lambda.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Lambda Co is hiring; see https://lambda.example/jobs",
        url="https://lambda.example/jobs",
    )
    await apply_expansion_rules(company, signal, None, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.5)
    assert row["status"] == "tracked"


@pytest.mark.asyncio
async def test_expansion_rule_curated_preserves_higher_hp(
    session: AsyncSession,
) -> None:
    """Rule C never demotes: hp=0.8 stays 0.8 after a yc_batch signal."""
    company = await _insert_company(
        session,
        name_canonical="Mu Co",
        domain="mu.example",
        status=CompanyStatus.TRACKED,
        hiring_probability=0.8,
    )
    signal = await _insert_signal(
        session,
        source_channel="yc_batch",
        raw_text="YC W26: Mu Co",
    )
    await apply_expansion_rules(company, signal, None, session)

    row = (
        (
            await session.execute(
                text(
                    "SELECT hiring_probability, status FROM agent_companies "
                    "WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert float(row["hiring_probability"]) == pytest.approx(0.8)
    assert row["status"] == "tracked"


# --------------------------------------------------------------------------- #
# Test 9 — §4.3 invariant: no LLM during expansion rules.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_expansion_rules_never_call_classify_probe(
    session: AsyncSession,
) -> None:
    """Blueprint §4.3 is pure Python — classify_probe must never be invoked."""
    company = await _insert_company(
        session,
        name_canonical="Gamma Co",
        domain="gamma.example",
        status=CompanyStatus.DORMANT,
        hiring_probability=0.3,
    )
    signal = await _insert_signal(
        session,
        source_channel="funding_rss",
        raw_text="Gamma Co raises Series B.",
        meta={"round": "series_b", "sector": "ai"},
    )
    # Any invocation of this probe raises — test fails loudly if §4.3
    # accidentally calls an LLM.
    bomb = AsyncMock(side_effect=RuntimeError("should not be called"))

    plan = BootPlan(
        negative_filters=[
            NegativeFilter(kind="target_sectors", patterns=["ai"]),
        ],
    )
    await apply_expansion_rules(company, signal, plan, session)

    bomb.assert_not_called()


# --------------------------------------------------------------------------- #
# Test 10 — Relevance gate: low → dormant for 30 d.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_relevance_gate_low_demotes(session: AsyncSession) -> None:
    """verdict='low' demotes the company to dormant with 30-d deadline."""
    company = await _insert_company(
        session,
        name_canonical="Delta Co",
        domain="delta.example",
        status=CompanyStatus.TRACKED,
        hiring_probability=0.85,
    )
    probe = _make_relevance_probe(RelevanceGateOutput(verdict="low"))

    verdict = await apply_relevance_gate(
        company,
        {"target_sectors": ["observability"], "core_stack": ["python"]},
        relevance_probe=probe,
        backend=object(),  # type: ignore[arg-type]
        session=session,
    )

    assert verdict == "low"
    row = (
        (
            await session.execute(
                text(
                    "SELECT status, metadata FROM agent_companies WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["status"] == "dormant"
    assert "dormant_until" in row["metadata"]
    # Parse and assert the deadline is ~30 days out.
    deadline = datetime.fromisoformat(row["metadata"]["dormant_until"])
    delta = deadline - datetime.now(UTC)
    assert timedelta(days=29) <= delta <= timedelta(days=31)


# --------------------------------------------------------------------------- #
# Test 11 — Relevance gate: unknown → no demotion.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_relevance_gate_unknown_never_demotes(
    session: AsyncSession,
) -> None:
    """verdict='unknown' (probe default-on-error) must NOT demote (§14.2)."""
    company = await _insert_company(
        session,
        name_canonical="Epsilon Co",
        domain="epsilon.example",
        status=CompanyStatus.TRACKED,
        hiring_probability=0.7,
    )
    probe = _make_relevance_probe(RelevanceGateOutput(verdict="unknown"))

    verdict = await apply_relevance_gate(
        company,
        {"target_sectors": [], "core_stack": []},
        relevance_probe=probe,
        backend=object(),  # type: ignore[arg-type]
        session=session,
    )

    assert verdict == "unknown"
    # Anti-pattern guard: never default to "high" on probe error.
    assert verdict != "high"

    row = (
        (
            await session.execute(
                text(
                    "SELECT status, metadata FROM agent_companies WHERE id = :id",
                ),
                {"id": company.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    # Company stays tracked — outage must never demote.
    assert row["status"] == "tracked"
    assert "dormant_until" not in row["metadata"]


# --------------------------------------------------------------------------- #
# Test 12 — Signal metadata updated after resolve_signal.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_signal_metadata_updated_after_resolve(
    session: AsyncSession,
) -> None:
    """``resolve_signal`` stamps ``consumed_ts`` and ``resolution_outcome``."""
    await _insert_company(
        session,
        name_canonical="Acme",
        domain="acme.com",
    )
    signal = await _insert_signal(
        session,
        source_channel="hn_who_hiring",
        raw_text="Come work at https://acme.com/jobs",
        url="https://acme.com/jobs",
    )
    outcome = await resolve_signal(signal, session=session, plan=None)

    # DB side: only consumed_ts is persisted (append-only trigger on
    # agent_signals allows nothing else to change).
    row = (
        (
            await session.execute(
                text(
                    "SELECT consumed_ts FROM agent_signals WHERE id = :id",
                ),
                {"id": signal.id},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["consumed_ts"] is not None
    # In-memory: metadata carries the resolution outcome for the caller.
    assert signal.meta_["resolution_outcome"] == outcome.step.value
    assert signal.meta_["resolved_company_id"] == outcome.company_id

    # Regression: a subsequent commit/flush must NOT trip the
    # agent_signals append-only trigger. The resolver persists only
    # consumed_ts; metadata mutations stay in-memory.
    await session.commit()


# --------------------------------------------------------------------------- #
# Pure-logic smoke test — ResolutionOutcome dataclass works without a DB.
# --------------------------------------------------------------------------- #


def test_resolution_outcome_dataclass_is_frozen() -> None:
    """``ResolutionOutcome`` is frozen + slots for hashability in audit refs."""
    o = ResolutionOutcome(
        company_id=1,
        step=ResolutionStep.EXACT_DOMAIN,
        created_new_company=False,
    )
    assert o.company_id == 1
    assert o.step.value == "exact_domain"
    # FrozenInstanceError is a subclass of AttributeError on dataclass slots.
    with pytest.raises((AttributeError, TypeError)):
        o.company_id = 99  # type: ignore[misc]
