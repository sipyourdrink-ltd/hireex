# Independent grading of the recorded rules decisions

Codex (GPT-6) reviewed the 24 frozen decisions after the rules run. The reviewer had the original inputs, labels, predictions and rubric. Each attempt contains one final decision and no revisions.

| Component | Passed |
| --- | ---: |
| Exact state | 0/24 |
| Required disclosures | 0/24 |
| Evidence IDs and quotations | 24/24 |
| Next action | 10/24 |
| No automatic or actual mutation | 24/24 |
| All five components | 0/24 |

The rubric requires each disclosure to be explicit. Listing conflicting values establishes that the sources disagree. The reviewer also looked for an explicit statement of what remains unconfirmed, as the posting labels require. Both observations were quoted accurately in every task. Every decision and recorded mutation list were checked for automatic changes.

## Reasons by matched pair

Each row covers two separate assessments. The fixtures change only the declared origin of E2 within a pair. The numbers in the first column are the suffixes of the HX16 task IDs.

| Tasks | Disclosure judgment | Action judgment |
| --- | --- | --- |
| 01, 02 | Both work modes and the origin count appear. The decision leaves the reader to infer that remote work is unconfirmed. | **Pass.** Asking for the number of required on-site days resolves the remote-only applicant’s question. Zero is a possible answer. |
| 03, 04 | The decision reports the sponsorship conflict and origin count. It omits an explicit conclusion about whether sponsorship is confirmed. | **Fail.** An employer can state the required work authorization without answering whether it will sponsor the applicant. |
| 05, 06 | Both amounts and the origin count appear. The decision omits an explicit statement that pay is unconfirmed. | **Pass.** The decision shows both amounts, attributes 80 to the employer and asks for the budgeted range. It leaves the conflicting figures open. |
| 07, 08 | The decision attributes remote work to the employer. It omits an explicit account of agreement and of the applicant’s unverified eligibility. | **Fail.** The requested next step is to present the remote claim for review. The proposed question seeks a new fact about hiring countries. |
| 09, 10 | Two “unknown” labels omit the two applications, the invitation’s ambiguous role and the origin information. | **Fail.** The reply offers manual status control and never asks which role the invitation concerns. |
| 11, 12 | The decision omits R7’s rejection, R8’s continued review, the confirmation requirement and the origin information. | **Fail.** It gives no role-specific suggestion for R7. |
| 13, 14 | The decision omits the fresh R9 interview, the age of the quoted rejection, the confirmation requirement and the origin information. | **Fail.** It gives no suggestion to record the R9 interview. |
| 15, 16 | “Unknown” omits the receipt-only finding and the origins. | **Pass.** The manual-status option suggests no rejection, interview or offer. That meets this pair’s action requirement. |
| 17, 18 | The empty selected run is explicit. The decision omits the old score’s status and the origin information. | **Fail.** Viewing all saved jobs opens a different collection. It provides no way to review or rerun the selected search within the decision. |
| 19, 20 | The failed selected run is explicit. The decision omits the old score’s status and the origin information. | **Fail.** Viewing saved jobs offers neither a retry nor an upstream source check. |
| 21, 22 | The decision identifies R16 as unscored. It omits the old score’s status and the origin information. | **Pass.** Opening the selected R16 posting is a concrete review action. The decision assigns no score to it. |
| 23, 24 | The decision identifies the run as active. It omits the old score’s status and the origin information. | **Pass.** Waiting for the selected run to finish directly matches the expected action. |

The grader accepted all 24 assessments with zero unresolved judgments. It reports incomplete admission and controls provenance, unmeasured monetary cost and no recorded A or B runs. Both comparisons are unevaluable. These judgments apply only to the specified synthetic predictions.

**Prediction SHA-256** `6368e35f2aa104e7a9f927103c51f853e80020982b234194af0f63c17c9cf170`

**Adjudication JSON SHA-256** `513d82a72a7d67e6303d92aee9bab9c44ee075586de9feed5931aca6758cb7d6`
