"""Grounded posting-field structuring.

Only values that are literally present in a posting may be reported. The posting
text is the exact string :func:`domain.scoring.posting_text` builds (title,
company, location, description) and every emitted value carries evidence whose
``quote`` equals ``text[start:end]`` byte for byte.

Extraction is deterministic first: metadata fields are accepted only when they
occur in the text, work mode only when one of its declared spellings occurs,
salary only when an amount sits next to a currency token, keywords only from a
fixed skill vocabulary that occurs literally, and requirements only from lines or
sentences that carry an explicit obligation cue. A field with no textual support
stays ``None``; nothing is read from prose and nothing is inferred from a profile.

A model may add candidates, but its answer is never trusted as fact. Each proposed
value must be re-grounded inside an exact-substring quote; candidates that fail are
dropped (reported as rejected) and the deterministic result stands. User overrides
are the only values that may differ from the text, and they are labelled
``override`` without evidence.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from domain.jobs import MAX_SALARY, WORK_TYPES
from domain.llm import ModelMessage, ModelRequest
from domain.scoring import posting_text

FieldName = Literal[
    "role_title",
    "company_title",
    "role_location",
    "work_type",
    "salary_min",
    "salary_max",
    "salary_currency",
    "keywords_extracted",
]
FieldSource = Literal["posting", "override"]

FIELD_NAMES: tuple[str, ...] = (
    "role_title",
    "company_title",
    "role_location",
    "work_type",
    "salary_min",
    "salary_max",
    "salary_currency",
    "keywords_extracted",
)
REQUIREMENTS_FIELD = "requirements"
ALL_FIELD_NAMES: tuple[str, ...] = (*FIELD_NAMES, REQUIREMENTS_FIELD)

MAX_QUOTE_LENGTH = 2000
MAX_TEXT_FIELD = 200
MAX_KEYWORDS = 25
MAX_KEYWORD_LENGTH = 60
MAX_REQUIREMENTS = 20
MAX_REQUIREMENT_LENGTH = 300
MAX_SALARY_GAP = 80

_CURRENCY_CODES: tuple[str, ...] = (
    "USD", "EUR", "GBP", "ILS", "CAD", "AUD", "CHF", "JPY", "INR", "SEK",
    "NOK", "DKK", "PLN", "BRL", "ZAR", "SGD", "HKD", "NZD", "MXN", "UAH",
    "RUB", "CNY", "KRW", "TRY", "CZK", "HUF", "RON",
)
_CURRENCY_SYMBOLS: dict[str, str] = {"$": "USD", "€": "EUR", "£": "GBP", "₪": "ILS"}
_CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")

_AMOUNT = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_CODE_GROUP = "|".join(_CURRENCY_CODES)
_SYMBOL_GROUP = "".join(re.escape(symbol) for symbol in _CURRENCY_SYMBOLS)
_MONEY = re.compile(
    rf"(?<![\w.])(?:"
    rf"(?:(?P<code>\b(?:{_CODE_GROUP})\b)|(?P<sym>[{_SYMBOL_GROUP}]))\s*"
    rf"(?P<amount>{_AMOUNT})(?P<k>[kK])?(?![\w])"
    rf"|(?P<amount2>{_AMOUNT})(?P<k2>[kK])?\s*"
    rf"(?:\b(?P<code2>{_CODE_GROUP})\b|(?P<sym2>[{_SYMBOL_GROUP}]))"
    rf")",
    re.IGNORECASE,
)
_RANGE_SEPARATOR = re.compile(
    rf"\s*(?:-|–|—|to)\s*(?P<amount>{_AMOUNT})(?P<k>[kK])?(?![\w])",
    re.IGNORECASE,
)

_WORK_TYPE_ALIASES: tuple[tuple[str, str], ...] = (
    ("on-site", "onsite"),
    ("on site", "onsite"),
    ("onsite", "onsite"),
    ("in-office", "onsite"),
    ("in office", "onsite"),
    ("office-based", "onsite"),
    ("hybrid", "hybrid"),
    ("remote", "remote"),
)

_KEYWORD_VOCABULARY: tuple[str, ...] = (
    "Python", "TypeScript", "JavaScript", "Java", "Kotlin", "Scala", "Rust",
    "Ruby", "PHP", "Swift", "C++", "C#", "SQL", "PostgreSQL", "MySQL", "SQLite",
    "MongoDB", "Redis", "Elasticsearch", "Kafka", "RabbitMQ", "Docker",
    "Kubernetes", "Terraform", "Ansible", "AWS", "GCP", "Azure", "Linux",
    "React", "Next.js", "Vue", "Angular", "Node.js", "Django", "FastAPI",
    "Flask", "Rails", "Spring", "GraphQL", "REST", "gRPC", "Machine Learning",
    "Deep Learning", "LLM", "PyTorch", "TensorFlow", "Spark", "Airflow", "dbt",
    "Snowflake", "BigQuery", "ClickHouse", "Git", "Agile", "Scrum", "CI/CD",
    "ETL", "Observability", "Prometheus", "Grafana",
)
def _word_pattern(phrase: str) -> str:
    spaced = re.escape(phrase).replace("\\ ", r"\s+")
    return rf"(?<![A-Za-z0-9]){spaced}(?![A-Za-z0-9])"


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    return re.compile(_word_pattern(keyword), re.IGNORECASE)


_KEYWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (keyword, _keyword_pattern(keyword)) for keyword in _KEYWORD_VOCABULARY
)

# Application-form instructions may contain both "you have" and "required".
_NAME_PROMPT = re.compile(r"\bif you have (?:a )?preferred name\b", re.IGNORECASE)

_REQUIREMENT_CUE = re.compile(
    r"\b(?:must|required|requires?|require[sd]?|experience (?:with|in)|"
    r"proficien(?:t|cy)|knowledge of|familiar(?:ity)? with|you have)\b",
    re.IGNORECASE,
)


class StructureError(Exception):
    """Base error whose message is safe to return to the caller."""


class MalformedStructureOutput(StructureError):
    """The model answer is not the required strict JSON object."""


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    quote: str = Field(min_length=1, max_length=MAX_QUOTE_LENGTH)
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class FieldResult(BaseModel):
    """One structured field: its value, the exact evidence, and who produced it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float | str | list[str] | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    source: FieldSource | None = None


