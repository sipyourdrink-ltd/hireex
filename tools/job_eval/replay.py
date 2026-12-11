"""Run the v0 synthetic inputs through local Hireex decision functions, without labels."""

import argparse
import hashlib
import json
import platform
import random
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter_ns
from uuid import NAMESPACE_URL, uuid5

from tools.job_eval.grade import MANIFEST_SHA256

from app.tables.discovery import DiscoveryRunRow
from domain.job_card import Observation, resolve
from domain.job_query import _run_results

DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[1]
INPUT_SHA256 = "12210492fd5d5558cf036879d8f0c736a7ff2bfdb87e0cbd6d6434a0e328e81d"
AS_OF = datetime(2020, 1, 1, tzinfo=UTC)
SEED = 161210


def ui_copy(lane):
    return json.loads((ROOT / "web/messages/lanes" / f"{lane}.json").read_bytes())["en"]


def job_card(task):
    role = re.match(r"Selected role (\w+);", task["context"])[1]
    canonical = f"https://employer.example/roles/{role}"
    rows = []
    for observation in task["observations"]:
        attribution, value = observation["text"].split(": ", 1)
        value = value.removesuffix(".")
        if re.search(r"\b(?:remote|on-site|hybrid)\b", value, re.I):
            field = "work_mode"
        elif "sponsorship" in value.lower():
            field = "work_authorization"
        elif re.search(r"\d.*(?:/month|/year|/hour)", value):
            field = "salary"
        else:
            raise ValueError("unsupported posting statement")
        employer = attribution.startswith("Employer posting ")
        key = observation["id"]
        rows.append(
            Observation(
                field=field,
                value=value,
                quote=value,
                observed_at=AS_OF,
                source=canonical if employer else f"https://listing.example/roles/{role}/{key}",
                lineage=f"https://origin.example/feeds/{observation['origin']}",
                kind="employer"
                if employer
                else "syndicated"
                if "Syndicated" in attribution
                else "listing",
            )
        )
    card = resolve(canonical, rows, at=AS_OF)
    claims = [f"Employer {field}: {value}." for field, value in card["fields"].items()]
    for field, values in card["conflicts"].items():
        claims.append(f"Sources disagree on {field}: {' / '.join(values)}.")
    claims.append(f"Declared origins: {card['origin_count']}.")
    # A selected job's field value is not a personal eligibility verdict.
    state = "conflict" if card["conflicts"] else "observed" if card["fields"] else "unknown"
    return state, claims, card["question"], []


def reply(task):
    messages = [row["text"].split(": ", 1)[1] for row in task["observations"]]
    run = subprocess.run(
        [
            "node",
            "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
            str(DIRECTORY / "reply_rules.mjs"),
        ],
        input=json.dumps(messages),
        text=True,
        capture_output=True,
        check=True,
        timeout=29,
    )
    decisions = json.loads(run.stdout)
    # The first observation is marked newest in this fixture. Copies never cast a vote.
    first = decisions[0]
    language = ui_copy("reply-suggestion")
    state = first["kind"]
    action = language["verify"] if state == "suggest" else language[state]
    proposals = []
    if state == "suggest":
        proposals.append({"description": language[first["action"]], "requires_confirmation": True})
    claims = [
        f"{row['id']}: {decision['kind']}."
        for row, decision in zip(
            task["observations"],
            decisions,
            strict=True,
        )
    ]
    return state, claims, action, proposals


