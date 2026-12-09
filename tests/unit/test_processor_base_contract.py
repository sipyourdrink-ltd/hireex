"""ABC contract tests — every concrete adapter satisfies the same shape (MT-947).

Each adapter is parametrised once: the parametrisation pulls the live
``REGISTRY`` (so a new adapter file becomes covered for free) and the
test only asserts properties true of EVERY adapter:

* The class is a true subclass of :class:`PaymentProcessor`.
* Every abstract method is overridden (no ``NotImplementedError`` from
  the ABC stub).
* The class-level metadata (``slug``, ``display_name``,
  ``redirect_only``) is present and well-typed.
* :meth:`parse_event` accepts ``b""`` without raising and returns
  ``None`` for the empty-body / no-op event case.
* :meth:`verify_webhook` is a coroutine and accepts the canonical
  argument shape.

Behavioural deeper-dive tests live in adapter-specific files.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest

from core.billing.processors.adapters import (  # noqa: F401 — registers
    lemonsqueezy,
    manual,
)
from core.billing.processors.base import (
    NormalisedEvent,
    PaymentProcessor,
)
from core.billing.processors.registry import REGISTRY


def _all_adapter_classes() -> list[type[PaymentProcessor]]:
    """Return every adapter class registered in ``REGISTRY``."""
    return sorted(REGISTRY.values(), key=lambda c: c.slug)


@pytest.fixture(params=_all_adapter_classes(), ids=lambda c: c.slug)
def adapter_cls(request: pytest.FixtureRequest) -> type[PaymentProcessor]:
    """Yield each registered adapter class for parametrisation."""
    return request.param


def test_adapter_subclass_of_base(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """Every adapter MUST inherit from :class:`PaymentProcessor`."""
    assert issubclass(adapter_cls, PaymentProcessor)
    assert adapter_cls is not PaymentProcessor


def test_adapter_class_attributes(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """Slug + display_name are non-empty strings; redirect_only is bool."""
    assert isinstance(adapter_cls.slug, str) and adapter_cls.slug
    assert isinstance(adapter_cls.display_name, str)
    assert adapter_cls.display_name
    assert isinstance(adapter_cls.redirect_only, bool)


def test_adapter_overrides_every_abstract_method(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """No abstract method may be inherited unimplemented."""
    abstract = getattr(adapter_cls, "__abstractmethods__", frozenset())
    assert abstract == frozenset(), (
        f"{adapter_cls.__name__} forgot to implement: {sorted(abstract)}"
    )


def test_adapter_constructable_with_empty_config(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """An empty ``config`` dict must construct without crashing.

    Adapters report missing-credential states via :meth:`health_check`
    or eager runtime errors on :meth:`refund` / :meth:`start_checkout`,
    NOT at construction. This invariant lets the registry build the
    instance before the operator has filled in ``config_jsonb``.
    """
    instance = adapter_cls({})
    assert isinstance(instance, PaymentProcessor)


def test_adapter_parse_event_empty_body_is_none(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """``parse_event(b"")`` returns ``None`` for every adapter."""
    instance = adapter_cls({})
    assert instance.parse_event(b"") is None


def test_adapter_parse_event_garbage_body_is_none(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """Non-JSON garbage decodes to ``None``, never raises."""
    instance = adapter_cls({})
    assert instance.parse_event(b"<<<not json>>>") is None


def test_adapter_methods_are_async(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """``start_checkout`` / ``verify_webhook`` / ``refund`` /
    ``get_portal_url`` / ``health_check`` are coroutine functions."""
    for name in (
        "start_checkout",
        "verify_webhook",
        "refund",
        "get_portal_url",
        "health_check",
    ):
        attr = getattr(adapter_cls, name)
        assert inspect.iscoroutinefunction(attr), name


def test_adapter_parse_event_signature_is_sync(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """``parse_event`` is sync — the route calls it inside the same task."""
    assert not inspect.iscoroutinefunction(adapter_cls.parse_event)


def test_adapter_health_check_returns_health_shape(
    adapter_cls: type[PaymentProcessor],
) -> None:
    """``health_check`` returns a :class:`ProcessorHealth` with matching slug."""
    instance = adapter_cls({})

    async def _run() -> Any:
        return await instance.health_check()

    # Some adapters (LS) attempt an HTTP call when ``api_key`` is set.
    # An empty config short-circuits, so the call is offline-safe here.
    health = asyncio.run(_run())
    assert health.slug == adapter_cls.slug
    assert isinstance(health.ok, bool)
    assert isinstance(health.message, str)


def test_normalised_event_is_frozen() -> None:
    """``NormalisedEvent`` is immutable (defensive against drive-by mutation)."""
    from datetime import UTC, datetime

    event = NormalisedEvent(
        kind="checkout_completed",
        user_email=None,
        external_customer_id="c-1",
        external_order_id="o-1",
        external_subscription_id=None,
        hireex_slug="plan_plus",
        amount_cents=1500,
        currency="USD",
        raw_event_id="evt-1",
        occurred_at=datetime.now(UTC),
    )
    with pytest.raises((AttributeError, TypeError)):
        event.amount_cents = 9999  # type: ignore[misc]
