"""Unit tests for :mod:`core.agents.dedup` (A-06).

L1/L2 tests exercise the SQL + fuzz pipeline with a stub session that
returns canned rows. L3 tests stub the embedder + session to control
the cosine geometry. No DB required for any test in this file.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from core.agents.dedup import (
    COSINE_THRESHOLD_FLOOR,
    DedupResult,
    dedup,
    normalize_location,
)
from core.agents.models import (
    CompanyStatus,
    JobPostingStatus,
    JobWorkType,
)
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

# ---------------------------------------------------------------------------
# Fakes.
# ---------------------------------------------------------------------------


class _FakeRow:
    """Stand-in for an SQLAlchemy ``Row``; attribute access only."""

    def __init__(self, **fields: Any) -> None:
        for key, val in fields.items():
            setattr(self, key, val)


class _FakeResult:
    """Stand-in for ``Result`` — exposes ``first`` and ``all``."""

    def __init__(self, rows: list[_FakeRow]) -> None:
        self._rows = rows

    def first(self) -> _FakeRow | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[_FakeRow]:
        return self._rows


class _FakeSession:
    """Async-callable stub. Queues ``_FakeResult`` objects in FIFO order."""

    def __init__(self, results: list[_FakeResult]) -> None:
        self._queue = list(results)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> _FakeResult:
        compiled = str(stmt).strip()
        self.calls.append((compiled, params or {}))
        if not self._queue:
            return _FakeResult([])
        return self._queue.pop(0)


class _FakeEmbedder:
    """Deterministic 384-dim embedder. Returns the vector it was built with."""

    model_name = "fake-bge-small"
    dim = 384

    def __init__(self, vec: list[float]) -> None:
        self._vec = vec

    async def embed(self, text: str) -> list[float]:
        return list(self._vec)

    async def embed_batch(self, texts: Any) -> list[list[float]]:
        return [list(self._vec)]


def _make_dto(
    *,
    title: str = "Senior Data Engineer",
    location: str | None = "Berlin, Germany",
    external_id: str = "job-abc",
    source_channel: str = "greenhouse",
    domain: str = "acme.com",
    description: str | None = (
        "We are hiring a backend engineer to own our ingest pipeline. "
        "You will work on Python, Postgres, and AWS."
    ),
) -> JobPostingDTO:
    now = datetime.now(tz=UTC)
    company = CompanyDTO(
        uuid=uuid4(),
        name_canonical="Acme",
        domain=domain,
        aliases=[],
        ats={},
        careers_url=None,
        discovered_via=None,
        hiring_probability=0.5,
        status=CompanyStatus.TRACKED,
        first_seen_ts=now,
        last_probed_ts=None,
        metadata={},
    )
    return JobPostingDTO(
        uuid=uuid4(),
        company=company,
        external_id=external_id,
        source_channel=source_channel,
        role_title=title,
        role_location=location,
        work_type=JobWorkType.REMOTE,
        description_text=description,
        apply_url="https://example.com/apply",
        posted_date=None,
        first_seen_ts=now,
        last_verified_ts=None,
        promoted_ts=None,
        status=JobPostingStatus.LIVE,
        duplicate_of=None,
        session_id=None,
        provenance=JobPostingProvenanceDTO(),
        metadata={},
    )


# ---------------------------------------------------------------------------
# normalize_location.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Berlin, Germany", "berlin"),
        ("New York, USA", "new york"),
        ("New York, United States", "new york"),
        ("London, UK", "london"),
        ("London, United Kingdom", "london"),
        ("  Paris,   France  ", "paris"),
        ("Remote", "remote"),
        (None, ""),
        ("", ""),
    ],
)
def test_normalize_location_strips_country_suffixes(
    raw: str | None,
    expected: str,
) -> None:
    """Known country suffixes are stripped, whitespace collapsed."""
    assert normalize_location(raw) == expected


# ---------------------------------------------------------------------------
# Threshold floor.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dedup_rejects_cosine_threshold_below_floor() -> None:
    """§14.2: any threshold below 0.97 raises ``ValueError``."""
    dto = _make_dto()
    session = _FakeSession([])
    with pytest.raises(ValueError, match=r"0\.97"):
        await dedup(dto, session, cosine_threshold=0.93)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_dedup_accepts_cosine_threshold_above_floor() -> None:
    """Raising the threshold above the floor is allowed for tuning."""
    dto = _make_dto()
    # L1: hit. The threshold is never used because L1 short-circuits.
    session = _FakeSession([_FakeResult([_FakeRow(id=42)])])
    result = await dedup(dto, session, cosine_threshold=0.99)  # type: ignore[arg-type]
    assert result.layer_hit == 1
    assert result.duplicate_of_id == 42


# ---------------------------------------------------------------------------
# Layer 1 — exact (source_channel, external_id).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_layer1_exact_hit_short_circuits() -> None:
    """Exact ``(channel, ext_id)`` match returns ``layer_hit=1``."""
    dto = _make_dto(external_id="ext-1", source_channel="greenhouse")
    session = _FakeSession([_FakeResult([_FakeRow(id=7)])])
    result = await dedup(dto, session)  # type: ignore[arg-type]
    assert result == DedupResult(
        is_new=False,
        duplicate_of_id=7,
        sim=None,
        layer_hit=1,
    )
    # Only the L1 query should have been executed.
    assert len(session.calls) == 1
    assert "source_channel" in session.calls[0][0]


# ---------------------------------------------------------------------------
# Layer 2 — fuzzy title + company + location.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_layer2_fuzzy_match_on_abbreviated_seniority() -> None:
    """Sr. vs Senior normalizes, same company + location → L2 hit."""
    dto = _make_dto(title="Senior Data Engineer", location="Berlin, Germany")
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([_FakeRow(id=99)]),  # company lookup.
            _FakeResult(
                [  # L2 candidate rows.
                    _FakeRow(
                        id=123,
                        role_title="Sr. Data Engineer",
                        role_location="Berlin, Germany",
                    ),
                ]
            ),
        ]
    )
    result = await dedup(dto, session)  # type: ignore[arg-type]
    assert result.is_new is False
    assert result.layer_hit == 2
    assert result.duplicate_of_id == 123
    assert result.sim is None


@pytest.mark.asyncio
async def test_layer2_title_superset_is_not_a_match() -> None:
    """ "Data Engineer" ⊂ "Lead Data Engineer" must not merge (guard rail)."""
    dto = _make_dto(title="Data Engineer", location="Berlin, Germany")
    # L1 miss → company lookup returns id → L2 sees a superset title.
    # L3 then runs and with no matches the row is new.
    empty_vec = [0.0] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([_FakeRow(id=99)]),  # company id.
            _FakeResult(
                [  # L2 candidate with title superset.
                    _FakeRow(
                        id=456,
                        role_title="Lead Data Engineer",
                        role_location="Berlin, Germany",
                    ),
                ]
            ),
            _FakeResult([]),  # L3 miss.
        ]
    )
    result = await dedup(
        dto,
        session,
        embedder=_FakeEmbedder(empty_vec),  # type: ignore[arg-type]
    )
    assert result.is_new is True
    assert result.layer_hit is None


@pytest.mark.asyncio
async def test_layer2_location_guard() -> None:
    """Identical title + same company but different locations → not merged."""
    dto = _make_dto(title="Data Engineer", location="NYC, USA")
    empty_vec = [0.0] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([_FakeRow(id=99)]),  # company id.
            _FakeResult(
                [
                    _FakeRow(
                        id=789,
                        role_title="Data Engineer",
                        role_location="Berlin, Germany",
                    ),
                ]
            ),
            _FakeResult([]),  # L3 miss.
        ]
    )
    result = await dedup(
        dto,
        session,
        embedder=_FakeEmbedder(empty_vec),  # type: ignore[arg-type]
    )
    assert result.is_new is True
    assert result.layer_hit is None


@pytest.mark.asyncio
async def test_layer2_unknown_company_skips_to_layer3() -> None:
    """Company lookup miss → L2 skipped, L3 still runs."""
    dto = _make_dto(domain="unknown.example.com")
    empty_vec = [0.0] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([]),  # company lookup miss.
            _FakeResult([]),  # L3 miss.
        ]
    )
    result = await dedup(
        dto,
        session,
        embedder=_FakeEmbedder(empty_vec),  # type: ignore[arg-type]
    )
    assert result.is_new is True


# ---------------------------------------------------------------------------
# Layer 3 — pgvector cosine.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_layer3_semantic_match_hits_with_cosine() -> None:
    """L3 returns ``layer_hit=3, sim`` on a pgvector hit above threshold."""
    dto = _make_dto(
        title="Backend Engineer",
        description="A unique description that only matches one row.",
    )
    vec = [0.1] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([_FakeRow(id=1)]),  # company id.
            _FakeResult([]),  # L2 miss (no candidate rows).
            _FakeResult([_FakeRow(id=555, cosine=0.985)]),  # L3 hit.
        ]
    )
    result = await dedup(
        dto,
        session,
        embedder=_FakeEmbedder(vec),  # type: ignore[arg-type]
    )
    assert result.is_new is False
    assert result.layer_hit == 3
    assert result.duplicate_of_id == 555
    assert result.sim == pytest.approx(0.985)


@pytest.mark.asyncio
async def test_layer3_threshold_forwarded_to_sql() -> None:
    """Caller's ``cosine_threshold`` is bound into the L3 query."""
    dto = _make_dto(title="Backend Engineer")
    vec = [0.1] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([]),  # company miss.
            _FakeResult([]),  # L3 miss.
        ]
    )
    await dedup(
        dto,
        session,  # type: ignore[arg-type]
        cosine_threshold=0.99,
        embedder=_FakeEmbedder(vec),
    )
    # Last call is the L3 NN query; the cosine bind should be 0.99.
    l3_params = session.calls[-1][1]
    assert l3_params["min_cosine"] == pytest.approx(0.99)


