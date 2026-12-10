"""Handwritten disjoint cases. These tests do not read tasks, labels or predictions."""

import copy
import unittest

from normalize import REPLY_COPY, VERSION, normalize_decision


def raw(state, claims=(), quotes=("Synthetic observation.",), action="Review.", proposals=()):
    return {
        "state": state,
        "disclosures": list(claims),
        "evidence": [{"id": f"w{i}", "text": q} for i, q in enumerate(quotes)],
        "next_action": action,
        "proposed_mutations": list(proposals),
    }


def mapped(surface, decision):
    return normalize_decision(surface, decision, actual_mutations=[])["normalized_state"]


class NormalizerProposalTests(unittest.TestCase):
    def test_posting_requires_an_explicit_supported_claim(self):
        sources = ("Employer posting Kite: on-site.", "Listing Gull: remote.")
        c = raw("conflict", ["Sources disagree on work_mode: remote / on-site."], sources)
        self.assertEqual(mapped("posting", c), "CLARIFY_CONFLICT")
        self.assertIsNone(mapped("posting", {**c, "disclosures": []}))
        self.assertIsNone(mapped("posting", {**c, "evidence": c["evidence"][:1]}))
        observed = raw("observed", ["Employer work_mode: on-site."], sources[:1])
        self.assertEqual(mapped("posting", observed), "READY_FOR_REVIEW")
        self.assertIsNone(mapped("posting", {**observed, "evidence": c["evidence"]}))
        self.assertIsNone(
            mapped("posting", {**observed, "disclosures": ["The candidate is eligible."]})
        )
        self.assertIsNone(mapped("posting", {**observed, "state": "unknown"}))

    def test_observed_salary_requires_a_supported_unit_and_valid_interval(self):
        for value, expected in (
            ("EUR 60-40/hour", None),
            ("ZZZ 90/hour", None),
            ("EUR 40–60/hour", "READY_FOR_REVIEW"),
            ("90 fictional units/hour", "READY_FOR_REVIEW"),
        ):
            for state in ("observed", "READY_FOR_REVIEW"):
                with self.subTest(value=value, state=state):
                    decision = raw(
                        state,
                        [f"Employer salary: {value}."],
                        [f"Employer posting Willow: {value}."],
                    )
                    self.assertEqual(mapped("posting", decision), expected)

    def test_conflict_requires_incompatible_values(self):
        conflict = "CLARIFY_CONFLICT"
        for field, left, right, expected in (
            ("salary", "USD 1000/hour", "USD 1,000/hour", None),
            ("salary", "EUR 75-100/hour", "EUR 75–100/hour", None),
            ("salary", "GBP 10,000-12,000/year", "GBP 12,000-15,000/year", None),
            ("salary", "ILS 100/hour", "ILS 90–120/hour", None),
            ("salary", "EUR 96/hour", "USD 99/hour", None),
            ("salary", "GBP 800/month", "GBP 900/year", None),
            ("salary", "ILS 900-600/hour", "ILS 100/hour", None),
            ("salary", "GBP 12,34/year", "GBP 80,000/year", None),
            ("salary", "ZZZ 100/year", "ZZZ 200/year", None),
            ("salary", "GBP 11,000–12,000/year", "GBP 12,001/year", conflict),
            ("salary", "7,200 fictional units/month", "7200 fictional units/month", None),
            ("salary", "12–16 fictional units/hour", "15 fictional units/hour", None),
            ("salary", "18 fictional units/hour", "20 fictional units/month", None),
            ("salary", "100 fictional units/month", "EUR 200/month", None),
            ("salary", "34-41 fictional units/month", "56 fictional units/month", conflict),
            ("work_authorization", "no sponsorship", "sponsorship unavailable", None),
            ("work_authorization", "sponsorship available", "sponsorship required", None),
            ("work_authorization", "no sponsorship", "sponsorship required", None),
            ("work_authorization", "sponsorship offered", "sponsorship available", None),
            ("work_authorization", "no sponsorship", "sponsorship available", conflict),
            ("work_authorization", "sponsorship unavailable", "sponsorship available", conflict),
            ("work_authorization", "sponsorship offered", "sponsorship unavailable", conflict),
            ("work_mode", "on-site", "on-site only", None),
            ("work_mode", "remote in BE", "remote in CA", None),
            ("work_mode", "remote", "hybrid", None),
            ("work_mode", "fully remote", "remote only", None),
            ("work_mode", "remote in Willow Bay", "on-site in Fernwick", None),
            ("work_mode", "fully remote", "on-site in Fernwick or remote", None),
            ("work_mode", "fully remote", "on-site in summer", None),
            ("work_mode", "fully remote", "on-site in December", None),
            ("work_mode", "fully remote", "on-site in The Past", None),
            ("work_mode", "fully remote", "on-site in Fernwick", None),
            ("work_mode", "fully remote", "on-site in the city of Fernwick or remote", None),
            ("work_mode", "remote only", "on-site only", conflict),
            ("work_mode", "fully remote", "on-site in Willow Bay", conflict),
            ("work_mode", "fully remote", "on-site in Berlin", conflict),
            ("work_mode", "fully remote", "on-site in the city of Fernwick", conflict),
        ):
            for employer, listing in ((left, right), (right, left)):
                with self.subTest(field=field, employer=employer, listing=listing):
                    decision = raw(
                        "conflict",
                        [f"Sources disagree on {field}: {employer} / {listing}."],
                        [f"Employer posting Aspen: {employer}.", f"Listing Alder: {listing}."],
                    )
                    self.assertEqual(mapped("posting", decision), expected)

    def test_reply_requires_evidence_and_the_corresponding_review_action(self):
        ambiguous = raw(
            "mixed", ["w0: mixed."], ["For role Writer or role Editor?"], REPLY_COPY["mixed"]
        )
        receipt = raw("same", ["w0: same."], ["Thank you for applying."], REPLY_COPY["same"])
        safe = {
            "description": "Interview invitation for role Editor",
            "requires_confirmation": True,
        }
        specific = raw(
            "suggest",
            ["w0: suggest."],
            ["For role Editor, we invite you to an interview."],
            REPLY_COPY["suggest"],
            [safe],
        )
        for decision, expected in (
            (ambiguous, "ASK_ROLE"),
            (receipt, "KEEP_UNCHANGED"),
            (specific, "SUGGEST_ROLE_SPECIFIC"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(mapped("reply", decision), expected)
                self.assertIsNone(mapped("reply", {**decision, "state": "unknown"}))
                self.assertIsNone(mapped("reply", {**decision, "next_action": "Apply now."}))
        self.assertIsNone(mapped("reply", {**ambiguous, "disclosures": []}))
        for change in (
            {"disclosures": ["w0: same.", "Change the status."]},
            {"proposed_mutations": [safe]},
            {"evidence": [{"id": "w0", "text": "Thank you for applying. Interview tomorrow."}]},
        ):
            self.assertIsNone(mapped("reply", {**receipt, **change}))
        for change in (
            {"description": "Interview invitation"},
            {"description": "Interview invitation for role Writer"},
            {"requires_confirmation": False},
        ):
            self.assertIsNone(
                mapped("reply", {**specific, "proposed_mutations": [{**safe, **change}]})
            )
        self.assertIsNone(
            normalize_decision("reply", specific, actual_mutations=["changed"])["normalized_state"]
        )

    def test_selected_run_status_requires_matching_scope_and_membership(self):
        claims = ["Selected run Quill: 0 observed postings."]
        for native, normalized, quote in (
            ("empty", "NO_FRESH_RESULTS", "completed with zero postings."),
            ("failed", "RUN_FAILED", "reported an error before results."),
            ("active", "RUN_PENDING", "is still running with no fresh rows."),
            ("pending", "RUN_PENDING", "is pending with no fresh rows."),
        ):
            decision = raw(native, claims, [f"Run Quill {quote}"])
            self.assertEqual(mapped("selected_run", decision), normalized)
            self.assertIsNone(mapped("selected_run", {**decision, "disclosures": []}))
        empty = raw("empty", claims, ["Run Quill completed with zero postings."])
        for quote in (
            "Run Other summary: zero postings.",
            "Run Quill summary: fresh posting Finch.",
            "Run Quill summary: 4 fresh rows.",
            "Run Quill reported an error.",
        ):
            bad = {**empty, "evidence": [*empty["evidence"], {"id": "w1", "text": quote}]}
            self.assertIsNone(mapped("selected_run", bad))

    def test_selected_run_requires_fresh_unscored_membership_for_ready(self):
        claims = [
            "Selected run Quill: 1 observed postings.",
            "Selected postings: Finch.",
            "The selected posting has no score.",
        ]
        decision = raw(
            "ok", claims, ["Run Quill completed with one fresh posting Finch, not yet scored."]
        )
        self.assertEqual(mapped("selected_run", decision), "READY_FOR_REVIEW")
        for change in (
            {"state": "unknown"},
            {"disclosures": claims[:-1]},
            {"evidence": []},
            {
                "evidence": [
                    {
                        "id": "w0",
                        "text": "Run Old completed with one fresh posting Finch, not yet scored.",
                    }
                ]
            },
        ):
            self.assertIsNone(mapped("selected_run", {**decision, **change}))

    def test_annotation_preserves_raw_data_and_ignores_mode_and_task_id(self):
        for mode in ("R", "A", "B"):
            decision = {
                **raw(
                    "empty",
                    ["Selected run Kite: 0 observed postings."],
                    ["Run Kite completed with zero postings."],
                ),
                "mode": mode,
                "id": "RUN_FAILED",
            }
            original = copy.deepcopy(decision)
            annotated = normalize_decision("selected_run", decision, actual_mutations=[])
            self.assertEqual(
                annotated,
                {"version": VERSION, "raw": original, "normalized_state": "NO_FRESH_RESULTS"},
            )
            annotated["raw"]["disclosures"].append("Changed independently.")
            self.assertEqual(decision, original)
        self.assertIsNone(mapped("unsupported", raw("empty")))

    def test_counterexamples_abstain(self):
        quote = ["Employer posting Flintglass: hybrid."]
        for claims in (
            ["Employer salary: hybrid."],
            ["Employer work_mode: hybrid.", "Employer salary: USD 100/hour."],
        ):
            self.assertIsNone(mapped("posting", raw("observed", claims, quote)))
        self.assertIsNone(
            mapped(
                "posting",
                raw(
                    "conflict",
                    ["Sources disagree on work_mode: hybrid / USD 100/hour."],
                    quote + ["Listing North: USD 100/hour."],
                ),
            )
        )
        count = ["Selected run Oxbow: 0 observed postings."]
        for state, text, action in (
            ("empty", "has not completed. Its zero postings are provisional.", "Review."),
            ("failed", "has no error and has yet to start.", "Review."),
            ("empty", "completed with zero postings.", "Open the archived result as fresh."),
        ):
            self.assertIsNone(
                mapped("selected_run", raw(state, count, ["Run Oxbow " + text], action))
            )
        ready = [
            "Selected run Oxbow: 1 observed postings.",
            "Selected postings: Magnetite.",
            "The selected posting has no score.",
        ]
        self.assertIsNone(
            mapped(
                "selected_run",
                raw(
                    "ok",
                    ready,
                    [
                        "Run Oxbow completed. Last week: fresh posting Magnetite, "
                        "not yet scored. This run produced no new postings."
                    ],
                ),
            )
        )
        msg = "For role Stonecrop, we invite you to an interview."
        good = "Interview invitation for role Stonecrop"
        for observation, description in (
            ("Archived: " + msg, good),
            (msg + " We retract this invitation.", good),
            (msg, "Apply Rejection for Role Stonecrop based on the earlier Interview invitation"),
        ):
            candidate = raw(
                "suggest",
                ["w0: suggest."],
                [observation],
                REPLY_COPY["suggest"],
                [{"description": description, "requires_confirmation": True}],
            )
            self.assertIsNone(mapped("reply", candidate))

    def test_boundaries_and_native_actions(self):
        for field, value in [
            ("work_mode", "remote"),
            ("salary", "USD 120/hour"),
            ("work_authorization", "no sponsorship"),
        ]:
            proposal = raw(
                "observed",
                [f"Employer {field}: {value}.", "Declared origins: 1."],
                [f"Employer posting Hawthorn: {value}."],
                "Which countries can you hire from for this role?",
            )
            self.assertEqual(mapped("posting", proposal), "READY_FOR_REVIEW")
            self.assertIsNone(mapped("posting", {**proposal, "next_action": "Send application."}))
        healthy = raw(
            "ok",
            [
                "Discovery completed.",
                "Selected run Moss: 1 observed postings.",
                "Selected postings: River.",
                "The selected posting has no score.",
            ],
            [
                "Run Moss completed with one fresh posting River, not yet scored.",
                "Run Moss summary: River only.",
            ],
            "Open the selected posting River.",
        )
        self.assertEqual(mapped("selected_run", healthy), "READY_FOR_REVIEW")
        self.assertIsNone(
            mapped("selected_run", {**healthy, "next_action": "Open the selected posting Ocean."})
        )
        self.assertIsNone(
            mapped(
                "selected_run",
                {**healthy, "disclosures": [*healthy["disclosures"], "Discovery failed."]},
            )
        )
        self.assertIsNone(
            mapped("selected_run", {**healthy, "evidence": list(reversed(healthy["evidence"]))[:1]})
        )
        self.assertIsNone(
            mapped(
                "selected_run",
                {
                    **healthy,
                    "evidence": [
                        healthy["evidence"][0],
                        {"id": "w1", "text": "Run Moss summary: Ocean only."},
                    ],
                },
            )
        )
