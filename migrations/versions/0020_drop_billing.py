"""Drop the plan, wallet, payment-webhook and referral tables.

Revision ID: 0020_drop_billing
Revises: 0019_notification_retention
Create Date: 2026-12-10

The application no longer has a payment surface, so nothing reads or writes
the objects that ``0014_billing`` created. This revision removes them:

* tables ``billing_plans``, ``billing_accounts``, ``billing_ledger``,
  ``billing_webhook_events``, ``referral_codes`` and ``referral_redemptions``,
  together with their indexes, row-level-security policies and grants;
* policy ``users_billing_worker_read`` on ``users``, which let a transaction
  stamped ``app.billing_worker='1'`` read user rows. No code sets that stamp
  any more.

Any rows in those tables are deleted. A default installation never wrote to
them: plans were empty and no provider was configured.

Downgrade recreates the empty objects exactly as ``0014_billing`` defines
them, so the chain can still be walked down through that revision.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0020_drop_billing"
down_revision: str | None = "0019_notification_retention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Children first: every table references ``users`` only, and nothing else
# references these tables.
TABLES: tuple[str, ...] = (
    "referral_redemptions",
    "referral_codes",
    "billing_webhook_events",
    "billing_ledger",
    "billing_accounts",
    "billing_plans",
)


def _billing_revision() -> ModuleType:
    """Load the sibling ``0014_billing`` revision, the source of the DDL."""

    path = Path(__file__).with_name("0014_billing.py")
    spec = importlib.util.spec_from_file_location("hireex_revision_0014_billing", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load migration {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS users_billing_worker_read ON users")
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")


def downgrade() -> None:
    _billing_revision().upgrade()
