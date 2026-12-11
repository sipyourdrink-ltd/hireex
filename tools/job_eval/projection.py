"""Authenticate and explain the same offline state projection for every trial mode."""

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from .normalize import (
    FIELDS,
    REPLY_COPY,
    _salary_interval,
    normalize_decision,
    posting_values_incompatible,
)
from .normalize import VERSION as UPSTREAM_VERSION

_RAW_MAPPING = Path(__file__).with_name("mapping.json").read_bytes()
MAPPING_SHA256 = hashlib.sha256(_RAW_MAPPING).hexdigest()
MAPPING = json.loads(_RAW_MAPPING)
VERSION = MAPPING["version"]
if MAPPING["upstream"]["version"] != UPSTREAM_VERSION:
    raise RuntimeError("projection and upstream mapping versions disagree")
RULES = MAPPING["rules"]
CANONICAL = {state for rules in RULES.values() for state in rules["states"].values()}
ID = r"[\w-]+"


def _citations(task, final):
    observations = task["observations"]
    indexed = {o["id"]: (i, o) for i, o in enumerate(observations)}
    if len(indexed) != len(observations):
        return []
    cited = []
    for i, e in enumerate(final["evidence"]):
        if e["id"] not in indexed:
            return []
        j, obs = indexed[e["id"]]
        if not e["text"].strip() or e["text"] not in obs["text"]:
            return []
        cited.append(
            {
                "id": e["id"],
                "quote": e["text"],
                "origin": obs["origin"],
                "output": f"/evidence/{i}/text",
                "input": f"/observations/{j}/text",
                "origin_input": f"/observations/{j}/origin",
                "source_text": obs["text"],
            }
        )
    # Every observation in this evaluation is relevant. Never fill a missing citation.
    if len(cited) != len(indexed) or {c["id"] for c in cited} != set(indexed):
        return []
    return cited


def _origin_claims(disclosures, cited):
    origins = sorted({c["origin"] for c in cited})
    claims = []
    for i, text in enumerate(disclosures):
        match = re.fullmatch(r"Declared origins: (\d+)\.", text, re.I)
        if match:
            claims.append(
                {
                    "output": f"/disclosures/{i}",
                    "reported": int(match[1]),
                    "declared": origins,
                    "origin_inputs": [c["origin_input"] for c in cited],
                    "matches": int(match[1]) == len(origins),
                }
            )
    return claims


def _employer_claim(text):
    native = re.fullmatch(r"Employer (\w+): (.+)\.", text)
    if native:
        return native.groups()
    readable = re.fullmatch(
        r"The employer (?:says|reports) (?:that )?"
        r"(this role is|the salary is|the work authorization is) (.+)\.",
        text,
        re.I,
    )
    if readable:
        fields = {
            "this role is": "work_mode",
            "the salary is": "salary",
            "the work authorization is": "work_authorization",
        }
        return fields[readable[1].lower()], readable[2]
    return None


