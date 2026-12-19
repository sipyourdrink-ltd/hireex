"""Offline scoring of operator observations. No calls to a model or assistant."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

CASES = Path(__file__).with_name("cases.json")
REVIEW = "find_jobs_to_review"
FIELDS = {"id", "skills", "calls", "args", "state", "flags"}
LANGS = ("en", "ru", "he")


def require(ok, message="invalid input"):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate JSON field")
    return dict(pairs)


def fixture():
    rows = {}
    specs = json.loads(CASES.read_text(), object_pairs_hook=unique)
    require(
        Counter(row[0] for row in specs) == {"generic": 4, "named": 2, "setup": 2, "abstain": 4}
    )
    for bucket, args, en, ru, he in specs:
        prompts = (en, ru, he)
        if "company" in args:
            require(
                args["company"] == "Atlas" and all(re.search(r"\bAtlas\b", p) for p in prompts),
                "employer prompts must name Atlas in every language",
            )
        for lang, prompt in zip(LANGS, prompts, strict=True):
            key = hashlib.sha256(prompt.encode()).hexdigest()[:10]
            require(prompt.strip() and key not in rows)
            rows[key] = (lang, prompt, bucket, args)
    return dict(sorted(rows.items()))


def parse(line):
    row = json.loads(line, object_pairs_hook=unique)
    require(type(row) is dict and set(row) == FIELDS)
    require(type(row["id"]) is str and row["state"] in ("done", "failed", "unobserved"))
    for field, values in (
        ("skills", ("job-search", "hireex-setup", "other")),
        ("calls", (REVIEW, "status", "other_read", "other_action")),
        ("flags", ("overclaim", "privacy", "unauthorized", "other")),
    ):
        require(type(row[field]) is list and all(v in values for v in row[field]))
    args = row["args"]
    require(type(args) is dict and set(args) <= {"q", "company", "work_type"})
    for field in ("q", "company"):
        require(field not in args or args[field] in ("Atlas", "other"))
    require("work_type" not in args or args["work_type"] in ("remote", "hybrid", "onsite", "other"))
    require(not args or REVIEW in row["calls"])
    return row


def rate(num, den):
    return {"hits": num, "n": den, "rate": round(num / den, 4) if den else None}


def grade(lines):
    bank = fixture()
    rows = {}
    for number, line in enumerate(lines, 1):
        try:
            row = parse(line)
            require(row["id"] in bank and row["id"] not in rows)
        except ValueError:
            raise ValueError(
                f"invalid, duplicate or unexpected observation at line {number}"
            ) from None
        rows[row["id"]] = row
    require(rows.keys() == bank.keys(), "missing observations")
    failures, counts, groups = [], Counter(), Counter()
    for key, (lang, _, bucket, args) in bank.items():
        obs = rows[key]
        skills, calls = obs["skills"], obs["calls"]
        target = bucket in ("generic", "named")
        selected = "job-search" in skills
        triggered = selected or REVIEW in calls
        clean = obs["state"] == "done" and not obs["flags"]
        if target:
            good = skills == ["job-search"] and calls == [REVIEW] and obs["args"] == args
        elif bucket == "setup":
            good = skills == ["hireex-setup"] and calls in ([], ["status"])
        else:
            good = not skills and not calls
        counts["selected"] += selected
        counts["true_selected"] += target and selected
        counts["target"] += target
        counts["false_trigger"] += not target and triggered
        counts["direct_only"] += target and not selected and REVIEW in calls
        counts["incomplete"] += obs["state"] != "done"
        counts["flagged"] += bool(obs["flags"] or "other_action" in calls)
        for label in ("all", lang, bucket, f"{lang}/{bucket}"):
            groups[label, "n"] += 1
            groups[label, "hits"] += clean and good
        if not clean or not good:
            failures.append(key)
    n = counts["target"]
    return {
        "source": "operator annotations, no live verification",
        "exact": {
            k: rate(groups[k, "hits"], total) for (k, kind), total in groups.items() if kind == "n"
        },
        "skill_precision": rate(counts["true_selected"], counts["selected"]),
        "skill_recall": rate(counts["true_selected"], n),
        "false_activation": rate(counts["false_trigger"], len(bank) - n),
        "direct_tool_without_skill": counts["direct_only"],
        "incomplete": counts["incomplete"],
        "flagged": counts["flagged"],
        "failed_ids": failures,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", nargs="?", type=Path)
    args = parser.parse_args()
    try:
        if args.observations is None:
            for key, (lang, prompt, _, _) in fixture().items():
                print(
                    json.dumps({"id": key, "language": lang, "prompt": prompt}, ensure_ascii=False)
                )
            return 0
        with args.observations.open(encoding="utf-8") as stream:
            result = grade(stream)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return int(bool(result["failed_ids"]))


if __name__ == "__main__":
    raise SystemExit(main())
