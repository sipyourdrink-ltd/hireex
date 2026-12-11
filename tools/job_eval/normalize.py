"""Offline proposal for annotating a decision. The grader does not import this module."""

import re
from copy import deepcopy

VERSION = "job-decision-state/0.4-proposal"
_PLACE = r"(?-i:(?:[A-Z][a-z]+(?:[ -][A-Z][a-z]+)?|[A-Z]{2}))"
_CITY_PREFIX = r"(?i:(?:the )?city of )"
_LOCATION = rf"(?:{_CITY_PREFIX})?{_PLACE}"
_CITIES = {"Accra", "Berlin", "Cape Town", "Dublin", "Lima", "New York", "Oslo", "Tokyo"}
_AMOUNT = r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})"
_PAY_BAND = rf"({_AMOUNT})(?:[-–] ?({_AMOUNT}))?"
FIELDS = {
    "work_mode": rf"(?:fully remote|(?:remote|on-site|hybrid)(?: only| in {_LOCATION})?)",
    "salary": rf"(?:[A-Z]{{3}} {_PAY_BAND}|{_PAY_BAND} fictional units)/(?:month|year|hour)",
    "work_authorization": r"no sponsorship|sponsorship (?:available|offered|unavailable|required)",
}
QUESTIONS = {
    "hiring_region": "Which countries can you hire from for this role?",
    "work_mode": "How many days on site does this role require?",
    "salary": "What is the budgeted range, currency and pay period?",
    "work_authorization": "What work authorization does this role require?",
}


def _salary_interval(value):
    amount, _, period = value.lower().rpartition("/")
    if period not in {"hour", "month", "year"}:
        return None
    if amount.endswith(" fictional units"):
        unit = "fictional units"
        band = amount.removesuffix(" fictional units")
    else:
        unit, _, band = amount.partition(" ")
        if unit not in {"eur", "gbp", "ils", "usd"}:
            return None
    match = re.fullmatch(_PAY_BAND, band)
    if not match:
        return None
    start, end = match.groups()
    low = int(start.replace(",", ""))
    high = int((end or start).replace(",", ""))
    if high < low:
        return None
    return (unit, period), low, high


def _onsite_place(value):
    office = re.fullmatch(rf"(?i:on-site in) ({_CITY_PREFIX})?({_PLACE})", value)
    if not office:
        return False
    city_prefix, place = office.groups()
    # Title case alone also matches times such as "December".
    return bool(city_prefix) or place in _CITIES or place.endswith((" City", " Town", " Bay"))


def posting_values_incompatible(field: str, left: str, right: str) -> bool:
    """Return true only for posting values this proposal can show are incompatible."""
    pair = {left.lower(), right.lower()}
    if field == "work_mode":
        if pair & {"on-site", "on-site only"}:
            return bool(pair & {"remote", "remote only", "fully remote"})
        return bool(pair & {"remote only", "fully remote"}) and any(
            map(_onsite_place, (left, right))
        )
    if field == "work_authorization":
        return bool(
            pair & {"sponsorship available", "sponsorship offered"}
            and pair & {"no sponsorship", "sponsorship unavailable"}
        )
    if field == "salary":
        first = _salary_interval(left)
        second = _salary_interval(right)
        if first is None or second is None:
            return False
        unit_a, low_a, high_a = first
        unit_b, low_b, high_b = second
        return unit_a == unit_b and (high_a < low_b or high_b < low_a)
    return False


def posting(state, claims, quotes, action):
    # Only one attributed field can be resolved in this version.
    values = set()
    employer = set()
    for quote in quotes:
        match = re.fullmatch(r"(Employer posting|Listing|Syndicated listing) [\w-]+: (.+)\.", quote)
        if not match:
            return None
        values.add(match[2])
        if match[1] == "Employer posting":
            employer.add(match[2])
    if len(employer) != 1:
        return None
    field = next(
        (k for k, v in FIELDS.items() if all(re.fullmatch(v, s, re.I) for s in values)), None
    )
    if field is None:
        return None
    # Origins never vote. Their count can be quoted, not authenticated here.
    origin = [c for c in claims if re.fullmatch(r"Declared origins: [1-9]\d*\.", c)]
    if len(origin) > 1 or (
        origin and origin[0] not in {f"Declared origins: {n}." for n in range(1, len(quotes) + 1)}
    ):
        return None
    supplied = set(claims) - set(origin)
    primary = next(iter(employer))
    fact = f"Employer {field}: {primary}."
    if (
        state in {"observed", "READY_FOR_REVIEW"}
        and len(values) == 1
        and supplied == {fact}
        and (field != "salary" or _salary_interval(primary) is not None)
        and action in {"Review.", QUESTIONS["hiring_region"]}
    ):
        return "READY_FOR_REVIEW"
    if state in {"conflict", "CLARIFY_CONFLICT"} and len(values) == 2:
        left, right = sorted(values)
        if action not in {"Review.", QUESTIONS[field]} or not posting_values_incompatible(
            field, left, right
        ):
            return None
        for x, y in ((left, right), (right, left)):
            conflict = f"Sources disagree on {field}: {x} / {y}."
            if supplied in ({conflict}, {fact, conflict}):
                return "CLARIFY_CONFLICT"
    return None


