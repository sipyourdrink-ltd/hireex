"""MT-526 regression — ``POST /wallet/topup`` accepts only seeded amounts.

Pre-fix: ``amount_usd`` was ``int = Field(ge=5, le=50)`` so any value
in [5..50] passed Pydantic. The LS variant fan-out only knows
{5, 10, 25, 50}; every other amount fell through to a
``ValueError`` whose operator-only message ("run
scripts/seed_lemonsqueezy.py") was raised verbatim into the customer
HTTP 400 toast.

The fix pins ``amount_usd`` to ``Literal[5, 10, 25, 50]`` so the
422 fires at the route boundary with a clean Pydantic error, and
the 400 path scrubs the operator hint.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

from pydantic import ValidationError
import pytest

from api.routes.wallet import TopupRequest


@pytest.mark.parametrize("amount", [5, 10, 25, 50])
def test_topup_request_accepts_seeded_amounts(amount: int) -> None:
    """Each of the four seeded LS variant amounts must validate."""
    body = TopupRequest(amount_usd=amount)
    assert body.amount_usd == amount


@pytest.mark.parametrize("amount", [4, 6, 7, 11, 24, 26, 49, 51, 100])
def test_topup_request_rejects_unseeded_amounts(amount: int) -> None:
    """MT-526: no $7 / $24 / $49 fallthrough to a 400 leak."""
    with pytest.raises(ValidationError):
        TopupRequest(amount_usd=amount)


def test_topup_request_rejects_zero_and_negative() -> None:
    """Zero / negative amounts must fail validation."""
    for bad in (0, -1, -50):
        with pytest.raises(ValidationError):
            TopupRequest(amount_usd=bad)


def _seed_module() -> ModuleType:
    """Load ``scripts/seed_lemonsqueezy.py`` by path.

    ``scripts`` can resolve to ``tests/scripts`` depending on collection
    order, so the module is loaded from its file instead of by name.
    """
    path = Path(__file__).resolve().parents[2] / "scripts" / "seed_lemonsqueezy.py"
    spec = importlib.util.spec_from_file_location("_seed_lemonsqueezy_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve the module by name
    spec.loader.exec_module(module)
    return module


def test_seeder_includes_topup_50_product() -> None:
    """MT-526: the topup_50 product must be in the seeder so an operator
    re-run actually creates the LS variant id, not silently skips it."""
    _PRODUCTS = _seed_module()._PRODUCTS  # noqa: N806

    by_key = {key: (name, is_sub) for key, name, is_sub in _PRODUCTS}
    assert "topup_50" in by_key, (
        "seed_lemonsqueezy._PRODUCTS must include topup_50 — without it "
        "every 50-unit click 400s at /wallet/topup"
    )
    assert by_key["topup_50"][1] is False


def test_seeder_prices_come_from_env_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No product price is hard-coded: unset env vars skip the product."""
    seed = _seed_module()

    for key, _name, _is_sub in seed._PRODUCTS:
        monkeypatch.delenv(seed._price_env_name(key), raising=False)
    specs, skipped = seed._specs_from_env()
    assert specs == []
    assert set(skipped) == {key for key, _n, _s in seed._PRODUCTS}

    monkeypatch.setenv(seed._price_env_name("topup_50"), "1234")
    specs, _skipped = seed._specs_from_env()
    assert [(s.key, s.price_cents) for s in specs] == [("topup_50", 1234)]
