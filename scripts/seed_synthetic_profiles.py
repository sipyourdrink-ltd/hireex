"""Seed 5 deterministic synthetic user profiles for the MT-15 cosine-threshold study.

Idempotent: uses ``INSERT ... ON CONFLICT (email) DO UPDATE`` so re-runs
are safe. Embeddings are always recomputed on every run for drift-safety
(fastembed is cheap at 5 profiles).

Usage:
    uv run python scripts/seed_synthetic_profiles.py
    uv run python scripts/seed_synthetic_profiles.py --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import sys

# Ensure the repo root is importable when run directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from core.config import Settings
from core.profile import CandidateProfile  # the typed schema used by build_profile_text
from core.scoring.reuse import embed_profile

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Deterministic UUIDs — fixed so the seeder is idempotent across runs.
# ---------------------------------------------------------------------------
_SYNTHETIC_USERS: list[dict[str, str]] = [
    {
        "id": "00000000-mt15-0001-0000-000000000001",
        "email": "synthetic_senior_backend@example.com",
        "display_name": "Synthetic — Senior Backend",
        "blurb": (
            "Senior Backend Engineer, 8y. Python/Go, Postgres + Kafka + K8s. Built "
            "payments and ranking services at fintech-scale. Looks for staff IC roles "
            "in distributed systems, no people-management."
        ),
    },
    {
        "id": "00000000-mt15-0002-0000-000000000002",
        "email": "synthetic_frontend@example.com",
        "display_name": "Synthetic — Frontend",
        "blurb": (
            "Frontend Engineer, 5y. React, TypeScript, Next.js, design-system work. "
            "Strong on accessibility and visual polish. Open to fullstack but core "
            "stack is FE. Prefers product companies over agencies."
        ),
    },
    {
        "id": "00000000-mt15-0003-0000-000000000003",
        "email": "synthetic_sre@example.com",
        "display_name": "Synthetic — SRE/Platform",
        "blurb": (
            "SRE / Platform, 6y. AWS + Terraform + K8s, Prometheus/Grafana, on-call "
            "rotation lead. Background in incident management and SLO work. Wants a "
            "platform team owning developer experience."
        ),
    },
    {
        "id": "00000000-mt15-0004-0000-000000000004",
        "email": "synthetic_data_scientist@example.com",
        "display_name": "Synthetic — Data Scientist",
        "blurb": (
            "Data Scientist, 4y. Python, Pandas, scikit-learn, light PyTorch. "
            "Experimentation, A/B, causal inference. Looks for product DS roles at "
            "consumer marketplaces or fintech, NOT pure research."
        ),
    },
    {
        "id": "00000000-mt15-0005-0000-000000000005",
        "email": "synthetic_product_manager@example.com",
        "display_name": "Synthetic — Product Manager",
        "blurb": (
            "Product Manager, 7y. B2B SaaS, growth + retention surfaces. Strong on "
            "roadmap, discovery, and quant. Looks for senior PM at Series-B/C "
            "companies, prefers remote-first."
        ),
    },
]


def _blurb_to_profile(blurb: str) -> CandidateProfile:
    """Wrap a free-text blurb into the minimal ``CandidateProfile`` shape.

    ``build_profile_text`` concatenates typed sub-fields; we put the whole
    blurb in ``candidateProfile.identity`` so it lands verbatim in the
    embedding source string. This matches how sparse profiles embed in prod.

    Args:
        blurb: One-paragraph candidate description.

    Returns:
        Minimal :class:`core.profile.CandidateProfile` populated enough
        for :func:`core.scoring.reuse.embed_profile`.
    """
    from core.profile.schema import (
        CandidateProfileSection,
    )

    return CandidateProfile(
        candidateProfile=CandidateProfileSection(identity=blurb),
    )


async def _upsert_user(
    session: AsyncSession,
    *,
    user_id: str,
    email: str,
    display_name: str,
    embedding: list[float],
    dry_run: bool,
) -> bool:
    """Upsert one synthetic user row.

    Args:
        session: Active async session.
        user_id: Deterministic UUID string.
        email: Synthetic email address (unique key).
        display_name: Human-readable label for the archetype.
        embedding: Pre-computed 384-dim profile vector.
        dry_run: When ``True`` execute the SELECT side only; skip INSERT.

    Returns:
        ``True`` if the row was inserted/updated, ``False`` on dry-run.
    """
    if dry_run:
        log.info("dry-run: would upsert %s (%s)", email, user_id)
        return False

    # ``ON CONFLICT (email) DO UPDATE`` updates the embedding on every run
    # (drift-safety) but preserves ``created_at`` via the WHERE clause
    # so the timestamp reflects original seed time.
    stmt = text(
        """
        INSERT INTO users (id, email, display_name, plan, is_synthetic,
                           profile_embedding, created_at)
        VALUES (:id, :email, :display_name, 'free', TRUE,
                :emb::vector, now())
        ON CONFLICT (email) DO UPDATE
            SET display_name     = EXCLUDED.display_name,
                is_synthetic     = TRUE,
                profile_embedding = EXCLUDED.profile_embedding
        """,
    )
    await session.execute(
        stmt,
        {
            "id": user_id,
            "email": email,
            "display_name": display_name,
            "emb": f"[{','.join(str(v) for v in embedding)}]",
        },
    )
    log.info("upserted synthetic user %s (%s)", email, user_id)
    return True


async def seed(dry_run: bool = False) -> int:
    """Embed and upsert all 5 synthetic profiles.

    Args:
        dry_run: Print what would happen without writing.

    Returns:
        Number of rows upserted (0 for dry-run).
    """
    settings = Settings()
    engine = create_async_engine(settings.database.url, echo=False)
    async_session: sessionmaker = sessionmaker(  # type: ignore[call-overload]
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    upserted = 0
    async with async_session() as session, session.begin():
        for spec in _SYNTHETIC_USERS:
            profile = _blurb_to_profile(spec["blurb"])
            embedding = await embed_profile(profile)
            ok = await _upsert_user(
                session,
                user_id=spec["id"],
                email=spec["email"],
                display_name=spec["display_name"],
                embedding=embedding,
                dry_run=dry_run,
            )
            if ok:
                upserted += 1

    await engine.dispose()
    return upserted


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Seed 5 deterministic synthetic users for the MT-15 study.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be inserted without writing to the DB.",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    asyncio.run(seed(dry_run=args.dry_run))


if __name__ == "__main__":
    main()
