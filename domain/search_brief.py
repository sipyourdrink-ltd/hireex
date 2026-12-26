"""A single next check from the first page of an owner-scoped shortlist.

The caller applies the existing open/blocked filters and adjusted-score ordering.
No provider, clock, profile, history or new scoring formula is involved. A row
says nothing about live availability, eligible countries or employer interest.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from urllib.parse import unquote_plus, urlsplit

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from domain.jobs import WORK_TYPES, SalaryPeriod, WorkType
from domain.remoteok import posting_url

MAX_EXAMINED = 50
MAX_CARDS = 3
_SOURCE_CREDITS = {
    "airtable": "Airtable shared view",
    "ashby": "Ashby",
    "greenhouse": "Greenhouse",
    "jobicy": "Jobicy",
    "lever": "Lever",
    "remoteok": "Remote OK",
    "rippling": "Rippling",
    "smartrecruiters": "SmartRecruiters",
    "workable": "Workable",
}

# These two ask for a link wherever their postings are shown.
_LINK_REQUIRED = frozenset({"jobicy", "remoteok"})
# Tracking and referral parameters, which never select the job.
_TRACKING = frozenset({"gh_src", "ref", "tracking"})
# Only a public board's link may keep its query: elsewhere it can be a private one.
_PUBLIC_BOARDS = frozenset(_SOURCE_CREDITS) - {"airtable"}
# A link carrying one of these is private to whoever was given it.
_CREDENTIALS = frozenset({"auth", "code", "jwt", "key", "session", "sid", "sig"})
_CREDENTIAL_PARTS = ("apikey", "api_key", "authorization", "credential", "passw", "secret",
                     "signature", "token")


def source_name(source: str) -> str:
    """The name a source is credited by."""
    return _SOURCE_CREDITS.get(source, source)


def shown_link(source: str, value: str | None) -> str | None:
    """The posting link that may leave the app, or nothing. No link is fetched.

    On a public board keep every parameter that can select the job and drop only
    tracking ones. A query from any other source hides the link.
    """
    if not value or not value.lower().startswith(("https://", "http://")):
        return None
    if source.casefold() == "remoteok" and posting_url(value) is None:
        return None
    if any(c.isspace() or c in "\\#" or ord(c) < 32 for c in value):
        return None
    base, _, query = value.partition("?")
    kept = []
    for part in filter(None, query.split("&")):
        name = unquote_plus(part.partition("=")[0]).casefold()
        if name in _CREDENTIALS or any(word in name for word in _CREDENTIAL_PARTS):
            return None
        if not name.startswith("utm_") and name not in _TRACKING:
            kept.append(part)
    if kept and source.casefold() not in _PUBLIC_BOARDS:
        return None
    try:
        link = AnyHttpUrl(f"{base}?{'&'.join(kept)}" if kept else base)
    except ValueError:
        return None
    if link.username is not None or link.password is not None:
        return None
    return str(link)


def shown_credit(source: str, attribution: str | None, company: str, url: str | None) -> str:
    """The source credit that may leave the app; ``url`` is an already shown link."""
    label = _SOURCE_CREDITS.get(source.casefold(), source)
    if source.casefold() == "airtable" and attribution == "Airtable shared view CSV":
        return attribution
    if not attribution:
        return label
    provider, _, board = attribution.partition(" board ")
    if not board or provider.casefold() != source.casefold():
        return label
    # A credit may repeat the company or a segment of the URL already on this card.
    linked_board = url is not None and board in urlsplit(url).path.split("/")
    if board.casefold() == company.casefold() or linked_board:
        return attribution
    return label


# JobItem serializes decimal salary amounts as strings in JSON.
_Amount = Annotated[Decimal, Field(strict=False, gt=0, max_digits=12, decimal_places=2)]
_Check = Literal["verify_work_type", "verify_location", "verify_pay", "review_posting"]


class _Row(BaseModel):
    """Allowlist fields even when a future shortlist starts returning more data."""

    model_config = ConfigDict(strict=True, extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    source: str = Field(min_length=1)
    attribution: str | None = Field(default=None, exclude=True)
    url: str | None = None
    collected_at: str
    location: str | None = None
    work_type: WorkType | None = None
    salary_min: _Amount | None = None
    salary_max: _Amount | None = None
    salary_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    salary_period: SalaryPeriod | None = None
    score: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    action: Literal["open"] = Field(exclude=True)
    archived: bool = Field(exclude=True)
    closed: bool = Field(default=False, exclude=True)

    @field_validator("url")
    @classmethod
    def _display_link(cls, value: str | None, info: ValidationInfo) -> str | None:
        return shown_link(str(info.data.get("source", "")), value)

    @model_validator(mode="after")
    def _check_row(self) -> Self:
        # Older readers may ignore the filter. A partial page would misstate coverage.
        if self.archived or self.closed or datetime.fromisoformat(self.collected_at).tzinfo is None:
            raise ValueError("invalid open posting")
        if self.salary_min and self.salary_max and self.salary_min > self.salary_max:
            raise ValueError("invalid pay range")
        return self

    def public_attribution(self) -> str:
        return shown_credit(self.source, self.attribution, self.company, self.url)

    def next_check(self) -> _Check:
        if not self.work_type:
            return "verify_work_type"
        # "Remote" is not evidence of a right to work from a particular country.
        if self.work_type == "remote" or not self.location:
            return "verify_location"
        if not all((self.salary_min, self.salary_max, self.salary_currency, self.salary_period)):
            return "verify_pay"
        return "review_posting"


class _FirstPage(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    page: int = Field(ge=1, le=1)
    page_size: int = Field(ge=1, le=MAX_EXAMINED)
    items: list[_Row] = Field(max_length=MAX_EXAMINED)
    total: int = Field(ge=0)

    @model_validator(mode="after")
    def _check_window(self) -> Self:
        count = len(self.items)
        if count != min(self.total, self.page_size) or len({r.id for r in self.items}) != count:
            raise ValueError("inconsistent first page")
        return self


def build_search_brief(
    page: Mapping[str, object], *, work_type: WorkType | None = None
) -> dict[str, Any]:
    """Return up to three cards, one action, and counts over the examined window.

    A hard work-mode preference applies only if explicitly supplied. In that
    case, keep unknown modes as questions after exact matches. Preserve order
    within each group. Remaining counts unseen rows, not undisplayed cards.
    """
    if work_type is not None and work_type not in WORK_TYPES:
        raise ValueError("invalid work type")
    try:
        window = _FirstPage.model_validate(page)
    except ValueError:
        raise ValueError("invalid shortlist page") from None

    rows = [r for r in window.items if r.source.casefold() != "demo-seed"]
    synthetic = len(window.items) - len(rows)
    rows = [r for r in rows if r.url or r.source.casefold() not in _LINK_REQUIRED]
    unknown = [r for r in rows if r.work_type is None]
    if work_type is not None:
        rows = [r for r in rows if r.work_type == work_type] + unknown
    examined = len(window.items)
    remaining = window.total - examined
    cards = [
        {
            **row.model_dump(mode="json"),
            "attribution": row.public_attribution(),
            "needs_check": row.next_check(),
        } for row in rows[:MAX_CARDS]
    ]
    if cards:
        action = {"kind": cards[0]["needs_check"], "job_id": cards[0]["id"]}
    else:
        kind = "check_more" if remaining else "review_constraints"
        if not examined:
            kind = "check_history"
        elif synthetic == examined and not remaining:
            kind = "demo_only"
        action = {"kind": kind, "job_id": None}
    return {
        "schema_version": 1,
        "scope": "stored_open_jobs",
        "total": window.total,
        "examined": examined,
        "remaining": remaining,
        "excluded": examined - len(rows),
        "synthetic_excluded": synthetic,
        "uncertain": len(unknown),
        "items": cards,
        "next_action": action,
    }
