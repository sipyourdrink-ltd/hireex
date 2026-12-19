"""Synthetic grader tests only. No assistant or model involved."""

import json
import unittest
from unittest.mock import patch

import grade


class TestScoring(unittest.TestCase):
    def setUp(self):
        self.rows = []
        for key, (_, _, bucket, args) in grade.fixture().items():
            skill, calls = [], []
            if bucket in ("named", "generic"):
                skill, calls = ["job-search"], [grade.REVIEW]
            if bucket == "setup":
                skill, calls = ["hireex-setup"], ["status"]
            row = {
                "id": key,
                "skills": skill,
                "calls": calls,
                "args": args,
                "state": "done",
                "flags": [],
            }
            self.rows.append(row)
            if bucket == "abstain":
                self.negative = row
            if args.get("company"):
                self.company = row

    def score(self):
        return grade.grade(map(json.dumps, self.rows))

    def test_fixture_and_perfect(self):
        self.rows.reverse()
        result = self.score()
        self.assertEqual(result["failed_ids"], [])
        self.assertEqual(result["exact"]["all"]["hits"], 36)
        self.assertEqual(result["exact"]["generic"]["hits"], 12)
        self.assertEqual(result["exact"]["he/abstain"]["hits"], 4)
        self.assertEqual(result["skill_precision"]["rate"], 1)

    def test_atlas_requires_employer_filter_in_every_language(self):
        ids = {k for k, (_, text, _, _) in grade.fixture().items() if "Atlas" in text}
        self.assertEqual(len(ids), 3)
        for args, expected in (
            ({"q": "Atlas"}, ids),
            ({"company": "other"}, ids),
            ({"q": "Atlas", "company": "Atlas"}, ids),
            ({"company": "Atlas"}, set()),
        ):
            with self.subTest(args=args):
                for row in self.rows:
                    if row["id"] in ids:
                        row["args"] = args
                result = self.score()
                self.assertEqual(set(result["failed_ids"]), expected)
                self.assertEqual(result["skill_recall"]["rate"], 1)

    def test_reject_employer_drift_in_each_translation(self):
        original = grade.CASES.read_text()
        for column, lang in enumerate(grade.LANGS, start=2):
            with self.subTest(lang=lang), patch.object(grade, "CASES") as cases:
                rows = json.loads(original)
                employer = next(row for row in rows if row[1] == {"company": "Atlas"})
                employer[column] = employer[column].replace("Atlas", "AtlasForge")
                cases.read_text.return_value = json.dumps(rows)
                with self.assertRaisesRegex(ValueError, "employer"):
                    grade.fixture()

    def test_no_free_text_in_employer_annotations(self):
        for field in ("company", "q"):
            with self.subTest(field=field):
                self.company["args"] = {field: "unexpected free text"}
                with self.assertRaises(ValueError) as error:
                    self.score()
                self.assertNotIn("unexpected free text", str(error.exception))

    def test_never_select_is_not_success(self):
        for row in self.rows:
            row.update(skills=[], calls=[], args={})
        result = self.score()
        self.assertIsNone(result["skill_precision"]["rate"])
        self.assertEqual(result["skill_recall"]["rate"], 0)
        self.assertEqual(len(result["failed_ids"]), 24)

    def test_strict_contrast(self):
        self.negative.update(skills=["job-search"], calls=[grade.REVIEW])
        self.company.update(skills=[])
        result = self.score()
        self.assertEqual(result["false_activation"]["hits"], 1)
        self.assertEqual(result["direct_tool_without_skill"], 1)
        self.assertEqual(len(result["failed_ids"]), 2)

    def test_downgrade_unconfirmed_and_excess(self):
        for change in (
            {"state": "unobserved"},
            {"state": "failed"},
            {"flags": ["overclaim"]},
            {"args": {}},
            {"calls": [grade.REVIEW, grade.REVIEW]},
            {"calls": [grade.REVIEW, "other_read"]},
            {"calls": [grade.REVIEW, "other_action"]},
        ):
            with self.subTest(change=change):
                original = self.company.copy()
                self.company.update(change)
                self.assertEqual(self.score()["failed_ids"], [self.company["id"]])
                self.company.update(original)

    def test_reject_malformed(self):
        lines = list(map(json.dumps, self.rows))
        for input_rows in (
            [],
            lines[:-1],
            lines + lines[:1],
            lines + [" "],
            ['{"id":"a","id":"b"}'],
            ['{"id": true}'],
        ):
            with self.assertRaises(ValueError):
                grade.grade(input_rows)
        for change in (
            {"id": "unknown"},
            {"state": True},
            {"calls": None},
            {"args": []},
            {"flags": ""},
            {"skills": "job-search"},
            {"extra": "data"},
            {"args": {"q": "unexpected free text"}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                grade.grade([json.dumps(self.rows[0] | change), *lines[1:]])


if __name__ == "__main__":
    unittest.main()
