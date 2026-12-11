"""Build a bounded, local job card. Never dereference a link or read a personal profile."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any, Literal, Self
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from domain.claim_identity import CLAIM_PATTERN, claim_fingerprint

FieldName = Literal["hiring_region", "work_mode", "salary", "work_authorization", "status"]
QUESTIONS: dict[str, str] = {
    "hiring_region": "Which countries can you hire from for this role?",
    "work_mode": "How many days on site does this role require?",
    "salary": "What is the budgeted range, currency and pay period?",
    "work_authorization": "What work authorization does this role require?",
    "status": "Is the team still interviewing for this role?",
}


def public_link(value: str) -> str:
    # An inert reference, never a fetch target. Drop attribution and tracking.
    raw = urlsplit(value)
    host = raw.hostname
    if (
        raw.scheme != "https"
        or not host
        or "." not in host
        or raw.username is not None
        or raw.port is not None
        or raw.netloc.lower() != host
        or "\\" in value
        or any(char.isspace() or not char.isprintable() for char in value)
        or "@" in raw.path
        or "%40" in raw.path.lower()
    ):
        raise ValueError("expected a public HTTPS reference")
    # Keep job identity, e.g. multiple requisitions on /careers?jobId=42.
    if not re.fullmatch(r"(?:[a-z0-9-]+[.])+[a-z]{2,63}", host) or not raw.path.strip("/"):
        raise ValueError("expected a public posting")
    params: dict[str, str] = {}
    for key, val in parse_qsl(raw.query, keep_blank_values=True, max_num_fields=32):
        if key in {"jobId", "jobid", "job_id", "requisitionId", "gh_jid"}:
            if key in params or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", val):
                raise ValueError("ambiguous posting identity")
            params[key] = val
        elif key.casefold().startswith("utm_") or key.casefold() in {"gh_src", "tracking"}:
            continue
        else:
            raise ValueError("ambiguous posting identity")
    suffix = "?" + urlencode(sorted(params.items())) if params else ""
    return f"https://{host}{raw.path}{suffix}"


class Observation(BaseModel):
    """One attributed field. Authority is supplied, never inferred from repetition."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    field: FieldName
    value: str = Field(min_length=1, max_length=120)
    quote: str = Field(min_length=1, max_length=320)
    source: str = Field(max_length=1024)
    lineage: str | None = Field(default=None, max_length=1024)
    kind: Literal["employer", "syndicated", "listing"]
    observed_at: AwareDatetime
    ttl_seconds: int = Field(default=86400, ge=1, le=2592000, strict=True)

    @field_validator("source", "lineage")
    @classmethod
    def reference(cls, value: str | None) -> str | None:
        return public_link(value) if value is not None else None

    @model_validator(mode="after")
    def literal(self) -> Self:
        if any(not ch.isprintable() for ch in self.quote) or "@" in self.quote:
            raise ValueError("public single-line excerpts only")
        if self.value.casefold() not in self.quote.casefold():
            raise ValueError("claim must appear in the supplied excerpt")
        if (self.field in {"hiring_region", "work_authorization", "work_mode"}
                and self.quote.casefold() != self.value.casefold()
                and (not re.search(rf"(?<!\w){re.escape(self.value)}(?!\w)", self.quote, re.I)
                     or re.search(r"\b(?:not|no|except|excluding|outside|cannot)\b",
                                  self.quote, re.I))):
            raise ValueError("retain the complete qualified public statement")
        if self.field == "status" and self.quote.strip().casefold() != self.value.casefold():
            raise ValueError("use the explicit status label")
        if self.field == "status" and self.value.lower() not in {"open", "closed"}:
            raise ValueError("unrecognized status")
        if self.kind == "syndicated" and self.lineage is None:
            raise ValueError("supply the originating feed")
        if self.field == "status":
            self.value = self.value.lower()
        return self


class JobCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    canonical_url: str | None = Field(default=None, max_length=1024)
    posting_id: UUID | None = None
    observations: list[Observation] = Field(default_factory=list, max_length=32)
    claim_fingerprint: str | None = Field(default=None, pattern=CLAIM_PATTERN)

    @model_validator(mode="after")
    def one_role(self) -> Self:
        if (self.canonical_url is None) == (self.posting_id is None):
            raise ValueError("choose one role")
        if self.canonical_url is not None:
            self.canonical_url = public_link(self.canonical_url)
        return self


def job_fingerprint(canonical_url: str) -> str:
    """Identify an already normalized public vacancy URL."""
    return "job_" + sha256(canonical_url.encode()).hexdigest()


def observation_fingerprint(job_id: str, row: Observation) -> str:
    """Reobserving the same statement updates its dates without changing its identity."""
    return claim_fingerprint(
        job_id, row.field, row.source, row.kind, row.lineage, row.value, row.quote,
    )


def _claim_values(field: str, rows: list[Observation]) -> set[str]:
    values = {row.value for row in rows}
    if field != "salary" or len(values) < 2:
        return values
    groups: dict[_SalaryBounds, dict[str | None, str]] = {}
    other = set()
    for row in sorted(rows, key=lambda r: (r.kind != "employer",
                      not r.quote.startswith("Structured posting fields:"), r.value)):
        terms = _salary_terms(row.value)
        if terms is None or row.value[terms[0]:terms[1]] != row.value:
            other.add(row.value)
            continue
        _, _, bounds, period = terms
        groups.setdefault(bounds, {}).setdefault(period, row.value)
    for periods in groups.values():
        if len(periods) > 1:
            periods.pop(None, None)
        other.update(periods.values())
    return other


