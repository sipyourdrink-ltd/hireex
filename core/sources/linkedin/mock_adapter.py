"""
Mock LinkedIn adapter for testing purposes.
"""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta
import logging
import random
import uuid

from core.db.models import JobListing, WorkType
from core.sources.base import SourceAdapter

logger = logging.getLogger(__name__)

# Sample job titles and companies for mock data
JOB_TITLES = [
    "Senior Python Developer",
    "Machine Learning Engineer",
    "Full Stack Developer",
    "Data Scientist",
    "DevOps Engineer",
    "Software Engineer",
    "Backend Developer",
    "Frontend Developer",
    "AI Researcher",
    "Cloud Engineer",
]

COMPANIES = [
    "TechCorp",
    "DataSystems",
    "CloudWave",
    "InnoTech",
    "DevSolutions",
    "AILabs",
    "CodeMasters",
    "ByteWorks",
    "QuantumSoft",
    "NexGen",
]

LOCATIONS = [
    "Remote",
    "New York, NY",
    "San Francisco, CA",
    "Austin, TX",
    "Seattle, WA",
    "Boston, MA",
    "Chicago, IL",
    "Los Angeles, CA",
    "Denver, CO",
    "Atlanta, GA",
]

WORK_TYPES = [
    WorkType.REMOTE,
    WorkType.HYBRID,
    WorkType.ONSITE,
]

DESCRIPTION_TEMPLATE = """
# {title} at {company}

## About the Role
We are looking for a skilled {title} to join our team at {company}. This is a {work_type} position based in {location}.

## Responsibilities
- Design, develop, and maintain {tech_stack} applications
- Collaborate with cross-functional teams to define, design, and ship new features
- Ensure the performance, quality, and responsiveness of applications
- Identify and correct bottlenecks and fix bugs

## Requirements
- {min_experience}+ years of experience with {tech_stack}
- Strong understanding of {tech_stack} and related frameworks
- Experience with {database} databases
- Knowledge of {additional_tech}
- Excellent problem-solving skills

## Benefits
- Competitive salary
- Health insurance
- 401(k) matching
- Flexible work hours
- Professional development opportunities
- {additional_benefit}

Apply now to join our team!
"""

TECH_STACKS = {
    "Python": [
        "Django",
        "Flask",
        "FastAPI",
        "SQLAlchemy",
        "Pandas",
        "NumPy",
        "PyTorch",
        "TensorFlow",
    ],
    "JavaScript": [
        "React",
        "Angular",
        "Vue",
        "Node.js",
        "Express",
        "Next.js",
        "TypeScript",
    ],
    "Java": ["Spring Boot", "Hibernate", "Maven", "Gradle", "JUnit"],
    "Go": ["Gin", "Echo", "gRPC", "Gorilla"],
    "Ruby": ["Rails", "Sinatra", "RSpec"],
}

DATABASES = [
    "PostgreSQL",
    "MySQL",
    "MongoDB",
    "Redis",
    "Elasticsearch",
    "DynamoDB",
    "Cassandra",
]

ADDITIONAL_TECHS = [
    "Docker",
    "Kubernetes",
    "AWS",
    "GCP",
    "Azure",
    "CI/CD",
    "Git",
    "Microservices",
    "REST APIs",
    "GraphQL",
]

BENEFITS = [
    "Unlimited PTO",
    "Remote work options",
    "Home office stipend",
    "Gym membership",
    "Free lunches",
    "Mental health days",
    "Stock options",
    "Paid parental leave",
    "Learning budget",
    "Team retreats",
]


