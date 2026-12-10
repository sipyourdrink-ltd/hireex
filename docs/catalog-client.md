# Revisit a reviewed vacancy

Try one fictional job from the bundled examples on your computer. The catalog
fixture listens on loopback and reads only the checked-in examples. Hireex
runs normally when the fixture is stopped.

From a source checkout with Python 3.12+, start the fixture in one terminal.

```sh
python3 tools/catalog_fixture.py --port 8765
```

In a second terminal, run the client from the same checkout. The frozen
dependency install requires uv. After that, each command uses only loopback.

```sh
uv sync --frozen
JOB=job_5ffdfe9f822c07fadfbf9581a2a9f1cf500ae2fdb630ba0f939c369571c63e48
uv run --frozen python -m domain.vacancy_catalog "$JOB" --port 8765
uv run --frozen python -m domain.vacancy_catalog "$JOB" --compare --port 8765
uv run --frozen python -m domain.vacancy_catalog "$JOB" --since 1 --port 8765
```

The first call returns `current` and `open`. The comparison shows the employer
reporting US and two boards repeating one worldwide claim from the same feed.
The final call shows the fictional reopening at revision 2. Passing `--since 2`
returns an empty change list and checks the current facts again. The fixture
shifts the checked-in timestamps once at startup, preserving source ages and
expiry intervals. Its dates describe the replay.

To check when the employer last confirmed the US hiring region, send the
claim fingerprint from the offline job card to the loopback fixture.

```sh
curl -sS --json '{"lookup":"claim_99a6cead2daeeb6b14ac4f3836855a0615a8efe8a43807e19ebe50c7253b6eff"}' \
  http://127.0.0.1:8765/v1/check_claim
```

The response identifies the job, public source, field and literal value. Check
`fresh` before using the value. An expired statement retains its last check and
expiry date. An unknown or withdrawn fingerprint returns `recognized: false`.

To reproduce an outage, stop the fixture with Ctrl+C and run the first lookup
again. It exits with status 1 and returns `unavailable` with job status
`unknown`. Restart the fixture with `--scenario rate-limited`, `unavailable`,
`expired`, `withdrawn`, or `closed` to exercise each response independently.
Only the closed scenario returns a confirmed closure.

The catalog defaults to port 8765. To use it alongside the personal Hireex
MCP server, keep that server on stdio or start it with
`uv run --frozen hireex-mcp --http --port 8766` and connect your client to
`http://127.0.0.1:8766/mcp`. The Hireex app stays on port 8080. You can also
choose a different catalog port by passing the same `--port` to the fixture and
the catalog client.

The lookup takes one vacancy or claim fingerprint. Job history also accepts a
revision cursor. Saved profiles and application decisions stay local to Hireex.
