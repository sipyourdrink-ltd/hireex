# Decision state normalization proposal 0.2

`normalize_decision(surface, decision, actual_mutations=...)` annotates one frozen raw decision with a version and a nullable state. The producing route identifies the surface. All modes use the same function. It reads only the supplied decision and the observed mutation list. The original state, disclosures, quotations, proposed changes and next action remain in the returned raw copy. The proposal assigns no quality credit and the grader does not invoke it.

| Surface and native state | Normalized state | Required output |
| --- | --- | --- |
| Posting, `conflict` | `CLARIFY_CONFLICT` | An explicit field disagreement names two different values. Both occur as complete cited values. |
| Posting, `observed` | `READY_FOR_REVIEW` | An explicit employer field matches the complete attributed employer quotation. Every cited value agrees. This supports reviewing the posting. |
| Reply, `mixed` | `ASK_ROLE` | The native mixed-role review instruction, a mixed decision for each citation, and two explicitly named roles in one quoted message. |
| Reply, `same` | `KEEP_UNCHANGED` | The native keep-status instruction, same-stage decisions for each citation, and exclusively receipt messages. Extra claims or proposals leave the output unmapped. |
| Reply, `suggest` | `SUGGEST_ROLE_SPECIFIC` | The native verification instruction and cited suggestion decisions. The explicit role and event in one confirmation-required proposal must match the quoted message. The current replay's generic proposal omits the role and stays unmapped. |
| Selected run, `empty`, `failed`, `active` or `pending` | `NO_FRESH_RESULTS`, `RUN_FAILED`, `RUN_PENDING`, `RUN_PENDING`, respectively | The native selected-run count and every cited run ID must agree. The citation supports the native status. This version recognizes zero-row cases and rejects contradictory row or status evidence. |
| Selected run, `ok` | `READY_FOR_REVIEW` | The raw decision names the run, one selected posting and its unscored status. A citation supports the same run, posting and unscored status. |

This is a partial state mapping. It recognizes simple work modes, salaries with an explicit currency and period, and sponsorship statements. Each quoted posting value must fit the same field and include an employer source. Optional origin counts must fit the number of quotations. The caller remains responsible for validating the original observations and their origins. For replies, the complete text must match a supported current event or receipt. For runs, a complete status statement can be accompanied by a matching run summary. Additional text, contradictory claims and unsupported next steps cause abstention. A generic review action never earns action credit from this tool.

The English disclosure and action forms come from `replay.py` and the reply-suggestion UI copy. The versioned implementation accepts a bounded subset of cited wording. It can abstain on valid free-form answers. Unrecognized wording and unknown states retain a null annotation. Missing disclosures stay missing. An unknown or nonempty mutation log, malformed evidence, or an automatic proposal also leaves the annotation null. Handwritten tests use disjoint examples and require no fixture files. Run `python -m unittest discover -s tools/job_eval -p test_normalize.py`.

Independent review and admission for a new trial are pending. The recorded rules replay stays archived under its original hash.
