"""Score the synthetic postings with local Ollama models through the real scoring path.

    uv run python scripts/eval_model_tiers.py --models qwen3:4b-instruct-2507-q4_K_M ministral-3:8b
    uv run python scripts/eval_model_tiers.py --models ... --out results.json

Not part of pytest: it runs real local inference. Each posting in
``tests/fixtures/synthetic_postings/postings.json`` is scored against the
fictional candidate in ``candidate_profile.toml`` by
:class:`core.scoring.engine.JobScorer` with an
:class:`core.llm.backends.openrouter.OpenRouterBackend` in local-model mode
(the same request, schema and parsing the product uses), and the unified
score (:func:`core.scoring.formulas.final_score_from_job_score`) is mapped to
a fit band with the product's recommendation thresholds.

Only the Ollama server given by ``--base-url`` is contacted, and it must be a
loopback address: nothing leaves the machine. The LLM response cache is off
so every posting is a fresh generation.

Per model it reports: schema-valid rate, exact band agreement,
within-one-band agreement, Spearman rank correlation between the unified
score and the labelled band, median latency per posting (after one untimed
warm-up call that loads the model), the memory Ollama reports for the
loaded model, prompt token counts and the model's size and licence.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import ipaddress
import json
import logging
import os
from pathlib import Path
import platform
import statistics
import sys
import time
import tomllib
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# Single-user mode: the user's own model-server address is honoured.
os.environ.setdefault("HIREEX_AUTH__LOCAL_SINGLE_USER", "true")

import httpx  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures" / "synthetic_postings"
BAND_ORDER = {"weak": 0, "medium": 1, "strong": 2}


def _loopback_only(base_url: str) -> str:
    host = urlsplit(base_url).hostname or ""
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        sys.exit(f"--base-url must be a loopback address, got {base_url!r}")
    return base_url.rstrip("/")


class _RetryCounter(logging.Handler):
    """Counts the backend's "primary model ... failed" retries."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage().startswith("primary model "):
            self.count += 1


def band_for(score: float, thresholds: dict[str, float]) -> str:
    if score >= thresholds["strong"]:
        return "strong"
    if score >= thresholds["medium"]:
        return "medium"
    return "weak"


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Spearman's rho with average ranks for ties (None if undefined)."""
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx == 0 or vy == 0:
        return None
    return round(cov / (vx * vy) ** 0.5, 3)


def _licence_name(text: str) -> str:
    head = " ".join(text.split())[:400].lower()
    if "apache license" in head:
        return "Apache-2.0"
    if "mit license" in head or head.startswith("mit"):
        return "MIT"
    return "see licence text"


async def _ollama(base: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base, timeout=30.0, trust_env=False)


async def model_facts(client: httpx.AsyncClient, model: str) -> dict[str, Any]:
    tags = (await client.get("/api/tags")).json().get("models", [])
    entry = next(
        (m for m in tags if m.get("name") == model or m.get("model") == model), None
    )
    if entry is None:
        raise SystemExit(f"model {model!r} is not installed in this Ollama")
    show = (await client.post("/api/show", json={"model": model})).json()
    info = show.get("model_info") or {}
    ctx = next((v for k, v in info.items() if k.endswith(".context_length")), None)
    details = entry.get("details") or {}
    return {
        "size_bytes": entry.get("size"),
        "parameter_size": details.get("parameter_size"),
        "quantization": details.get("quantization_level"),
        "family": details.get("family"),
        "context_length_max": ctx,
        "licence": _licence_name(show.get("license") or ""),
        "licence_first_line": (show.get("license") or "").strip().splitlines()[0][:120]
        if show.get("license")
        else "",
    }


async def loaded_memory(client: httpx.AsyncClient, model: str) -> dict[str, Any]:
    for m in (await client.get("/api/ps")).json().get("models", []):
        if m.get("name") == model or m.get("model") == model:
            return {
                "size": m.get("size"),
                "size_vram": m.get("size_vram"),
                "context_length": m.get("context_length"),
            }
    return {}


