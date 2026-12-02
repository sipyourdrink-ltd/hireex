"""
LinkedIn data parser utilities.
"""

import re

from core.db.models import WorkType


def extract_skills_from_description(description: str) -> list[str]:
    """
    Extract potential skills from job description.

    Args:
        description: Job description text

    Returns:
        List of extracted skills
    """
    # Common tech skills regex patterns
    patterns = [
        r"\b(Python|JavaScript|TypeScript|Java|C\+\+|C#|Go|Rust|PHP|Ruby|Swift)\b",
        r"\b(React|Angular|Vue|Django|Flask|Spring|Express|Laravel|Rails)\b",
        r"\b(SQL|MySQL|PostgreSQL|MongoDB|Redis|Elasticsearch|Cassandra|DynamoDB)\b",
        r"\b(AWS|GCP|Azure|Docker|Kubernetes|Terraform|Jenkins|Git)\b",
        r"\b(REST|GraphQL|gRPC|WebSockets|OAuth|JWT|SAML)\b",
    ]

    skills: set[str] = set()
    for pattern in patterns:
        matches = re.findall(pattern, description, re.IGNORECASE)
        for match in matches:
            skills.add(match)

    return sorted(skills)


def extract_work_type(data: dict) -> WorkType:
    """
    Extract work type from LinkedIn job data.

    Args:
        data: LinkedIn job data

    Returns:
        WorkType enum value
    """
    # Check explicit remote flag
    if data.get("workRemoteAllowed", False):
        return WorkType.REMOTE

    # Check location and description text
    location = data.get("location", "").lower()
    description = data.get("description", "").lower()

    # Check for remote keywords
    remote_keywords = ["remote", "удаленно", "удаленная работа", "дистанционно"]
    for keyword in remote_keywords:
        if keyword in location or keyword in description:
            return WorkType.REMOTE

    # Check for hybrid keywords
    hybrid_keywords = ["hybrid", "гибрид", "гибридный"]
    for keyword in hybrid_keywords:
        if keyword in location or keyword in description:
            return WorkType.HYBRID

    # Check for onsite keywords
    onsite_keywords = ["onsite", "in office", "в офисе"]
    for keyword in onsite_keywords:
        if keyword in location or keyword in description:
            return WorkType.ONSITE

    # Default to unknown if no clear indicators
    return WorkType.UNKNOWN


def extract_tags(job_data: dict) -> list[str]:
    """
    Extract tags from job data for filtering.

    Args:
        job_data: LinkedIn job data

    Returns:
        List of tags
    """
    tags = []

    # Add work type tag
    work_type = extract_work_type(job_data)
    tags.append(work_type.value)

    # Add easy apply tag if applicable
    if job_data.get("applyMethod") == "SIMPLE_APPLY":
        tags.append("easy-apply")

    # Add company size tag if available
    if "companyDetails" in job_data and "size" in job_data["companyDetails"]:
        size = job_data["companyDetails"]["size"].lower()
        if "small" in size:
            tags.append("small-company")
        elif "medium" in size:
            tags.append("medium-company")
        elif "large" in size:
            tags.append("large-company")

    # Add industry tag if available
    if "industries" in job_data:
        for industry in job_data["industries"]:
            tags.append(f"industry:{industry.lower().replace(' ', '-')}")

    return tags


def compress_description(description: str, max_length: int = 1000) -> str:
    """
    Compress job description to a shorter summary.

    Args:
        description: Full job description
        max_length: Maximum length of compressed description

    Returns:
        Compressed description
    """
    if not description or len(description) <= max_length:
        return description

    # Extract first paragraph (often contains summary)
    paragraphs = re.split(r"\n\s*\n", description)
    first_paragraph = paragraphs[0] if paragraphs else ""

    # If first paragraph is too short, combine first few paragraphs
    if len(first_paragraph) < 100 and len(paragraphs) > 1:
        first_paragraph = " ".join(paragraphs[:2])

    # Extract requirements section if present
    requirements = ""
    req_patterns = [
        r"(?:requirements|qualifications|what you need|what we\'re looking for):(.*?)(?:\n\n|\Z)",
        r"(?:требования|квалификация|что вам нужно|кого мы ищем):(.*?)(?:\n\n|\Z)",
    ]

    for pattern in req_patterns:
        req_match = re.search(pattern, description, re.IGNORECASE | re.DOTALL)
        if req_match:
            requirements = req_match.group(1).strip()
            break

    # Combine first paragraph and requirements
    result = first_paragraph
    if requirements and (len(result) + len(requirements) + 20) <= max_length:
        result += "\n\nRequirements: " + requirements

    # Truncate if still too long
    if len(result) > max_length:
        result = result[: max_length - 3] + "..."

    return result
