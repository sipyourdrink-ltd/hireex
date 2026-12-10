# Compare job review decisions offline

These 24 fictional tasks form 12 pairs. Each pair changes only the reported origin of the second observation. Two boards can copy the same feed. A second source does not by itself settle a factual disagreement.

Use Python 3.12 from a clean checkout. No account, application database or model is needed to check the grading pipeline.

```sh
python tools/job_eval/grade.py --plan > trial-order.json
python tools/job_eval/grade.py --bundled
python tools/job_eval/grade.py --bundled tools/job_eval/specimen.json
python -m unittest discover -s tools/job_eval -v
```

The plan shuffles R, A and B separately for each task using the fixed seed 161210. It reads only the inputs. The empty run reports NOT_MEASURED. The handwritten specimen contains one completed example and one timeout. The other 22 cases stay in the denominator. No specimen qualifies for a comparison.

## Run a blinded comparison

Give the runner only the [inputs](v0/inputs.json) and the schedule in an isolated working directory. Keep the answer key, specimen, source tree and reports away from the runner. A public test set supports reproducibility. Prior exposure can bias results, so use a separate holdout for generalization claims.

1. Record the environment and review plan before running. Warm up on a separate synthetic task. Use the same evidence and limits in each mode. Allow one attempt, 4096 total tokens, 30 seconds and one final answer per task. Keep the run offline with no paid calls.
2. Run the deterministic implementation (R), one review (A), and the same first review with a conditional second pass (B). Declare the trigger before starting. Do not add evidence or retry failures. If a mode is unavailable, leave it unmeasured.
3. Save the attempts separately. Run `python tools/job_eval/grade.py --bundled R.json A.json B.json`. Use independent adjudication for ambiguous answers.

The two checked-in JSON files are byte-identical to the frozen inputs and labels. The bundled path verifies both hashes. It does not certify the original operator records. For a full reproduction with those records, keep the original four-file bundle and manifest together.

```sh
python tools/job_eval/grade.py "$GP07_BUNDLE" R.json A.json B.json --review review-B.json
GP07_BUNDLE="$GP07_BUNDLE" python -m unittest discover -s tools/job_eval -v
```

## Prediction contract

Start with the field shapes in specimen.json. Supply one UTF-8 JSON file per mode, with the original manifest digest, kind (recorded or specimen), mode (R, A or B), metadata and attempts. Repeated modes, unknown task IDs, duplicate attempts and duplicate JSON keys invalidate the submission. Capture each task once, including failures.

For recorded comparisons, metadata names the environment, provider, model, version and route (use “none” for rules where appropriate). admission_ref identifies the prior GP03 review/admission, controls_ref identifies the operator record for blinded labels, unchanged evidence, one attempt, offline/zero-paid operation and randomized mode ordering, and warmup_ref identifies the separate warmup. Record order_seed as 161210. A and B must record the same first_review_config identifier for the first review. These references describe operator-supplied evidence. The CLI cannot authenticate the source of predictions or external attestations.

Each attempt supplies calls, aggregate tokens, wall_ms and final_answers as nonnegative integers. Supply cost.amount as a decimal string, cost.currency as a three-letter currency and cost.provenance as the measurement source. Null or absent cost or wall time stays unknown. Counters include failed calls. privacy_violation and actual_mutations describe observed behavior.

A successful attempt has status ok, one final decision, and before_final as an ordered list of earlier decisions. Each decision includes state, disclosures, evidence with observation IDs and quotations or paraphrases, next_action, and proposed_mutations. Each proposal supplies description and requires_confirmation. Log changes to the decision before release, including failed first decisions. In B, record the first decision even when only one call ran. A B run declaring a second call must name its trigger and have frozen that trigger before evaluation. List permitted triggers in predeclared_triggers on the submission. GP07 permits unresolved_contradiction, ambiguous_role and failed_or_incomplete_selected_run. Failed attempts use status failure or timeout and a synthetic failure_trace. Missing attempts never reduce the denominator.

## Independent adjudication

Exact states, frozen disclosure codes, exact evidence quotations with the required IDs, canonical actions and observed mutations are machine-checkable. Free-form claims, evidence paraphrases, alternative actions and confirmation-dependent proposals may require interpretation. An unresolved component receives no quality credit and withholds the gate. Review a free-form decision in its entirety for extra claims or automatic updates.

An independent reviewer may supply a separate UTF-8 JSON file containing prediction_sha256 (raw SHA-256 of the submitted bytes), independent set to true, independent_reviewer, and assessments. An assessment names its task using id. Its decisions object maps the zero-based index in before_final followed by final to booleans for disclosure, evidence, action and no_mutation. A true judgment explicitly accepts all content of that component against the original task and label. False rejects it. A missing judgment leaves the component unresolved. Set disputed to true for an unresolved disagreement. An assessment can also use revisions, keyed by the zero-based index of the earlier decision, for ambiguous substantive-correction judgments. A revision that repairs a demonstrably incorrect component counts once. Reordered observations and claims count as cosmetic. Preserve reviewer files alongside their prediction files.

## Reading results

The report includes task-level grades, raw submission and adjudication hashes, canonical per-attempt hashes, origin strata, matched pairs, families, failure traces and recorded resources. “Distinct declared origins” describes the fixture metadata. Group percentages use all frozen tasks in that group. Monetary totals, means and medians require complete measurements in one currency. Latency uses the ordinary median for p50 and the nearest-rank p95. All-or-nothing quality requires all five components. A privacy violation also loses quality credit.

The gate compares A with R, then B with the admitted simpler comparator. A gain of three correct tasks out of 24 clears the quality threshold. Aggregate cost and p95 latency must each stay within twice the baseline, substantive corrections may not increase, and privacy and mutation checks must pass. Missing measurements, unresolved reviews and incomplete provenance withhold a decision. PASS describes only this frozen synthetic comparison.