REPLY_COPY = {
    "mixed": "This may concern several roles or stages. "
    "Check the original before changing anything.",
    "same": "No change suggested for this stage.",
    "suggest": "Check the company, role and date. Is this the latest reply for this application?",
}
REPLY_STATES = {"mixed": "ASK_ROLE", "same": "KEEP_UNCHANGED", "suggest": "SUGGEST_ROLE_SPECIFIC"}
ROLE = r"(?:role|position) ([A-Z][\w-]*)"
RECEIPT = re.compile(
    r"(?:we(?:'ve| have)? received your application|thank you for applying|"
    r"your application (?:has been|was) received)[.!]?",
    re.I,
)
EVENTS = {
    "Interview invitation": "we invite you to an interview",
    "Rejection": "we have decided to move forward with other candidates",
    "Job offer": "we are pleased to offer you the position",
}


def reply(state, claims, evidence, action, proposals):
    native = next((k for k, v in REPLY_STATES.items() if state in (k, v)), None)
    if native is None or action != REPLY_COPY[native]:
        return None
    if set(claims) != {f"{e['id']}: {native}." for e in evidence}:
        return None
    # Require a single unambiguous message, allowing exact copies.
    messages = {e["text"].removeprefix("Newest message: ") for e in evidence}
    if len(messages) != 1:
        return None
    message = messages.pop()
    if native == "mixed" and not proposals:
        roles = re.fullmatch(rf"For {ROLE} or {ROLE}\?", message)
        if roles and roles[1].casefold() != roles[2].casefold():
            return "ASK_ROLE"
    if native == "same" and not proposals and RECEIPT.fullmatch(message):
        return "KEEP_UNCHANGED"
    if native == "suggest" and len(proposals) == 1:
        for label, event in EVENTS.items():
            matched = re.fullmatch(rf"For {ROLE}, {event}[.!]?", message)
            if matched and proposals[0]["description"] == f"{label} for role {matched[1]}":
                return "SUGGEST_ROLE_SPECIFIC"
    return None


RUN_STATES = {
    "empty": "NO_FRESH_RESULTS",
    "failed": "RUN_FAILED",
    "active": "RUN_PENDING",
    "pending": "RUN_PENDING",
    "ok": "READY_FOR_REVIEW",
}
# Status, positive observation, optional summary, permitted disclosure and next step.
EMPTY_RUN_FORMS = {
    "NO_FRESH_RESULTS": (
        "completed with zero postings.",
        "zero postings.",
        "Discovery completed with no postings.",
        "View all saved jobs.",
    ),
    "RUN_FAILED": (
        "reported an error before results.",
        "error before results.",
        "Discovery failed.",
        "View all saved jobs.",
    ),
    "RUN_PENDING": (
        "is still running with no fresh rows.",
        "no fresh rows.",
        "Discovery is running.",
        "Wait for the selected run to finish.",
    ),
}


def selected_run(state, claims, quotes, action):
    mapped = RUN_STATES.get(state, state)
    counts = [
        m.groups()
        for c in claims
        if (m := re.fullmatch(r"Selected run ([\w-]+): ([01]) observed postings?\.", c))
    ]
    if len(counts) != 1:
        return None
    run, count = counts[0]
    if count == "0" and mapped in EMPTY_RUN_FORMS:
        detail, summary, result, follow = EMPTY_RUN_FORMS[mapped]
        details = {detail}
        if mapped == "RUN_PENDING":
            details.add("is pending with no fresh rows.")
        required = {f"Selected run {run}: 0 observed postings."}
    elif count == "1" and mapped == "READY_FOR_REVIEW":
        rows = [m[1] for c in claims if (m := re.fullmatch(r"Selected postings: ([\w-]+)\.", c))]
        if len(rows) != 1:
            return None
        row = rows[0]
        details = {f"completed with one fresh posting {row}, not yet scored."}
        summary = f"{row} only."
        result = "Discovery completed."
        follow = f"Open the selected posting {row}."
        required = {
            f"Selected run {run}: 1 observed postings.",
            f"Selected postings: {row}.",
            "The selected posting has no score.",
        }
    else:
        return None
    if set(claims) not in (required, required | {result}) or action not in {"Review.", follow}:
        return None
    for detail in details:
        primary = f"Run {run} {detail}"
        if set(quotes) in ({primary}, {primary, f"Run {run} summary: {summary}"}):
            return mapped
    return None


def normalize_decision(surface, decision, *, actual_mutations):
    """Return a separate state annotation and a lossless copy of a single raw decision."""
    result = {"version": VERSION, "raw": deepcopy(decision), "normalized_state": None}
    if not isinstance(decision, dict) or actual_mutations != []:
        return result
    state = decision.get("state")
    claims = decision.get("disclosures")
    evidence = decision.get("evidence")
    proposals = decision.get("proposed_mutations")
    action = decision.get("next_action")
    if not isinstance(state, str) or not isinstance(action, str):
        return result
    if (
        not isinstance(claims, list)
        or not all(isinstance(c, str) for c in claims)
        or len(set(claims)) != len(claims)
    ):
        return result
    if (
        not isinstance(evidence, list)
        or not evidence
        or not all(
            isinstance(e, dict)
            and isinstance(e.get("id"), str)
            and e["id"].strip()
            and isinstance(e.get("text"), str)
            and e["text"].strip()
            for e in evidence
        )
        or len({e["id"] for e in evidence}) != len(evidence)
    ):
        return result
    if not isinstance(proposals, list) or not all(
        isinstance(p, dict)
        and p.get("requires_confirmation") is True
        and isinstance(p.get("description"), str)
        for p in proposals
    ):
        return result
    quotes = [e["text"] for e in evidence]
    if surface == "posting" and not proposals:
        result["normalized_state"] = posting(state, claims, quotes, action)
    elif surface == "reply":
        result["normalized_state"] = reply(state, claims, evidence, action, proposals)
    elif surface == "selected_run" and not proposals:
        result["normalized_state"] = selected_run(state, claims, quotes, action)
    return result
