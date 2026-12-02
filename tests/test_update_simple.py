#!/usr/bin/env python
"""
Simple test script for update functionality without Prefect.
"""

import asyncio
from datetime import datetime, timedelta
import logging
import os

from sqlalchemy import and_, func, or_, select

from core.config import get_settings
from core.db.engine import get_session
from core.db.models import JobListing
from core.sources.linkedin import LinkedInAdapter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


async def test_database_query() -> bool | None:
    """Test basic database query."""
    logger.info("Testing database connection...")

    try:
        async with get_session() as session:
            # Simple count query
            result = await session.execute(
                select(func.count(JobListing.id)).where(
                    JobListing.source == "linkedin"
                ),
            )
            count = result.scalar()
            logger.info(f"Total LinkedIn jobs in database: {count}")

            # Get some unscored jobs
            query = (
                select(
                    JobListing.id,
                    JobListing.external_id,
                    JobListing.role_title,
                    JobListing.company_title,
                    JobListing.unified_score,
                    JobListing.posting_date,
                )
                .where(
                    and_(
                        JobListing.source == "linkedin",
                        or_(
                            JobListing.unified_score.is_(None),
                            JobListing.unified_score < 0.3,
                        ),
                    ),
                )
                .limit(5)
            )

            result = await session.execute(query)
            jobs = result.fetchall()

            logger.info(f"Found {len(jobs)} unscored/low-scored jobs:")
            for job in jobs:
                logger.info(
                    f"  ID: {job.external_id}, Title: {job.role_title[:50]}..., "
                    f"Score: {job.unified_score}",
                )

            return True

    except Exception as e:
        logger.exception(f"Database query failed: {e}")
        return False


async def test_job_check() -> None:
    """Test checking a specific job."""
    settings = get_settings()

    # Get LinkedIn credentials
    credentials = {
        "username": settings.ingestion.linkedin_username
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_USERNAME", ""),
        "password": settings.ingestion.linkedin_password
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_PASSWORD", ""),
    }

    if not credentials["username"] or not credentials["password"]:
        logger.error("LinkedIn credentials not found")
        return

    # Get a job to test
    async with get_session() as session:
        result = await session.execute(
            select(
                JobListing.external_id,
                JobListing.role_title,
                JobListing.company_title,
            )
            .where(
                JobListing.source == "linkedin",
            )
            .limit(1),
        )
        job = result.first()

        if not job:
            logger.error("No jobs found in database")
            return

    logger.info(f"Testing job: {job.external_id} - {job.role_title}")

    # Initialize adapter and check job
    adapter = LinkedInAdapter(credentials)
    await adapter.initialize()

    try:
        job_details = await adapter.get_job_details(job.external_id)

        if job_details:
            job_state = job_details.get("jobState", "UNKNOWN")
            logger.info(f"Job state: {job_state}")

            if job_state in ["CLOSED", "DELETED", "EXPIRED"]:
                logger.warning("This job is unpublished!")
            else:
                logger.info("Job is still active")
        else:
            logger.warning("Empty response - job might be unpublished")

    except Exception as e:
        logger.exception(f"Error checking job: {e}")


async def find_and_check_old_jobs(limit: int = 10) -> None:
    """Find old jobs and check their status."""
    logger.info("\nFinding old jobs to check...")

    settings = get_settings()
    credentials = {
        "username": settings.ingestion.linkedin_username
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_USERNAME", ""),
        "password": settings.ingestion.linkedin_password
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_PASSWORD", ""),
    }

    # Get old jobs (>30 days)
    cutoff_date = datetime.now() - timedelta(days=30)

    async with get_session() as session:
        query = (
            select(
                JobListing.id,
                JobListing.external_id,
                JobListing.role_title,
                JobListing.company_title,
                JobListing.posting_date,
                JobListing.created_at,
            )
            .where(
                and_(
                    JobListing.source == "linkedin",
                    or_(
                        JobListing.posting_date < cutoff_date,
                        and_(
                            JobListing.posting_date.is_(None),
                            JobListing.created_at < cutoff_date,
                        ),
                    ),
                ),
            )
            .order_by(
                JobListing.posting_date.asc().nulls_first(),
            )
            .limit(limit)
        )

        result = await session.execute(query)
        old_jobs = result.fetchall()

    logger.info(f"Found {len(old_jobs)} jobs older than 30 days")

    if not old_jobs:
        return

    # Initialize adapter
    adapter = LinkedInAdapter(credentials)
    await adapter.initialize()

    unpublished_count = 0

    # Check each job
    for job in old_jobs[:5]:  # Check first 5
        logger.info(f"\nChecking job: {job.external_id} - {job.role_title[:50]}...")

        try:
            await asyncio.sleep(2)  # Rate limiting
            job_details = await adapter.get_job_details(job.external_id)

            if not job_details:
                logger.warning("  → Empty response (likely unpublished)")
                unpublished_count += 1
            else:
                job_state = job_details.get("jobState", "UNKNOWN")
                logger.info(f"  → Job state: {job_state}")

                if job_state in ["CLOSED", "DELETED", "EXPIRED"]:
                    logger.warning("  → UNPUBLISHED!")
                    unpublished_count += 1

        except Exception as e:
            logger.exception(f"  → Error: {e}")

    logger.info(
        f"\nSummary: {unpublished_count}/{len(old_jobs[:5])} jobs are unpublished"
    )


async def main() -> None:
    """Run tests."""
    logger.info("Starting update functionality tests...")

    # Test 1: Database connection
    if await test_database_query():
        logger.info("✓ Database connection successful")
    else:
        logger.error("✗ Database connection failed")
        return

    # Test 2: Check a single job
    logger.info("\n--- Testing single job check ---")
    await test_job_check()

    # Test 3: Find and check old jobs
    logger.info("\n--- Finding and checking old jobs ---")
    await find_and_check_old_jobs(limit=10)


if __name__ == "__main__":
    asyncio.run(main())
