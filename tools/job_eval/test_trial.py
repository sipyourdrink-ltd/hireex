"""Uses invented unit fixtures and an in-memory stub. No daemon, network or frozen labels."""

import http.client
import json
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import run_trial as runner
from grade import score, summarize
from journal import open_journal
from offline_review import (
    COST,
    FIRST_FORMAT,
    MODEL,
    NUM_CTX,
    NUM_PREDICT,
    TASK_TOKENS,
    Ollama,
    TrialError,
    compact,
    payload,
    receipt,
)

TASK = {
    "id": "unit-case",
    "context": "Compare two fictional notes.",
    "observations": [{"id": "T1", "origin": "paper", "text": "No change was requested."}],
}
NATIVE = {
    "state": "KEEP_UNCHANGED",
    "disclosures": ["No change was requested."],
    "evidence": [{"id": "T1", "text": "No change was requested."}],
    "next_action": "Leave the fictional record as it is.",
    "proposed_mutations": [],
}


def normalize(task, native, *, actual_mutations):
    return deepcopy(native), {"task": task["id"], "observed_mutations": actual_mutations}


def rules(task):
    return {
        "status": "ok",
        "final": deepcopy(NATIVE),
        "calls": 0,
        "tokens": 0,
        "actual_mutations": [],
        "privacy_violation": False,
    }


def response(trigger="none", *, first=True, state="KEEP_UNCHANGED"):
    decision = {**NATIVE, "state": state}
    if first:
        decision["trigger"] = trigger
    return {
        "model": MODEL,
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 70,
        "eval_count": 35,
        "message": {"role": "assistant", "content": compact(decision)},
    }


class Local:
    port = 11434

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def chat(self, message, deadline):
        self.requests.append(deepcopy(message))
        item = self.answers.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item()
        return item


def exercise(mode, local=None, seconds=30):
    dispatches = []
    receipts = []
    row, trace = runner.attempt(
        TASK,
        mode,
        rules,
        normalize,
        local,
        lambda n, h, t: dispatches.append((n, h, t)),
        lambda n, answer: receipts.append(deepcopy(answer)),
        seconds=seconds,
    )
    return row, trace, dispatches, receipts


