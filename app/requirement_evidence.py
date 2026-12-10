"""Private, local evidence snapshots linked to versioned posting requirements."""

from __future__ import annotations

import fcntl
import hashlib
import os
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter, model_validator

from app.persistence import (
    UnsafeDataPath,
    atomic_write_bytes,
    ensure_user_directory,
    remove_file,
    user_directory,
)
from domain.job_query import JobDetail
from domain.posting_fields import REQUIREMENTS_FIELD, extract_fields
from domain.profile import CandidateProfile

ReviewReason = Literal[
    "profile_changed",
    "excerpt_missing",
    "requirement_changed",
    "requirement_removed",
    "source_edited",
]


class Requirement(BaseModel):
    id: UUID
    version: str
    label: str
    evidence_ids: list[UUID] = Field(default_factory=list)


class Source(BaseModel):
    """The owner's local citation. Source labels are inert text, including private references."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_type: Literal["profile_excerpt", "artifact", "work_sample"]
    attribution: Literal["self_report", "external_reference"]
    source_label: str = Field(min_length=1, max_length=300)
    excerpt: str = Field(default="", max_length=2000)
    source_date: date
    verification_status: Literal["unverified", "verified"] = "unverified"
    gap: str = Field(default="", max_length=1000)
    next_action: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def check_excerpt(self) -> Source:
        if self.source_type == "profile_excerpt" and not self.excerpt:
            raise ValueError("a profile excerpt needs quoted text")
        return self


class LinkDraft(Source):
    requirement_id: UUID
    requirement_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile_version: int = Field(ge=0, strict=True)


class LinkUpdate(LinkDraft):
    expected_revision: int = Field(ge=1, strict=True)
    reviewed: StrictBool = False


class StoredLink(LinkDraft):
    id: UUID
    requirement_label: str
    revision: int = 1
    source_edited: bool = False


class EvidenceLink(StoredLink):
    review_reasons: list[ReviewReason]


class EvidencePage(BaseModel):
    profile_version: int
    requirements: list[Requirement]
    links: list[EvidenceLink]


class EvidenceConflict(ValueError):
    """The client used an old profile, requirement, or link revision."""


class UnknownLink(LookupError):
    """No such link in the caller's posting file."""


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _requirement_id(job_id: UUID, label: str) -> UUID:
    return uuid5(job_id, _normalized(label).casefold())


def requirements_for(detail: JobDetail) -> dict[UUID, Requirement]:
    """Use actual posting text offline and supplement it with any existing evaluation."""
    labels = extract_fields(detail.item)[REQUIREMENTS_FIELD].value
    candidates = (
        [label for label in labels if isinstance(label, str)] if isinstance(labels, list) else []
    )
    if detail.evaluation:
        candidates.extend(
            criterion["name"]
            for criterion in detail.evaluation.criteria
            if isinstance(criterion.get("name"), str)
        )
        candidates.extend(detail.evaluation.missing_requirements)

    # Group duplicate labels deterministically. A substantive rename is a new
    # requirement, so earlier links remain available for explicit review.
    grouped: dict[UUID, str] = {}
    for raw in candidates:
        label = _normalized(raw)
        if label:
            identifier = _requirement_id(detail.item.id, label)
            grouped[identifier] = min(label, grouped.get(identifier, label))
    return {
        identifier: Requirement(
            id=identifier, label=label, version=hashlib.sha256(label.encode()).hexdigest()
        )
        for identifier, label in grouped.items()
    }


def _profile_strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _profile_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _profile_strings(child)