async def evaluate(model: str, base: str, prompt_path: Path) -> dict[str, Any]:  # noqa: PLR0915
    from core.agent_setup.ollama import HIREEX_NUM_CTX, OllamaClient
    from core.cache import redis_helper
    from core.config import CandidateProfile, get_settings
    from core.llm.backends import openrouter
    from core.profile.traits import strip_excluded_profile_traits
    from core.scoring.engine import JobScorer
    from core.scoring.formulas import final_score_from_job_score

    redis_helper.cache = None  # every posting is a fresh generation
    user = {
        "backend": "ollama",
        "llm_local_model": model,
        "llm_local_base_url": base,
    }
    openrouter.load_user_settings = lambda *_a, **_k: dict(user)  # type: ignore[assignment]

    data = json.loads((FIXTURES / "postings.json").read_text(encoding="utf-8"))
    thresholds = data["bands"]
    raw_profile = tomllib.loads(
        (FIXTURES / "candidate_profile.toml").read_text(encoding="utf-8")
    )
    profile = CandidateProfile(**strip_excluded_profile_traits(raw_profile))

    def make_scorer() -> tuple[Any, JobScorer]:
        backend = openrouter.OpenRouterBackend(get_settings(), user_id=uuid4())
        return backend, JobScorer(get_settings(), backend, prompt_path=prompt_path)

    async with await _ollama(base) as client:
        facts = await model_facts(client, model)
        # The model as pulled, with the server's default context window.
        _, plain = make_scorer()
        try:
            await plain.score(data["postings"][0], profile)
            default_context = "ok"
        except Exception as exc:
            default_context = f"{type(exc).__name__}: {str(exc)[:120]}"
        # What the setup server registers: hireex-<model> with a larger context.
        variant = await OllamaClient(base).create_variant(model, HIREEX_NUM_CTX)
        user["llm_local_model"] = variant
        backend, scorer = make_scorer()
        warm_start = time.perf_counter()
        warm_ok = True
        try:
            await scorer.score(data["postings"][0], profile)
        except Exception:
            warm_ok = False
        warmup_s = round(time.perf_counter() - warm_start, 1)
        peak: dict[str, Any] = await loaded_memory(client, variant)

        # The backend retries a failed first answer once (same model in local
        # mode) and logs "primary model ... failed"; count those per posting.
        retries = _RetryCounter()
        logging.getLogger(openrouter.__name__).addHandler(retries)
        rows: list[dict[str, Any]] = []
        for posting in data["postings"]:
            start = time.perf_counter()
            retries.count = 0
            row: dict[str, Any] = {"id": posting["id"], "label": posting["label"]}
            try:
                result = await scorer.score(posting, profile)
                unified = final_score_from_job_score(result)
                row.update(
                    valid=True,
                    unified=round(unified, 1),
                    match_score=result.match_score,
                    band=band_for(unified, thresholds),
                )
            except Exception as exc:
                row.update(valid=False, error=f"{type(exc).__name__}: {str(exc)[:160]}")
            row["latency_s"] = round(time.perf_counter() - start, 2)
            row["first_try_valid"] = row["valid"] and retries.count == 0
            meta = backend.pop_last_call_meta()
            row["prompt_tokens"] = meta[0] if meta else None
            row["completion_tokens"] = meta[1] if meta else None
            mem = await loaded_memory(client, variant)
            if (mem.get("size") or 0) > (peak.get("size") or 0):
                peak = mem
            rows.append(row)
            print(
                f"  {model} {posting['id']} {row.get('band', 'INVALID')} {row['latency_s']}s",
                flush=True,
            )

    logging.getLogger(openrouter.__name__).removeHandler(retries)
    valid = [r for r in rows if r["valid"]]
    exact = sum(1 for r in valid if r["band"] == r["label"])
    within = sum(
        1 for r in valid if abs(BAND_ORDER[r["band"]] - BAND_ORDER[r["label"]]) <= 1
    )
    n = len(rows)
    prompt_tokens = [r["prompt_tokens"] for r in rows if r.get("prompt_tokens")]
    return {
        "model": model,
        "variant": variant,
        "num_ctx": HIREEX_NUM_CTX,
        "default_context_result": default_context,
        **facts,
        "postings": n,
        "valid_rate": round(len(valid) / n, 3),
        "first_try_valid_rate": round(
            sum(1 for r in rows if r["first_try_valid"]) / n, 3
        ),
        "exact_band_agreement": round(exact / n, 3),
        "within_one_band_agreement": round(within / n, 3),
        "spearman": spearman(
            [r["unified"] for r in valid],
            [float(BAND_ORDER[r["label"]]) for r in valid],
        ),
        "median_latency_s": round(statistics.median(r["latency_s"] for r in rows), 1),
        "warmup_s": warmup_s,
        "warmup_ok": warm_ok,
        "peak_loaded_bytes": peak.get("size"),
        "peak_loaded_vram_bytes": peak.get("size_vram"),
        "runtime_context_length": peak.get("context_length"),
        "max_prompt_tokens": max(prompt_tokens) if prompt_tokens else None,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument(
        "--prompt",
        type=Path,
        default=None,
        help="scoring prompt (default: prompts/score_job.md, else the shipped example)",
    )
    parser.add_argument(
        "--out", type=Path, default=None, help="write full results as JSON"
    )
    args = parser.parse_args()
    base = _loopback_only(args.base_url)
    prompt = args.prompt
    if prompt is None:
        own = REPO / "prompts" / "score_job.md"
        prompt = own if own.is_file() else REPO / "prompts" / "score_job.example.md"

    results = []
    for model in args.models:
        print(f"== {model}", flush=True)
        results.append(asyncio.run(evaluate(model, base, prompt)))
    report = {
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
        "machine": {
            "os": platform.system(),
            "arch": platform.machine(),
        },
        "prompt": str(prompt.relative_to(REPO))
        if prompt.is_relative_to(REPO)
        else prompt.name,
        "results": results,
    }
    print(
        f"{'model':40} {'valid':>6} {'exact':>6} {'within1':>7} {'rho':>6} {'med s':>6} {'GB':>5}"
    )
    for r in results:
        size = (r["size_bytes"] or 0) / 1e9
        print(
            f"{r['model']:40} {r['valid_rate']:6.2f} {r['exact_band_agreement']:6.2f} "
            f"{r['within_one_band_agreement']:7.2f} {r['spearman']!s:>6} "
            f"{r['median_latency_s']:6.1f} {size:5.1f}"
        )
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