class MockLinkedInAdapter(SourceAdapter):
    """Mock LinkedIn adapter for testing."""

    def __init__(self, credentials: dict[str, str]) -> None:
        """
        Initialize mock LinkedIn adapter.

        Args:
            credentials: Dictionary with 'username' and 'password' keys (not used)
        """
        self._initialized = True
        logger.info("Mock LinkedIn adapter initialized")

    @property
    def source_name(self) -> str:
        """Return the name of the source."""
        return "linkedin"

    async def initialize(self) -> None:
        """Initialize the mock adapter (no-op)."""
        logger.info("Mock LinkedIn adapter initialization (no-op)")
        await asyncio.sleep(0.5)  # Simulate initialization time
        self._initialized = True

    def _generate_mock_job(self, query: str) -> dict:
        """Generate a mock job listing."""
        job_id = str(uuid.uuid4())[:8]

        # Select random values for the job
        title = random.choice(JOB_TITLES)
        if (
            query and random.random() > 0.3
        ):  # 70% chance to include the query in the title
            title = title.replace("Developer", query.replace("Developer", "").strip())

        company = random.choice(COMPANIES)
        location = random.choice(LOCATIONS)
        work_type = random.choice(WORK_TYPES)

        # Generate a posting date within the last 30 days (timezone-aware)
        days_ago = random.randint(0, 30)
        posting_date = datetime.now(UTC) - timedelta(days=days_ago)

        # Generate applicant count
        applicants = random.randint(0, 200)

        # Generate tech stack
        main_tech = random.choice(list(TECH_STACKS.keys()))
        frameworks = random.sample(
            TECH_STACKS[main_tech], min(3, len(TECH_STACKS[main_tech]))
        )

        # Generate description
        description = DESCRIPTION_TEMPLATE.format(
            title=title,
            company=company,
            work_type=work_type.value.lower(),
            location=location,
            tech_stack=f"{main_tech} and {', '.join(frameworks)}",
            min_experience=random.randint(1, 7),
            database=random.choice(DATABASES),
            additional_tech=random.choice(ADDITIONAL_TECHS),
            additional_benefit=random.choice(BENEFITS),
        )

        # Create the mock job data
        return {
            "entityUrn": f"urn:li:fs_normalized_jobPosting:{job_id}",
            "title": title,
            "companyName": company,
            "location": location,
            "description": description,
            "listedAt": int(posting_date.timestamp() * 1000),
            "applies": applicants,
            "applyMethod": "SIMPLE_APPLY"
            if random.random() > 0.5
            else "COMPANY_WEBSITE",
            "workRemoteAllowed": work_type == WorkType.REMOTE,
        }

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> list[dict]:
        """
        Generate mock job listings.

        Args:
            query: Job title or keywords
            location: Location for job search
            limit: Maximum number of results
            offset: Pagination offset

        Returns:
            List of mock job data dictionaries
        """
        logger.info(
            f"Mock LinkedIn adapter searching for '{query}' in '{location}', limit={limit}, offset={offset}"
        )

        # Add a small delay to simulate API call
        await asyncio.sleep(random.uniform(0.5, 1.5))

        # Generate mock jobs
        jobs = []
        for _ in range(limit):
            job = self._generate_mock_job(query)
            jobs.append(job)
            logger.debug(f"Generated mock job: {job['title']} at {job['companyName']}")

        logger.info(f"Generated {len(jobs)} mock job listings")
        return jobs

    async def get_job_details(self, job_id: str) -> dict:
        """
        Get detailed information about a specific job.

        Args:
            job_id: Job identifier

        Returns:
            Detailed mock job data dictionary
        """
        logger.info(f"Mock LinkedIn adapter fetching details for job ID: {job_id}")

        # Add a small delay to simulate API call
        await asyncio.sleep(random.uniform(0.3, 1.0))

        # Generate a mock job with the specified ID
        job_data = self._generate_mock_job("")
        job_data["entityUrn"] = f"urn:li:fs_normalized_jobPosting:{job_id}"

        # Add some additional fields that would be in the detailed view
        job_data["employmentStatus"] = random.choice(
            ["FULL_TIME", "PART_TIME", "CONTRACT"]
        )
        job_data["experienceLevel"] = random.choice(
            ["ENTRY_LEVEL", "MID_SENIOR", "DIRECTOR", "EXECUTIVE"]
        )
        job_data["industries"] = [
            random.choice(
                ["Technology", "Finance", "Healthcare", "Education", "Retail"]
            )
        ]

        logger.debug(
            f"Generated mock job details for ID {job_id}: {job_data['title']} at {job_data['companyName']}"
        )
        return job_data

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """
        Convert mock job data to a JobListing model.

        Args:
            raw_data: Raw job data

        Returns:
            JobListing model instance
        """
        # Extract job ID
        job_id = raw_data.get("entityUrn", "").split(":")[-1]
        logger.debug(f"Parsing mock job listing for {job_id}")

        # Extract work type
        work_type = WorkType.UNKNOWN
        if raw_data.get("workRemoteAllowed") or (
            "location" in raw_data and "remote" in raw_data["location"].lower()
        ):
            work_type = WorkType.REMOTE
        elif "location" in raw_data and "hybrid" in raw_data["location"].lower():
            work_type = WorkType.HYBRID
        else:
            work_type = WorkType.ONSITE

        # Extract posting date
        posting_date = None
        if "listedAt" in raw_data:
            with contextlib.suppress(TypeError, ValueError):
                posting_date = datetime.fromtimestamp(
                    raw_data["listedAt"] / 1000, tz=UTC
                )

        # Extract applicant count
        applicants_count = None
        if "applies" in raw_data:
            with contextlib.suppress(TypeError, ValueError):
                applicants_count = int(raw_data["applies"])

        # Extract easy apply flag
        easy_apply = False
        if "applyMethod" in raw_data:
            easy_apply = raw_data.get("applyMethod") == "SIMPLE_APPLY"

        # Create job listing
        job = JobListing(
            source="linkedin",
            external_id=job_id,
            role_title=raw_data.get("title", ""),
            company_title=raw_data.get("companyName", ""),
            role_location=raw_data.get("location", ""),
            role_description=raw_data.get("description", ""),
            work_type=work_type,
            job_posting_url=f"https://www.linkedin.com/jobs/view/{job_id}/",
            posting_date=posting_date,
            applicants_count=applicants_count,
            easyapply=easy_apply,
            raw_payload=raw_data,
        )

        logger.info(f"Parsed mock job listing: {job.role_title} at {job.company_title}")
        return job
