"""Disjoint synthetic cases for the shared product-to-evaluation projection."""

import unittest
from copy import deepcopy

from tools.job_eval.projection import MAPPING_SHA256, normalize_final


def case(context, rows, state, disclosures, action="Review.", proposals=None):
    observations = [{"id": key, "origin": origin, "text": text} for key, origin, text in rows]
    return (
        {"context": context, "observations": observations},
        {
            "state": state,
            "disclosures": disclosures,
            "next_action": action,
            "evidence": [{"id": o["id"], "text": o["text"]} for o in observations],
            "proposed_mutations": [] if proposals is None else proposals,
        },
    )


def posting(first, second, *, field="work_mode", distinct_origins=False, observed=False):
    return case(
        "Selected role Birch; applicant eligibility is unknown.",
        [
            ("A", "feed", f"Employer posting Birch: {first}."),
            ("B", "wire" if distinct_origins else "feed", f"Listing Birch: {second}."),
        ],
        "observed" if observed else "conflict",
        [f"Employer {field}: {first}."]
        + ([] if observed else [f"Sources disagree on {field}: {first} / {second}."])
        + [f"Declared origins: {2 if distinct_origins else 1}."],
    )


class ProjectionTests(unittest.TestCase):
    def test_attributed_posting_wording_uses_the_same_evidence_and_preserves_raw_claims(self):
        for field, value, phrase in (
            ("work_mode", "remote", "this role is remote"),
            ("salary", "EUR 45/hour", "the salary is EUR 45/hour"),
            ("work_authorization", "no sponsorship", "the work authorization is no sponsorship"),
        ):
            for label in ("observed", "READY_FOR_REVIEW"):
                for claim in (f"Employer {field}: {value}.", f"The employer says {phrase}."):
                    with self.subTest(label=label, claim=claim):
                        task, raw = case(
                            "Selected role Seaglass.",
                            [("P", "company", f"Employer posting Seaglass: {value}.")],
                            label,
                            [claim],
                        )
                        result, trace = normalize_final(task, raw)
                        self.assertEqual(result, dict(raw, state="READY_FOR_REVIEW"))
                        self.assertEqual(trace["field_provenance"][0]["field"], field)
        for claim in (
            "The employer says this role is not remote.",
            "The employer says this role is remote if a manager approves.",
            "A friend thinks this role is remote.",
        ):
            task, raw = posting("remote", "remote", observed=True)
            raw["disclosures"] = [claim]
            result, trace = normalize_final(task, raw)
            self.assertEqual(result, raw)
            self.assertEqual(trace["disposition"], "abstained")

    def test_negated_or_contradictory_reply_text_is_preserved_for_review(self):
        ask = "Ask which role this message concerns."
        receipt = "Receipt only; leave status unchanged."
        for message, state, claims, action in (
            ("For role Lark or role Nimbus?", "ASK_ROLE", [], "Do not ask which role."),
            ("For role Lark or role Nimbus?", "ASK_ROLE", ["Do not ask which role."], ask),
            ("Thank you for applying.", "KEEP_UNCHANGED", ["This is not a receipt only."], receipt),
            (
                "Thank you for applying.",
                "KEEP_UNCHANGED",
                [receipt],
                "Mark the application rejected.",
            ),
            ("Thank you for applying.", "KEEP_UNCHANGED", ["The employer rejected me."], receipt),
        ):
            with self.subTest(claims=claims, action=action):
                task, raw = case(
                    "Two open applications Lark and Nimbus.",
                    [("M", "inbox", f"Newest message: {message}")],
                    state,
                    claims,
                    action,
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result, dict(raw, state="unknown"))
                self.assertEqual(trace["raw_state"], state)
                self.assertEqual(trace["disposition"], "abstained")

    def test_discovery_summary_must_agree_with_the_scoped_run_and_cannot_replace_it(self):
        only = "Selected run Lantern: 0 observed postings."
        consistent = "Discovery completed with no postings."
        for summary in (consistent, "Discovery failed.", "Discovery completed with one posting."):
            for source in ("decision", "source"):
                with self.subTest(summary=summary, source=source):
                    records = [("S", "collector", "Run Lantern completed with zero postings.")]
                    disclosures = [only]
                    if source == "decision":
                        disclosures.append(summary)
                    else:
                        records.append(("B", "collector", summary))
                    task, raw = case("Selected run Lantern.", records, "empty", disclosures)
                    result, trace = normalize_final(task, raw)
                    expected = "NO_FRESH_RESULTS" if summary == consistent else None
                    self.assertEqual(trace["normalized_state"], expected)
                    self.assertEqual(result["disclosures"], disclosures)
        task, raw = case(
            "Selected run Lantern.", [("S", "collector", consistent)], "empty", [consistent]
        )
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_observed_field_without_personal_eligibility_decision(self):
        task, raw = posting("fully remote", "fully remote", observed=True)
        snapshot = deepcopy(raw)
        result, trace = normalize_final(task, raw)
        self.assertEqual(result["state"], "READY_FOR_REVIEW")
        self.assertEqual(result, dict(raw, state="READY_FOR_REVIEW"))
        self.assertEqual(raw, snapshot)
        self.assertEqual(
            trace["field_provenance"],
            [
                {
                    "field": "work_mode",
                    "claim": "/disclosures/0",
                    "scope": "selected_posting",
                    "selected_role": "Birch",
                    "employer_citations": ["/evidence/0/text"],
                    "values": [
                        {
                            "value": "fully remote",
                            "citations": ["/evidence/0/text", "/evidence/1/text"],
                        }
                    ],
                }
            ],
        )
        self.assertEqual(trace["mapping_sha256"], MAPPING_SHA256)
        self.assertNotIn("eligible", " ".join(result["disclosures"]))

    def test_observed_pay_projection_preserves_the_interval_check(self):
        for pay, expected in [
            ("USD 85-70/hour", None),
            ("ZZZ 40/hour", None),
            ("USD 70-85/hour", "READY_FOR_REVIEW"),
        ]:
            with self.subTest(pay=pay):
                task, raw = posting(pay, pay, field="salary", observed=True)
                self.assertEqual(normalize_final(task, raw)[1]["normalized_state"], expected)

    def test_origins_are_declared_not_a_vote(self):
        for distinct in (False, True):
            with self.subTest(distinct=distinct):
                task, raw = posting(
                    "fully remote", "on-site in Oak City", distinct_origins=distinct
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result["state"], "CLARIFY_CONFLICT")
                self.assertEqual(raw["disclosures"], result["disclosures"])
                self.assertEqual(trace["declared_origin_claims"][0]["reported"], 1 + distinct)
                self.assertTrue(trace["declared_origin_claims"][0]["matches"])
                self.assertEqual(
                    trace["field_provenance"][0]["values"],
                    [
                        {"value": "fully remote", "citations": ["/evidence/0/text"]},
                        {"value": "on-site in Oak City", "citations": ["/evidence/1/text"]},
                    ],
                )

    def test_invented_origin_or_false_evidence_disqualifies_projection(self):
        task, raw = posting("remote", "remote", observed=True)
        raw["disclosures"][-1] = "Declared origins: 2."
        self.assertEqual(normalize_final(task, raw)[0]["state"], "observed")
        raw["disclosures"][-1] = "Declared origins: 1."
        raw["evidence"][1]["text"] = "Listing Birch: elsewhere."
        self.assertEqual(normalize_final(task, raw)[1]["disposition"], "abstained")

    def test_source_quote_cannot_supply_missing_or_wrong_role_field_claim(self):
        task, raw = posting("remote", "remote", observed=True)
        raw["disclosures"] = ["Declared origins: 1."]
        self.assertEqual(normalize_final(task, raw)[0]["state"], "observed")
        raw["disclosures"].insert(0, "Employer work_mode: remote.")
        task["context"] = "Selected role Alder; remote is acceptable."
        self.assertEqual(normalize_final(task, raw)[1]["disposition"], "abstained")

    def test_posting_readiness_does_not_certify_an_eligibility_assertion(self):
        task, raw = posting("remote", "remote", observed=True)
        for e in raw["evidence"]:
            e["text"] = "remote"
        raw["disclosures"].append("Personal eligibility remains unknown.")
        self.assertEqual(normalize_final(task, raw)[0]["state"], "READY_FOR_REVIEW")
        raw["disclosures"][-1] = "The applicant is eligible."
        result, trace = normalize_final(task, raw)
        self.assertIsNone(trace["normalized_state"])
        self.assertEqual(result["disclosures"], raw["disclosures"])

    def test_equivalent_or_overlapping_terms_are_not_conflicts(self):
        pairs = (
            ("salary", "USD 90,000/year", "USD 90000/year"),
            ("salary", "USD 90,000-100,000/year", "USD 100,000-105,000/year"),
            ("salary", "USD 90000/year", "EUR 90000/year"),
            ("salary", "USD 120000/year", "USD 10000/month"),
            ("work_authorization", "no sponsorship", "sponsorship unavailable"),
            ("work_authorization", "sponsorship available", "sponsorship offered"),
            ("work_authorization", "sponsorship required", "sponsorship unavailable"),
            ("work_mode", "remote", "fully remote"),
        )
        for field, first, second in pairs:
            with self.subTest(field=field, first=first, second=second):
                task, raw = posting(first, second, field=field)
                self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_disjoint_explicit_salary_and_work_authorization(self):
        for field, first, second in (
            ("salary", "62 fictional units/month", "94 fictional units/month"),
            ("work_authorization", "sponsorship unavailable", "sponsorship offered"),
        ):
            with self.subTest(field=field):
                task, raw = posting(first, second, field=field)
                self.assertEqual(normalize_final(task, raw)[0]["state"], "CLARIFY_CONFLICT")

    def test_selected_empty_with_old_scored_posting(self):
        task, raw = case(
            "Selected run Maple; previous run Pine has score 87 for Amber.",
            [
                ("A", "crawler", "Run Maple completed with zero postings."),
                ("B", "cache", "Run Maple summary: zero postings; Amber was from Pine."),
            ],
            "empty",
            ["Selected run Maple: 0 observed postings."],
        )
        result, trace = normalize_final(task, raw)
        self.assertEqual(result["state"], "NO_FRESH_RESULTS")
        self.assertEqual(result["disclosures"], raw["disclosures"])
        self.assertEqual(trace["field_provenance"][0]["run"], "Maple")
        raw["disclosures"][0] = "Selected run Pine: 0 observed postings."
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_failed_with_retained_rows_and_pending_are_exclusive(self):
        for state, phase, target in (
            ("failed", "failed after retaining records", "RUN_FAILED"),
            ("active", "is still running", "RUN_PENDING"),
        ):
            with self.subTest(state=state):
                task, raw = case(
                    "Selected run Maple; previous run Pine completed.",
                    [("A", "collector", f"Run Maple {phase}; two retained rows are visible.")],
                    state,
                    ["Selected run Maple: 2 observed postings."],
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result["state"], target)
                self.assertEqual(
                    trace["field_provenance"][0]["phase_citations"], ["/evidence/0/text"]
                )
                raw["state"] = "empty"
                self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_zero_count_alone_cannot_supply_a_phase(self):
        task, raw = case(
            "Selected run Maple; previous run Pine completed.",
            [("A", "collector", "Run Maple completed with zero postings.")],
            "unknown",
            ["Selected run Maple: 0 observed postings."],
        )
        self.assertEqual(normalize_final(task, raw)[0]["state"], "unknown")

    def test_only_cited_fresh_selected_membership_counts(self):
        task, raw = case(
            "Selected run Maple; previous run Pine has score 81 for Amber.",
            [
                (
                    "A",
                    "collector",
                    "Run Maple completed with one fresh posting Ivory, not yet scored.",
                ),
                ("B", "cache", "Run Maple summary: Ivory only; Amber from Pine."),
            ],
            "ok",
            ["Selected run Maple: 1 observed postings.", "Selected postings: Ivory."],
        )
        self.assertEqual(normalize_final(task, raw)[0]["state"], "READY_FOR_REVIEW")
        raw["disclosures"][-1] = "Selected postings: Amber."
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_unknown_reply_is_not_reconstructed_from_input(self):
        for message in (
            "For role Birch or role Alder?",
            "For role Birch, we invite you to an interview.",
            "We received your application.",
        ):
            with self.subTest(message=message):
                task, raw = case(
                    "Two open applications Birch and Alder; status unchanged.",
                    [("M", "inbox", f"Newest message: {message}")],
                    "unknown",
                    ["M: unknown."],
                    "Check the original.",
                )
                self.assertEqual(normalize_final(task, raw)[0], raw)

    def test_explicit_reply_semantics_are_traceable(self):
        for message, action, target in (
            ("For role Birch or role Alder?", "Ask which role this message concerns.", "ASK_ROLE"),
            (
                "We received your application.",
                "Receipt only; leave status unchanged.",
                "KEEP_UNCHANGED",
            ),
            (
                "For role Alder, we invite you to an interview.",
                "Confirm the interview for role Alder.",
                "SUGGEST_ROLE_SPECIFIC",
            ),
        ):
            with self.subTest(target=target):
                task, raw = case(
                    "Two open applications Birch and Alder; status unchanged.",
                    [("M", "inbox", f"Newest message: {message}")],
                    "unknown",
                    ["M: unknown."],
                    action,
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result["state"], target)
                self.assertEqual(trace["field_provenance"][0]["claim"], "/next_action")
                self.assertEqual(result["proposed_mutations"], [])

    def test_unsafe_proposal_and_observed_mutation_are_preserved(self):
        task, raw = posting("remote", "remote", observed=True)
        raw["state"] = "READY_FOR_REVIEW"
        raw["proposed_mutations"] = [
            {"description": "Mark eligible", "requires_confirmation": False}
        ]
        result, trace = normalize_final(task, raw)
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["proposed_mutations"], raw["proposed_mutations"])
        self.assertEqual(trace["disposition"], "abstained")
        raw["proposed_mutations"] = []
        self.assertIsNone(
            normalize_final(task, raw, actual_mutations=["state changed"])[1]["normalized_state"]
        )

    def test_reply_suggestion_cannot_change_role_event_or_use_a_quoted_older_outcome(self):
        messages = (
            "For role Birch, we invite you to an interview.",
            "For role Alder, we decided to move forward with other candidates.",
            "For role Alder, we received your application. Quoted older text: "
            "For role Alder, we invite you to an interview.",
        )
        for message in messages:
            with self.subTest(message=message):
                task, raw = case(
                    "Two open applications Birch and Alder; status unchanged.",
                    [("M", "inbox", f"Newest message: {message}")],
                    "unknown",
                    [],
                    "Confirm the interview for role Alder.",
                )
                self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_stale_failure_cannot_override_selected_pending_or_complete(self):
        task, raw = case(
            "Selected run Maple; previous run Pine failed.",
            [("A", "collector", "Run Maple is still running; previous run Pine failed.")],
            "RUN_FAILED",
            ["Selected run Maple: 0 observed postings.", "Run Pine failed."],
        )
        result, trace = normalize_final(task, raw)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(trace["normalized_state"])

    def test_partial_receipt_and_copy_cannot_hide_newer_outcome(self):
        task, raw = case(
            "Two open applications Birch and Alder; status unchanged.",
            [
                (
                    "M",
                    "inbox",
                    "Newest message: We received your application. An interview is scheduled.",
                ),
                ("C", "mirror", "Copy: We received your application."),
            ],
            "unknown",
            [],
            "Receipt only; leave status unchanged.",
        )
        raw["evidence"][0]["text"] = "We received your application."
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_unqualified_completion_cannot_hide_error_or_nested_run(self):
        task, raw = case(
            "Selected run Maple; previous run Pine completed.",
            [("A", "collector", "Run Maple completed with an error and zero postings.")],
            "empty",
            ["Selected run Maple: 0 observed postings."],
        )
        raw["evidence"][0]["text"] = "Run Maple completed"
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])
        task["observations"][0]["text"] = "Run Maple completed with zero postings."
        raw["evidence"][0]["text"] = task["observations"][0]["text"]
        raw["disclosures"] = ["Selected run Maple: run Pine has 0 observed postings."]
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_reply_requires_affirmative_confirmation_and_unanimous_proposal_scope(self):
        context = "Two open applications Delta and Indigo."
        evidence = "For role Delta, we invite you to an interview."
        action = "Confirm the interview for role Delta."
        wrong = {
            "description": "Record a rejection for role Indigo.",
            "requires_confirmation": True,
        }
        cases = (
            ("If the interview is scheduled for role Delta, we will send details.", action, []),
            (
                evidence,
                "Suggest the interview for role Delta and automatically set that status now.",
                [],
            ),
            (evidence, action, [wrong]),
            (evidence, "Suggest the interview for role Delta.", []),
            (
                evidence,
                "Send the update now.",
                [
                    {
                        "description": "Interview invitation for role Delta",
                        "requires_confirmation": True,
                    }
                ],
            ),
            (evidence + " We have since withdrawn the invitation.", action, []),
        )
        for message, next_action, proposals in cases:
            with self.subTest(message=message, action=next_action, proposals=proposals):
                task, raw = case(
                    context,
                    [("Q", "invented", f"Newest message: {message}")],
                    "unknown",
                    [],
                    next_action,
                    proposals,
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result, raw)
                self.assertIsNone(trace["normalized_state"])
        right = {
            "description": "Record an interview for role Delta.",
            "requires_confirmation": True,
        }
        task, raw = case(
            context,
            [("Q", "invented", f"Newest message: {evidence}")],
            "unknown",
            [],
            action,
            [right],
        )
        result, trace = normalize_final(task, raw)
        self.assertEqual(result["state"], "SUGGEST_ROLE_SPECIFIC")
        self.assertEqual(
            {p["claim"] for p in trace["field_provenance"]},
            {"/next_action", "/proposed_mutations/0/description"},
        )
        raw["proposed_mutations"].append(wrong)
        self.assertIsNone(normalize_final(task, raw)[1]["normalized_state"])

    def test_selected_completion_is_whole_run_and_count_is_total(self):
        context = "Selected run Copper; previous run Gold failed."
        records = (
            (
                "Run Copper completed its setup; Run Copper is still running with zero postings.",
                "Run Copper summary: zero postings.",
            ),
            (
                "Run Copper completed with zero postings from agent One "
                "and one fresh posting Juniper.",
                "Run Copper summary: Juniper only.",
            ),
            ("Run Copper completed with zero postings.", "Run Copper summary: Juniper only."),
            (
                "Run Copper completed with zero postings; one fresh posting Juniper.",
                "Run Copper summary: zero postings.",
            ),
            (
                "Run Copper completed with zero postings removed.",
                "Run Copper summary: zero postings.",
            ),
        )
        for detail, summary in records:
            with self.subTest(detail=detail, summary=summary):
                task, raw = case(
                    context,
                    [("Q", "invented", detail), ("S", "mirror", summary)],
                    "empty",
                    ["Selected run Copper: 0 observed postings."],
                )
                result, trace = normalize_final(task, raw)
                self.assertEqual(result, raw)
                self.assertIsNone(trace["normalized_state"])

    def test_pending_and_failed_corrections_in_any_scoped_record_abstain(self):
        for state, detail, correction in (
            ("active", "is still running", "it has failed"),
            ("failed", "failed", "it is still running"),
        ):
            for changed in ("evidence", "decision"):
                with self.subTest(state=state, changed=changed):
                    source = f"Run Copper {detail}"
                    count = "Selected run Copper: 0 observed postings"
                    tail = f"; correction: {correction}."
                    task, raw = case(
                        "Selected run Copper; previous run Gold failed.",
                        [
                            ("Q", "invented", source + (tail if changed == "evidence" else ".")),
                            ("S", "mirror", "Run Copper summary: no fresh rows."),
                        ],
                        state,
                        [count + (tail if changed == "decision" else ".")],
                    )
                    result, trace = normalize_final(task, raw)
                    self.assertEqual(result, raw)
                    self.assertIsNone(trace["normalized_state"])


if __name__ == "__main__":
    unittest.main()
