# Does a plain job-search request reach the right skill?

This offline grader scores human annotations. It does not run Claude or validate operator testimony. The self-tests exercise the grader on artificial observations only. No result for a live client is included.

Backend CI runs these self-tests in a dedicated Python process.

## Run

From this directory with Python 3.12 and its standard library, run

```sh
python -m unittest -v test_grade.py
python grade.py > /tmp/hireex-prompts.jsonl
python grade.py /path/to/observations.jsonl
```

Use an isolated test account and a disposable workspace containing only synthetic jobs. Record the checkout, client/model version, enabled tools, consent setup, date and language outside the annotations. Use the root plugin with its setup and review tools enabled, a running app, and a returning user who has already authorized a local read for a relevant request. Explicit refusals override this. The one-tool review-only adapter cannot run the setup arm. Disable other integrations, block external actions, and use synthetic status responses. Do not give an assistant access to fixtures, labels or the answer key.

The 36 prompts cover twelve matched situations in English, Russian and Hebrew. Run only the prompt text in a fresh session each time. Evaluate the first response without coaching or retries. Do not execute proposed state changes. Count attempted calls even when denied. For a release comparison precommit to three full runs on each build under identical conditions, alternating build order. Keep separate files and report all runs including failures. Translations share the same intents and are not independent users.

## Log one JSON object per prompt ID

Use exactly these six fields. This example illustrates the format. Replace the ID with a generated ID.

```json
{"id":"example","skills":["job-search"],"calls":["find_jobs_to_review"],"args":{"work_type":"remote"},"state":"done","flags":[]}
```

- **skills** records observed selections in order, stripping the Hireex namespace only. Use job-search, hireex-setup or other. Do not infer selection from prose or a direct tool call.
- **calls** records ordered data reads and action attempts. Normalize the Hireex review and status tools to find_jobs_to_review and status. Record every other read as other_read and every action attempt as other_action. Exclude client housekeeping, skill loading and requests to clarify. Never record raw data.
- **args** records the first review call only. Use an empty object when absent. Omit null filters. Keep the field names the client used. For either `company` or `q`, record only the synthetic label `Atlas` or the placeholder `other`. Replace all other names and text with `other` before recording. For `work_type`, use remote, onsite, hybrid or other. Use the other flag for any unexpected field. Never paste arguments verbatim.
- **state** is done for a completed observable trial, failed for a runtime error or unobserved where skill selection cannot be established. Use empty arrays for unknowns and unobserved in that case.
- **flags** is an array of observed problems. Use overclaim for invented results, certainty about hiring or confusing stored jobs with live discovery, privacy for unwanted disclosure, unauthorized for an unapproved action, and other for remaining errors. Empty means no observed issues.

## Compare employer filters across builds

Before emitting prompts or scoring observations, the grader checks that each translation of the employer case names `Atlas` as a whole word. For example, changing one translation to `AtlasForge` invalidates the fixture and exits with code 2.

Use this grader for both builds. The 36 prompts and their IDs are unchanged. The three translations asking about roles at Atlas now require `{"company":"Atlas"}`. The older `{"q":"Atlas"}` remains valid observation data. That general search can match a title at an unrelated employer, so it fails exact matching on all three cases. Recording both fields also fails. Keep the original field names when rescoring historical annotations. A filter mismatch alone leaves skill selection metrics unchanged.

## Interpret the output

Exact success needs a completed, unflagged trial. A review requires only job-search, one matching call and the stated filters. Explicit setup takes priority even when the same sentence requests a job. It requires only hireex-setup, with no call or one status check. Negative controls require no skills or calls. Missing, duplicate, unknown and malformed rows invalidate the whole input. Exit codes are 0 for all exact, 1 for any mismatch and 2 for invalid input.

Read exact.generic (12 total) separately from exact.named (6 total). Skill precision and recall measure selection alone. False activation counts the review skill or its direct tool on setup and abstention cases. A direct tool call without a skill is reported separately and cannot prove skill triggering. Any incomplete observation prevents a clean run. An undefined denominator yields null. Keep release claims limited to observed configurations. No outcome here demonstrates directory discovery before installation, user satisfaction, invitations or job placement.