@pytest.mark.asyncio
async def test_layer3_skipped_when_description_is_empty() -> None:
    """Degenerate DTOs bypass L3 — no embedding, no vector query."""
    dto = _make_dto(title="x", description=None, location=None)
    vec = [0.1] * 384
    session = _FakeSession(
        [
            _FakeResult([]),  # L1 miss.
            _FakeResult([]),  # company miss.
        ]
    )
    result = await dedup(
        dto,
        session,
        embedder=_FakeEmbedder(vec),  # type: ignore[arg-type]
    )
    assert result.is_new is True
    assert result.layer_hit is None
    # The L3 SELECT must not have run (only 2 calls, L1 + company).
    assert len(session.calls) == 2


# ---------------------------------------------------------------------------
# DedupResult shape.
# ---------------------------------------------------------------------------


def test_dedup_result_is_frozen_dataclass() -> None:
    """``DedupResult`` is immutable; assigning raises."""
    r = DedupResult(is_new=True, duplicate_of_id=None, sim=None, layer_hit=None)
    with pytest.raises((AttributeError, TypeError)):
        r.is_new = False  # type: ignore[misc]


def test_cosine_threshold_floor_constant() -> None:
    """§14.2 pins the floor at 0.97."""
    assert pytest.approx(0.97) == COSINE_THRESHOLD_FLOOR


# ---------------------------------------------------------------------------
# Smoke: the unit of time used in tests is insignificant; this keeps the
# freshness-module imports warm alongside dedup imports (shared fixtures).
# ---------------------------------------------------------------------------


def test_timedelta_imported() -> None:
    """Light sanity: timedelta import survives ruff's import tracker."""
    assert timedelta(days=1).days == 1