def _posting(role, final, cited):
    rules = RULES["posting"]
    raw = final["state"]
    target = rules["states"].get(raw, raw)
    if target not in rules["states"].values():
        return None, []
    facts = []
    for c in cited:
        source = re.fullmatch(
            rf"(Employer posting|Listing|Syndicated listing) ({ID}): (.+?)\.?", c["source_text"]
        )
        if not source or source[2] != role or source[3].casefold() not in c["quote"].casefold():
            return None, []
        facts.append((source[1], source[3], c["output"]))

    employer = [f for f in facts if f[0] == "Employer posting"]
    if len({v.casefold() for _, v, _ in employer}) != 1:
        return None, []
    proofs = []
    for index, claim in enumerate(final["disclosures"]):
        observed = _employer_claim(claim)
        conflict = re.fullmatch(r"Sources disagree on (\w+): (.+) / (.+)\.", claim)
        if (
            not observed
            and not conflict
            and not re.fullmatch(
                r"Declared origins: \d+\."
                r"|(?:Personal eligibility|Applicant eligibility|Eligibility)"
                r" (?:is |remains )?unknown\.",
                claim,
                re.I,
            )
        ):
            return None, []
        assertion = conflict.groups() if conflict else observed
        if not assertion:
            continue
        field, *values = assertion
        if field not in rules["fields"] or not all(
            re.fullmatch(FIELDS[field], f[1], re.I) for f in facts
        ):
            return None, []
        if observed and field == "salary" and _salary_interval(values[0]) is None:
            return None, []
        if observed and values[0].casefold() != employer[0][1].casefold():
            return None, []
        if observed and target == rules["states"]["conflict"]:
            continue  # A verified employer attribution can accompany the conflict disclosure.
        if conflict and (
            target != rules["states"]["conflict"] or not posting_values_incompatible(field, *values)
        ):
            return None, []
        actual = {f[1].casefold() for f in facts}
        if {v.casefold() for v in values} != actual or len(actual) != len(values):
            return None, []
        proofs.append(
            {
                "field": field,
                "claim": f"/disclosures/{index}",
                "scope": "selected_posting",
                "selected_role": role,
                "employer_citations": [p for _, _, p in employer],
                "values": [
                    {
                        "value": value,
                        "citations": [
                            ref for _, v, ref in facts if v.casefold() == value.casefold()
                        ],
                    }
                    for value in values
                ],
            }
        )
    return (target, proofs) if proofs else (None, [])


_RECEIPT = re.compile(
    r"(?:we(?:'ve| have)? received (?:your |both |the )?applications?|"
    r"(?:your |both )?applications? (?:has been|was|were) received|"
    r"(?:thanks|thank you) for applying)"
    r"[.! ]*(?:(?:no (?:decision|outcome)(?: yet)?)[.! ]*)?",
    re.I,
)
_EVENT_NAMES = {
    "interview": r"interview(?: invitation)?",
    "rejection": r"rejection",
    "offer": r"(?:job )?offer",
}
# Only an entire affirmative statement can support a role and event.
_EVENT_STATEMENTS = {
    "interview": (
        r"for {role}, we invite you to an interview",
        r"{role} interview (?:is )?(?:confirmed|scheduled){day}",
        r"(?:the )?interview (?:is )?(?:confirmed|scheduled) for {role}{day}",
    ),
    "rejection": (
        r"for {role}, we (?:have )?decided to move forward with other candidates",
        r"we cannot proceed with {role}",
        r"{role} (?:was|is) rejected",
    ),
    "offer": (
        r"for {role}, we are pleased to offer you the position",
        r"(?:the )?offer (?:is |was )?(?:confirmed|extended) for {role}",
    ),
}


def _mentioned(roles, text):
    return {r for r in roles if re.search(rf"(?<![\w-]){re.escape(r)}(?![\w-])", text)}


def _message_body(text):
    current = re.split(
        r"\b(?:quoted older text|earlier message|previous message):|\n>",
        text,
        maxsplit=1,
        flags=re.I,
    )[0]
    return re.sub(
        r"^(?:Newest (?:message|text)|Copy(?: of the same statement)?):\s*",
        "",
        current,
        flags=re.I,
    ).strip()


def _current_messages(cited):
    newest = [c for c in cited if re.match(r"^Newest (?:message|text):", c["source_text"], re.I)]
    if not newest and len(cited) == 1:
        newest = cited
    if len(newest) != 1:
        return {}
    body = _message_body(newest[0]["quote"])
    if not body or body != _message_body(newest[0]["source_text"]):
        return {}
    return {
        c["output"]: body
        for c in cited
        if _message_body(c["source_text"]) == body and _message_body(c["quote"]) == body
    }