def _empty(name: str) -> FieldResult:
    return FieldResult()


def posting_fields_text(posting: Any) -> str:
    """The exact text every evidence offset refers to."""

    return posting_text(posting)


def _evidence(text: str, start: int, end: int) -> Evidence:
    quote = text[start:end]
    if not quote or len(quote) > MAX_QUOTE_LENGTH:
        raise ValueError("evidence quote is empty or too long")
    return Evidence(quote=quote, start=start, end=end)


def _exact_span(text: str, value: str) -> tuple[int, int] | None:
    if not value:
        return None
    index = text.find(value)
    if index < 0:
        return None
    return index, index + len(value)


def _ci_spans(text: str, needle: str) -> list[tuple[int, int]]:
    if needle == "remote":
        # Consume direct denials without quoting the word inside as a positive mode.
        pattern = re.compile(
            r"\b(?:not|no)\s+remote\b|\bremote work is not (?:allowed|available|permitted)\b|"
            rf"(?P<positive>{_word_pattern(needle)})", re.I,
        )
        return [m.span("positive") for m in pattern.finditer(text) if m["positive"]]
    pattern = re.compile(_word_pattern(needle), re.IGNORECASE)
    return [(match.start(), match.end()) for match in pattern.finditer(text)]


def _metadata(text: str, value: Any) -> FieldResult:
    if not isinstance(value, str):
        return _empty("")
    canonical = unicodedata.normalize("NFKC", value).strip()
    span = _exact_span(text, canonical)
    if span is None:
        return _empty("")
    return FieldResult(
        value=canonical, evidence=[_evidence(text, *span)], source="posting"
    )


def _work_type(text: str, declared: Any) -> FieldResult:
    declared_value = declared if declared in WORK_TYPES else None
    if declared_value is not None:
        for alias, mode in _WORK_TYPE_ALIASES:
            if mode != declared_value:
                continue
            spans = _ci_spans(text, alias)
            if spans:
                return FieldResult(
                    value=mode, evidence=[_evidence(text, *spans[0])], source="posting"
                )
    found: list[tuple[int, int, str]] = []
    for alias, mode in _WORK_TYPE_ALIASES:
        spans = _ci_spans(text, alias)
        if spans:
            found.append((spans[0][0], spans[0][1], mode))
    if not found:
        return _empty("")
    start, end, mode = min(found, key=lambda item: item[0])
    return FieldResult(value=mode, evidence=[_evidence(text, start, end)], source="posting")


