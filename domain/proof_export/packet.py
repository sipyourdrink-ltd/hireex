"""Project selected, explicitly shareable fields before rendering any public bytes."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import UTC, date, datetime
from html import escape
from typing import Annotated, Any, Literal, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

VERSION = "0.1-draft"
FORMATS = ("json", "html", "email", "request")
Topic = Literal["location", "compensation_overlap", "credentials", "acceptable_proof", "timeline"]
SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}\Z")
LINK = re.compile(r"(?i)(?:\b(?:[a-z][a-z0-9+.-]*://|www\.|mailto:|data:|javascript:)|\]\s*\()")


def label(value: object, limit: int = 100) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value)
    ):
        raise ValueError("Expected short, nonempty, single-line text")
    return value.strip()


def visible(value: str) -> str:
    value = label(value, 200)
    if LINK.search(value):
        raise ValueError("Describe the selected field in plain text without a link")
    return value


def identifier(value: object) -> str:
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise ValueError("Invalid identifier")
    return value


def instant(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Expected an ISO timestamp with a timezone") from exc
    if parsed.utcoffset() is None:
        raise ValueError("Expected a timezone on the timestamp")
    return parsed.astimezone(UTC)


def timestamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Expected a timezone on the timestamp")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def calendar_date(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value).isoformat()


def obj(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return cast(dict[str, Any], value)


def serialized(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


Short = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(visible)]
Detail = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(visible)]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(calendar_date)]


class PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Role(PublicModel):
    id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")]
    title: Short


class Constraint(PublicModel):
    name: Short
    value: Detail


class Evidence(PublicModel):
    requirement: Short
    summary: Detail
    source_kind: Literal[
        "work_sample", "credential", "reference", "public_record", "user_attestation"
    ]
    basis: Literal["verified", "self_reported"]
    as_of: Day
    valid_through: Day | None
    freshness: Literal["dated", "current", "stale"]


class Question(PublicModel):
    topic: Topic
    question: Detail


class Request(Question):
    id: str


class Consent(PublicModel):
    recipient: Annotated[str, Field(min_length=1, max_length=100), AfterValidator(label)]
    purpose: Annotated[str, Field(min_length=1, max_length=100), AfterValidator(label)]
    expires_at: Annotated[
        str,
        Field(json_schema_extra={"format": "date-time"}),
        AfterValidator(lambda value: timestamp(instant(value))),
    ]


class Packet(PublicModel):
    schema_version: Literal["0.1-draft"]
    role: Role
    candidate_constraints: list[Constraint]
    evidence: list[Evidence]
    unknowns: list[Question]
    consent: Consent
    request: Request | None


def pick(record: dict[str, Any], *keys: str) -> dict[str, Any]:
    if any(key not in record for key in keys):
        raise ValueError("A selected field is missing required details")
    return {key: record[key] for key in keys}


def project(
    source: dict[str, Any],
    profile: str,
    selected: list[str],
    consent: Consent,
    ask: str | None,
    request_id: str | None,
    today: date,
) -> Packet:
    if source.get("profile_id") != profile:
        raise ValueError("Source belongs to a different profile")
    if len(selected) > 5 or len(set(selected)) != len(selected):
        raise ValueError("Select at most five distinct fields per one-page packet")
    fields = obj(source.get("fields"))
    role = Role.model_validate(pick(obj(source.get("role")), "id", "title"))
    packet = Packet(
        schema_version="0.1-draft",
        role=role,
        consent=consent,
        candidate_constraints=[],
        evidence=[],
        unknowns=[],
        request=None,
    )
    for key in sorted(selected):
        row = obj(fields.get(identifier(key)))
        if row.get("disclosure") != "share_now":
            raise ValueError("Selected field requires a share_now disclosure")
        kind = row.get("kind")
        if kind == "constraint":
            packet.candidate_constraints.append(
                Constraint.model_validate(pick(row, "name", "value"))
            )
        elif kind == "evidence":
            detail = pick(row, "requirement", "summary", "source_kind", "basis", "as_of")
            end = row.get("valid_through")
            if end is not None:
                if not isinstance(end, str):
                    raise ValueError("Expected a valid evidence date")
                end = calendar_date(end)
            detail.update(
                valid_through=end,
                freshness="dated"
                if end is None
                else ("stale" if end < today.isoformat() else "current"),
            )
            evidence = Evidence.model_validate(detail)
            if evidence.as_of > today.isoformat() or (end and end < evidence.as_of):
                raise ValueError("Evidence dates are inconsistent")
            if evidence.basis == "verified" and evidence.source_kind == "user_attestation":
                raise ValueError("A candidate attestation is self-reported")
            packet.evidence.append(evidence)
        elif kind == "question":
            question = Question.model_validate(pick(row, "topic", "question"))
            packet.unknowns.append(question)
            if key == ask and request_id is not None:
                packet.request = Request(id=request_id, **question.model_dump())
        else:
            raise ValueError("Unknown selected field kind")
    if ask is not None and packet.request is None:
        raise ValueError("Choose one selected question for the reviewer")
    return packet


def answer_template(packet: Packet) -> dict[str, str | None]:
    if packet.request is None:
        raise ValueError("This packet has no reviewer request")
    return {
        "request_id": packet.request.id,
        "role_id": packet.role.id,
        "recipient": packet.consent.recipient,
        "answer": "",
        "source": None,
        "date": None,
    }


def sections(packet: Packet) -> list[tuple[str, list[str]]]:
    return [
        ("Constraints", [f"{x.name} — {x.value}" for x in packet.candidate_constraints]),
        (
            "Evidence",
            [
                f"{x.requirement} — {x.summary} ({x.basis.replace('_', '-')}, "
                f"{x.source_kind.replace('_', ' ')}, as of {x.as_of}"
                + (f", valid through {x.valid_through}, {x.freshness}" if x.valid_through else "")
                + ")"
                for x in packet.evidence
            ],
        ),
        ("Open questions", [x.question for x in packet.unknowns]),
    ]


def render(packet: Packet) -> dict[str, bytes]:
    role, consent = packet.role, packet.consent
    header = [
        role.title,
        f"Role ID: {role.id}",
        f"Recipient: {consent.recipient}",
        f"Purpose: {consent.purpose}",
        f"Consent expires: {consent.expires_at}",
    ]
    email = [*header]
    style = (
        "body{font:1rem/1.4 system-ui,sans-serif;max-width:50rem;margin:2rem auto;"
        "padding:0 1rem;color:#202020}h1,h2,p{margin:.4em 0}ul{padding-inline-start:1.3em}"
        "main{overflow-wrap:anywhere}li{margin:.25em 0}@page{size:auto;margin:12mm}"
        "@media print{body{margin:0;padding:0;font:10pt/1.25 sans-serif;max-width:none}"
        "h1{font-size:16pt}h2{font-size:12pt}li{break-inside:avoid}h2{break-after:avoid}}"
    )
    html = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Role proof summary</title><style>{style}</style></head><body><main>",
        f'<h1 dir="auto">{escape(header[0])}</h1>',
    ]
    html.extend(f'<p dir="auto">{escape(x)}</p>' for x in header[1:])
    for name, items in sections(packet):
        if items:
            email.extend(["", name, *[f"- {item}" for item in items]])
            html.append(f"<section><h2>{name}</h2><ul>")
            html.extend(f'<li dir="auto">{escape(item)}</li>' for item in items)
            html.append("</ul></section>")
    result: dict[str, bytes] = {}
    if packet.request:
        reference = f"Reviewer request: {packet.request.id}"
        email.extend(["", reference])
        html.append(f"<p>{escape(reference)}</p>")
        request = [
            *header,
            "",
            packet.request.question,
            "",
            "Choose yes, no or unknown. Optionally add a source and a YYYY-MM-DD date.",
            "Return the edited JSON object by email or local file.",
            "",
            serialized(answer_template(packet)).decode().rstrip(),
        ]
        result["request"] = ("\n".join(request) + "\n").encode()
    result["json"] = serialized(packet.model_dump())
    result["email"] = ("\n".join(email) + "\n").encode()
    result["html"] = ("\n".join([*html, "</main></body></html>"]) + "\n").encode()
    return result


def digest(scope: dict[str, Any], outputs: dict[str, bytes]) -> str:
    parts = {name: hashlib.sha256(data).hexdigest() for name, data in outputs.items()}
    return hashlib.sha256(
        serialized({"version": VERSION, "scope": scope, "files": parts})
    ).hexdigest()


def public_error(error: ValueError) -> str:
    # Pydantic errors may include raw values from the private source.
    return "Invalid field value or type" if isinstance(error, ValidationError) else str(error)
