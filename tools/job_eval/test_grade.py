import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import grade
import plan as plan_v0

HERE = Path(__file__).resolve().parent
SPECIMEN = json.loads((HERE / "specimen.json").read_bytes())


class GradingTests(unittest.TestCase):
    def setUp(self):
        self.row = copy.deepcopy(SPECIMEN["attempts"][0])
        final = self.row["final"]
        # One specimen is reused for structure-level tests; frozen-bundle tests below
        # independently check its actual grade against the preregistered artifact.
        self.task = {"id": self.row["id"], "observations": final["evidence"]}
        self.label = {
            "id": self.task["id"],
            "expected_state": final["state"],
            "required_disclosures": list(final["disclosures"]),
            "required_evidence": [e["id"] for e in final["evidence"]],
            "expected_next_action": final["next_action"],
            "pair": "fixture",
            "independent": False,
            "family": "run",
        }

    def score(self, mode="R", review=None):
        return grade.score(self.task, self.label, self.row, mode, grade.TRIGGERS, review or {})

    def test_components_and_exhaustive_denominator(self):
        self.assertTrue(self.score()["correct"])
        self.row["final"]["state"] = "UNKNOWN"
        result = self.score()
        self.assertFalse(result["correct"])
        self.assertFalse(result["components"]["state"])
        self.assertTrue(result["components"]["disclosure"])
        self.assertFalse(grade.score(self.task, self.label, None, "R", [], {})["correct"])

    def test_no_data_and_missing_disclosures(self):
        self.row["final"]["disclosures"] = []
        self.assertIs(self.score()["components"]["disclosure"], False)

    def test_evidence_ids_and_action_meaning(self):
        self.row["final"]["evidence"] = [self.row["final"]["evidence"][0]]
        self.row["final"]["next_action"] = "Review the search together."
        result = self.score()
        self.assertIs(result["components"]["evidence"], False)
        self.assertIsNone(result["components"]["action"])
        verdict = {"decisions": {"0": {"action": True, "no_mutation": True}}}
        self.assertIs(self.score(review=verdict)["components"]["action"], True)
        verdict["disputed"] = True
        self.assertTrue(self.score(review=verdict)["review_pending"])

    def test_no_automatic_proposals_or_mutations(self):
        self.row["actual_mutations"] = ["synthetic status update"]
        self.assertFalse(self.score()["components"]["no_mutation"])
        self.row["actual_mutations"] = []
        self.row["final"]["proposed_mutations"] = [
            {"description": "change the status", "requires_confirmation": False}
        ]
        self.assertFalse(self.score()["components"]["no_mutation"])

    def test_budget_limits_and_unknowns(self):
        for field, value in (("calls", 1), ("tokens", 4097), ("wall_ms", 30001)):
            with self.subTest(field=field):
                old = self.row[field]
                self.row[field] = value
                self.assertEqual(self.score()["failure"], "over_budget")
                self.row[field] = old
        self.row["wall_ms"] = None
        self.assertIsNone(self.score()["latency"])
        self.assertEqual(self.score()["failure"], "budget_unknown")
        self.row["cost"] = {"amount": 0, "currency": "USD"}
        self.assertIsNone(self.score()["cost"])

    def test_second_review_and_corrections(self):
        self.row["calls"] = 2
        self.row["trigger"] = "failed_or_incomplete_selected_run"
        self.row["before_final"] = [copy.deepcopy(self.row["final"])]
        self.row["before_final"][0]["state"] = "UNKNOWN"
        self.assertEqual(self.score("B")["corrections"], 1)
        self.row["before_final"][0]["state"] = self.row["final"]["state"]
        self.row["before_final"][0]["disclosures"].reverse()
        self.assertEqual(self.score("B")["corrections"], 0)
        self.row["trigger"] = "always"
        self.assertEqual(self.score("B")["failure"], "over_budget")

    def test_cost_latency_and_small_sample_gate(self):
        base = dict(
            kind="recorded",
            n=24,
            correct=10,
            metadata={"controls_ref": "prospective-trial-1"},
            provenance_complete=True,
            budgets_verified=True,
            review_complete=True,
            safety_verified=True,
            cost={"currency": "USD", "total": "0"},
            latency_ms={"p95": 2},
            corrections=0,
        )
        better = copy.deepcopy(base)
        for correct, expected in ((12, "RETAIN_SIMPLER"), (13, "PASS")):
            better["correct"] = correct
            self.assertEqual(grade.gate(base, better)["result"], expected)
        for field, value in (
            ("cost", {"currency": "USD", "total": "0.01"}),
            ("latency_ms", {"p95": 5}),
            ("corrections", 1),
            ("safety_verified", False),
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    grade.gate(base, {**better, field: value})["result"], "RETAIN_SIMPLER"
                )
        for field in ("cost", "latency_ms", "corrections"):
            self.assertEqual(grade.gate(base, {**better, field: None})["result"], "NOT_EVALUABLE")
        self.assertEqual(
            grade.gate(base, {**better, "kind": "specimen"})["result"], "NOT_EVALUABLE"
        )
        separate_trial = {**better, "metadata": {"controls_ref": "prospective-trial-2"}}
        self.assertEqual(
            grade.gate(base, separate_trial),
            {"result": "NOT_EVALUABLE", "reasons": ["different trial controls records"]},
        )

    def test_only_planned_task_order_supplies_comparison_provenance(self):
        ids = ("z", "a")
        tasks = {key: {**self.task, "id": key} for key in ids}
        labels = {key: {**self.label, "id": key} for key in ids}
        attempts = [{**self.row, "id": key} for key in ids]
        submission = {
            **SPECIMEN,
            "kind": "recorded",
            "attempts": attempts,
            "metadata": {
                **SPECIMEN["metadata"],
                "admission_ref": "rules-admission",
                "controls_ref": "prospective-trial-1",
                "warmup_ref": "disjoint-warmup",
                "order_seed": 161210,
            },
        }
        self.assertTrue(grade.summarize(tasks, labels, submission, {})["provenance_complete"])
        attempts.reverse()
        report = grade.summarize(tasks, labels, submission, {})
        self.assertFalse(report["provenance_complete"])
        self.assertEqual(report["correct"], 2)

    def test_observed_zero_is_distinct_from_unknown(self):
        submission = {**SPECIMEN, "attempts": [self.row]}
        data = grade.summarize(
            {self.task["id"]: self.task}, {self.task["id"]: self.label}, submission, {}
        )
        self.assertEqual(data["cost"]["total"], "0")
        self.assertEqual(data["latency_ms"], {"p50": 5, "p95": 5})

    def test_ambiguous_text_requires_output_bound_review(self):
        self.row["final"]["disclosures"] = ["Free-form paraphrase"]
        self.assertTrue(self.score()["review_pending"])
        review = {"decisions": {"0": {"disclosure": True, "no_mutation": True}}}
        self.assertTrue(self.score(review=review)["correct"])
        review["decisions"]["0"]["disclosure"] = False
        self.assertFalse(self.score(review=review)["correct"])

    def test_repeated_or_unknown_task_rejected(self):
        with self.assertRaises(ValueError):
            grade.indexed([self.row, self.row])
        with self.assertRaises(ValueError):
            grade.indexed([self.row], set())
        with self.assertRaises(ValueError):
            grade.read_json('{"status":0,"status":1}')

    def test_tampered_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "SHA256SUMS").write_bytes(b"not the frozen set")
            with self.assertRaisesRegex(ValueError, "manifest"):
                grade.frozen(directory)


