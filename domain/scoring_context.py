"""Canonical posting facts and comparisons for the job seeker's scoring request."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from domain.profile import CandidateProfile, SalaryExpectation


class VerifiedTerm(BaseModel):
    """A candidate-stated condition checked against structured posting fields."""

    model_config = ConfigDict(frozen=True)

    name: str
    kind: Literal["requirement", "preference"]
    met: bool | None
    note: str


MATCH_GUIDANCE = """Distinguish a mandatory job requirement or stated dealbreaker
from a preference. A criterion is true when supported, false when contradicted and
null when evidence is insufficient. An omitted qualification is unknown. A soft
preference or unpublished term alone is never a failed requirement.

Use the supplied structured checks when assessing the role. They are attached to
the result automatically. Do not repeat them as model-generated criteria. If the
posting text adds relevant conditions, cite the exact wording and explain them
separately. Assess work arrangements and interview conditions only against
preferences the candidate explicitly stated. Cite the profile and posting for a
claimed conflict. Do not infer personal, health, or psychological traits. Describe
uncertainty and process friction separately from confirmed requirement conflicts;
do not count the same condition twice."""

_SALARY_FIELDS = ("salary_min", "salary_max", "salary_currency", "salary_period")
_ANNUAL_MULTIPLIER = {"month": 12, "year": 1}


def _amount_text(value: Decimal | int) -> str:
    amount = format(value, "f") if isinstance(value, Decimal) else str(value)
    return amount.rstrip("0").rstrip(".") if "." in amount else amount


def scoring_evidence_text(raw_text: str, posting: Any) -> str:
    """Append source-supplied terms for scoring without changing raw extraction offsets."""

    fields = {}
    for name in ("work_type", *_SALARY_FIELDS):
        value = getattr(posting, name, None)
        if value is not None:
            fields[name] = _amount_text(value) if name in ("salary_min", "salary_max") else value
    if not fields:
        return raw_text
    return raw_text + "\n\nPOSTING_FIELDS:\n" + json.dumps(fields, ensure_ascii=False)


def _salary_term(floor: SalaryExpectation, posting: Any) -> VerifiedTerm:
    low = getattr(posting, "salary_min", None)
    high = getattr(posting, "salary_max", None)
    currency = getattr(posting, "salary_currency", None)
    period = getattr(posting, "salary_period", None)
    expected = f"{floor.minimum} {floor.currency}/{floor.period}"
    note = f"Your stated floor is {expected}. "
    met = None
    if low is None and high is None:
        note += "The structured posting has no salary bounds."
    elif currency != floor.currency or period is None:
        note += "The posted currency or pay period is missing or incomparable."
    elif period != floor.period and (
        period not in _ANNUAL_MULTIPLIER or floor.period not in _ANNUAL_MULTIPLIER
    ):
        note += "Comparing these pay periods would require a work schedule."
    else:
        # Month/year conversion is exact; hourly amounts compare only with hourly floors.
        factor = _ANNUAL_MULTIPLIER.get(period, 1)
        threshold = floor.minimum * _ANNUAL_MULTIPLIER.get(floor.period, 1)
        if high is not None and high * factor < threshold:
            met = False
            note += f"The posted maximum is {_amount_text(high)} {currency}/{period}."
        elif low is not None and low * factor >= threshold:
            met = True
            note += f"The posted minimum is {_amount_text(low)} {currency}/{period}."
        else:
            note += "The available bounds leave the attainable offer uncertain."
    return VerifiedTerm(name="Published salary floor", kind="requirement", met=met, note=note)


def assess_terms(profile: CandidateProfile, posting: Any) -> tuple[VerifiedTerm, ...]:
    """Return only user-declared terms. Missing listing data remains explicitly unknown."""

    terms = []
    if profile.salary is not None:
        terms.append(_salary_term(profile.salary, posting))
    if profile.work_modes:
        mode = getattr(posting, "work_type", None)
        met = mode in profile.work_modes if mode is not None else None
        stated = f"Your stated preference allows {', '.join(profile.work_modes)}. "
        stated += (
            f"The posting lists {mode}." if mode is not None else "No structured mode supplied."
        )
        terms.append(
            VerifiedTerm(
                name="Listed work-mode preference", kind="preference", met=met, note=stated
            )
        )
    return tuple(terms)