def resolve(
    canonical: str,
    observations: list[Observation],
    *,
    at: datetime,
    claim_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Evaluate at a fixed time. A copied statement is not a second primary."""
    url = public_link(canonical)
    job_id = job_fingerprint(url)
    if claim_fingerprint is not None and not re.fullmatch(CLAIM_PATTERN, claim_fingerprint):
        raise ValueError("expected a public claim fingerprint")
    if at.tzinfo is None:
        raise ValueError("supply a timezone")
    now = at.astimezone(UTC)
    fields: dict[str, str] = {}
    provenance: dict[str, list[str]] = {}
    conflicts: dict[str, list[str]] = {}
    seen: dict[str, list[Observation]] = defaultdict(list)
    audit: list[dict[str, Any]] = []
    distinct: dict[tuple[str, str, str, str, datetime, str], Observation] = {}
    for row in observations:
        key = (row.field, row.source, row.kind, row.lineage or row.source,
               row.observed_at, row.value)
        if key in distinct and distinct[key] != row:
            raise ValueError("ambiguous duplicate")
        distinct[key] = row
    latest: dict[tuple[str, str], datetime] = {}
    for row in distinct.values():
        key2 = row.field, row.source
        if row.observed_at <= now:
            latest[key2] = max(latest.get(key2, row.observed_at), row.observed_at)
    for entry in sorted(distinct):
        row = distinct[entry]
        until = row.observed_at + timedelta(seconds=row.ttl_seconds)
        if row.observed_at > now:
            freshness = "future"
        elif now >= until:
            freshness = "expired"
        elif latest[(row.field, row.source)] != row.observed_at:
            freshness = "superseded"
        else:
            freshness = "current"
            seen[row.field].append(row)
        audit.append({
            **row.model_dump(mode="json"),
            "claim_fingerprint": observation_fingerprint(job_id, row),
            "fresh": freshness == "current",
            "freshness": freshness,
            "expires_at": until.isoformat(),
        })
    for field in QUESTIONS:
        rows = seen[field]
        primary = _claim_values(
            field, [r for r in rows if r.kind == "employer" and r.source == url],
        )
        values = _claim_values(field, rows)
        if len(values) > 1:
            conflicts[field] = sorted(values)
        if len(primary) == 1:
            fields[field] = next(iter(primary))
            provenance[field] = [url]
    status = fields.pop("status", "unknown").lower()
    if claim_fingerprint is not None:
        matches = [row for row in audit if row["claim_fingerprint"] == claim_fingerprint]
        last_seen = max(
            (datetime.fromisoformat(row["observed_at"]) for row in matches
             if row["freshness"] != "future"),
            default=None,
        )
        name = matches[0]["field"] if matches else ""
        resolved = fields.get(name)
        if name == "status" and status != "unknown":
            resolved = status
        return {
            "schema_version": 1,
            "fingerprint": job_id,
            "canonical_url": url,
            "claim_fingerprint": claim_fingerprint,
            "recognized": bool(matches),
            "evaluated_at": now.isoformat(),
            "last_checked": last_seen.isoformat() if last_seen is not None else None,
            "resolved_value": resolved,
            "conflicts": {name: conflicts[name]} if name in conflicts else {},
            "sources": matches,
        }
    ask = next((f for f in QUESTIONS if f in conflicts), None)
    if not ask:
        ask = next((f for f in QUESTIONS if f != "status" and f not in fields), "status")
    if status == "closed":
        ask = "status"
    last = max((r.observed_at for r in observations if r.observed_at <= now), default=None)
    return {
        "schema_version": 1,
        "canonical_url": url,
        "fingerprint": job_id,
        "evaluated_at": now.isoformat(),
        "status": status,
        "fields": fields,
        "conflicts": conflicts,
        "sources": audit,
        "provenance": provenance,
        "last_checked": last.isoformat() if last is not None else None,
        "origin_count": len({r.lineage or r.source for rows in seen.values() for r in rows}),
        "question": QUESTIONS[ask],
        "basis": "Supplied observations only. Confirm the source and excerpt before sharing.",
    }


_BOARD_HOSTS = {
    "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io",
                   "job-boards.eu.greenhouse.io"},
    "lever": {"jobs.lever.co", "jobs.eu.lever.co"},
    "ashby": {"jobs.ashbyhq.com"},
    "workable": {"apply.workable.com"},
    "smartrecruiters": {"jobs.smartrecruiters.com"},
    "rippling": {"ats.rippling.com"},
}
_SCOPE = re.compile(
    r"\b(?:remote(?:ly)?[ ,:–—-]+worldwide|worldwide remote|"
    r"(?:US|USA|United States|Canada|UK|EU|Europe|Israel)[ -]+only)\b",
    re.IGNORECASE,
)
_AUTHORIZATION = re.compile(
    r"\b(?:work authori[sz]ation|authori[sz]ed to work|right to work|"
    r"(?:visa|immigration) sponsorship|work (?:permit|visa))\b", re.IGNORECASE,
)
_STATUS_LABEL = re.compile(r"^\s*(?:job |posting )?status\s*:\s*(open|closed)\s*[.]?\s*$", re.I)
_PAY_PERIOD = re.compile(
    r"k?(?:\s*(?:(?:per\s+|/\s*|an?\s+)(year|yr|annum|month|mo|hour|hr|day|week)"
    r"|(annually|yearly|monthly|hourly|daily|weekly))\b)?", re.I,
)
_PERIOD_ALIASES = {"annually": "year", "yearly": "year", "yr": "year", "annum": "year",
                   "monthly": "month", "mo": "month", "hourly": "hour", "hr": "hour",
                   "daily": "day", "weekly": "week"}
_PAY_BOUND = re.compile(r"\b(up to|at most|from|at least|starting at)\s*$", re.I)
_SalaryBounds = tuple[str, Decimal | None, Decimal | None]


def approved_original_url(raw: str | None, *, adapter: str | None = None) -> str | None:
    """Accept a mirror's explicit link to a specific job on a known employer board."""
    if not raw:
        return None
    try:
        canonical = public_link(raw)
    except ValueError:
        return None
    parts = urlsplit(canonical)
    hosts = _BOARD_HOSTS.values() if adapter is None else (_BOARD_HOSTS.get(adapter, set()),)
    if (not any(parts.hostname in group for group in hosts)
            or len(parts.path.strip("/").split("/")) < 2):
        return None
    return canonical


def _structured_salary(item: Any) -> str | None:
    """Render only the bounds, currency and period supplied by this adapter."""
    low, high, currency = item.salary_min, item.salary_max, item.salary_currency
    if not currency or (low is None and high is None):
        return None
    if low is None:
        value = f"up to {currency} {high:,}"
    elif high is None:
        value = f"from {currency} {low:,}"
    elif low == high:
        value = f"{currency} {low:,}"
    else:
        value = f"{currency} {low:,}–{high:,}"
    return f"{value} per {item.salary_period}" if item.salary_period else value


_BETWEEN_AMOUNTS = re.compile(
    r"(\bbetween\s+(?:[A-Z]{3}\s*|[$€£₪])?[\d,.]+k?\s+)and(?=\s+(?:[A-Z]{3}\s*|[$€£₪])?\d)",
    re.I,
)
_PAY_CLAUSES = re.compile(
    r"(?<=[.!?])\s+|[\r\n;]+|,\s+|\s+(?:plus|and|including|with)\s+|\s+\+\s+",
    re.I,
)
_EXTRAS = re.compile(
    r"\b(?:bonus(?:es)?|stipends?|allowances?|reimbursements?|relocation|one[- ]time)\b", re.I,
)
_BASE_PAY = re.compile(r"\b(?:salary|base pay|pay range|wages?|compensation)\b", re.I)


def _salary_terms(clause: str) -> tuple[int, int, _SalaryBounds, str | None] | None:
    """Read quoted bounds and units without inventing a missing range endpoint or pay period."""
    from domain.posting_fields import _salary_fields

    fields = _salary_fields(clause)
    pieces = [piece for field in fields.values() for piece in field.evidence]
    if not pieces:
        return None
    start, end = min(p.start for p in pieces), max(p.end for p in pieces)
    currency = str(fields["salary_currency"].value)
    low: Decimal | None = Decimal(str(fields["salary_min"].value))
    high: Decimal | None = Decimal(str(fields["salary_max"].value))
    bound = _PAY_BOUND.search(clause[:start])
    if bound and low == high:
        start = bound.start()
        if bound[1].lower() in {"up to", "at most"}:
            low = None
        else:
            high = None
    suffix = _PAY_PERIOD.match(clause, end)
    unit = (suffix[1] or suffix[2] or "").lower() if suffix else ""
    return start, suffix.end() if suffix else end, (currency, low, high), _PERIOD_ALIASES.get(
        unit, unit or None,
    )


def _salary_excerpts(text: str, item: Any, structured: bool) -> list[str]:
    """Keep separate pay statements. Money in a benefit is not a salary range."""
    excerpts = []
    # Normalize only the connector, preserving character offsets for the source quote.
    marked = _BETWEEN_AMOUNTS.sub(r"\1 - ", text)
    offset = 0
    for divider in _PAY_CLAUSES.finditer(marked + "\n"):
        left, offset = offset, divider.end()
        clause = marked[left:divider.start()]
        if not any(ch.isdigit() for ch in clause) or _EXTRAS.search(clause):
            continue
        if "budget" in clause.lower() and not _BASE_PAY.search(clause):
            continue
        terms = _salary_terms(clause)
        if terms is None:
            continue
        start, end, bounds, period = terms
        if structured:
            # Only an explicit pay claim can dispute a structured salary.
            if not period and not _BASE_PAY.search(clause):
                continue
            if (bounds == (item.salary_currency, item.salary_min, item.salary_max)
                    and (not period or period == item.salary_period)):
                continue
        excerpts.append(text[left + start:left + end])
    return excerpts


def listing_observations(
    item: Any, *, from_adapter: bool = False, lineage: str | None = None,
) -> list[Observation]:
    """Retain literal source statements before canonical metadata is merged."""
    from domain.posting_fields import extract_fields, posting_fields_text

    url = public_link(item.url)
    primary = from_adapter and urlsplit(url).hostname in _BOARD_HOSTS.get(item.source, set())
    fields = extract_fields(item)
    text = posting_fields_text(item)
    result: list[Observation] = []

    def append(
        field: FieldName, value: str, *, authoritative: bool = True, structured: bool = False,
    ) -> None:
        if not value or len(value) > 120 or not value.isprintable() or "@" in value:
            return
        quote = f"Structured posting fields: {value}" if structured else value
        row = Observation(
            field=field, source=url, lineage=lineage or url, quote=quote, value=value,
            kind=("employer" if primary and authoritative
                  else "syndicated" if lineage and lineage != url else "listing"),
            observed_at=item.collected_at,
        )
        if row not in result:
            result.append(row)

    location = fields["role_location"]
    if location.evidence:
        place = location.evidence[0].quote
        # A location or company headquarters alone does not define hiring eligibility.
        append("hiring_region", place, authoritative=bool(_SCOPE.fullmatch(place)))
    mode = fields["work_type"]
    if mode.evidence:
        append("work_mode", mode.evidence[0].quote, authoritative=item.work_type == mode.value)
    if from_adapter and item.work_type and (not mode.evidence or item.work_type != mode.value):
        append("work_mode", item.work_type, structured=True)
    structured_salary = _structured_salary(item) if from_adapter else None
    if structured_salary is not None:
        append("salary", structured_salary, structured=True)
    for excerpt in _salary_excerpts(text, item, structured_salary is not None):
        append("salary", excerpt)
    for statement in re.split(r"(?<=[.!?])\s+|[\r\n]+", item.description):
        statement = statement.strip()
        if _AUTHORIZATION.search(statement):
            append("work_authorization", statement)
        if _SCOPE.fullmatch(statement.rstrip(".")):
            append("hiring_region", statement.rstrip("."))
        status = _STATUS_LABEL.fullmatch(statement)
        if status:
            append("status", status.group(1))
    return result



def main() -> int:
    """Offline equivalent of the pasted-input MCP path."""
    import argparse
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Compare supplied job observations locally")
    parser.add_argument("document", type=Path)
    parser.add_argument("--at", help="Replay a dated example at this ISO-8601 instant")
    parser.add_argument("--claim", help="Look up one claim fingerprint within this job")
    parser.add_argument("--text", action="store_true", help="Print a compact shareable summary")
    args = parser.parse_args()
    try:
        with args.document.open("rb") as src:
            raw = src.read(131073)
        if len(raw) > 131072:
            raise ValueError("input too large")
        doc = JobCheck.model_validate_json(raw)
        if doc.canonical_url is None:
            raise ValueError("offline input requires a public link")
        now = datetime.fromisoformat(args.at) if args.at else datetime.now(UTC)
        if args.claim is not None and doc.claim_fingerprint not in (None, args.claim):
            raise ValueError("choose one claim fingerprint")
        result = resolve(
            doc.canonical_url, doc.observations, at=now,
            claim_fingerprint=args.claim if args.claim is not None else doc.claim_fingerprint,
        )
    except (OSError, ValueError, OverflowError):
        print("Check the public observation file and replay time.", file=sys.stderr)
        return 2
    if args.text:
        print(result["canonical_url"])
        if "claim_fingerprint" in result:
            print("Claim:", result["claim_fingerprint"])
            print("Recognized:", "yes" if result["recognized"] else "no")
            print("Resolved value:", result["resolved_value"] or "unknown")
        else:
            print("Status:", result["status"])
        print("Last checked:", result["last_checked"] or "unknown")
        print("Evaluated at:", result["evaluated_at"])
        for key, value in result.get("fields", {}).items():
            print(key, value)
        for key, values in result["conflicts"].items():
            print("Conflict", key, " / ".join(values))
        for claim in result["sources"]:
            print(
                f"{claim['field']} [{claim['freshness']}] {claim['kind']} {claim['source']} "
                f"({claim['observed_at']}): {claim['quote']}"
            )
        if "question" in result:
            print(result["question"])
            print(result["basis"])
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
