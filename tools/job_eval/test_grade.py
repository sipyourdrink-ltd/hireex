import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import grade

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
        tasks, labels = grade.frozen(None)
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
        with tempfile.TemporaryDirectory() as tmp, patch.object(grade, "V0", Path(tmp)):
            inputs = (HERE / "v0" / "inputs.json").read_bytes()
            (Path(tmp) / "inputs.json").write_bytes(inputs)
            plan = grade.trial_plan()
            self.assertEqual(plan, grade.trial_plan())
            self.assertEqual(plan["seed"], 161210)
            expected = [row["id"] for row in json.loads(inputs)["tasks"]]
            self.assertEqual([row["id"] for row in plan["schedule"]], expected)
            for row in plan["schedule"]:
                self.assertEqual(set(row), {"id", "order"})
                self.assertEqual(sorted(row["order"]), ["A", "B", "R"])
            self.assertGreater(len({tuple(x["order"]) for x in plan["schedule"]}), 1)

    def test_modified_bundled_data_is_rejected(self):
        for name in ("inputs.json", "labels.json"):
            with self.subTest(file=name), tempfile.TemporaryDirectory() as tmp:
                for f in ("inputs.json", "labels.json"):
                    data = (HERE / "v0" / f).read_bytes()
                    (Path(tmp) / f).write_bytes(data + (b" " if name == f else b""))
                with (
                    patch.object(grade, "V0", Path(tmp)),
                    self.assertRaisesRegex(ValueError, "frozen file mismatch"),
                ):
                    grade.frozen(None)

    def test_cli_is_portable_and_does_not_invent_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, str(HERE / "grade.py")]
            raw = subprocess.check_output([*cmd, "--bundled"], cwd=tmp)
            result = json.loads(raw)
            self.assertFalse(result["data_source"]["original_bundle_verified"])
            self.assertFalse(result["comparison_complete"])
            for mode in result["modes"].values():
                self.assertEqual(mode, {"status": "NOT_MEASURED"})
            invalid = subprocess.run([*cmd, "--plan", "R.json"], cwd=tmp, capture_output=True)
            self.assertEqual(invalid.returncode, 2)

    def test_frozen_specimen_and_no_runs(self):
        bundle = Path(os.environ["GP07_BUNDLE"]) if os.getenv("GP07_BUNDLE") else None
        report = grade.report(bundle, [HERE / "specimen.json"])
        self.assertEqual(report["modes"]["R"]["correct"], 1)
        self.assertEqual(report["modes"]["R"]["n"], 24)
        self.assertEqual(report["modes"]["R"]["failures"], {"missing": 22, "timeout": 1})
        self.assertEqual(len(report["modes"]["R"]["pairs"]), 12)
        self.assertEqual(report["comparisons"]["B_vs_R"]["result"], "NOT_EVALUABLE")
        self.assertEqual(grade.report(bundle, [])["modes"]["R"], {"status": "NOT_MEASURED"})

    def test_changed_predictions_invalidate_review(self):
        bundle = Path(os.environ["GP07_BUNDLE"]) if os.getenv("GP07_BUNDLE") else None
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


if __name__ == "__main__":
    unittest.main()
