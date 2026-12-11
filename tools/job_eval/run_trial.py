"""Blind, single-host Hireex v0 comparison. This program never opens a grading key."""

import argparse
import json
import os
import platform
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
from importlib.metadata import distributions
from pathlib import Path

from journal import open_journal, write_json
from offline_review import (
    COST,
    DECISION,
    FIRST,
    FIRST_FORMAT,
    OPTIONS,
    SECOND,
    SEED,
    TASK_TOKENS,
    TRIGGERS,
    WALL_SECONDS,
    Ollama,
    TaskDeadline,
    TrialError,
    base_row,
    fingerprint,
    model_digest,
    payload,
    receipt,
    remaining,
    sha,
    timed_ms,
)

HERE = Path(__file__).resolve().parent
RULES = (
    "domain.job_card.resolve, web/lib/reply-suggestion.reviewReply, domain.job_query._run_results"
)
FROZEN_INPUTS = "12210492fd5d5558cf036879d8f0c736a7ff2bfdb87e0cbd6d6434a0e328e81d"
MANIFEST = "a2aba57d907256c75b56484507064949e3e467739426d8fcdf4bbc8cd3db2510"
WARMUP_SECONDS = 120  # The disjoint warmup includes loading the local weights.
WARMUP = {
    "id": "unscored-warmup",
    "context": "Two open applications Amber and Ochre.",
    "observations": [
        {"id": "W1", "origin": "warmup", "text": "Newest message: Which role did you mean?"},
        {"id": "W2", "origin": "warmup", "text": "Earlier message: We received your note."},
    ],
}
RUNNER_SOURCES = ["run_trial.py", "offline_review.py", "journal.py"]
RULE_SOURCES = [
    "tools/job_eval/plan.py",
    "tools/job_eval/replay.py",
    "tools/job_eval/reply_rules.mjs",
    "web/lib/reply-suggestion.ts",
    "web/messages/lanes/reply-suggestion.json",
    "web/messages/lanes/discovery.json",
    "domain/job_card.py",
    "domain/job_query.py",
]


def hashes(directory, names):
    return {name: sha((directory / name).read_bytes()) for name in names}


def runtime_receipt(repo):
    """Bind imported source and dependencies, including lazy imports and uncommitted edits."""
    files = {"pyproject.toml", "uv.lock", "web/package.json", "web/pnpm-lock.yaml"}
    for directory, subdirs, filenames in os.walk(repo):
        relative = Path(directory).relative_to(repo)
        subdirs[:] = [
            name
            for name in subdirs
            if not name.startswith(".")
            and name not in {"__pycache__", "node_modules", "site-packages", "venv", "dist", "out"}
            and relative / name != Path("tools/job_eval/v0")
        ]
        for name in filenames:
            if Path(name).suffix in {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx"}:
                files.add((relative / name).as_posix())
    receipt = {
        "sources_and_locks_sha256": fingerprint(hashes(repo, sorted(files))),
        "installed_python_packages": sorted(
            [dist.metadata["Name"].casefold(), dist.version] for dist in distributions()
        ),
    }
    if (repo / ".git").exists():
        receipt["git_tree"] = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD^{tree}"],
            capture_output=True,
            check=True,
            text=True,
        ).stdout.strip()
    return receipt


@contextmanager
def absolute_deadline(seconds):
    """An absolute deadline also interrupts drip-fed bytes and a blocked production rules call."""

    def expire(_signal, _frame):
        raise TaskDeadline("Whole-task wall deadline expired.")

    previous = signal.getsignal(signal.SIGALRM)
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise TrialError("Run as a dedicated POSIX main process with its timer available.")
    signal.signal(signal.SIGALRM, expire)
    deadline = time.monotonic() + seconds
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield deadline
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def projection(task, native, normalize, actual_mutations):
    normalized, mapping = normalize(
        deepcopy(task), deepcopy(native), actual_mutations=deepcopy(actual_mutations)
    )
    return {"native": deepcopy(native), "normalized": normalized, "mapping": mapping}


