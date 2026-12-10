#!/usr/bin/env python3
"""Fail closed on complete Checks API snapshots for one release commit.

Input is one API response or the pages from gh api --paginate --slurp.
Required executions must all be settled. A non-success is superseded only by
a successful execution that started strictly after every non-success ended.
Overlapping, tied, or unfinished attempts require a later successful rerun;
check IDs are identifiers, not clocks.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from typing import Any

REQUIRED_JOBS = (
    "Backend lint, types and tests",
    "Migrations on fresh PostgreSQL 17",
    "Frontend lint, types, tests and static export",
    "Clean-room provenance scanner and shell syntax",
    "Build and smoke (amd64)",
    "Build and smoke (arm64)",
)


def load_checks(payload: Any, sha: str) -> list[dict[str, Any]]:
    pages = payload if isinstance(payload, list) else [payload]
    if not pages:
        raise ValueError("empty API snapshot")
    checks: dict[int, dict[str, Any]] = {}
    expected_total: int | None = None
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("invalid API page")
        total = page.get("total_count")
        runs = page.get("check_runs")
        if type(total) is not int or total < 0 or not isinstance(runs, list):
            raise ValueError("invalid API page count or check_runs")
        if expected_total is not None and total != expected_total:
            raise ValueError("API result changed during pagination; retry")
        expected_total = total
        for run in runs:
            if not isinstance(run, dict):
                raise ValueError("invalid check run")
            run_id = run.get("id")
            if type(run_id) is not int or run_id <= 0 or run_id in checks:
                raise ValueError("invalid or duplicate check ID; retry snapshot")
            if run.get("head_sha") != sha:
                raise ValueError("check SHA does not match tagged commit")
            if not isinstance(run.get("name"), str):
                raise ValueError("invalid check name")
            checks[run_id] = run
    if len(checks) != expected_total:
        raise ValueError("incomplete API snapshot; fetch every page")
    return list(checks.values())


def timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing execution timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid execution timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("execution timestamp has no timezone")
    return parsed


def check_job(runs: list[dict[str, Any]]) -> str | None:
    if not runs:
        return "missing required check"
    successes: list[datetime] = []
    failures: list[datetime] = []
    for run in runs:
        if run.get("status") != "completed":
            return "unresolved execution; all required executions must settle"
        try:
            started = timestamp(run.get("started_at"))
            completed = timestamp(run.get("completed_at"))
        except ValueError as exc:
            return str(exc)
        if completed < started:
            return "execution completed before it started"
        if not isinstance(run.get("conclusion"), str) or not run["conclusion"]:
            return "missing check conclusion"
        if run["conclusion"] == "success":
            successes.append(started)
        else:
            failures.append(completed)
    if not successes:
        return "no successful execution"
    if failures and max(successes) <= max(failures):
        return "requires a successful rerun started after every non-success ended"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("snapshot", type=argparse.FileType("r", encoding="utf-8"))
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
        parser.error("--sha must be a full commit SHA")
    try:
        with args.snapshot as source:
            checks = load_checks(json.load(source), args.sha)
    except (ValueError, OSError) as exc:
        print(f"error: release checks blocked: {exc}", file=sys.stderr)
        return 1
    errors = []
    for name in REQUIRED_JOBS:
        reason = check_job([run for run in checks if run["name"] == name])
        if reason:
            errors.append(f"- {name}: {reason}")
    if errors:
        print("error: release checks blocked on " + args.sha, file=sys.stderr)
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"all required checks succeeded on {args.sha}; all executions settled")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
