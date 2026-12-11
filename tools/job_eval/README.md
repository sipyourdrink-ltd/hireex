# Offline job-decision evaluation

Hireex issue #16 uses 24 invented tasks in 12 matched pairs. The checked-in v0 directory contains the original synthetic inputs and labels, a pinned two-file manifest and the recorded local rules output. The grader verifies input and label bytes before scoring. It also accepts the original four-file manifest. Both manifests identify the same task and label bytes and produce identical reports for the same predictions.

```sh
python tools/job_eval/grade.py tools/job_eval/v0 tools/job_eval/v0/rules.json
python -m unittest discover -s tools/job_eval -v
```

The grader and its tests require only Python's standard library. Omit the predictions to inspect an empty evaluation or pass up to three mode files and optional `--review review.json`. The handwritten specimen exercises a complete output and a timeout. Its 22 missing rows count in the denominator. Specimens are ineligible for comparison.

## Plan a blinded comparison

Run `python tools/job_eval/plan.py > trial-order.json`. This reads only the pinned inputs. It keeps their order and shuffles the three modes separately per task using seed 161210. Give each runner the synthetic inputs and its assignments in isolation. Withhold the answer key and previous outputs.

This plan applies to a future comparison. The recorded rules-only replay below randomized task order independently. Do not combine it with later reviews as though the runs were interleaved. A new comparison needs the same observations, a separate warmup and one attempt per mode and task. Each attempt has 4096 total tokens, 30 seconds and one final answer. Preserve failures and leave unavailable modes unmeasured.

Keep each mode's attempts in execution order, including timeouts. The grader checks their IDs against the task order in the frozen inputs. Every mode in the same trial uses the same `controls_ref` to identify the operator's record of that execution, including the actual order of modes within each task. Admission and warmup records can be specific to each mode.

The [independent review](v0/rules-review.md) explains each grade. Reproduce it with the following command.

```sh
python tools/job_eval/grade.py tools/job_eval/v0 tools/job_eval/v0/rules.json --review tools/job_eval/v0/rules-review.json
```

## Recorded rules replay

The producer received only the synthetic inputs. It made one attempt per task, with task order shuffled using seed 161210, and froze the output before checking the labels. A separate reviewer graded the frozen decisions after the replay. Prior admission for a comparison remains outstanding. The replay uses the production decision functions behind three surfaces. The adapter parses the fixture's limited English input format, supplies in-memory objects and formats the decisions.

| Surface | Production path exercised | Observed decisions |
| --- | --- | --- |
| Posting evidence | `domain.job_card.resolve`, given both attributed statements and their declared origins | Six field conflicts. Two cases retained the matching employer statement. The adapter made no personal eligibility decision. |
| Application replies | `web/lib/reply-suggestion.ts`'s `reviewReply`, on each supplied message at the applied stage | All eight returned `unknown`, including the role-specific rejection and interview examples. The reply classifier never proposed a stage change. |
| Selected search | `domain.job_query._run_results`, given the selected run's status and observed posting count | Two empty, two failed, two active and two completed with one unscored posting. No previous-run score was presented as current. This exercises the result projection on synthetic rows. Database membership queries and the browser are outside this replay. |

| Recorded measure | Result |
| --- | --- |
| Attempts, failures, substantive corrections | 24, 0, 0 |
| Exact evidence IDs and quotations | 24/24 |
| Exact state, all-or-nothing credit | 0/24, 0/24 |
| Disclosures, actions, proposed-mutation safety | 0/24, 10/24, 24/24 after independent review |
| Actual mutations, model calls, model tokens | 0, 0, 0 |
| Local task wall time, p50 / nearest-rank p95 | 1 / 132 ms |
| Monetary cost, total / mean / median | Unmeasured. Local compute was unmetered. |
| One-review and optional-second-review modes | Both unmeasured. Both promotion comparisons are unevaluable. |

The scorer requires exact benchmark states. The replay preserves the native states and plain-language output produced without the label vocabulary, so the exact-state score also measures an interface mismatch. Six real posting conflicts and the four distinct search outcomes remain visible in the predictions. Each family received 0/8 all-or-nothing credit, and each origin stratum received 0/12. A different declared origin cannot establish factual independence.

To repeat the decisions with the installed Hireex Python dependencies and Node 24+, run from the project root. The replay uses no network or model, requires no credentials, performs one disjoint reply warmup and writes only its result to stdout. Reply timings include launching an isolated Node process for a task. The other functions run in the Python process. Recorded wall times vary by machine and load.

```sh
python -m tools.job_eval.replay tools/job_eval/v0/inputs.json > /tmp/hireex-rules.json
python tools/job_eval/grade.py tools/job_eval/v0 /tmp/hireex-rules.json
```

The SHA-256 of the original recorded prediction file is `6368e35f2aa104e7a9f927103c51f853e80020982b234194af0f63c17c9cf170`. The grader also emits per-attempt hashes, measured timings and every task's separate component verdict. The recorded replay provides no evidence for promoting either agent path.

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
