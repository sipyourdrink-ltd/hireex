#!/usr/bin/env python3
"""
Script to restore jobs that were incorrectly filtered due to LLM errors.

This script finds jobs in filtered_jobs table that have error messages
in their ai_model_reasoning field and moves them back to job_listings
for re-processing.
"""

import asyncio
from datetime import UTC, datetime
import logging

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from core.db.engine import get_session
from core.db.models import FilteredJobListing, JobListing

logger = logging.getLogger(__name__)


async def find_error_jobs() -> list[FilteredJobListing]:
    """Find jobs in filtered_jobs that have error messages."""
    logger.info("Starting to find error jobs in filtered_jobs table...")

    try:
        async with get_session() as session:
            logger.info("Database session established, executing query...")

            # Find jobs with error messages in reasoning
            stmt = select(FilteredJobListing).where(
                text("lower(ai_model_reasoning) LIKE '%error%'"),
            )

            logger.info("Executing SQL query to find error jobs...")
            result = await session.execute(stmt)

            logger.info("Query executed, fetching results...")
            error_jobs = result.scalars().all()

            logger.info(f"Found {len(error_jobs)} jobs with errors in filtered_jobs")
            return error_jobs

    except Exception as e:
        logger.exception(f"Error finding error jobs: {e}")
        raise


async def restore_job_to_listings(
    filtered_job: FilteredJobListing, dry_run: bool = True
) -> bool:
    """
    Restore a job from filtered_jobs back to job_listings.

    Args:
        filtered_job: The FilteredJobListing to restore
        dry_run: If True, only log what would be done

    Returns:
        True if successful, False otherwise
    """
    try:
        if dry_run:
            logger.info(
                f"DRY RUN: Would restore '{filtered_job.role_title}' at {filtered_job.company_title}"
            )
            return True

        async with get_session() as session:
            # Create new JobListing from FilteredJobListing
            job_data = {
                k: v
                for k, v in filtered_job.__dict__.items()
                if k != "id" and not k.startswith("_")
            }

            # Clean up the ai_model_reasoning to remove error messages
            if job_data.get("ai_model_reasoning"):
                reasoning = job_data["ai_model_reasoning"]
                # Remove prefilter error messages
                if "[prefilter]" in reasoning:
                    parts = reasoning.split(";")
                    cleaned_parts = []
                    for part in parts:
                        part = part.strip()
                        if not (part.startswith("[prefilter]") and "Error:" in part):
                            cleaned_parts.append(part)
                    job_data["ai_model_reasoning"] = (
                        "; ".join(cleaned_parts) if cleaned_parts else None
                    )

            # Handle raw_payload - ensure it's always a dict (never None)
            if job_data.get("raw_payload") is None:
                job_data["raw_payload"] = {}
            elif isinstance(job_data["raw_payload"], dict):
                # Remove prefilter data from raw_payload if it contains errors
                prefilter_data = job_data["raw_payload"].get("prefilter")
                if prefilter_data and "Error:" in str(
                    prefilter_data.get("reasoning", "")
                ):
                    # Remove the prefilter data so job can be re-processed
                    del job_data["raw_payload"]["prefilter"]
                    # If raw_payload becomes empty, keep it as empty dict (not None)
                    if not job_data["raw_payload"]:
                        job_data["raw_payload"] = {}
            else:
                # If raw_payload is not a dict, reset it to empty dict
                job_data["raw_payload"] = {}

            # Update timestamp
            job_data["updated_at"] = datetime.now(UTC)

            # Create new JobListing
            restored_job = JobListing(**job_data)

            # Add to job_listings
            session.add(restored_job)
            await session.flush()  # Get ID

            # Remove from filtered_jobs
            await session.delete(filtered_job)
            await session.commit()

            logger.info(
                f"✅ RESTORED: '{restored_job.role_title}' at {restored_job.company_title} → job_listings"
            )
            return True

    except IntegrityError:
        logger.warning(
            f"⚠️  DUPLICATE: '{filtered_job.role_title}' at {filtered_job.company_title} already exists in job_listings"
        )
        # Job already exists in job_listings, just remove from filtered_jobs
        if not dry_run:
            async with get_session() as session:
                await session.delete(filtered_job)
                await session.commit()
                logger.info("🗑️  REMOVED: Duplicate from filtered_jobs")
        return True

    except Exception as e:
        logger.exception(
            f"❌ FAILED to restore '{filtered_job.role_title}' at {filtered_job.company_title}: {e}"
        )
        return False


async def restore_error_jobs(dry_run: bool = True) -> dict:
    """
    Main function to restore all error jobs.

    Args:
        dry_run: If True, only log what would be done

    Returns:
        Dictionary with restoration statistics
    """
    logger.info(f"Starting error job restoration (dry_run={dry_run})")

    try:
        # Find error jobs with timeout
        logger.info("Step 1: Finding error jobs...")
        error_jobs = await asyncio.wait_for(find_error_jobs(), timeout=30.0)
        logger.info(f"Step 1 completed: Found {len(error_jobs)} error jobs")

        if not error_jobs:
            logger.info("No error jobs found to restore")
            return {"total_found": 0, "restored": 0, "failed": 0}

        # Restore jobs
        logger.info("Step 2: Starting restoration process...")
        restored_count = 0
        failed_count = 0

        for i, job in enumerate(error_jobs):
            logger.info(
                f"Processing job {i + 1}/{len(error_jobs)}: '{job.role_title}' at {job.company_title}"
            )
            logger.debug(f"Error reasoning: {job.ai_model_reasoning[:200]}...")

            try:
                success = await asyncio.wait_for(
                    restore_job_to_listings(job, dry_run=dry_run),
                    timeout=10.0,
                )
                if success:
                    restored_count += 1
                else:
                    failed_count += 1
            except TimeoutError:
                logger.exception(
                    f"Timeout restoring job: '{job.role_title}' at {job.company_title}"
                )
                failed_count += 1
            except Exception as e:
                logger.exception(
                    f"Error restoring job: '{job.role_title}' at {job.company_title}: {e}"
                )
                failed_count += 1

            # Small delay to avoid overwhelming the database
            if i < len(error_jobs) - 1:  # Don't sleep after the last job
                await asyncio.sleep(0.1)

        logger.info(
            f"Restoration completed: {restored_count} restored, {failed_count} failed"
        )

        if dry_run:
            logger.info("This was a dry run. No actual changes were made.")

        return {
            "total_found": len(error_jobs),
            "restored": restored_count,
            "failed": failed_count,
        }

    except TimeoutError:
        logger.exception("Restoration process timed out")
        raise
    except Exception as e:
        logger.exception(f"Error in restoration process: {e}")
        raise


async def main() -> None:
    """Main entry point."""
    import argparse

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Parse arguments
    parser = argparse.ArgumentParser(
        description="Restore error jobs from filtered_jobs to job_listings"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Only show what would be done (default: True)",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Actually perform the restoration"
    )

    args = parser.parse_args()

    # Determine if this is a dry run
    dry_run = not args.execute

    if dry_run:
        pass
    else:
        response = input("Are you sure you want to proceed? (yes/no): ")
        if response.lower() != "yes":
            return

    # Run restoration
    results = await restore_error_jobs(dry_run=dry_run)

    if dry_run and results["total_found"] > 0:
        pass


if __name__ == "__main__":
    asyncio.run(main())