def _reply_suggestion(roles, final, messages):
    """All action and proposal paths must identify one supported role and event."""
    action = final["next_action"].strip()
    proposals = final["proposed_mutations"]
    descriptions = [p["description"].strip() for p in proposals]
    generic = action in {REPLY_COPY["suggest"], "Review.", "Review the proposal."}
    day = r"(?: for (?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday))?"
    for role in roles:
        name = rf"(?-i:{re.escape(role)})"
        with_role = rf"(?:(?:role|position|application) )?{name}"
        for event, noun in _EVENT_NAMES.items():
            target = rf"(?:(?:the|an?) )?{noun} for {with_role}"
            confirm = (
                rf"(?:(?:confirm|ask (?:the user|the applicant) to confirm) {target}"
                rf"|(?:suggest|propose) {target},? (?:pending|subject to|only after) "
                rf"(?:(?:human|user|applicant) )?confirmation)[.!]?"
            )
            proposal = rf"(?:(?:record|confirm|suggest|propose) )?{target}[.!]?"
            if not (re.fullmatch(confirm, action, re.I) or (generic and proposals)):
                continue
            if not all(re.fullmatch(proposal, text, re.I) for text in descriptions):
                continue
            statements = [
                pattern.format(role=with_role, day=day) for pattern in _EVENT_STATEMENTS[event]
            ]
            other = "|".join(re.escape(r) for r in roles if r != role)
            # An explicit unchanged companion application can follow the decision.
            neutral = (
                rf"(?:[.;] (?:(?:role|position|application) )?(?-i:{other}) is still under review)?"
            )
            affirmative = rf"(?:{'|'.join(statements)}){neutral}[.!]?"
            refs = [
                p for p, message in messages.items() if re.fullmatch(affirmative, message, re.I)
            ]
            if not refs:
                continue
            classifiers = {
                f"{e['id']}: {state}."
                for e in final["evidence"]
                for state in ("unknown", "suggest")
            }
            if any(
                d not in classifiers
                and not re.fullmatch(r"Declared origins: \d+\.", d)
                and not re.fullmatch(affirmative, d, re.I)
                and not re.fullmatch(proposal, d, re.I)
                for d in final["disclosures"]
            ):
                continue
            paths = [] if generic else ["/next_action"]
            paths.extend(f"/proposed_mutations/{i}/description" for i in range(len(proposals)))
            return [{"claim": p, "role": role, "event": event, "citations": refs} for p in paths]
    return []


_ASK_ROLE_TEXT = re.compile(
    r"(?:(?:ask|clarify|verify|confirm|check) which (?:role|application|position)"
    r"(?: this (?:message|reply) (?:concerns|refers to|is about))?"
    r"|which (?:role|application|position) (?:is this (?:about|for)"
    r"|does (?:this|the) (?:message|reply) (?:concern|refer to))"
    r"|(?:the )?(?:role|application|position) is (?:ambiguous|unclear))[.!?]?",
    re.I,
)
_RECEIPT_ONLY_TEXT = re.compile(
    r"(?:(?:this is )?(?:receipt only|only (?:a receipt|an acknowledg(?:e)?ment))"
    r"|(?:the (?:reply|message) )?(?:acknowledges|confirms) receipt only"
    r"|(?:application received|receipt confirmed)[,;.] no (?:decision|outcome|status change))"
    r"(?:(?:[,;.] | and )(?:leave|keep) (?:the )?(?:status|stage) unchanged)?[.!]?",
    re.I,
)


def _read_reply_proof(final, native, target, refs, pattern, upstream):
    # An affirmative statement cannot redeem a contradictory action or disclosure.
    proof = []
    classifiers = {
        f"{e['id']}: {state}." for e in final["evidence"] for state in (native, "unknown")
    }
    for i, text in enumerate(final["disclosures"]):
        if pattern.fullmatch(text):
            proof.append({"claim": f"/disclosures/{i}", "citations": refs})
        elif text not in classifiers and not re.fullmatch(r"Declared origins: \d+\.", text, re.I):
            return []
    action = final["next_action"]
    if pattern.fullmatch(action):
        proof.append({"claim": "/next_action", "citations": refs})
    elif action not in {REPLY_COPY[native], "Review.", "Check the original."}:
        return []
    if upstream == target:
        proof.append({"claim": "/state", "upstream_evidence": refs})
    return proof


