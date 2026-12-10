"""Freshness decay + verify helpers for ``agent_job_postings`` (A-06).

Blueprint §6.2 + §6.3:

* :func:`freshness_score` — pure ``exp(-ln(2) * age_days / half_life)``
  computed on read. Never stored. Closed / 404 rows return ``0.0``
  unconditionally — the decay curve cannot resurrect a dead posting.
* :func:`status_on_verify` — maps ``(http_code, body_excerpt)`` to the
  four-valued status enum. 404 → ``"404"``; 2xx + closure phrase →
  ``"closed"``; otherwise ``"live"``.
* :func:`verify_cadence` — daily under 7 d, weekly 7-30 d, monthly
  30 d+. Strict boundary at 7 and 30 (``< 7``, ``< 30``).
* :func:`fresh_stream` — async generator yielding live postings whose
  freshness clears :data:`FRESH_FLOOR` (``0.1``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import math
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text

from core.agents.models import AgentJobPosting, JobPostingStatus

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.schemas import JobPostingDTO

JobStatus = Literal["live", "stale", "closed", "404"]

# Closure phrases live here (not in config) so import-time users get
# the defaults. Runtime overrides come through
# ``core.agents.config.AgentDedup.closure_phrases``.
CLOSURE_PHRASES: tuple[str, ...] = (
    "no longer accepting",
    "position filled",
    "this role has been closed",
    "job has been filled",
    "position has been closed",
)

# Minimum freshness score emitted by :func:`fresh_stream`. Below this
# the decay curve has crossed ~3 half-lives; treat the row as stale.
FRESH_FLOOR: float = 0.1


# ---------------------------------------------------------------------------
# Pure helpers.
# ---------------------------------------------------------------------------


def freshness_score(
    job: AgentJobPosting,
    *,
    now: datetime | None = None,
    half_life_days: int = 30,
) -> float:
    """Return an exponential-decay freshness score in ``[0.0, 1.0]``.

    ``exp(-ln(2) * age_days / half_life)`` — at ``age_days == half_life``
    the score is exactly ``0.5``. Closed / 404 rows return ``0.0``
    regardless of age; §6.2 pins the behaviour so stale cache entries
    cannot resurrect.

    Args:
        job: The posting whose freshness we want. Only ``first_seen_ts``
            and ``status`` are read.
        now: Optional reference time — tests pin this to make decay
            values deterministic. Defaults to ``datetime.now(UTC)``.
        half_life_days: Controls the decay rate. Default ``30`` matches
            the blueprint's recommended half-life for v1.

    Returns:
        Float in ``[0.0, 1.0]``.
    """
    status_val = _status_value(job.status)
    if status_val in ("closed", "404"):
        return 0.0
    if job.first_seen_ts is None:
        return 0.0
    reference = now or datetime.now(tz=UTC)
    first_seen = _as_utc(job.first_seen_ts)
    age_seconds = (reference - first_seen).total_seconds()
    age_days = max(0.0, age_seconds / 86400.0)
    return math.exp(-math.log(2) * age_days / half_life_days)


def status_on_verify(
    http_code: int,
    body_excerpt: str | None,
    *,
    closure_phrases: tuple[str, ...] = CLOSURE_PHRASES,
) -> JobStatus:
    """Return the new :data:`JobStatus` for a verify probe outcome.

    * ``http_code == 404`` → ``"404"``.
    * ``http_code != 200`` → ``"stale"`` — the URL responded but not
      with the posting; a follow-up verify may recover it.
    * ``http_code == 200`` + any closure phrase in ``body_excerpt``
      (case-insensitive substring) → ``"closed"``.
    * Otherwise → ``"live"``.

    Args:
        http_code: HTTP status from the verify fetch.
        body_excerpt: Any portion of the response body — the apply
            button region or the ``<title>`` are both fine. ``None``
            when the caller didn't capture a body.
        closure_phrases: Overridable list of phrases that, when
            observed in ``body_excerpt``, flag the posting as closed.
            Defaults to :data:`CLOSURE_PHRASES`.

    Returns:
        One of ``"live" | "stale" | "closed" | "404"``.
    """
    if http_code == 404:
        return "404"
    if http_code != 200:
        return "stale"
    if body_excerpt:
        lower = body_excerpt.lower()
        if any(phrase in lower for phrase in closure_phrases):
            return "closed"
    return "live"


def verify_cadence(age_days: float) -> timedelta:
    """Return how long to wait before the next verify for a posting.

    * ``age_days < 7`` → ``timedelta(days=1)`` (daily).
    * ``7 <= age_days < 30`` → ``timedelta(days=7)`` (weekly).
    * ``age_days >= 30`` → ``timedelta(days=30)`` (monthly).
    """
    if age_days < 7:
        return timedelta(days=1)
    if age_days < 30:
        return timedelta(days=7)
    return timedelta(days=30)


# ---------------------------------------------------------------------------
# Stream helper — backed by ``agent_job_postings``.
# ---------------------------------------------------------------------------


async def fresh_stream(
    session: AsyncSession,
    *,
    since: datetime | None = None,
    half_life_days: int = 30,
    fresh_floor: float = FRESH_FLOOR,
) -> AsyncIterator[AgentJobPosting]:
    """Yield live ``AgentJobPosting`` rows above :data:`FRESH_FLOOR`.

    * Only ``status = 'live'`` rows are considered — ``'closed'`` and
      ``'404'`` are filtered at the DB to guarantee the decay curve
      cannot resurrect them regardless of age.
    * ``freshness_score`` is applied in Python so tests can inject a
      deterministic ``now`` / ``half_life`` pair.

    Args:
        session: Async SQLAlchemy session.
        since: Optional minimum ``first_seen_ts``. Rows older than this
            are skipped at the DB.
        half_life_days: Decay half-life forwarded to
            :func:`freshness_score`.
        fresh_floor: Minimum score emitted. Rows below this are skipped.

    Yields:
        :class:`AgentJobPosting` rows in ``first_seen_ts`` descending
        order.
    """
    sql = """
        SELECT id, uuid, company_id, external_id, source_channel,
               role_title, role_location, work_type, description_text,
               apply_url, posted_date, first_seen_ts, last_verified_ts,
               promoted_ts, status, duplicate_of, session_id, provenance,
               metadata, created_at
          FROM agent_job_postings
         WHERE status = 'live'
    """
    params: dict[str, object] = {}
    if since is not None:
        sql += " AND first_seen_ts >= :since"
        params["since"] = since
    sql += " ORDER BY first_seen_ts DESC"

    result = await session.execute(text(sql), params)
    now = datetime.now(tz=UTC)
    for row in result.mappings():
        # Feed the raw mapping through pydantic to exercise its tz
        # validator — keeps decay calls on aware datetimes even when
        # the driver returns naive ones.
        posting = AgentJobPosting.model_validate(
            {
                **dict(row),
                "meta_": row.get("metadata", {}),
            }
        )
        score = freshness_score(
            posting,
            now=now,
            half_life_days=half_life_days,
        )
        if score >= fresh_floor:
            yield posting


# ---------------------------------------------------------------------------
# Legacy shim — A-03 scaffold exposed ``transition_status``; keep it
# importable so ``core/agents/__init__.py`` (out of scope for A-06)
# does not break on import.
# ---------------------------------------------------------------------------


def transition_status(
    posting: JobPostingDTO,
    *,
    http_status: int,
    body_excerpt: str,
) -> str:
    """Return the new posting status. Thin wrapper over :func:`status_on_verify`.

    Kept for back-compat with the A-03 scaffold import path. Returns
    the enum string, e.g. ``"live"`` / ``"closed"`` / ``"404"``.
    """
    del posting  # signature kept for scaffold back-compat
    return status_on_verify(http_status, body_excerpt)


# ---------------------------------------------------------------------------
# Internals.
# ---------------------------------------------------------------------------


def _status_value(status: JobPostingStatus | str | None) -> str:
    """Return the string form of a ``status`` field, tolerating ``str`` / enum."""
    if status is None:
        return "live"
    if isinstance(status, JobPostingStatus):
        return status.value
    return str(status)


def _as_utc(value: datetime) -> datetime:
    """Coerce a ``datetime`` to UTC-aware, assuming UTC if naive."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


__all__ = (
    "CLOSURE_PHRASES",
    "FRESH_FLOOR",
    "JobStatus",
    "fresh_stream",
    "freshness_score",
    "status_on_verify",
    "transition_status",
    "verify_cadence",
)
