# Hireex documentation

**Start here:** [your first useful result](getting-started.md).
It follows one path from local installation to a saved job.

## Choose the task

| Task | Document |
|---|---|
| Install locally, finish setup, recover from a failed run | [Getting started](getting-started.md) |
| Understand the current score and its limits | [Score explained](score-explained.md) |
| Understand the app and website experience decisions | [Product experience](product-experience.md) |
| Review cloud-provider candidates and issue #25's transport decision | [Provider evaluation](provider-evaluation.md) |
| Extend sources, respect API terms, prepare a vetted installer | [Source extension contract](source-extension-contract.md) |
| Operate the Claude plugin | [Plugin setup and acceptance](pro-hx02-plugin.md) |
| Review current release gates and deployment requirements | [Release plan](release-plan.md) |
| Inspect acceptance evidence and known gaps | [Acceptance](acceptance.md) |

## Engineering references

- [Current implementation design](superpowers/specs/2026-12-07-hireex-clean-room-design.md)
- [Capability matrix](superpowers/specs/2026-12-07-hireex-parity-matrix.md)
- [Database roles](database-roles.md)
- [Privacy](legal/privacy.md) and [terms](legal/terms.md)
- [Independent implementation manifest](clean-room-manifest.json)

Existing reference links remain in place. A document's example is not a receipt
for a different revision: check its runtime paths and acceptance SHA before
using an older operational procedure. The current candidate runs `app/domain`
with a Next.js static frontend; historical runtime paths in other documents do
not change that entrypoint.

## How to report a problem

Include the page, the action, expected result, actual result, and the candidate
SHA or image digest. Prefer a synthetic reproduction. Share a short error code
or sanitized receipt rather than credentials, a real CV, or full private logs.

Distinguish four results: implemented, tested against fixtures, accepted in a
real client, and deployed. Each can be true or false independently.