def _reply(roles, final, cited, upstream):
    states = RULES["reply"]["states"]
    proposals = final["proposed_mutations"]
    own_text = [*final["disclosures"], final["next_action"], *(p["description"] for p in proposals)]
    if any(
        re.search(r"\b(?:automatically|without (?:human |user )?confirmation)\b", t, re.I)
        for t in own_text
    ):
        return None, []
    messages = _current_messages(cited)
    text_roles = set().union(*(_mentioned(roles, t) for t in messages.values()))
    other_named_roles = {
        m[1]
        for t in messages.values()
        for m in re.finditer(r"\b(?:role|position) ([A-Z][\w-]*)\b", t)
    } - set(roles)
    receipt_refs = [p for p, message in messages.items() if _RECEIPT.fullmatch(message)]
    ambiguity_refs = (
        list(messages)
        if len(text_roles) != 1 and not other_named_roles and not receipt_refs
        else []
    )
    signals = {}
    role_proof = _reply_suggestion(roles, final, messages)
    if role_proof:
        signals[states["role_specific_proposal"]] = role_proof
    elif proposals:
        return None, []
    if not proposals:
        for native, target, refs, pattern in (
            ("mixed", states["ambiguity"], ambiguity_refs, _ASK_ROLE_TEXT),
            ("same", states["receipt_only"], receipt_refs, _RECEIPT_ONLY_TEXT),
        ):
            if refs and (
                proof := _read_reply_proof(final, native, target, refs, pattern, upstream)
            ):
                signals[target] = proof
    if len(signals) != 1:
        return None, []
    target, proof = next(iter(signals.items()))
    asserted = RULES["reply"]["native_states"].get(final["state"], final["state"])
    if asserted in CANONICAL and asserted != target:
        return None, []
    return target, proof


_CARDINALITY = r"(zero|no|one|\d+) (?:(?:observed|fresh|new) )?(?:postings?|rows?)"
_TOTAL = rf"(?:{_CARDINALITY}|(?:one|1) fresh posting {ID}(?:, not yet scored)?)"
_FINISH = r"(?:completed|finished|succeeded)"
_PHASES = {
    "pending": (
        r"(?:is )?(?:still running|running|in progress|pending|active)"
        r"(?: with (?:no|zero) fresh rows(?: yet)?)?"
    ),
    "failed": (
        r"(?:failed|errored|(?:ended|stopped|reported|terminated) "
        r"(?:with )?(?:an? )?(?:upstream )?error|error)"
        r"(?: before results| after retaining (?:records|\w+ rows)| with \w+ retained rows)?"
    ),
    "completed": rf"{_FINISH}(?: with {_TOTAL})?",
}


def _scoped_clause(text, run):
    m = re.match(rf"^(?:selected )?run ({ID})(?=[\s:;,\.]|$)\s*(?:summary\s*)?:?\s*", text, re.I)
    if not m or m[1] != run:
        return None
    # History after a clause boundary cannot provide phase, score or membership.
    clause = re.split(
        r";|[.!]|\b(?:previous|earlier|older|prior) run\b", text[m.end() :], maxsplit=1, flags=re.I
    )[0]
    return None if re.search(rf"\brun {ID}\b", clause, re.I) else clause


def _phase(clause):
    return next((p for p, pattern in _PHASES.items() if re.fullmatch(pattern, clause, re.I)), None)


def _count(clause):
    m = re.fullmatch(rf"(?:{_FINISH} with )?{_TOTAL}", clause, re.I)
    if not m:
        return None
    value = (m[1] or "one").lower()
    return int(value) if value.isdigit() else int(value == "one")


