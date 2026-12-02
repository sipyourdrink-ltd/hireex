#!/usr/bin/env python
"""
Test script to check LinkedIn job status and API responses.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

from core.config import get_settings
from core.sources.linkedin import LinkedInAdapter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


async def test_job_status(job_id: str, adapter: LinkedInAdapter) -> dict:
    """Test fetching a specific job to check its status."""
    logger.info(f"\nTesting job ID: {job_id}")
    logger.info(f"URL: https://www.linkedin.com/jobs/view/{job_id}")

    try:
        job_details = await adapter.get_job_details(job_id)

        # Save raw response for analysis
        output_dir = Path("logs/linkedin_test")
        output_dir.mkdir(parents=True, exist_ok=True)

        filename = output_dir / f"job_{job_id}.json"
        with open(filename, "w") as f:
            json.dump(job_details, f, indent=2, default=str)

        logger.info(f"Raw response saved to: {filename}")

        # Analyze key fields that might indicate unpublished status
        if not job_details:
            logger.warning("Empty response - job might be unpublished")
            return {"status": "empty_response", "job_id": job_id}

        # Check various fields
        status_indicators = {
            "title": job_details.get("title"),
            "companyName": job_details.get("companyName"),
            "description": bool(job_details.get("description")),
            "jobState": job_details.get("jobState"),
            "listedAt": job_details.get("listedAt"),
            "expireAt": job_details.get("expireAt"),
            "closedAt": job_details.get("closedAt"),
            "deletedAt": job_details.get("deletedAt"),
            "isDeleted": job_details.get("isDeleted"),
            "isClosed": job_details.get("isClosed"),
            "applies": job_details.get("applies"),
            "views": job_details.get("views"),
            "applyMethod": job_details.get("applyMethod"),
            "workplaceTypesResolutionResults": bool(
                job_details.get("workplaceTypesResolutionResults")
            ),
        }

        logger.info("Status indicators:")
        for key, value in status_indicators.items():
            logger.info(f"  {key}: {value}")

        # Detect if job is likely unpublished
        is_unpublished = False
        unpublished_reasons = []

        if job_details.get("isDeleted"):
            is_unpublished = True
            unpublished_reasons.append("isDeleted=True")

        if job_details.get("isClosed"):
            is_unpublished = True
            unpublished_reasons.append("isClosed=True")

        if job_details.get("jobState") in ["CLOSED", "DELETED", "EXPIRED"]:
            is_unpublished = True
            unpublished_reasons.append(f"jobState={job_details.get('jobState')}")

        if job_details.get("closedAt") or job_details.get("deletedAt"):
            is_unpublished = True
            unpublished_reasons.append("has closedAt/deletedAt timestamp")

        # Sometimes unpublished jobs have minimal data
        if not job_details.get("title") and not job_details.get("companyName"):
            is_unpublished = True
            unpublished_reasons.append("missing title and company")

        result = {
            "job_id": job_id,
            "status": "unpublished" if is_unpublished else "active",
            "reasons": unpublished_reasons,
            "indicators": status_indicators,
        }

        if is_unpublished:
            logger.warning(
                f"Job appears to be UNPUBLISHED: {', '.join(unpublished_reasons)}"
            )
        else:
            logger.info("Job appears to be ACTIVE")

        return result

    except Exception as e:
        logger.exception(f"Error fetching job {job_id}: {e}")
        return {"status": "error", "job_id": job_id, "error": str(e)}


async def main() -> None:
    """Test LinkedIn job status checking."""

    # Test job IDs provided by user
    unpublished_jobs = [
        "3407748853",
        "4258846317",
        "3351443758",
    ]

    published_jobs = [
        "4266720073",
        "4272890999",
    ]

    settings = get_settings()

    # Get LinkedIn credentials
    credentials = {
        "username": settings.ingestion.linkedin_username
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_USERNAME", ""),
        "password": settings.ingestion.linkedin_password
        or os.environ.get("HIREEX_INGESTION__LINKEDIN_PASSWORD", ""),
    }

    if not credentials["username"] or not credentials["password"]:
        logger.error("LinkedIn credentials not found in settings or environment")
        return

    # Initialize adapter
    adapter = LinkedInAdapter(credentials)
    await adapter.initialize()

    results = {
        "unpublished": [],
        "published": [],
    }

    # Test unpublished jobs
    logger.info("\n=== Testing reportedly UNPUBLISHED jobs ===")
    for job_id in unpublished_jobs:
        result = await test_job_status(job_id, adapter)
        results["unpublished"].append(result)
        await asyncio.sleep(2)  # Rate limiting

    # Test published jobs
    logger.info("\n=== Testing reportedly PUBLISHED jobs ===")
    for job_id in published_jobs:
        result = await test_job_status(job_id, adapter)
        results["published"].append(result)
        await asyncio.sleep(2)  # Rate limiting

    # Summary
    logger.info("\n=== SUMMARY ===")
    logger.info("Unpublished jobs analysis:")
    for result in results["unpublished"]:
        logger.info(
            f"  {result['job_id']}: {result.get('status')} - {result.get('reasons', [])}"
        )

    logger.info("\nPublished jobs analysis:")
    for result in results["published"]:
        logger.info(
            f"  {result['job_id']}: {result.get('status')} - {result.get('reasons', [])}"
        )

    # Save results
    output_file = Path("logs/linkedin_test/analysis_results.json")
    with open(output_file, "w") as f:
        json.dump(results, f, indent=2)
    logger.info(f"\nAnalysis results saved to: {output_file}")


if __name__ == "__main__":
    asyncio.run(main())
