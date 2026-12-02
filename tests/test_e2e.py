#!/usr/bin/env python
"""
End-to-end test for the HireEx Rebirth pipeline.
"""

import asyncio
import logging
from pathlib import Path
import sys

from rich.console import Console
from rich.panel import Panel

# Add the project root to Python path
project_root = Path(__file__).parent.absolute()
sys.path.insert(0, str(project_root))

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)
console = Console()


async def test_ingest():
    """Test the ingestion flow."""
    console.print(
        Panel.fit(
            "Testing job ingestion",
            title="HireEx E2E Test",
            border_style="blue",
        ),
    )

    from flows.ingest import ingest_jobs

    try:
        # Test with a small limit to avoid rate limiting
        result = await ingest_jobs(
            query="Python Developer",
            location="Remote",
            source="linkedin",
            limit=5,
            fetch_details=True,
        )

        console.print(
            f"✅ Ingestion test successful: {len(result)} jobs saved", style="green"
        )
        return len(result) > 0
    except Exception as e:
        console.print(f"❌ Ingestion test failed: {e}", style="red")
        return False


async def test_scoring():
    """Test the scoring flow."""
    console.print(
        Panel.fit(
            "Testing job scoring",
            title="HireEx E2E Test",
            border_style="blue",
        ),
    )

    from flows.score import score_jobs

    try:
        # Test with a small batch size
        result = await score_jobs(batch_size=2, max_concurrent=1)

        console.print(
            f"✅ Scoring test successful: {result['processed']} jobs processed, "
            f"{result['successful']} successful, {result['failed']} failed",
            style="green",
        )
        return result["successful"] > 0
    except Exception as e:
        console.print(f"❌ Scoring test failed: {e}", style="red")
        return False


async def test_list_jobs():
    """Test listing jobs from the database."""
    console.print(
        Panel.fit(
            "Testing job listing",
            title="HireEx E2E Test",
            border_style="blue",
        ),
    )

    from sqlalchemy import select

    from core.db.engine import get_session
    from core.db.models import JobListing

    try:
        async with get_session() as session:
            query = select(JobListing).order_by(JobListing.id.desc()).limit(5)
            result = await session.execute(query)
            jobs = result.scalars().all()

            console.print(f"✅ Found {len(jobs)} jobs in the database", style="green")

            # Display job details
            for job in jobs:
                console.print(
                    f"Job ID: {job.id}, Title: {job.role_title}, "
                    f"Company: {job.company_title}, Score: {job.unified_score}",
                )

            return len(jobs) > 0
    except Exception as e:
        console.print(f"❌ Job listing test failed: {e}", style="red")
        return False


async def main() -> None:
    """Run all tests."""
    console.print(
        Panel.fit(
            "Running end-to-end tests for HireEx Rebirth",
            title="HireEx E2E Test",
            border_style="blue",
        ),
    )

    # Test ingestion
    ingest_success = await test_ingest()

    # Test scoring if ingestion was successful
    scoring_success = False
    if ingest_success:
        scoring_success = await test_scoring()

    # Test listing jobs
    listing_success = await test_list_jobs()

    # Summary
    console.print(
        Panel.fit(
            f"Ingestion: {'✅' if ingest_success else '❌'}\n"
            f"Scoring: {'✅' if scoring_success else '❌'}\n"
            f"Listing: {'✅' if listing_success else '❌'}",
            title="Test Results",
            border_style="green" if all([ingest_success, listing_success]) else "red",
        ),
    )


if __name__ == "__main__":
    asyncio.run(main())