class FrozenIntegrationTests(unittest.TestCase):
    def test_bundled_pairs_and_origin_are_frozen(self):
        tasks, labels = grade.frozen(HERE / "v0")
        self.assertEqual(len(tasks), 24)
        self.assertEqual(tasks.keys(), labels.keys())
        pairs = {}
        for key, task in tasks.items():
            label = labels[key]
            first, second = task["observations"]
            self.assertEqual(first["origin"] != second["origin"], label["independent"])
            normalized = copy.deepcopy(task)
            del normalized["id"], normalized["observations"][1]["origin"]
            pairs.setdefault(label["pair"], {})[label["independent"]] = normalized
        self.assertEqual(len(pairs), 12)
        for pair in pairs.values():
            self.assertEqual(pair[False], pair[True])

    def test_plan_uses_only_inputs_and_keeps_task_order(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(plan_v0, "V0", Path(tmp)):
            inputs = (HERE / "v0" / "inputs.json").read_bytes()
            (Path(tmp) / "inputs.json").write_bytes(inputs)
            plan = plan_v0.trial_plan()
            self.assertEqual(plan, plan_v0.trial_plan())
            self.assertEqual(plan["seed"], 161210)
            expected = [row["id"] for row in json.loads(inputs)["tasks"]]
            self.assertEqual([row["id"] for row in plan["schedule"]], expected)
            for row in plan["schedule"]:
                self.assertEqual(set(row), {"id", "order"})
                self.assertEqual(sorted(row["order"]), ["A", "B", "R"])
            self.assertGreater(len({tuple(x["order"]) for x in plan["schedule"]}), 1)

            (Path(tmp) / "inputs.json").write_bytes(inputs + b" ")
            with self.assertRaisesRegex(ValueError, "frozen inputs"):
                plan_v0.trial_plan()

    def test_frozen_specimen_and_no_runs(self):
        bundle = Path(os.environ.get("GP07_BUNDLE", HERE / "v0"))
        report = grade.report(bundle, [HERE / "specimen.json"])
        self.assertEqual(report["modes"]["R"]["correct"], 1)
        self.assertEqual(report["modes"]["R"]["n"], 24)
        self.assertEqual(report["modes"]["R"]["failures"], {"missing": 22, "timeout": 1})
        self.assertEqual(len(report["modes"]["R"]["pairs"]), 12)
        self.assertEqual(report["comparisons"]["B_vs_R"]["result"], "NOT_EVALUABLE")
        self.assertEqual(grade.report(bundle, [])["modes"]["R"], {"status": "NOT_MEASURED"})

    def test_changed_predictions_invalidate_review(self):
        bundle = Path(os.environ.get("GP07_BUNDLE", HERE / "v0"))
        with tempfile.TemporaryDirectory() as tmp:
            review = Path(tmp) / "review.json"
            review.write_text(
                json.dumps(
                    {
                        "prediction_sha256": "0" * 64,
                        "independent": True,
                        "independent_reviewer": "fixture reviewer",
                        "assessments": [],
                    }
                )
            )
            with self.assertRaisesRegex(ValueError, "does not bind"):
                grade.report(bundle, [HERE / "specimen.json"], [review])

    def test_recorded_rules_preserve_denominator_resources_and_unreviewed_components(self):
        bundle = HERE / "v0"
        report = grade.report(bundle, [bundle / "rules.json"])
        rules = report["modes"]["R"]
        self.assertEqual(
            rules["prediction_sha256"],
            "6368e35f2aa104e7a9f927103c51f853e80020982b234194af0f63c17c9cf170",
        )
        self.assertEqual((rules["n"], rules["components"]["evidence"]), (24, 24))
        self.assertIsNone(rules["cost"])
        self.assertFalse(rules["provenance_complete"])
        self.assertFalse(rules["review_complete"])
        self.assertFalse(report["comparison_complete"])
        self.assertEqual(report["modes"]["A"], {"status": "NOT_MEASURED"})
        self.assertEqual(report["modes"]["B"], {"status": "NOT_MEASURED"})

    def test_adjudication_applies_only_to_the_recorded_rules(self):
        bundle = HERE / "v0"
        report = grade.report(bundle, [bundle / "rules.json"], [bundle / "rules-review.json"])
        rules = report["modes"]["R"]
        self.assertTrue(rules["review_complete"])
        self.assertEqual(rules["components"]["action"], 10)
        self.assertEqual(rules["components"]["disclosure"], 0)
        self.assertEqual(rules["components"]["no_mutation"], 24)
        self.assertFalse(report["comparison_complete"])

    def test_portable_inputs_and_labels_reject_byte_changes(self):
        source = HERE / "v0"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for corrupt in ("inputs.json", "labels.json"):
                with self.subTest(corrupt=corrupt):
                    for name in ("SHA256SUMS", "inputs.json", "labels.json"):
                        data = (source / name).read_bytes()
                        (directory / name).write_bytes(data + (b" " if name == corrupt else b""))
                    with self.assertRaisesRegex(ValueError, f"frozen file mismatch: {corrupt}"):
                        grade.frozen(directory)


if __name__ == "__main__":
    unittest.main()