@dataclass(frozen=True)
class EvidenceContext:
    requirements: dict[UUID, Requirement]
    profile_version: int
    profile_strings: tuple[str, ...]

    @classmethod
    def from_detail(
        cls, detail: JobDetail, profile: CandidateProfile, version: int
    ) -> EvidenceContext:
        return cls(requirements_for(detail), version, tuple(_profile_strings(profile.model_dump())))

    def requirement_for(self, draft: LinkDraft) -> Requirement:
        requirement = self.requirements.get(draft.requirement_id)
        if self.profile_version != draft.profile_version:
            raise EvidenceConflict("profile_changed")
        if requirement is None or requirement.version != draft.requirement_version:
            raise EvidenceConflict("requirement_changed")
        return requirement

    def link(self, stored: StoredLink) -> EvidenceLink:
        reasons: list[ReviewReason] = []
        requirement = self.requirements.get(stored.requirement_id)
        if requirement is None:
            reasons.append("requirement_removed")
        elif requirement.version != stored.requirement_version:
            reasons.append("requirement_changed")
        if stored.profile_version != self.profile_version:
            reasons.append("profile_changed")
        if stored.source_type == "profile_excerpt" and not any(
            stored.excerpt in value for value in self.profile_strings
        ):
            reasons.append("excerpt_missing")
        if stored.source_edited:
            reasons.append("source_edited")
        return EvidenceLink(**stored.model_dump(), review_reasons=reasons)

    def page(self, stored: list[StoredLink]) -> EvidencePage:
        requirements = {
            key: value.model_copy(deep=True) for key, value in self.requirements.items()
        }
        links = [self.link(item) for item in stored]
        for link in links:
            req = requirements.get(link.requirement_id)
            if req and req.version == link.requirement_version:
                req.evidence_ids.append(link.id)
        return EvidencePage(
            profile_version=self.profile_version,
            requirements=list(requirements.values()),
            links=links,
        )

    def with_criterion_evidence(self, detail: JobDetail, stored: list[StoredLink]) -> JobDetail:
        evaluation = detail.evaluation
        if evaluation is None:
            return detail
        current: dict[UUID, list[str]] = {}
        if evaluation.profile_version == self.profile_version:
            for link in stored:
                if not self.link(link).review_reasons:
                    current.setdefault(link.requirement_id, []).append(str(link.id))
        criteria = []
        for criterion in evaluation.criteria:
            name = criterion.get("name")
            key = _requirement_id(detail.item.id, name) if isinstance(name, str) else None
            criteria.append(
                {
                    **criterion,
                    "requirement_id": str(key) if key else None,
                    "evidence_ids": current.get(key, []) if key else [],
                }
            )
        return detail.model_copy(
            update={"evaluation": evaluation.model_copy(update={"criteria": criteria})}
        )


_LINKS = TypeAdapter(list[StoredLink])
_SOURCE_FIELDS = {"source_type", "attribution", "source_label", "excerpt", "source_date"}


class EvidenceStore:
    """One atomic document per caller and posting, with cross-worker serialized mutations."""

    def __init__(self, data_dir: Path, user_id: UUID, job_id: UUID) -> None:
        self.data_dir = data_dir
        self.user_id = user_id
        self.filename = f"requirement-evidence-{UUID(str(job_id))}.json"

    def read(self) -> list[StoredLink]:
        target = user_directory(self.data_dir, self.user_id) / self.filename
        if target.is_symlink():
            raise UnsafeDataPath("evidence file must not be a symlink")
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            return []
        return _LINKS.validate_json(data)

    @contextmanager
    def _editing(self) -> Iterator[list[StoredLink]]:
        directory = ensure_user_directory(self.data_dir, self.user_id)
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            links = self.read()
            yield links
            if links:
                atomic_write_bytes(
                    self.data_dir, self.user_id, self.filename, _LINKS.dump_json(links)
                )
            else:
                remove_file(self.data_dir, self.user_id, self.filename)
        finally:
            os.close(descriptor)

    def save(
        self, context: EvidenceContext, draft: LinkDraft | LinkUpdate, link_id: UUID | None = None
    ) -> EvidenceLink:
        requirement = context.requirement_for(draft)
        fields = draft.model_dump(include=set(LinkDraft.model_fields))
        with self._editing() as links:
            if isinstance(draft, LinkUpdate):
                previous = next((link for link in links if link.id == link_id), None)
                if previous is None:
                    raise UnknownLink
                if previous.revision != draft.expected_revision:
                    raise EvidenceConflict("link_changed")
                if not draft.reviewed and (
                    previous.profile_version != draft.profile_version
                    or previous.requirement_id != draft.requirement_id
                    or previous.requirement_version != draft.requirement_version
                ):
                    raise EvidenceConflict("review_required")
                source_changed = previous.model_dump(include=_SOURCE_FIELDS) != draft.model_dump(
                    include=_SOURCE_FIELDS
                )
                edited = source_changed or (previous.source_edited and not draft.reviewed)
                if edited:
                    fields["verification_status"] = "unverified"
                saved = StoredLink(
                    **fields,
                    id=previous.id,
                    revision=previous.revision + 1,
                    source_edited=edited,
                    requirement_label=requirement.label,
                )
                links[links.index(previous)] = saved
            else:
                saved = StoredLink(**fields, id=uuid4(), requirement_label=requirement.label)
                links.append(saved)
        return context.link(saved)

    def delete(self, link_id: UUID) -> None:
        with self._editing() as links:
            for link in links:
                if link.id == link_id:
                    links.remove(link)
                    return
            raise UnknownLink


def export_user_evidence(data_dir: Path, user_id: UUID) -> list[dict[str, object]]:
    """Include only this caller's citations in their explicit local data export."""
    directory = user_directory(data_dir, user_id)
    rows: list[dict[str, object]] = []
    for path in sorted(directory.glob("requirement-evidence-*.json")):
        try:
            job_id = UUID(path.stem.removeprefix("requirement-evidence-"))
        except ValueError:
            continue
        store = EvidenceStore(data_dir, user_id, job_id)
        if path.name == store.filename:
            rows.extend(
                {"posting_id": str(job_id), **link.model_dump(mode="json")} for link in store.read()
            )
    return rows
