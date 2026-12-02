"""MT-567 — wallet GET surfaces the 30-day cost-subsidy delta.

Backend-side regression: the ``WalletGetResponse`` Pydantic model must
declare ``model_spend_subsidised_cents`` so the frontend toast has a
field to read. We do not exercise the SQL aggregate here (covered by
the integration test path on Postgres) — the unit-test guard is that
the schema doesn't drift back to the pre-MT-567 shape.
"""

from __future__ import annotations

import pytest

from api.routes.wallet import WalletGetResponse


def test_wallet_response_exposes_subsidy_field() -> None:
    """``model_spend_subsidised_cents`` must be a declared int field."""
    fields = WalletGetResponse.model_fields
    assert "model_spend_subsidised_cents" in fields, (
        "WalletGetResponse must surface model_spend_subsidised_cents "
        "for MT-567 cost-receipt toast."
    )
    field = fields["model_spend_subsidised_cents"]
    # The default must be 0 — the frontend treats 0 as "no toast" so a
    # missing-data path doesn't accidentally fire the perk surface.
    assert field.default == 0, (
        "model_spend_subsidised_cents must default to 0 so a stale DB / "
        "missing-rows path no-ops the toast cleanly."
    )


def test_subsidy_field_is_integer_typed() -> None:
    """Cents are integers — never floats — to avoid drift on arithmetic."""
    fields = WalletGetResponse.model_fields
    field = fields["model_spend_subsidised_cents"]
    assert field.annotation is int, (
        "model_spend_subsidised_cents must be int-typed (USD cents)."
    )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"model_spend_subsidised_cents": 0}, 0),
        ({"model_spend_subsidised_cents": 110}, 110),
        ({"model_spend_subsidised_cents": -50}, -50),  # below-cost calls
        ({}, 0),  # absent key falls through to default
    ],
)
def test_subsidy_field_round_trips(payload: dict[str, int], expected: int) -> None:
    """The Pydantic model must accept and round-trip the field cleanly."""
    resp = WalletGetResponse(**payload)
    assert resp.model_spend_subsidised_cents == expected
    dumped = resp.model_dump()
    assert dumped["model_spend_subsidised_cents"] == expected
