# Product experience and acceptance

This document connects the app, the website and release acceptance. It is a
current behavior contract, not a claim that every proposed improvement shipped.

## One useful path

**Set up → collect → inspect → save → apply explicitly.**

Each stage should show the saved state, the next useful action and a recovery
path. Advanced controls can remain available without appearing before the
first successful run.

| Surface | Requirement | This change |
|---|---|---|
| Agent Overview | Returning from another work tab reads current figures | Implemented and covered |
| Search controls | Create/resume actually executes; Stop stays usable | Implemented and covered |
| Recovery | Lost execution response can be checked/retried by the same ID | Implemented and covered |
| Jobs | Guided mode reaches All, Review, Saved and Applied | Implemented and covered |
| Command palette | Keyboard highlight is announced while input keeps focus | Implemented and covered |
| Scheduler | User edits survive enqueue; one failed user does not block others | Implemented for one shared scheduler instance |
| Profile/model setup | Clear prerequisites, saved-state feedback, optional AI | Guide supplied; overlapping source changes await handoff |
| Public website | Outcome-first preview with a meaningful action | Contract below; implementation belongs to the site package |

The associated regression files are
[Overview](../web/tests/agent-workbench.spec.ts),
[Search](../web/tests/pipeline-player.test.tsx),
[Discovery](../web/tests/discovery.spec.ts),
[Jobs](../web/tests/jobs-page.test.tsx),
[palette](../web/tests/command-palette.test.tsx), and
[scheduler](../tests/test_automation_concurrency.py).
The PR receipt binds their final execution and CI outcomes to the exact
candidate SHA; this design document alone is not that receipt.

## Framework decision

The application already uses React 19.3.1 with Next.js 16.5.0, a static export,
Tailwind 4 and Radix components. Moving it “to React” would not change its
architecture. Fixing execution, state, recovery and navigation provides the
concrete benefit in this change.

The website can keep static HTML/CSS with small interactive code for a
deterministic example. A React migration should earn its cost through actual
shared components/state or maintainability needs. A framework rewrite is not a
substitute for a useful first-screen experience.

The specific framework recommendations in the linked private discussion were
not available to this task; they have not been invented.

## Website handoff

Use an obvious primary **Explore an example** action while public installation
is unresolved. Keep release status honest.

A synthetic walkthrough should let a visitor:

1. Inspect a sample profile and selected sources.
2. See collected jobs and an explained fit result.
3. Open a job, save or skip it, inspect the shortlist, then reset the example.
4. Understand that opening the employer's page and marking an application are
   separate explicit actions.

Label the sample as synthetic. It should require no account, API key or real CV.
Keep EN/RU/HE, keyboard focus, RTL, reduced motion, readable contrast and
320/375-pixel layouts. Preserve the existing install section anchor.

This contract does not authorize taking over another active site's source
claim. GP-03 owns the site handoff after the shared writer is identified/released.

## Cognitive accessibility

Use concrete labels and predictable placement. Show one primary next action
per state. Keep error text beside its recovery action and preserve useful user
input after errors. Explain whether a value is saved, still pending, unknown,
or computed; do not use an animation as evidence of work.

Guided mode reduces control density while retaining the complete useful path.
Avoid timers, streak pressure, artificial urgency or a score presented as a
judgment of the user.

## Release and deployment mapping

| Target | Intended artifact | Acceptance |
|---|---|---|
| Local workspace | Exact candidate image on a unique loopback port and fresh synthetic volume | Readiness, UI, stored state and isolated smoke |
| `hireex.ai` | Reviewed site artifact from the site package | Public copy, routing, locales, accessibility and H02 |
| `demo.hireex.ai` | Isolated admitted demo runtime with synthetic data | Authentication/isolation, reset behavior, rate limits, rollback and H02 |

The domain mapping is a coordination proposal for GP-03/operations, not evidence
of a changed live route. Capture the current routing configuration and served
artifact before changing either domain; preserve that exact rollback baseline.
An unrelated previous runtime is not a substitute for that baseline.

A local single-user container is not the public demo security model.
Remote login requires an admitted authentication/mail setup, and a public demo
requires a tested isolated synthetic-data implementation. Check the current
[acceptance gaps](acceptance.md) against the exact release candidate before
deploying.

## Verification boundaries

Record exact commit SHA or artifact hash for tests, independent review, client
acceptance and deployment separately. A previous candidate's AMD64/ARM64 build
receipt cannot accept an image containing changed frontend bytes.

The next useful comparison is a synthetic end-to-end walkthrough of the
candidate at narrow and wide widths. Avoid real CVs, production data or paid
model requests in that acceptance.