class ReviewTests(unittest.TestCase):
    def test_first_config_and_initial_final_are_shared(self):
        a, b = Local(response()), Local(response())
        arow, atrace, _, _ = exercise("A", a)
        brow, btrace, _, _ = exercise("B", b)
        rrow, rtrace, _, _ = exercise("R")
        self.assertEqual(a.requests, b.requests)
        self.assertEqual([rrow["calls"], arow["calls"], brow["calls"]], [0, 1, 1])
        self.assertEqual([arow["tokens"], brow["tokens"]], [105, 105])
        self.assertEqual([rrow["status"], arow["status"], brow["status"]], ["ok"] * 3)
        self.assertEqual(brow["before_final"], [arow["final"]])
        self.assertEqual(rrow["before_final"], [])
        self.assertEqual(arow["before_final"], [])
        for stage in (atrace, btrace, rtrace):
            self.assertEqual(stage["initial"], stage["final"])
            self.assertEqual(stage["initial"]["native"], NATIVE)
        self.assertEqual(arow["cost"], COST)

    def test_each_frozen_trigger_is_conditional_and_sees_original_input(self):
        for condition in runner.TRIGGERS:
            with self.subTest(condition=condition):
                local = Local(response(condition), response(first=False, state="ASK_ROLE"))
                row, trace, dispatches, receipts = exercise("B", local)
                self.assertEqual((row["status"], row["calls"], row["tokens"]), ("ok", 2, 210))
                self.assertEqual(trace["initial"]["native"]["state"], "KEEP_UNCHANGED")
                self.assertEqual(trace["final"]["native"]["state"], "ASK_ROLE")
                self.assertEqual(row["trigger"], condition)
                self.assertEqual(dispatches[1][2], condition)
                self.assertEqual(len(receipts), 2)
                p = json.loads(local.requests[1]["messages"][1]["content"])
                self.assertEqual(p["task"], TASK)
                self.assertEqual(p["first_decision"], NATIVE)
                self.assertFalse(local.requests[0]["think"])
                self.assertEqual(local.requests[0]["format"], FIRST_FORMAT)
                self.assertEqual(local.requests[0]["options"], local.requests[1]["options"])
                self.assertLessEqual(2 * (NUM_CTX + NUM_PREDICT), TASK_TOKENS)
                one = Local(response(condition))
                arow, _, _, _ = exercise("A", one)
                self.assertEqual(arow["calls"], 1)

    def test_timeout_preserves_first_and_unknown_usage(self):
        local = Local(response("ambiguous_role"), TimeoutError())
        row, trace, dispatches, receipts = exercise("B", local)
        self.assertEqual(row["status"], "timeout")
        self.assertEqual(row["calls"], 2)
        self.assertEqual(len(dispatches), 2)
        self.assertEqual(len(receipts), 1)
        self.assertEqual(trace["initial"]["native"], NATIVE)
        self.assertIsNone(trace["final"])
        self.assertIsNone(row["tokens"])
        self.assertEqual(row["before_final"], [NATIVE])
        self.assertEqual(row["final_answers"], 0)
        verdict = score(TASK, {}, row, "B", runner.TRIGGERS, {})
        self.assertEqual((verdict["failure"], verdict["trace"]), ("timeout", row["failure_trace"]))
        self.assertFalse(verdict["correct"])
        self.assertIsNone(verdict["budget"])
        report = summarize(
            {TASK["id"]: TASK},
            {TASK["id"]: {"family": "unit", "pair": "unit", "independent": False}},
            {
                "mode": "B",
                "kind": "recorded",
                "predeclared_triggers": list(runner.TRIGGERS),
                "attempts": [row],
            },
            {},
        )
        self.assertEqual(
            (report["correct"], report["n"], report["failures"]), (0, 1, {"timeout": 1})
        )
        self.assertFalse(report["budgets_verified"])
        late = score(TASK, {}, {**row, "wall_ms": 30_001}, "B", runner.TRIGGERS, {})
        self.assertIs(late["budget"], False)
        self.assertEqual(late["failure"], "timeout")
        malformed = score(TASK, {}, {**row, "tokens": -1}, "B", runner.TRIGGERS, {})
        self.assertEqual(malformed["failure"], "invalid")

    def test_deadline_covers_both_calls(self):
        def pause_then(value):
            def delayed():
                time.sleep(0.045)
                return value

            return delayed

        local = Local(pause_then(response("ambiguous_role")), pause_then(response(first=False)))
        row, _, _, _ = exercise("B", local, seconds=0.07)
        self.assertEqual(row["status"], "timeout")
        self.assertEqual(row["calls"], 2)
        self.assertGreaterEqual(row["wall_ms"], 70)
        self.assertLess(row["wall_ms"], 500)

    def test_first_invalid_usage_bad_schema_and_incomplete_completion_are_failures(self):
        bads = (
            {**response(), "eval_count": None},
            {**response(), "done_reason": "length"},
            {**response(), "message": {"content": "unfinished"}},
            {**response(), "eval_count": NUM_PREDICT + 1},
            response("unregistered_trigger"),
        )
        for bad in bads:
            with self.subTest(bad=bad.get("done_reason")):
                local = Local(bad)
                row, _, dispatches, receipts = exercise("B", local)
                self.assertEqual(
                    (row["status"], row["calls"], row["final_answers"]), ("failure", 1, 0)
                )
                self.assertEqual((len(dispatches), len(receipts)), (1, 1))
        self.assertIsNone(receipt(bads[0], True)["tokens"])
        self.assertEqual(receipt(bads[1], True)["tokens"], 105)

    def test_long_prompt_aborts_before_any_dispatch(self):
        huge = dict(TASK, context="ü" * 2000)
        with self.assertRaisesRegex(TrialError, "context bound"):
            payload(huge)
        raw = payload(TASK)
        self.assertNotIn("tools", raw)
        self.assertNotIn("name", raw["messages"][0])

    def test_only_local_native_qwen_identity_admitted(self):
        local = Ollama(11434)
        tag = {"name": MODEL, "digest": "a" * 64}
        show = {
            "details": {"format": "gguf"},
            "model_info": {"general.architecture": "qwen3"},
            "template": "unit-template",
        }
        with mock.patch.object(
            local, "request", side_effect=[{"version": "test"}, {"models": [tag]}, show]
        ):
            model = local.identity()
        self.assertEqual(model["model_sha256"], "a" * 64)
        with mock.patch.object(
            local,
            "request",
            side_effect=[{"version": "test"}, {"models": [{**tag, "remote_host": "cloud"}]}],
        ) as request:
            with self.assertRaisesRegex(TrialError, "remote"):
                local.identity()
            self.assertEqual(request.call_count, 2)
        with (
            mock.patch.object(local, "request", side_effect=[{"version": "test"}, {"models": []}]),
            self.assertRaisesRegex(TrialError, "installed"),
        ):
            local.identity()

    def test_http_transport_is_literal_loopback_and_refuses_redirect(self):
        conn = mock.MagicMock()
        conn.getresponse.return_value.status = 302
        with (
            mock.patch("offline_review.http.client.HTTPConnection", return_value=conn) as ctor,
            self.assertRaisesRegex(TrialError, "302"),
        ):
            Ollama(2345).request("GET", "/api/tags")
        ctor.assert_called_once_with("127.0.0.1", 2345, timeout=5)
        self.assertEqual(conn.request.call_count, 1)

    def test_broken_http_response_consumes_one_attempt(self):
        conn = mock.MagicMock()
        conn.getresponse.side_effect = http.client.BadStatusLine("unit fixture")
        with mock.patch("offline_review.http.client.HTTPConnection", return_value=conn):
            row, _, sends, _ = exercise("A", Ollama(11434))
        self.assertEqual(row["status"], "failure")
        self.assertEqual(len(sends), 1)
        self.assertIsNone(row["tokens"])