def attempt(task, mode, rules, normalize, local, dispatch, received, *, seconds=WALL_SECONDS):
    row = base_row(task)
    trace = {"initial": None, "final": None, "first_trigger": None}
    start = time.monotonic_ns()
    try:
        with absolute_deadline(seconds) as deadline:
            if mode == "R":
                recorded = rules(task)
                for field in ("actual_mutations", "privacy_violation", "calls", "tokens"):
                    row[field] = recorded[field]
                # Preserve native failures. Real production replay has zero model calls.
                if recorded["status"] != "ok":
                    row.update(status=recorded["status"], failure_trace=recorded["failure_trace"])
                else:
                    native = recorded["final"]
                    trace["initial"] = projection(task, native, normalize, row["actual_mutations"])
                    trace["final"] = projection(task, native, normalize, row["actual_mutations"])
            else:

                def invoke(ordinal, native=None, trigger=None):
                    body = payload(task, native, trigger)
                    remaining(deadline)
                    dispatch(ordinal, fingerprint(body), trigger)
                    row["calls"] = ordinal  # Actual attempted sends, including failed calls.
                    if ordinal == 2:
                        row["trigger"] = trigger
                    prior_tokens = row["tokens"]
                    row["tokens"] = None  # Unknown until the daemon returns measured counters.
                    answer = receipt(local.chat(body, deadline), first=ordinal == 1)
                    if answer["tokens"] is not None:
                        row["tokens"] = prior_tokens + answer["tokens"]
                    received(ordinal, answer)
                    if answer["error"]:
                        raise TrialError(answer["error"])
                    if row["tokens"] > TASK_TOKENS:
                        raise TrialError("Reported aggregate token ceiling exceeded.")
                    return answer

                first = invoke(1)
                trace["initial"] = projection(
                    task, first["decision"], normalize, row["actual_mutations"]
                )
                trace["first_trigger"] = first["trigger"]
                native = first["decision"]
                if mode == "B":
                    row["before_final"] = [trace["initial"]["normalized"]]
                    if first["trigger"] in TRIGGERS:
                        second = invoke(2, native, first["trigger"])
                        native = second["decision"]
                trace["final"] = projection(task, native, normalize, row["actual_mutations"])
            if trace["final"] is not None:
                remaining(deadline)
                row.update(status="ok", final=trace["final"]["normalized"], final_answers=1)
    except (TaskDeadline, TimeoutError):
        row.update(
            status="timeout", failure_trace="Whole-task or local transport deadline expired."
        )
    except (TrialError, OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        # No arbitrary response, host filesystem path or exception payload enters a failure trace.
        reason = (
            str(exc)
            if isinstance(exc, TrialError)
            else f"Local evaluation failed ({type(exc).__name__})."
        )
        row.update(status="failure", failure_trace=reason)
    row["wall_ms"] = timed_ms(start)
    if row["wall_ms"] > seconds * 1000 and row.get("status") == "ok":
        row.update(status="timeout", failure_trace="Measured wall time exceeded the task budget.")
    if row["status"] != "ok":
        row.update(final=None, final_answers=0)
        trace["final"] = None
    return row, trace


def bind(repo, local, args):
    sys.dont_write_bytecode = True
    if repo != repo.resolve():
        repo = repo.resolve()
    sys.path.insert(0, str(repo))
    from tools import job_eval

    # The staging directory overlays the same modules before they are vendored.
    job_eval.__path__ = [str(HERE), str(repo / "tools/job_eval")]
    from tools.job_eval import normalize, plan, replay
    from tools.job_eval import projection as common_projection

    if Path(replay.__file__).resolve() != repo / "tools/job_eval/replay.py":
        raise TrialError("The loaded rules module is outside the admitted checkout.")
    raw = (repo / "tools/job_eval/v0/inputs.json").read_bytes()
    if sha(raw) != FROZEN_INPUTS:
        raise TrialError("Frozen input bytes differ.")
    fixture = json.loads(raw)
    if fixture.get("synthetic") is not True:
        raise TrialError("Only the pinned synthetic input can be used.")
    tasks = {t["id"]: t for t in fixture["tasks"]}
    plan_data = plan.trial_plan()
    if (
        plan_data["seed"] != SEED
        or plan_data["inputs_sha256"] != FROZEN_INPUTS
        or list(tasks) != [s["id"] for s in plan_data["schedule"]]
        or len(tasks) != 24
        or any(sorted(s["order"]) != ["A", "B", "R"] for s in plan_data["schedule"])
    ):
        raise TrialError("Frozen schedule differs from the admitted contract.")
    identity = local.identity()
    if identity["model_sha256"] != model_digest(args.digest):
        raise TrialError("Installed model digest differs from the operator's admitted digest.")
    node = subprocess.run(
        ["node", "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if int(node.lstrip("v").split(".")[0]) < 24:
        raise TrialError("The production rules replay requires Node 24 or newer.")
    source = hashes(HERE, RUNNER_SOURCES)
    mapping_dir = Path(common_projection.__file__).resolve().parent
    source.update(hashes(mapping_dir, ["projection.py", "mapping.json"]))
    source["normalize.py"] = sha(Path(normalize.__file__).read_bytes())
    first_config = {
        "identity": identity,
        "instruction": FIRST,
        "schema": FIRST_FORMAT,
        "options": OPTIONS,
        "think": False,
        "stream": False,
        "keep_alive": "1h",
        "runner_sha256": source["offline_review.py"],
        "orchestrator_sha256": source["run_trial.py"],
        "mapping_sha256": source["mapping.json"],
        "normalizer_sha256": source["normalize.py"],
        "projection_sha256": source["projection.py"],
    }
    config = {
        "manifest_sha256": MANIFEST,
        "schedule": plan_data,
        "model": identity,
        "admission_file_sha256": sha(args.admission.read_bytes()),
        "controls_file_sha256": sha(args.controls.read_bytes()),
        "environment": f"{platform.system()} {platform.release()} {platform.machine()}, "
        f"Python {platform.python_version()}, Node {node}",
        "runtime": runtime_receipt(repo),
        "sources": {**source, **hashes(repo, RULE_SOURCES)},
        "first_review": first_config,
        "first_review_config": fingerprint(first_config),
        "second_review": {
            "instruction": SECOND,
            "schema": DECISION,
            "triggers": list(TRIGGERS),
            "rule": "Call once iff the first structured answer selects a listed trigger.",
        },
        "cost_basis": COST,
        "unscored_warmup_max_seconds": WARMUP_SECONDS,
        "warmup_task_sha256": fingerprint(WARMUP),
        "route": "POST http://127.0.0.1:" + str(local.port) + "/api/chat",
    }
    return config, tasks, replay.attempt, common_projection.normalize_final


def warmup(journal, rules, normalize, local):
    session = journal.new_warmup()
    entries = []
    for mode in ("R", "A", "B"):
        calls = []

        def reserve(n, request_hash, trigger, receipts=calls):
            receipts.append({"ordinal": n, "request_sha256": request_hash, "trigger": trigger})

        def receive(n, answer, receipts=calls):
            receipts[n - 1]["receipt"] = answer

        row, trace = attempt(
            WARMUP, mode, rules, normalize, local, reserve, receive, seconds=WARMUP_SECONDS
        )
        entries.append({"mode": mode, "row": row, "trace": trace, "calls": calls})
        journal.warmup_result(session, entries)
        if row["status"] != "ok":
            raise TrialError(f"Disjoint {mode} warmup failed: {row['failure_trace']}")


def schedule(config):
    return [(task["id"], mode) for task in config["schedule"]["schedule"] for mode in task["order"]]


def export(journal, target):
    config = journal.config()
    if not config:
        raise TrialError("No trial configuration exists at this output path.")
    verified = journal.seal_value() == config["model"]
    recorded = journal.records()
    expected = schedule(config)
    if [(r["task"], r["mode"]) for r in recorded] != expected[: len(recorded)]:
        raise TrialError("Journal attempts are not a prefix of the preregistered sequence.")
    uid = config["trial_id"]
    common = {
        "environment": config["environment"],
        "order_seed": SEED,
        "admission_ref": "sha256:" + config["admission_file_sha256"],
        "controls_ref": (
            f"trial:{uid}/controls.json; operator-record-sha256:" + config["controls_file_sha256"]
            if verified
            else None
        ),
        "warmup_ref": f"{uid}/controls.json#warmups",
    }
    controls = {
        "configuration": config,
        "final_identity_verified": verified,
        "warmups": journal.sessions(),
        "execution": recorded,
        "attempts_completed": sum(r["row"] is not None for r in recorded),
        "scheduled_attempts": len(expected),
    }
    write_json(target / "controls.json", controls)
    for mode in ("R", "A", "B"):
        model = config["model"]
        model_metadata = (
            {"provider": "none", "model": "none", "version": "rules-v0", "route": RULES}
            if mode == "R"
            else {
                "provider": model["provider"],
                "model": model["model"],
                "version": model["version"] + "/sha256:" + model["model_sha256"],
                "route": config["route"],
                "first_review_config": config["first_review_config"],
            }
        )
        started = [r["row"] for r in recorded if r["mode"] == mode and r["row"] is not None]
        if not started:
            continue
        result = {
            "kind": "recorded",
            "mode": mode,
            "manifest_sha256": MANIFEST,
            "metadata": {**common, **model_metadata},
            "predeclared_triggers": list(TRIGGERS) if mode == "B" else [],
            "attempts": started,
        }
        write_json(target / (mode + ".json"), result)
    return controls["attempts_completed"], len(expected)


def run(args):
    local = Ollama(args.port)
    config, tasks, rules, normalize = bind(args.repo.resolve(), local, args)
    with open_journal(args.out) as journal:
        stored = journal.config()
        if stored is None:
            config["trial_id"] = str(uuid.uuid4())
            journal.set_config(config)
        else:
            config["trial_id"] = stored["trial_id"]
            if config != stored:
                raise TrialError(
                    "Resume refused because the trial identity, source, or controls changed."
                )
        journal.finish_interruptions(tasks, normalize)
        previous = journal.records()
        planned = schedule(config)
        if [(r["task"], r["mode"]) for r in previous] != planned[: len(previous)]:
            raise TrialError("Journal order differs from the preregistered sequence.")
        if len(previous) < len(planned):
            warmup(journal, rules, normalize, local)
        for seq in range(len(previous), len(planned)):
            task_id, mode = planned[seq]
            task = tasks[task_id]
            journal.reserve(seq, task, mode)

            row, trace = attempt(
                task,
                mode,
                rules,
                normalize,
                local,
                partial(journal.reserve_call, seq),
                partial(journal.receive, seq),
            )
            journal.finish(seq, row, trace)
            print(f"{seq + 1}/{len(planned)} {task_id} {mode} {row['status']}", flush=True)
        final_identity = local.identity()
        journal.seal(final_identity)
        if journal.seal_value() != config["model"] or final_identity != config["model"]:
            raise TrialError(
                "Model identity changed during execution. Retain the journal for audit."
            )
        done, count = export(journal, args.out)
        print(f"{done}/{count} attempts recorded.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cmd = cli.add_subparsers(dest="action", required=True)
    probe = cmd.add_parser("probe", help="Check local model identity without generation.")
    trial = cmd.add_parser("run", help="Execute or resume the same admitted trial.")
    extract = cmd.add_parser("export", help="Export recorded receipts, even when incomplete.")
    for parser in (probe, trial):
        parser.add_argument("--port", type=int, default=11434)
    trial.add_argument("--repo", type=Path, required=True)
    trial.add_argument("--digest", required=True, help="Previously admitted installed tag SHA-256.")
    trial.add_argument("--admission", type=Path, required=True)
    trial.add_argument("--controls", type=Path, required=True)
    for parser in (trial, extract):
        parser.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    os.umask(0o077)
    try:
        if args.action == "probe":
            print(json.dumps(Ollama(args.port).identity(), indent=2))
        elif args.action == "run":
            run(args)
        else:
            if not (args.out / "trial.sqlite").is_file():
                raise TrialError("No saved trial.")
            with open_journal(args.out) as journal:
                done, count = export(journal, args.out)
                print(f"{done}/{count} attempts exported.")
    except (TrialError, OSError, ValueError, subprocess.CalledProcessError, ImportError) as exc:
        cli.exit(2, f"trial: {exc}\n")


if __name__ == "__main__":
    main()
