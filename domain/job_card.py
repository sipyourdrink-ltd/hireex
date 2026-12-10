"""Build a bounded, local job card. Never dereference a link or read a personal profile."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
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

    @model_validator(mode="after")
    def one_role(self) -> Self:
        if (self.canonical_url is None) == (self.posting_id is None):
            raise ValueError("choose one role")
        if self.canonical_url is not None:
            self.canonical_url = public_link(self.canonical_url)
        return self


def resolve(
    canonical: str,
    observations: list[Observation],
    *,
    at: datetime,
) -> dict[str, Any]:
    """Evaluate at a fixed time. A copied statement is not a second primary."""
    url = public_link(canonical)
    if at.tzinfo is None:
        raise ValueError("supply a timezone")
    now = at.astimezone(UTC)
    fields: dict[str, str] = {}
    provenance: dict[str, list[str]] = {}
    conflicts: dict[str, list[str]] = {}
    seen: dict[str, list[Observation]] = defaultdict(list)
    audit: list[dict[str, Any]] = []
    distinct: dict[tuple[str, str, datetime, str], Observation] = {}
    for row in observations:
        key = (row.field, row.source, row.observed_at, row.value)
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
        fresh = latest.get((row.field, row.source)) == row.observed_at and now < until
        if fresh:
            seen[row.field].append(row)
        audit.append(
            {**row.model_dump(mode="json"), "fresh": fresh, "expires_at": until.isoformat()}
        )
    for field in QUESTIONS:
        rows = seen[field]
        primary = {r.value for r in rows if r.kind == "employer" and r.source == url}
        values = {r.value for r in rows}
        if len(values) > 1:
            conflicts[field] = sorted(values)
        if len(primary) == 1:
            fields[field] = next(iter(primary))
            provenance[field] = [url]
    status = fields.pop("status", "unknown").lower()
    ask = next((f for f in QUESTIONS if f in conflicts), None)
    if not ask:
        ask = next((f for f in QUESTIONS if f != "status" and f not in fields), "status")
    if status == "closed":
        ask = "status"
    last = max((r.observed_at for r in observations if r.observed_at <= now), default=None)
    return {
        "schema_version": 1,
        "canonical_url": url,
        "fingerprint": "job_" + sha256(url.encode()).hexdigest(),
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


def listing_observations(item: Any) -> list[Observation]:
    """Ground saved metadata in the same excerpts as the posting viewer."""
    from domain.posting_fields import extract_fields

    fields = extract_fields(item)
    result = []
    mapping: dict[str, FieldName] = {
        "role_location": "hiring_region",
        "work_type": "work_mode",
        "salary_min": "salary",
    }
    for name, field in mapping.items():
        entry = fields[name]
        if not entry.evidence or entry.value is None:
            continue
        quote = entry.evidence[0].quote
        value = quote if field == "salary" else str(entry.value)
        if (
            len(value) > 120
            or len(quote) > 320
            or "@" in quote
            or value.casefold() not in quote.casefold()
            or not quote.isprintable()
        ):
            continue
        result.append(
            Observation(
                field=field,
                source=item.url,
                kind="listing",
                quote=quote,
                value=value,
                observed_at=item.last_seen_at,
            )
        )
    return result


def main() -> int:
    """Offline equivalent of the pasted-input MCP path."""
    import argparse
    import json
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Compare supplied job observations locally")
    parser.add_argument("document", type=Path)
    parser.add_argument("--at", help="Replay a dated example at this ISO-8601 instant")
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
        result = resolve(doc.canonical_url, doc.observations, at=now)
    except (OSError, ValueError, OverflowError):
        print("Check the public observation file and replay time.", file=sys.stderr)
        return 2
    if args.text:
        print(result["canonical_url"], result["status"], result["evaluated_at"])
        for key, value in result["fields"].items():
            print(key, value)
        for key, values in result["conflicts"].items():
            print("Conflict", key, " / ".join(values))
        for claim in result["sources"]:
            if claim["fresh"]:
                print(claim["kind"], claim["source"], claim["observed_at"], claim["quote"])
        print(result["question"])
        print(result["basis"])
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
