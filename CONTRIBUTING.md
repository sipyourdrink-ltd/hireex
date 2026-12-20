# Contributing

See [development and checks](README.md#development-and-deeper-documentation) for setup.

## Run Python tests

From the repository root, install the development dependencies and run the
unit tests with [the test launcher](scripts/run_tests.py).

```sh
uv sync --frozen --extra dev
uv run --frozen python scripts/run_tests.py --unit -q
```

Use `--integration` for integration tests or omit the suite flag to run both
directories. The launcher forwards pytest options such as `-q` and `-k`.

End-to-end tests require a separate run with `--e2e`. Use a disposable
database only. If the launcher stops at the database check, follow its
setup instructions before retrying. Never point it at your working database.

## Help maintain Hireex

Pick one public issue and check for an existing PR. You can reproduce a bug,
review a change or send a small PR from your fork without an invitation.

For an installation report, include the revision, OS, runtime, commands and
expected and actual results. Record installation, startup and a successful
tool call separately. Mark anything you could not test as unknown. Use
fictional data and remove personal paths, account details and credentials.
Preview the rendered Markdown and check the links before submitting.

If both sides want to continue, the owner can offer Triage for this repository
to help label and route issues. Triage reviews are advisory. Write access,
release authority and access to other repositories require separate decisions.

### Proposed review and release checklist

This is a proposal for maintainers. GitHub settings and the existing
[release plan](docs/release-plan.md) still apply.

- Record the PR head SHA and required CI results. Count two distinct eligible
  human reviewers for that SHA. Exclude the author, other contributors to the
  patch and anyone who pushed it. The owner can be one reviewer when independent.
  A new head needs two fresh approvals. If either reviewer is missing, wait.
- Flag changes to workflows, installers, packaging and deployment for owner
  review. Record the impact on documentation, the demo and the public site,
  including “none” when appropriate. The owner handles any private follow-up.
- Before publishing, obtain and record two independent approvals for the exact
  release commit, version and destination. Record the artifact digest before
  promotion. If the candidate changes, obtain both approvals again. Keep owner
  authorization and rollback checks separate. Cover both the [Lite release](.github/workflows/release.yml)
  and the [manual image build](.github/workflows/docker.yml).

## Licensing of contributions

- Your contribution is licensed under the project license, as section 11 of `LICENSE` describes. There is no separate contributor agreement.
- Sign off each commit (`git commit -s`). The sign-off certifies the Developer Certificate of Origin 1.1 (https://developercertificate.org): you wrote the change, or you have the right to submit it under the project license.
- Do not submit code under GPL, AGPL, or any other license that cannot be combined with the project license.
- A new dependency must be under a permissive license (MIT, BSD, Apache-2.0, ISC and similar). MPL-2.0 and LGPL are acceptable only for a dependency used unchanged as a separate library. Anything else needs a maintainer decision before the pull request.
