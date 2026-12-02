"""Hireex-slug → provider-external-id catalog lookup.

The catalog is the seam that lets every adapter stay ignorant of our
internal product slugs. ``start_checkout`` resolves the variant id to
hand to the provider via :func:`resolve_external_id`; the same helper
backs the admin UI's "what variant maps where" table.

Storage lives in the ``payment_processor_products`` table — one row
per ``(processor, hireex_slug)`` pair. The migration that ships this
package seeds the LS rows from existing env values.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from core.billing.processors.base import ProductNotMapped

if TYPE_CHECKING:  # pragma: no cover - typing-only
    from sqlalchemy.ext.asyncio import AsyncSession


async def resolve_external_id(
    session: AsyncSession,
    *,
    processor_slug: str,
    hireex_slug: str,
) -> str:
    """Return the provider's ``external_id`` for ``hireex_slug``.

    Joins ``payment_processor_products`` against
    ``payment_processors`` on ``slug`` so callers do not need to
    pre-resolve the processor's UUID.

    Args:
        session: Active :class:`AsyncSession`. Caller owns commit.
        processor_slug: ``payment_processors.slug`` — typically
            obtained from ``adapter.slug`` or the ``is_active`` row.
        hireex_slug: Internal product slug, e.g. ``plan_plus``,
            ``topup_5usd``, ``nerd_pack``.

    Returns:
        The provider-specific external id (variant id, price id, sku).

    Raises:
        ProductNotMapped: No row exists for the pair. Caller surfaces
            this as a 503 + Sentry alert ("operator action: map this
            product in /admin/billing/products").
    """
    sql = text(
        """
        SELECT pp_prod.external_id
        FROM payment_processor_products AS pp_prod
        JOIN payment_processors AS pp ON pp.id = pp_prod.processor_id
        WHERE pp.slug = :processor_slug
          AND pp_prod.hireex_slug = :hireex_slug
        LIMIT 1
        """,
    )
    result = await session.execute(
        sql,
        {"processor_slug": processor_slug, "hireex_slug": hireex_slug},
    )
    row = result.fetchone()
    if row is None or not row[0]:
        raise ProductNotMapped(
            f"No payment_processor_products row for "
            f"processor={processor_slug!r}, hireex_slug={hireex_slug!r}",
        )
    return str(row[0])


__all__ = ["ProductNotMapped", "resolve_external_id"]