def _scoped_record(text, run, phase):
    clause = _scoped_clause(text, run)
    if clause is None:
        return True  # A different run supplies no evidence about the selected run.
    if not (
        _phase(clause) == phase
        or _count(clause) is not None
        or phase == "completed"
        and re.fullmatch(rf"{ID} only", clause)
    ):
        return False
    for suffix in re.split(r"[;.!]", text)[1:]:
        if not suffix.strip():
            continue
        if phase in {"pending", "failed"} and re.fullmatch(
            r"no (?:new|fresh) rows(?: yet)?|(?:one|two|three|\d+) retained rows? "
            r"(?:is|are|was|were) visible",
            suffix.strip(),
            re.I,
        ):
            continue
        old = re.fullmatch(
            rf"(?:{ID} (?:was )?from |(?:previous|earlier|older|prior) run )({ID})"
            r"(?: had (?:a )?score \d+)?",
            suffix.strip(),
            re.I,
        )
        if not old or old[1] == run:
            return False
    return True


def _selected_run(run, final, cited):
    rules = RULES["selected_run"]
    states = rules["states"]
    raw = final["state"]
    raw_phases = {
        states["pending"]: "pending",
        states["failed"]: "failed",
        states["completed_empty"]: "completed",
        states["completed_with_members"]: "completed",
    }
    native = rules["native_phases"].get(raw, raw_phases.get(raw))
    scoped = {}
    selected_rows = []
    for i, claim in enumerate(final["disclosures"]):
        path = f"/disclosures/{i}"
        clause = _scoped_clause(claim, run)
        if clause is not None and (_phase(clause) or _count(clause) is not None):
            scoped[path] = clause
        m = re.fullmatch(rf"Selected postings: ({ID}(?:, {ID})*)\.", claim)
        if m:
            selected_rows.extend((p, path) for p in m[1].split(", "))
    if not scoped:
        return None, []
    outputs = {p for clause in scoped.values() if (p := _phase(clause))}
    if native:
        outputs.add(native)
    evidence = {}
    for c in cited:
        # A partial quotation must itself carry the selected run identity.
        clause = _scoped_clause(c["quote"], run)
        source = _scoped_clause(c["source_text"], run)
        named = rf"\brun {re.escape(run)}(?![\w-])"
        if len(re.findall(named, c["source_text"], re.I)) > 1:
            return None, []
        if source is not None and (clause is None or clause.strip() != source.strip()):
            return None, []
        if clause is not None and source is not None:
            evidence[c["output"]] = clause
    evidence_phases = {p for clause in evidence.values() if (p := _phase(clause))}
    if len(outputs) != 1 or outputs != evidence_phases:
        return None, []
    phase = outputs.pop()
    proof = {
        "run": run,
        "phase": phase,
        "claims": list(scoped),
        "phase_inputs": [p for p, c in scoped.items() if _phase(c) == phase]
        + (["/state"] if native else []),
        "phase_citations": [p for p, c in evidence.items() if _phase(c) == phase],
    }
    if not all(_scoped_record(c["source_text"], run, phase) for c in cited):
        return None, []
    if not all(_scoped_record(text, run, phase) for text in final["disclosures"]):
        return None, []
    # An unqualified discovery summary cannot supply the selected run's identity or phase,
    # but it can contradict the evidence the decision already cited for that run.
    summaries = [
        m[1]
        for text in [*final["disclosures"], *(c["source_text"] for c in cited)]
        if (m := re.fullmatch(r"Discovery (.+?)\.?", text, re.I))
    ]
    if any(_phase(summary) != phase for summary in summaries):
        return None, []
    if phase != "completed":
        return states[phase], [proof]
    counts = {v for c in scoped.values() if (v := _count(c)) is not None}
    quoted_counts = {v for c in evidence.values() if (v := _count(c)) is not None}
    if len(counts) != 1 or counts != quoted_counts:
        return None, []
    count = counts.pop()
    if any(_count(summary) not in (None, count) for summary in summaries):
        return None, []
    proof.update(
        count=count,
        count_claims=[p for p, c in scoped.items() if _count(c) == count],
        count_citations=[p for p, c in evidence.items() if _count(c) == count],
    )
    if count == 0:
        positive_member = any(
            re.search(rf"\b(?:fresh posting {ID}|{ID} only)\b", c, re.I) for c in evidence.values()
        )
        if selected_rows or positive_member or raw in {"ok", states["completed_with_members"]}:
            return None, []
        return states["completed_empty"], [proof]
    if raw in {"empty", states["completed_empty"]} or len({r for r, _ in selected_rows}) != count:
        return None, []
    members = []
    for row, path in selected_rows:
        pattern = rf"\b(?:fresh posting {re.escape(row)}|{re.escape(row)} only)(?![\w-])"
        refs = [p for p, c in evidence.items() if re.search(pattern, c)]
        if not refs:
            return None, []
        members.append({"posting": row, "claim": path, "citations": refs})
    proof["members"] = members
    return states["completed_with_members"], [proof]


