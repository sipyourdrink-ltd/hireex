# Contributing to HireEx

Thanks for the interest. HireEx is solo-maintained source-available software.
Small PRs and bug reports are welcome; bigger changes should start with an
issue so we can align scope before you write code.

## Scope signals

Before opening a PR, skim these to set expectations:

- **The [LICENSE](LICENSE)** — HireEx is non-commercial. Don't send contributions
  that assume commercial use, a managed-service flavour, or a recruiter-side
  angle. Commercial-use exceptions are handled via a separate, paid
  [commercial licence](LICENSE) (contact
  [support@hireex.ai](mailto:support@hireex.ai)).
- **[docs/privacy-and-data.md](docs/privacy-and-data.md)** — describes what
  data the project touches. Changes that would add third-party telemetry
  (analytics, crash reporters, feedback widgets, etc.) will be rejected by
  default. Local, opt-in, self-hosted observability is fine.
- **[docs/architecture.md](docs/architecture.md)** — understand the pipeline
  (ingest → dedup → pre-filter → score → triage) before proposing new
  primitives.

## Local dev

See [docs/contributing.md](docs/contributing.md) for the concrete setup
(venv, migrations, test matrix, MkDocs serve).

Short version:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev,docs]'

docker compose up -d db redis
alembic upgrade head

uvicorn api.main:app --reload      # terminal 1
( cd web && pnpm install && pnpm dev )  # terminal 2
```

## Code standards

- **Python**: `ruff check .`, `ruff format .`, `mypy`. Pydantic v2 at every
  I/O boundary. Google-style docstrings on public surface. 88-col.
- **TypeScript**: ESLint + Prettier. Keep hooks in `web/src/hooks/`, dumb
  components in `web/src/components/`. No `any` without a justifying comment.
- **SQL**: migrations reversible where possible; `down_revision` explicit;
  never edit an existing migration after it has landed on `master`.
- **Commits**: conventional-ish — `feat(scope): ...`, `fix(scope): ...`,
  `chore(scope): ...`, subject ≤ 72 chars.
- **Tests**: changes to scoring, filtering, or prompt structure must ship
  with an eval run. See `docs/contributing.md` for the harness.

## What's likely to land

- Bug fixes with a minimal repro in the PR body.
- New source adapters under `core/sources/` that follow the existing
  protocol.
- New LLM backends under `core/llm/backends/` that implement
  `ScoringBackend` / `PreFilterBackend`.
- Dashboard polish: keyboard shortcuts, new scoring-axis charts, empty-state
  fixes, accessibility improvements.
- Docs improvements, especially in `docs/configuration.md` and
  `docs/privacy-and-data.md`.

## What's unlikely to land

- Telemetry, analytics, or "send usage metrics back home" features.
- Integrations with recruiter-side / ATS-vendor tools.
- Frameworks that replace the deterministic Python orchestration with an
  LLM-driven meta-agent.
- Lockstep bumps to every dependency without a bug being fixed.

## Contributor Licence Agreement

By opening a pull request against this repository (or otherwise submitting a
contribution through GitHub, email, or any other channel), you represent
and agree to the following **Contributor Licence Agreement (CLA)**:

1. **Ownership.** You are the author of your contribution, or you have been
   authorised by the author(s) to submit it. If the contribution was made
   in the course of employment, your employer has waived or consented to
   the submission.

2. **Licence grant to the project.** You grant HireEx, as the
   copyright holder of HireEx, a perpetual, worldwide, non-exclusive,
   royalty-free, irrevocable licence to reproduce, prepare derivative
   works of, publicly display, publicly perform, sublicense, and
   distribute your contribution and such derivative works.

3. **Patent grant.** You grant the copyright holder a perpetual,
   worldwide, non-exclusive, royalty-free, irrevocable licence under any
   patents that you own or control that are necessarily infringed by your
   contribution, to make, have made, use, offer to sell, sell, and import
   the contribution and any combined work that includes it.

4. **Relicensing consent.** You consent that the copyright holder may
   relicense your contribution under any licence the copyright holder
   chooses — including more permissive licences (Apache-2.0, MIT),
   more restrictive licences, or a separate commercial licence — without
   any further notice, compensation, or approval from you, provided the
   new licence is consistent with the project's stated spirit of
   personal-use-first, non-commercial-by-default software.

5. **No warranty.** Your contribution is provided "AS IS", without
   warranty of any kind, express or implied. You disclaim any obligation
   to provide support.

6. **Acknowledgement is the credit.** You are credited in the git
   history (`git log`) and, where appropriate, in release notes. You do
   not acquire any additional attribution, trademark, or publicity
   rights in the project.

By submitting a PR you confirm you have read the CLA and agree to its
terms for that and any subsequent contribution to this repository, until
you revoke this agreement in writing. Withdrawal does not affect
contributions already submitted.

If you cannot agree to this CLA — for example, because of employer policy
— please open an issue describing the constraint before submitting code,
so we can discuss whether a bespoke arrangement is possible.

## Contact

- Bugs / feature requests — [GitHub Issues](https://hireex.ai/support)
- Commercial licensing / partnerships — [support@hireex.ai](mailto:support@hireex.ai)