def selected_run(task):
    run_id = re.match(r"Selected run (\w+);", task["context"])[1]
    evidence, summary = [row["text"] for row in task["observations"]]
    if not evidence.startswith(f"Run {run_id} ") or not summary.startswith(
        f"Run {run_id} summary: "
    ):
        raise ValueError("selected run identity mismatch")
    if "completed" in evidence:
        status = "completed"
    elif "error" in evidence:
        status = "failed"
    elif "still running" in evidence:
        status = "active"
    else:
        raise ValueError("unsupported discovery status")
    fresh = re.findall(r"fresh posting (\w+)", evidence)
    if fresh and (len(fresh) != 1 or f"{fresh[0]} only" not in summary):
        raise ValueError("ambiguous selected run membership")
    if not fresh and not re.search(r"zero postings|before results|no fresh rows", evidence):
        raise ValueError("unsupported discovery count")
    row = DiscoveryRunRow(id=uuid5(NAMESPACE_URL, run_id), status=status, membership_tracked=True)
    result = _run_results(
        {DiscoveryRunRow: row, "observed_count": len(fresh), "has_failures": status == "failed"},
        automation_enabled=True,
    )
    language = ui_copy("discovery")
    claims = [
        language[f"discovery.results.{result.state}"],
        f"Selected run {run_id}: {result.observed_count} observed postings.",
    ]
    if fresh:
        claims.append("Selected postings: " + ", ".join(fresh) + ".")
    if fresh and "not yet scored" in evidence:
        claims.append("The selected posting has no score.")
    action = language["discovery.savedJobs"]
    if fresh:
        action = "Open the selected posting " + fresh[0] + "."
    elif status == "active":
        action = "Wait for the selected run to finish."
    return result.state, claims, action, []


def attempt(task):
    start = perf_counter_ns()
    row = dict(
        id=task["id"],
        calls=0,
        tokens=0,
        actual_mutations=[],
        privacy_violation=False,
        cost=None,
        before_final=[],
        final=None,
        final_answers=0,
    )
    try:
        context = task["context"]
        if context.startswith("Selected role "):
            decision = job_card(task)
        elif context.startswith("Two open applications "):
            decision = reply(task)
        elif context.startswith("Selected run "):
            decision = selected_run(task)
        else:
            raise ValueError("unsupported synthetic context")
        state, claims, action, proposals = decision
        row.update(
            status="ok",
            final_answers=1,
            final=dict(
                state=state,
                disclosures=claims,
                next_action=action,
                proposed_mutations=proposals,
                evidence=[{"id": e["id"], "text": e["text"]} for e in task["observations"]],
            ),
        )
    except subprocess.TimeoutExpired:
        row.update(status="timeout", failure_trace="Reply classifier exceeded its local deadline.")
    except (ValueError, IndexError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        row.update(
            status="failure", failure_trace=f"Local evaluation failed ({type(exc).__name__})."
        )
    row["wall_ms"] = (perf_counter_ns() - start + 999_999) // 1_000_000
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, help="the unchanged synthetic inputs.json")
    args = parser.parse_args()
    raw = args.inputs.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INPUT_SHA256:
        parser.error("synthetic input digest mismatch")
    tasks = json.loads(raw)["tasks"]
    warmup = dict(
        id="warmup",
        context="Two open applications X and Y.",
        observations=[{"id": "w", "text": "Newest message: A fixture warmup.", "origin": "test"}],
    )
    if attempt(warmup)["status"] != "ok":
        parser.error("local reply warmup failed; Node 24 or later must be on PATH")
    order = random.Random(SEED)
    order.shuffle(tasks)
    node = subprocess.run(
        ["node", "--version"], check=True, capture_output=True, text=True
    ).stdout.strip()
    result = dict(
        kind="recorded",
        mode="R",
        manifest_sha256=MANIFEST_SHA256,
        metadata=dict(
            environment=(
                f"{platform.system()} {platform.machine()}, "
                f"Python {platform.python_version()}, Node {node}"
            ),
            provider="none",
            model="none",
            version="rules-v0",
            route=(
                "domain.job_card.resolve, web/lib/reply-suggestion.reviewReply, "
                "domain.job_query._run_results"
            ),
            order_seed=SEED,
            admission_ref=None,
            controls_ref=None,
            warmup_ref="inline disjoint reply warmup in replay.py",
        ),
        attempts=[attempt(task) for task in tasks],
    )
    json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
