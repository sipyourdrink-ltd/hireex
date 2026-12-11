# Synthetic Claude Duet demo replay

This offline replay exercises the existing three-tool demo MCP contract with one seeded synthetic posting. It uses no candidate data, accounts, connector registration, network requests, or external assistant.

## Run

From a checkout with the locked Python environment:

```sh
uv run --frozen python scripts/duet_demo_replay.py --scenario synthetic
```

A successful replay prints the negotiated protocol version and a job explicitly labeled `SYNTHETIC`. The replay calls `initialize`, `tools/list`, `demo_status`, `list_demo_jobs`, and `get_demo_job` against the local in-memory fixture.

## Fallback and refusal checks

```sh
uv run --frozen python scripts/duet_demo_replay.py --scenario unavailable
uv run --frozen python scripts/duet_demo_replay.py --scenario non-demo-source
uv run --frozen python scripts/duet_demo_replay.py --scenario fourth-tool
uv run --frozen python scripts/duet_demo_replay.py --scenario empty
```

- `unavailable` prints `Demo unavailable` and this document as the static alternative when no connector is verified.
- `non-demo-source` stops with exit code 2 instead of presenting a non-demo row.
- `fourth-tool` stops with exit code 2 when the advertised surface differs from the three demo tools.
- `empty` prints `Empty demo` for an empty synthetic corpus.

The replay does not establish compatibility with any hosted client. It is a local fixture check only. Do not register a connector or supply personal data for it.

## Automated checks

```sh
uv run --frozen --extra dev python -m pytest -q tests/test_demo_mcp.py -k duet_replay
```