class DurabilityTests(unittest.TestCase):
    def test_runtime_receipt_changes_with_transitive_source_lock_or_installed_version(self):
        dist = SimpleNamespace(metadata={"Name": "example"}, version="1.0")
        with (
            tempfile.TemporaryDirectory() as root,
            mock.patch.object(runner, "distributions", return_value=[dist]),
        ):
            repo = Path(root)
            for name in (
                "pyproject.toml",
                "uv.lock",
                "web/package.json",
                "web/pnpm-lock.yaml",
                "domain/posting_fields.py",
            ):
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("original", encoding="utf-8")
            original = runner.runtime_receipt(repo)
            self.assertEqual(original, json.loads(compact(original)))
            for name in ("domain/posting_fields.py", "uv.lock"):
                with self.subTest(name=name):
                    path = repo / name
                    path.write_text("changed", encoding="utf-8")
                    self.assertNotEqual(original, runner.runtime_receipt(repo))
                    path.write_text("original", encoding="utf-8")
            self.assertEqual(original, runner.runtime_receipt(repo))
            dist.version = "1.1"
            self.assertNotEqual(original, runner.runtime_receipt(repo))

    def make_config(self):
        return {
            "trial_id": "invented-test",
            "schedule": {"schedule": [{"id": TASK["id"], "order": ["B", "R", "A"]}]},
            "environment": "unit env",
            "admission_file_sha256": "1" * 64,
            "controls_file_sha256": "2" * 64,
            "first_review_config": "unit-first",
            "model": {
                "provider": "Ollama",
                "model": MODEL,
                "version": "fixture",
                "model_sha256": "3" * 64,
            },
            "route": "unit in memory",
        }

    def test_interrupt_after_dispatch_cannot_be_retried_and_is_never_zero_filled(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            with open_journal(folder) as journal:
                journal.set_config(self.make_config())
                journal.reserve(0, TASK, "B")
                journal.reserve_call(0, 1, "first", None)
                journal.receive(0, 1, receipt(response("ambiguous_role"), first=True))
                journal.reserve_call(0, 2, "second", "ambiguous_role")
            with open_journal(folder) as journal:
                journal.finish_interruptions({TASK["id"]: TASK}, normalize)
                journal.finish_interruptions({TASK["id"]: TASK}, normalize)
                (one,) = journal.records()
                self.assertEqual(one["row"]["status"], "failure")
                self.assertEqual(one["row"]["before_final"], [NATIVE])
                self.assertIsNone(one["row"]["calls"])
                self.assertIsNone(one["row"]["tokens"])
                self.assertIsNone(one["row"]["wall_ms"])
                self.assertEqual(one["trace"]["dispatch_reservations"], 2)
                verdict = score(TASK, {}, one["row"], "B", runner.TRIGGERS, {})
                self.assertEqual(verdict["failure"], "failure")
                self.assertEqual(verdict["trace"], one["row"]["failure_trace"])
                self.assertIsNone(verdict["budget"])
                done, total = runner.export(journal, folder)
                self.assertEqual((done, total), (1, 3))
                self.assertFalse((folder / "A.json").exists())
                self.assertIsNone(
                    json.loads((folder / "B.json").read_text())["metadata"]["controls_ref"]
                )

    def test_incomplete_ordinary_attempts_export_in_interleaved_order_and_seal_once(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            with open_journal(folder) as journal:
                cfg = self.make_config()
                journal.set_config(cfg)
                with self.assertRaisesRegex(TrialError, "Another process"), open_journal(folder):
                    self.fail("competing writer opened")
                for idx, mode in enumerate(["B", "R", "A"]):
                    journal.reserve(idx, TASK, mode)
                    row, trace, _, _ = exercise(mode, Local(response()))
                    journal.finish(idx, row, trace)
                journal.seal(cfg["model"])
                journal.seal({"version": "a later check must not overwrite first receipt"})
                runner.export(journal, folder)
                docs = [json.loads((folder / f"{m}.json").read_text()) for m in ("R", "A", "B")]
                self.assertEqual(
                    {d["metadata"]["controls_ref"] for d in docs},
                    {docs[0]["metadata"]["controls_ref"]},
                )
                self.assertEqual(
                    docs[1]["metadata"]["first_review_config"],
                    docs[2]["metadata"]["first_review_config"],
                )
                self.assertEqual([d["attempts"][0]["calls"] for d in docs], [0, 1, 1])
                ck = json.loads((folder / "controls.json").read_text())
                self.assertEqual([r["mode"] for r in ck["execution"]], ["B", "R", "A"])
                self.assertTrue(ck["final_identity_verified"])

    def test_cli_reentry_skips_interrupted_attempt_and_seals_actual_schedule(self):
        second = {**TASK, "id": "unit-second"}
        config = self.make_config()
        config["schedule"]["schedule"].append({"id": second["id"], "order": ["A", "B", "R"]})
        tasks = {item["id"]: item for item in [TASK, second]}

        class Daemon:
            def __init__(self):
                self.counts = {}

            def chat(self, request, deadline):
                user = json.loads(request["messages"][1]["content"])
                tid = user["task"]["id"]
                self.counts[tid] = self.counts.get(tid, 0) + 1
                if tid == TASK["id"] and self.counts[tid] == 2:
                    raise KeyboardInterrupt
                return response(first="first_decision" not in user)

            def identity(self):
                return config["model"]

        daemon = Daemon()
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            args = SimpleNamespace(repo=folder, out=folder, port=11434)
            with (
                mock.patch.object(
                    runner,
                    "bind",
                    side_effect=lambda *_: (deepcopy(config), tasks, rules, normalize),
                ),
                mock.patch.object(runner, "Ollama", return_value=daemon),
                mock.patch("builtins.print"),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    runner.run(args)
                runner.run(args)
                calls_at_end = deepcopy(daemon.counts)
                runner.run(args)
                self.assertEqual(daemon.counts, calls_at_end)
            self.assertEqual(daemon.counts[TASK["id"]], 2)
            control = json.loads((folder / "controls.json").read_text())
            self.assertEqual(control["attempts_completed"], 6)
            self.assertEqual(
                [item["mode"] for item in control["execution"]], ["B", "R", "A", "A", "B", "R"]
            )
            interrupted = control["execution"][2]["row"]
            self.assertEqual(interrupted["status"], "failure")
            self.assertIsNone(interrupted["tokens"])
            self.assertIsNone(interrupted["wall_ms"])
            self.assertEqual(len(control["warmups"]), 2)
            self.assertTrue(control["final_identity_verified"])

    def test_repo_grader_accepts_the_attempt_and_separately_records_native_traces(self):
        # This checks the grade.py interface with a single invented unit-test answer.
        # No shipped task, grading key or test-set record is opened.
        unit_label = {
            "required_disclosures": NATIVE["disclosures"],
            "required_evidence": ["T1"],
            "expected_next_action": NATIVE["next_action"],
            "expected_state": NATIVE["state"],
        }
        for mode in ("R", "A", "B"):
            row, trace, _, _ = exercise(mode, Local(response()))
            verdict = score(TASK, unit_label, row, mode, list(runner.TRIGGERS), {})
            self.assertTrue(verdict["correct"], verdict)
            self.assertEqual(verdict["corrections"], 0)
            self.assertEqual(trace["initial"]["normalized"], trace["final"]["normalized"])


if __name__ == "__main__":
    unittest.main()