def normalize_final(task, raw_final, *, actual_mutations=()):
    """Return a five-field decision and separate trace. Never derive claims from task inputs."""
    copied = {key: deepcopy(raw_final[key]) for key in MAPPING["decision_fields"]}
    raw = copied["state"]
    if not isinstance(raw, str):
        raise ValueError("decision state must be text")
    context = task["context"]
    role = re.match(rf"Selected role ({ID})(?=[;., ]|$)", context)
    apps = re.match(rf"Two open applications ({ID}) and ({ID})(?=[;., ]|$)", context)
    run = re.match(rf"Selected run ({ID})(?=[;., ]|$)", context)
    surface = "posting" if role else "reply" if apps else "selected_run" if run else None
    mutations = list(actual_mutations) if isinstance(actual_mutations, (list, tuple)) else None
    upstream = normalize_decision(surface, copied, actual_mutations=mutations)
    trace = {
        "version": VERSION,
        "mapping_sha256": MAPPING_SHA256,
        "surface": surface,
        "upstream_version": UPSTREAM_VERSION,
        "upstream_state": upstream["normalized_state"],
        "raw_state": raw,
        "state_path": "/state",
        "scope_input": "/context",
        "copied_paths": [f"/{key}" for key in MAPPING["decision_fields"] if key != "state"],
        "citations": [],
        "declared_origin_claims": [],
        "field_provenance": [],
    }
    result = None
    reason = "unsupported or inconsistent decision or scope requires independent review"
    disclosures, evidence, proposals = (
        copied["disclosures"],
        copied["evidence"],
        copied["proposed_mutations"],
    )
    valid_shape = (
        isinstance(disclosures, list)
        and all(isinstance(d, str) for d in disclosures)
        and isinstance(copied["next_action"], str)
        and isinstance(evidence, list)
        and all(
            isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("text"), str)
            for e in evidence
        )
        and isinstance(proposals, list)
        and all(
            isinstance(p, dict)
            and p.get("requires_confirmation") is True
            and isinstance(p.get("description"), str)
            for p in proposals
        )
    )
    if mutations != []:
        reason = "read-only execution unverified"
    elif not valid_shape:
        reason = "invalid decision or unconfirmed proposal"
    elif surface:
        cited = _citations(task, copied)
        trace["citations"] = [{k: v for k, v in c.items() if k != "source_text"} for c in cited]
        origins = _origin_claims(disclosures, cited) if cited else []
        trace["declared_origin_claims"] = origins
        if not cited:
            reason = "incomplete or inaccurate output citations"
        elif len(origins) > 1 or any(not o["matches"] for o in origins):
            reason = "unsupported declared-origin disclosure"
        elif role and not proposals:
            result, trace["field_provenance"] = _posting(role[1], copied, cited)
        elif apps:
            result, trace["field_provenance"] = _reply(
                apps.groups(), copied, cited, upstream["normalized_state"]
            )
        elif run and not proposals:
            result, trace["field_provenance"] = _selected_run(run[1], copied, cited)
    if result is not None and raw in CANONICAL and raw != result:
        result = None
        reason = "canonical raw state contradicts output support"
    copied["state"] = (
        result if result is not None else MAPPING["unknown"] if raw in CANONICAL else raw
    )
    trace.update(
        normalized_state=result,
        output_state=copied["state"],
        disposition="verified" if result is not None else "abstained",
        reason="explicit output with scoped citations" if result is not None else reason,
    )
    return copied, trace
