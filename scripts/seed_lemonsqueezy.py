"""Idempotent Lemon Squeezy seeder for HireEx (MT-09).

Lists existing variants in the configured store and creates the five
HireEx pricing artefacts when missing:

* Plus subscription: $9 / month (USD)
* Pro  subscription: $24 / month (USD)
* Wallet top-ups (one-time): $5 / $10 / $25

The script writes the resulting variant IDs to
``dev/runbooks/lemonsqueezy-variant-ids.md`` (template). The operator
copies them into ``pr/.env`` under the ``LEMONSQUEEZY_*_VARIANT_ID``
names — the seed script never edits ``.env`` directly (per ticket
prohibition: "do NOT read or paste real values from pr/.env").

Usage::

    uv run python scripts/seed_lemonsqueezy.py

Re-running the script is safe — it never duplicates variants and
mirrors the Kreon ``seed_stripe_products.py`` cadence (compare names
case-insensitively, create only when nothing matches).

Per ticket §"hard prohibitions": no real LS API calls in tests; this
script is intentionally `__main__`-gated so importing it does NOT
trigger network IO.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import sys
from typing import Any

import httpx

from core.config import get_settings

logger = logging.getLogger("seed_lemonsqueezy")


# The five HireEx-specific products. Names are matched case-
# insensitively against ``data.attributes.name`` on existing LS
# variants so a re-run is a no-op.
@dataclass(frozen=True, slots=True)
class _Spec:
    """One target variant — name + price + recurrence."""

    key: str  # local identifier echoed in the runbook table
    name: str  # human-visible name in the LS dashboard
    price_cents: int
    is_subscription: bool


_SPECS: tuple[_Spec, ...] = (
    _Spec("plus", "HireEx Plus", 900, True),
    _Spec("pro", "HireEx Pro", 2400, True),
    _Spec("topup_5", "HireEx Wallet Top-up $5", 500, False),
    _Spec("topup_10", "HireEx Wallet Top-up $10", 1000, False),
    _Spec("topup_25", "HireEx Wallet Top-up $25", 2500, False),
    # MT-526: $50 was promised by the wallet route + UI but missing from
    # the seeder, so an operator-run still left ``topup_50`` mapping to
    # ``None`` and every $50 click 400'd at the route boundary.
    _Spec("topup_50", "HireEx Wallet Top-up $50", 5000, False),
    # MT-51 Nerd Pack — paid sub-flag on Plus/Pro that unlocks read-only
    # views of the engineering surfaces. Standalone subscription variant
    # (one-line UX); the 15 % bundle discount is rendered marketing-side
    # and can be wired to a separate "bundle" variant later.
    _Spec("nerd_pack", "HireEx Nerd Pack", 199, True),
)


_RUNBOOK_PATH = Path("dev/runbooks/lemonsqueezy-variant-ids.md")


def _headers(api_key: str) -> dict[str, str]:
    """Standard JSON:API headers for the LS REST surface."""
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/vnd.api+json",
        "Content-Type": "application/vnd.api+json",
    }


async def _list_existing_variants(
    client: httpx.AsyncClient,
    base: str,
    api_key: str,
    store_id: str,
) -> list[dict[str, Any]]:
    """Return every variant attached to any product in ``store_id``.

    The LS REST API rejects ``filter[store_id]`` on ``/v1/variants``
    (400 Bad Request — only ``filter[product_id]`` and
    ``filter[status]`` are supported there). Walk the
    ``/v1/products?filter[store_id]=…`` collection first and follow up
    with one ``/v1/variants?filter[product_id]=…`` call per product.
    Both endpoints paginate via ``links.next``.
    """
    # 1. List products in the store.
    products: list[dict[str, Any]] = []
    next_url: str | None = f"{base}/products?filter[store_id]={store_id}&page[size]=100"
    while next_url:
        resp = await client.get(next_url, headers=_headers(api_key))
        resp.raise_for_status()
        body = resp.json()
        products.extend(body.get("data") or [])
        next_url = (body.get("links") or {}).get("next")

    # 2. For each product, fetch its variants.
    out: list[dict[str, Any]] = []
    for prod in products:
        pid = prod.get("id")
        if not pid:
            continue
        next_url = f"{base}/variants?filter[product_id]={pid}&page[size]=100"
        while next_url:
            resp = await client.get(next_url, headers=_headers(api_key))
            resp.raise_for_status()
            body = resp.json()
            out.extend(body.get("data") or [])
            next_url = (body.get("links") or {}).get("next")
    return out


def _match_existing(spec: _Spec, variants: list[dict[str, Any]]) -> str | None:
    """Return the LS variant id whose ``name`` matches ``spec`` (case-insensitive)."""
    target = spec.name.strip().lower()
    for variant in variants:
        attrs = variant.get("attributes") or {}
        name = str(attrs.get("name") or "").strip().lower()
        if name == target:
            return str(variant.get("id"))
    return None


async def _create_product(
    client: httpx.AsyncClient,
    base: str,
    api_key: str,
    store_id: str,
    spec: _Spec,
) -> dict[str, Any]:
    """Create one LS product (its first variant rides along).

    LS doesn't expose a ``POST /variants`` for first-time creation —
    you create a product and the API mints variant 0 automatically.
    The follow-up (price, interval) is set via ``POST /variants`` only
    for additional variants on the same product, which we do not need
    here (one variant per HireEx product).
    """
    payload = {
        "data": {
            "type": "products",
            "attributes": {
                "name": spec.name,
                "price": spec.price_cents,
                # LS recurrence: "subscription" or "one-time".
                "recurring": spec.is_subscription,
                "recurring_interval": "month" if spec.is_subscription else None,
            },
            "relationships": {
                "store": {
                    "data": {"type": "stores", "id": store_id},
                },
            },
        },
    }
    resp = await client.post(
        f"{base}/products",
        headers=_headers(api_key),
        json=payload,
    )
    resp.raise_for_status()
    return resp.json()


async def _resolve_or_create(
    client: httpx.AsyncClient,
    base: str,
    api_key: str,
    store_id: str,
    spec: _Spec,
    variants: list[dict[str, Any]],
) -> tuple[str | None, bool]:
    """Return ``(variant_id_or_None, created_now)`` for ``spec``.

    Returns ``(None, False)`` when the product is missing AND the LS
    REST API rejects POST /v1/products (which it does on every store
    we have ever tested — products are dashboard-only on the current
    LS API). The caller surfaces a "create manually" hint instead of
    crashing the rest of the run.
    """
    existing = _match_existing(spec, variants)
    if existing:
        return existing, False
    try:
        body = await _create_product(client, base, api_key, store_id, spec)
    except httpx.HTTPStatusError as exc:
        # 405 Method Not Allowed = LS API doesn't accept POST /products
        # for this account; 422 = validation rejection. Either way we
        # can't auto-create — fall through with a None id.
        if exc.response.status_code in {405, 422}:
            logger.warning(
                "LS rejects POST /products for %r (HTTP %s); create "
                "the product manually in the LS dashboard then re-run.",
                spec.name,
                exc.response.status_code,
            )
            return None, False
        raise
    # The product response doesn't directly include the new variant id —
    # re-list to pick it up. This is a one-time cost during seeding.
    refreshed = await _list_existing_variants(client, base, api_key, store_id)
    variants[:] = refreshed
    new_id = _match_existing(spec, refreshed)
    if not new_id:
        raise RuntimeError(
            f"Created product {spec.name!r} but could not find its variant: {body!r}",
        )
    return new_id, True


def _write_runbook(rows: list[tuple[_Spec, str | None, bool]]) -> None:
    """Write the variant-id table to the runbook (idempotent template)."""
    _RUNBOOK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [
        "# Lemon Squeezy variant IDs (HireEx)",
        "",
        "Generated by `scripts/seed_lemonsqueezy.py`. Copy these into",
        "`pr/.env` under the matching `LEMONSQUEEZY_*_VARIANT_ID` names —",
        "the seed script intentionally does NOT touch `.env`.",
        "",
        "| Plan / top-up | LS variant ID | Created on this run |",
        "| --- | --- | --- |",
    ]
    env_pairs: list[str] = []
    env_name_for_key = {
        "plus": "LEMONSQUEEZY_PLUS_VARIANT_ID",
        "pro": "LEMONSQUEEZY_PRO_VARIANT_ID",
        "topup_5": "LEMONSQUEEZY_TOPUP_5_VARIANT_ID",
        "topup_10": "LEMONSQUEEZY_TOPUP_10_VARIANT_ID",
        "topup_25": "LEMONSQUEEZY_TOPUP_25_VARIANT_ID",
        "nerd_pack": "LEMONSQUEEZY_NERD_PACK_VARIANT_ID",
    }
    missing: list[_Spec] = []
    for spec, vid, created in rows:
        if vid is None:
            lines.append(
                f"| {spec.name} | _**missing — create in LS dashboard**_ | no |"
            )
            missing.append(spec)
            continue
        lines.append(f"| {spec.name} | `{vid}` | {'yes' if created else 'no'} |")
        env_pairs.append(f"{env_name_for_key[spec.key]}={vid}")
    lines.extend(
        [
            "",
            "## Env block (paste into `pr/.env`)",
            "",
            "```env",
            *env_pairs,
            "```",
            "",
        ],
    )
    if missing:
        lines.extend(
            [
                "## Manual product creation needed",
                "",
                "The LS REST API does not accept POST /v1/products. Create",
                "these products in the LS dashboard, then re-run this seeder:",
                "",
            ],
        )
        for spec in missing:
            recurrence = "monthly subscription" if spec.is_subscription else "one-time"
            price_dollars = spec.price_cents / 100
            lines.append(
                f"- **{spec.name}** — ${price_dollars:.2f} {recurrence}",
            )
        lines.append("")
    _RUNBOOK_PATH.write_text("\n".join(lines), encoding="utf-8")


async def main() -> int:
    """Run the seeder. Returns a process exit code."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = get_settings().billing
    if not cfg.api_key:
        logger.error("LEMONSQUEEZY_API_KEY missing — set it in pr/.env first.")
        return 2
    if not cfg.store_id:
        logger.error("LEMONSQUEEZY_STORE_ID missing — set it in pr/.env first.")
        return 2

    rows: list[tuple[_Spec, str | None, bool]] = []
    async with httpx.AsyncClient(timeout=20.0) as client:
        existing = await _list_existing_variants(
            client,
            cfg.api_base,
            cfg.api_key,
            cfg.store_id,
        )
        for spec in _SPECS:
            variant_id, created = await _resolve_or_create(
                client,
                cfg.api_base,
                cfg.api_key,
                cfg.store_id,
                spec,
                existing,
            )
            logger.info(
                "%s %s — variant=%s",
                "created" if created else "exists",
                spec.name,
                variant_id,
            )
            rows.append((spec, variant_id, created))
    _write_runbook(rows)
    logger.info("Wrote runbook: %s", _RUNBOOK_PATH)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(asyncio.run(main()))
