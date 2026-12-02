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


def test_seeder_includes_topup_50_spec() -> None:
    """MT-526: the $50 variant must be in the seeder so an operator
    re-run actually creates the LS variant id, not silently skips it."""
    from scripts.seed_lemonsqueezy import _SPECS

    keys = {spec.key for spec in _SPECS}
    assert "topup_50" in keys, (
        "seed_lemonsqueezy._SPECS must include topup_50 — without it "
        "every $50 click 400s at /wallet/topup"
    )
    spec_50 = next(s for s in _SPECS if s.key == "topup_50")
    assert spec_50.price_cents == 5000
    assert not spec_50.is_subscription
