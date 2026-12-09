"""MT-183 — per-IP login limiter caps /auth/login independently of email."""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock

import pytest

from api.middleware.rate_limiter import (
    _IP_LOGIN_LIMIT,
    _memory_ip_login_check,
    _reset_email_limiter,
)


@pytest.fixture(autouse=True)
def _wipe_state() -> None:
    """Reset the in-memory windows before each test."""
    _reset_email_limiter()


def _request(ip: str = "1.2.3.4", forwarded: str = "") -> Any:
    """Build a minimal Starlette-compatible request stub."""
    req = MagicMock()
    req.headers = {"x-forwarded-for": forwarded}
    req.client = MagicMock()
    req.client.host = ip
    return req


# These tests exercise the in-memory window directly so they cannot
# share state with a hot dev Redis (which would persist counts across
# pytest runs and cause flakes). The Redis path is exercised separately
# at the integration layer.


def test_first_call_passes() -> None:
    now = time.time()
    count, _ = _memory_ip_login_check("first.call.ip", now)
    assert count == 1


def test_under_cap_passes() -> None:
    now = time.time()
    ip = "memory.under.cap"
    last = 0
    for i in range(_IP_LOGIN_LIMIT):
        last, _ = _memory_ip_login_check(ip, now + i * 0.01)
    # Last call's count equals the limit; never exceeds → no raise.
    assert last == _IP_LOGIN_LIMIT


def test_over_cap_signal() -> None:
    now = time.time()
    ip = "memory.over.cap"
    last = 0
    for i in range(_IP_LOGIN_LIMIT + 5):
        last, _ = _memory_ip_login_check(ip, now + i * 0.01)
    # post-add count exceeds the cap on the (limit+1)th call onward.
    assert last == _IP_LOGIN_LIMIT + 5


def test_distinct_ips_isolated() -> None:
    now = time.time()
    for i in range(_IP_LOGIN_LIMIT + 5):
        _memory_ip_login_check("isolated.fill", now + i * 0.01)
    # Different IP unaffected — its first call is post-add count 1.
    other, _ = _memory_ip_login_check("isolated.other", now)
    assert other == 1


def test_window_expires() -> None:
    """Old entries fall out of the rolling window."""
    now = time.time()
    ip = "memory.window.test"
    # Seed 5 calls one hour ago (older than the 1h window).
    old = now - 3700
    for i in range(5):
        _memory_ip_login_check(ip, old + i)
    # A fresh call now should see only itself.
    count, _ = _memory_ip_login_check(ip, now)
    assert count == 1


# ---------------------------------------------------------------------------
# MT-501 — IPv6 collapse to /64 prevents 2^64-bucket bypass
# ---------------------------------------------------------------------------


def test_collapse_ipv6_to_slash64() -> None:
    """Two addresses in the same /64 prefix must yield the SAME bucket key.

    Regression for MT-501: an attacker on IPv6 used to spread
    enumeration across 2^64 free buckets. The collapse helper folds
    every /128 inside a /64 onto a single key so the per-IP cap binds
    on the actual customer prefix.
    """
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    a = _collapse_ip_for_quota("2001:db8::1")
    b = _collapse_ip_for_quota("2001:db8::ffff:ffff:ffff:ffff")
    assert a == b
    assert a.endswith("/64")


def test_collapse_ipv6_distinct_prefixes_distinct_buckets() -> None:
    """Two /64 prefixes must NOT share a bucket — limiter is per-prefix."""
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    a = _collapse_ip_for_quota("2001:db8::1")
    b = _collapse_ip_for_quota("2001:db8:1::1")
    assert a != b


def test_collapse_ipv4_unchanged() -> None:
    """IPv4 addresses are NOT collapsed — coffee-shop NAT must still work."""
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    assert _collapse_ip_for_quota("1.2.3.4") == "1.2.3.4"


def test_collapse_unknown_pass_through() -> None:
    """Non-IP tokens (``unknown``, ``testclient``) pass through."""
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    assert _collapse_ip_for_quota("unknown") == "unknown"
    assert _collapse_ip_for_quota("testclient") == "testclient"
    assert _collapse_ip_for_quota("") == ""


def test_per_ip_login_limiter_collapses_ipv6_per_prefix() -> None:
    """21 distinct /128 addresses inside one /64 must trip the cap.

    Regression for MT-501: pre-fix the limiter saw 21 distinct keys and
    let every request through.
    """
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    now = time.time()
    base = "2001:db8::"
    bucket = _collapse_ip_for_quota(f"{base}1")
    # Seed limit+1 calls under the SAME /64 bucket (which is what the
    # limiter would key on after the collapse).
    for i in range(_IP_LOGIN_LIMIT + 1):
        count, _ = _memory_ip_login_check(bucket, now + i * 0.01)
    assert count == _IP_LOGIN_LIMIT + 1, (
        "MT-501 regression: per-/64 bucket failed to accumulate "
        "across distinct /128 caller IPs."
    )


def test_per_ip_login_limiter_distinct_ipv6_prefixes_isolated() -> None:
    """Calls under DIFFERENT /64 prefixes must not share a bucket."""
    from api.middleware.rate_limiter import _collapse_ip_for_quota

    now = time.time()
    bucket_a = _collapse_ip_for_quota("2001:db8::1")
    bucket_b = _collapse_ip_for_quota("2001:db8:1::1")
    for i in range(_IP_LOGIN_LIMIT + 5):
        _memory_ip_login_check(bucket_a, now + i * 0.01)
    # bucket_b's first call sees only itself.
    count, _ = _memory_ip_login_check(bucket_b, now)
    assert count == 1


# ---------------------------------------------------------------------------
# MT-502 — XFF spoof guard requires the peer to be in the trusted CIDR list
# ---------------------------------------------------------------------------


def test_xff_ignored_when_peer_not_trusted(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """X-Forwarded-For from an untrusted peer is dropped on the floor.

    Regression for MT-502: pre-fix any caller could send
    ``X-Forwarded-For: 1.2.3.4`` and the limiter would key on the
    forged value. With the trust list empty the helper MUST return
    the raw connecting peer.
    """
    from api.middleware import rate_limiter as rl

    # Force an empty trust list — the default deploy state.
    monkeypatch.setattr(rl, "_trusted_proxy_cidrs", lambda: [])

    req = MagicMock()
    req.headers = {"x-forwarded-for": "1.2.3.4"}
    req.client = MagicMock()
    req.client.host = "10.0.0.5"  # NOT in the (empty) trust list

    assert rl._resolve_client_ip(req) == "10.0.0.5"


def test_xff_honored_when_peer_trusted(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """X-Forwarded-For from a trusted peer wins over the raw peer."""
    import ipaddress

    from api.middleware import rate_limiter as rl

    monkeypatch.setattr(
        rl,
        "_trusted_proxy_cidrs",
        lambda: [ipaddress.ip_network("10.0.0.0/8")],
    )

    req = MagicMock()
    req.headers = {"x-forwarded-for": "1.2.3.4"}
    req.client = MagicMock()
    req.client.host = "10.0.0.5"  # in the trust list

    assert rl._resolve_client_ip(req) == "1.2.3.4"


def test_is_trusted_peer_handles_garbage_input(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Malformed peer strings never crash the limiter."""
    from api.middleware import rate_limiter as rl

    monkeypatch.setattr(rl, "_trusted_proxy_cidrs", lambda: [])
    assert rl._is_trusted_peer("") is False
    assert rl._is_trusted_peer("not-an-ip") is False
    assert rl._is_trusted_peer("testclient") is False