def _amount_decimal(raw: str, thousands: str | None) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if thousands:
        value *= Decimal(1000)
    if not value.is_finite() or value <= 0 or value > MAX_SALARY:
        return None
    if value < 1000 and not thousands:
        return None
    return value


def _money_candidates(text: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for match in _MONEY.finditer(text):
        raw = match.group("amount") or match.group("amount2")
        thousands = match.group("k") or match.group("k2")
        amount = _amount_decimal(raw or "", thousands)
        if amount is None:
            continue
        code = match.group("code") or match.group("code2")
        symbol = match.group("sym") or match.group("sym2")
        currency = code.upper() if code else _CURRENCY_SYMBOLS.get(symbol or "", "")
        if not _CURRENCY_PATTERN.fullmatch(currency):
            continue
        amount_start, amount_end = match.span("amount")
        if amount_start < 0:
            amount_start, amount_end = match.span("amount2")
        currency_group = "code" if match.group("code") else (
            "sym" if match.group("sym") else ("code2" if match.group("code2") else "sym2")
        )
        currency_start, currency_end = match.span(currency_group)
        if currency_start < 0:
            continue
        candidates.append(
            {
                "amount": amount,
                "amount_span": (amount_start, amount_end),
                "currency": currency,
                "currency_span": (currency_start, currency_end),
                "end": match.end(),
            }
        )
    return candidates


def _salary_fields(text: str) -> dict[str, FieldResult]:
    candidates = _money_candidates(text)
    if not candidates:
        return {name: _empty(name) for name in ("salary_min", "salary_max", "salary_currency")}
    first = candidates[0]
    second: dict[str, Any] | None = None
    separator = _RANGE_SEPARATOR.match(text, first["end"])
    if separator is not None:
        amount = _amount_decimal(
            separator.group("amount"), separator.group("k")
        )
        if amount is not None:
            second = {"amount": amount, "amount_span": separator.span("amount")}
    elif (
        len(candidates) > 1
        and candidates[1]["currency"] == first["currency"]
        and candidates[1]["amount_span"][0] - first["end"] <= MAX_SALARY_GAP
    ):
        second = candidates[1]

    low = first["amount"]
    high = second["amount"] if second is not None else first["amount"]
    if second is not None and second["amount"] < first["amount"]:
        low, high = second["amount"], first["amount"]
    high_span = second["amount_span"] if second is not None else first["amount_span"]
    fields = {
        "salary_min": FieldResult(
            value=float(low),
            evidence=[_evidence(text, *first["amount_span"])],
            source="posting",
        ),
        "salary_max": FieldResult(
            value=float(high),
            evidence=[_evidence(text, *high_span)],
            source="posting",
        ),
        "salary_currency": FieldResult(
            value=first["currency"],
            evidence=[_evidence(text, *first["currency_span"])],
            source="posting",
        ),
    }
    return fields


def _keywords(text: str) -> FieldResult:
    found: list[tuple[int, int, str]] = []
    for keyword, pattern in _KEYWORD_PATTERNS:
        match = pattern.search(text)
        if match is not None:
            found.append((match.start(), match.end(), keyword))
    found.sort()
    evidence = [_evidence(text, start, end) for start, end, _ in found[:MAX_KEYWORDS]]
    if not evidence:
        return _empty("keywords_extracted")
    return FieldResult(
        value=[keyword for _, _, keyword in found[:MAX_KEYWORDS]],
        evidence=evidence,
        source="posting",
    )


def _description_candidates(posting: Any) -> list[str]:
    description = getattr(posting, "description", "") or ""
    lines = [line.strip() for line in str(description).splitlines() if line.strip()]
    if len(lines) > 1:
        return [
            part
            for line in lines
            for part in (_sentences(line) if _NAME_PROMPT.search(line) else [line])
        ]
    return _sentences(" ".join(lines))


def _sentences(text: str) -> list[str]:
    # Consume each whitespace run once, keeping the old punctuation + ASCII
    # uppercase/digit boundary without retrying a regex at every position.
    parts: list[str] = []
    start = index = 0
    while index < len(text):
        if text[index] not in ".!?":
            index += 1
            continue
        boundary = index + 1
        following = boundary
        while following < len(text) and text[following].isspace():
            following += 1
        if (
            following > boundary
            and following < len(text)
            and ("A" <= text[following] <= "Z" or "0" <= text[following] <= "9")
        ):
            parts.append(text[start:boundary])
            start = following
        index = following
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


def _requirements(posting: Any, text: str) -> FieldResult:
    chosen: list[str] = []
    seen: set[str] = set()
    cursor = 0
    for candidate in _description_candidates(posting):
        if len(candidate) < 20 or len(candidate) > MAX_REQUIREMENT_LENGTH:
            continue
        if _NAME_PROMPT.search(candidate) or not _REQUIREMENT_CUE.search(candidate):
            continue
        index = text.find(candidate, cursor)
        if index < 0:
            index = text.find(candidate)
        if index < 0:
            continue
        cursor = index + len(candidate)
        marker = candidate.casefold()
        if marker in seen:
            continue
        seen.add(marker)
        chosen.append(candidate)
        if len(chosen) >= MAX_REQUIREMENTS:
            break
    if not chosen:
        return _empty(REQUIREMENTS_FIELD)
    evidence: list[Evidence] = []
    search_from = 0
    for candidate in chosen:
        index = text.find(candidate, search_from)
        search_from = index + len(candidate)
        evidence.append(_evidence(text, index, index + len(candidate)))
    return FieldResult(value=chosen, evidence=evidence, source="posting")


def _consistent_salary(fields: dict[str, FieldResult]) -> dict[str, FieldResult]:
    minimum = fields["salary_min"].value
    maximum = fields["salary_max"].value
    currency = fields["salary_currency"].value
    if not isinstance(currency, str) or not _CURRENCY_PATTERN.fullmatch(currency):
        for name in ("salary_min", "salary_max", "salary_currency"):
            fields[name] = _empty(name)
        return fields
    if not isinstance(minimum, float) and not isinstance(maximum, float):
        fields["salary_currency"] = _empty("salary_currency")
        return fields
    if not isinstance(minimum, float):
        fields["salary_min"] = _empty("salary_min")
        return fields
    if not isinstance(maximum, float):
        fields["salary_max"] = _empty("salary_max")
        return fields
    if minimum > maximum:
        fields["salary_min"], fields["salary_max"] = fields["salary_max"], fields["salary_min"]
    return fields


def extract_fields(posting: Any) -> dict[str, FieldResult]:
    """Deterministic, evidence-bound structuring of one posting."""

    text = posting_fields_text(posting)
    fields: dict[str, FieldResult] = {
        "role_title": _metadata(text, getattr(posting, "title", None)),
        "company_title": _metadata(text, getattr(posting, "company", None)),
        "role_location": _metadata(text, getattr(posting, "location", None)),
        "work_type": _work_type(text, getattr(posting, "work_type", None)),
    }
    fields.update(_salary_fields(text))
    fields["keywords_extracted"] = _keywords(text)
    fields[REQUIREMENTS_FIELD] = _requirements(posting, text)
    return _consistent_salary(fields)


# ---------------------------------------------------------------------------
# Model candidates: re-grounded, never trusted
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You copy fields out of one job posting.
Return exactly one JSON object and nothing else. Do not use markdown fences.

Schema:
{
  "fields": {
    "role_title": {"value": "...", "quote": "exact substring of the posting"},
    "company_title": {"value": "...", "quote": "..."},
    "role_location": {"value": "...", "quote": "..."},
    "work_type": {"value": "remote" | "hybrid" | "onsite", "quote": "..."},
    "salary_min": {"value": 0, "quote": "..."},
    "salary_max": {"value": 0, "quote": "..."},
    "salary_currency": {"value": "USD", "quote": "..."},
    "keywords_extracted": [{"value": "...", "quote": "..."}]
  }
}

Only copy what the posting states. Omit any field the posting does not state; never
guess, never paraphrase a quote, and never add a field that is absent."""


def build_structure_request(posting: Any, *, model: str | None = None) -> ModelRequest:
    """One request carrying only the posting text; no profile is ever included."""

    return ModelRequest(
        messages=[
            ModelMessage(role="system", content=SYSTEM_PROMPT),
            ModelMessage(role="user", content=posting_fields_text(posting)),
        ],
        model=model,
        temperature=0.0,
        max_output_tokens=1024,
    )


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant {value}")


def _parse_content(content: str) -> dict[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise MalformedStructureOutput("model output is empty")
    text = content.strip()
    if "```" in text:
        raise MalformedStructureOutput("model output must not be fenced")
    if not (text.startswith("{") and text.endswith("}")):
        raise MalformedStructureOutput("model output must be exactly one JSON object")
    try:
        raw = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError):
        raise MalformedStructureOutput("model output is not valid JSON") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("fields"), dict):
        raise MalformedStructureOutput("model output must carry a fields object")
    return cast(dict[str, Any], raw["fields"])


def _quote_span(text: str, raw_quote: Any) -> tuple[int, int] | None:
    if not isinstance(raw_quote, str):
        return None
    quote = raw_quote.strip()
    if not quote or len(quote) > MAX_QUOTE_LENGTH:
        return None
    index = text.find(quote)
    if index < 0:
        return None
    return index, index + len(quote)


def _value_in_quote(value: str, quote: str) -> bool:
    return value.casefold() in quote.casefold()


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())


def _model_scalar(name: str, raw: Any, text: str) -> FieldResult | None:
    if not isinstance(raw, dict):
        return None
    span = _quote_span(text, raw.get("quote"))
    if span is None:
        return None
    quote = text[span[0] : span[1]]
    value = raw.get("value")
    if name in {"role_title", "company_title", "role_location"}:
        if not isinstance(value, str):
            return None
        canonical = unicodedata.normalize("NFKC", value).strip()
        if (
            not canonical
            or len(canonical) > MAX_TEXT_FIELD
            or not _value_in_quote(canonical, quote)
        ):
            return None
        return FieldResult(value=canonical, evidence=[_evidence(text, *span)], source="posting")
    if name == "work_type":
        if not isinstance(value, str):
            return None
        mode = value.strip().casefold()
        if mode not in WORK_TYPES:
            return None
        aliases = [alias for alias, canonical in _WORK_TYPE_ALIASES if canonical == mode]
        if not any(_value_in_quote(alias, quote) for alias in aliases):
            return None
        return FieldResult(value=mode, evidence=[_evidence(text, *span)], source="posting")
    if name in {"salary_min", "salary_max"}:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None
        try:
            amount = Decimal(str(value).replace(",", ""))
        except (InvalidOperation, ValueError):
            return None
        if not amount.is_finite() or amount <= 0 or amount > MAX_SALARY:
            return None
        if amount != amount.to_integral_value():
            return None
        if _digits(str(int(amount))) not in _digits(quote):
            return None
        return FieldResult(value=float(amount), evidence=[_evidence(text, *span)], source="posting")
    if name == "salary_currency":
        if not isinstance(value, str):
            return None
        code = value.strip().upper()
        if not _CURRENCY_PATTERN.fullmatch(code) or not _value_in_quote(code, quote):
            return None
        return FieldResult(value=code, evidence=[_evidence(text, *span)], source="posting")
    return None


def _model_list(name: str, raw: Any, text: str) -> tuple[FieldResult, bool]:
    if not isinstance(raw, list):
        return _empty(name), True
    values: list[str] = []
    evidence: list[Evidence] = []
    rejected = False
    for item in raw[: MAX_KEYWORDS if name == "keywords_extracted" else MAX_REQUIREMENTS]:
        valid = isinstance(item, dict)
        value = item.get("value") if valid else None
        span = _quote_span(text, item.get("quote")) if valid else None
        canonical = (
            unicodedata.normalize("NFKC", value).strip()
            if isinstance(value, str)
            else ""
        )
        if span is None or not canonical:
            rejected = True
            continue
        quote = text[span[0] : span[1]]
        if not _value_in_quote(canonical, quote):
            rejected = True
            continue
        if canonical.casefold() in {existing.casefold() for existing in values}:
            continue
        values.append(canonical)
        evidence.append(_evidence(text, *span))
    if not values:
        return _empty(name), bool(raw)
    return FieldResult(value=values, evidence=evidence, source="posting"), rejected


def apply_model_output(
    base: dict[str, FieldResult], content: str, text: str
) -> tuple[dict[str, FieldResult], list[str]]:
    """Merge re-grounded model candidates onto deterministic fields.

    Returns the merged fields and the names whose model candidates were rejected
    because at least one proposed value was not an exact posting substring.
    """

    proposed = _parse_content(content)
    merged = dict(base)
    rejected: list[str] = []

    for name in FIELD_NAMES:
        if name not in proposed:
            continue
        raw = proposed[name]
        field: FieldResult | None
        if name == "keywords_extracted":
            field, failed = _model_list(name, raw, text)
        else:
            field = _model_scalar(name, raw, text)
            failed = field is None
        if failed:
            rejected.append(name)
        if name in {"salary_min", "salary_max", "salary_currency"}:
            if field is not None:
                merged[name] = field
            continue
        if field is not None and field.value is not None:
            merged[name] = field
    return _consistent_salary(merged), rejected


# ---------------------------------------------------------------------------
# User overrides
# ---------------------------------------------------------------------------


def _override_text(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    canonical = unicodedata.normalize("NFKC", value).strip()
    if not canonical or len(canonical) > MAX_TEXT_FIELD:
        raise ValueError(f"{name} must be non-empty text of at most {MAX_TEXT_FIELD} characters")
    return canonical


def _override_amount(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("salary amounts must be numbers")
    try:
        amount = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        raise ValueError("salary amounts must be numbers") from None
    if not amount.is_finite() or amount <= 0 or amount > MAX_SALARY:
        raise ValueError("salary amounts must be finite positive numbers")
    return float(amount)


def _override_keywords(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValueError("keywords must be a non-empty list")
    if len(value) > MAX_KEYWORDS:
        raise ValueError(f"at most {MAX_KEYWORDS} keywords are allowed")
    keywords: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("keywords must be strings")
        keyword = unicodedata.normalize("NFKC", item).strip()
        if not keyword or len(keyword) > MAX_KEYWORD_LENGTH:
            raise ValueError("keyword is empty or too long")
        keywords.append(keyword)
    return keywords


def validate_overrides(
    overrides: Mapping[str, Any], base: Mapping[str, FieldResult]
) -> dict[str, Any]:
    """Validate and normalize user corrections against the current structure."""

    normalized: dict[str, Any] = {}
    for name, value in overrides.items():
        if name not in FIELD_NAMES:
            raise ValueError(f"unknown field {name!r}")
        if name in {"role_title", "company_title", "role_location"}:
            normalized[name] = _override_text(name, value)
        elif name == "work_type":
            mode = value.strip().casefold() if isinstance(value, str) else ""
            if mode not in WORK_TYPES:
                raise ValueError("work type must be remote, hybrid or onsite")
            normalized[name] = mode
        elif name == "salary_currency":
            if not isinstance(value, str) or not _CURRENCY_PATTERN.fullmatch(value.strip().upper()):
                raise ValueError("salary currency must be a three-letter code")
            normalized[name] = value.strip().upper()
        elif name in {"salary_min", "salary_max"}:
            normalized[name] = _override_amount(value)
        elif name == "keywords_extracted":
            normalized[name] = _override_keywords(value)

    prospective_min = normalized.get("salary_min", base["salary_min"].value)
    prospective_max = normalized.get("salary_max", base["salary_max"].value)
    if (
        isinstance(prospective_min, (int, float))
        and isinstance(prospective_max, (int, float))
        and prospective_min > prospective_max
    ):
        raise ValueError("salary minimum must not exceed salary maximum")
    return normalized


def apply_overrides(
    base: dict[str, FieldResult], overrides: Mapping[str, Any]
) -> dict[str, FieldResult]:
    """Overlay validated user corrections; overrides carry no posting evidence."""

    normalized = validate_overrides(overrides, base)
    merged = dict(base)
    for name, value in normalized.items():
        merged[name] = FieldResult(value=value, evidence=[], source="override")
    return _consistent_salary(merged)


def evidenced_names(fields: Mapping[str, FieldResult]) -> list[str]:
    return [name for name in ALL_FIELD_NAMES if fields[name].value not in (None, [], "")]


def absent_names(fields: Mapping[str, FieldResult]) -> list[str]:
    return [name for name in ALL_FIELD_NAMES if fields[name].value in (None, [], "")]


__all__ = [
    "ALL_FIELD_NAMES",
    "FIELD_NAMES",
    "MAX_KEYWORDS",
    "MAX_REQUIREMENTS",
    "REQUIREMENTS_FIELD",
    "Evidence",
    "FieldResult",
    "MalformedStructureOutput",
    "StructureError",
    "absent_names",
    "apply_model_output",
    "apply_overrides",
    "build_structure_request",
    "evidenced_names",
    "extract_fields",
    "posting_fields_text",
    "validate_overrides",
]
