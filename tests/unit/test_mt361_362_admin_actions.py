"""MT-361 / MT-362 — admin invitations actions + users-list cookie scope.

The original failure mode for both tickets was the residual MT-62
contract: ``effective_cookie_name`` returned ``__Host-hireex-session``
even when the request was over ``http://`` and the resolver had flipped
``Secure`` OFF. Browsers REQUIRE the ``Secure`` attribute on any cookie
whose name starts with ``__Host-`` and silently drop the cookie
otherwise — so a dev login looped back to ``/login`` (MT-62), and on the
admin shell that DID load via the legacy bare cookie, the inner
``/api/admin/*`` proxy fetch landed without a session cookie and every
button looked inert (MT-361) and the users list never resolved (MT-362).

These tests pin :meth:`AuthSettings.resolve_cookie_name` and the
companion :attr:`AuthSettings.effective_cookie_name` property so a
future regression that re-introduces the prefix-without-Secure shape is
caught at unit-test time.
"""

from __future__ import annotations

from core.config import AuthSettings


def _settings(*, cookie_secure: bool, cookie_domain: str | None) -> AuthSettings:
    """Return a fresh ``AuthSettings`` with the two cookie levers set."""
    s = AuthSettings()
    s.cookie_secure = cookie_secure
    s.cookie_domain = cookie_domain
    s.cookie_name = "hireex-session"
    return s


def test_resolve_cookie_name_uses_host_prefix_only_when_secure() -> None:
    """``__Host-`` requires Secure; the helper enforces the contract."""
    cfg = _settings(cookie_secure=True, cookie_domain=None)
    assert cfg.resolve_cookie_name(secure=True) == "__Host-hireex-session"
    # A dev request that flipped Secure OFF must land the bare name.
    assert cfg.resolve_cookie_name(secure=False) == "hireex-session"


def test_resolve_cookie_name_drops_prefix_when_domain_set() -> None:
    """Legacy ``cookie_domain`` deploys keep the bare name unconditionally.

    The ``__Host-`` prefix forbids a Domain attribute; with one set the
    browser would refuse the cookie. The legacy ``.example.com`` deploy
    therefore keeps ``hireex-session`` regardless of the Secure flag.
    """
    cfg = _settings(cookie_secure=True, cookie_domain=".example.com")
    assert cfg.resolve_cookie_name(secure=True) == "hireex-session"
    assert cfg.resolve_cookie_name(secure=False) == "hireex-session"


def test_effective_cookie_name_honours_legacy_prod_default() -> None:
    """The property remains the prod-default shorthand.

    Pre-MT-361, `effective_cookie_name` always returned the prefixed
    name on a host-only deploy. The property now delegates to
    :meth:`resolve_cookie_name` with ``secure=cookie_secure`` so callers
    that read it without a request in scope (e.g. health probes) still
    see the prod-correct shape.
    """
    cfg_prod = _settings(cookie_secure=True, cookie_domain=None)
    assert cfg_prod.effective_cookie_name == "__Host-hireex-session"

    # Operator-pinned cookie_secure=False (rare but valid for HTTPS-
    # without-Secure local dev) drops the prefix.
    cfg_dev = _settings(cookie_secure=False, cookie_domain=None)
    assert cfg_dev.effective_cookie_name == "hireex-session"


# -----------------------------------------------------------------------
# P1-cookie: AuthSettings.cookie_attrs — single source of truth for the
# session cookie attribute bag. Every set_cookie / delete_cookie call
# against the session cookie threads through this method, so a missed
# branch here = a silently-dropped cookie in prod.
# -----------------------------------------------------------------------


def test_cookie_attrs_prod_host_only_yields_host_prefix() -> None:
    """PROD HTTPS with no domain → __Host-hireex-session, no Domain."""
    cfg = _settings(cookie_secure=True, cookie_domain=None)
    attrs = cfg.cookie_attrs(secure=True)
    assert attrs["key"] == "__Host-hireex-session"
    assert attrs["domain"] is None
    assert attrs["path"] == "/"
    assert attrs["secure"] is True
    assert attrs["httponly"] is True
    assert attrs["samesite"] == "lax"


def test_cookie_attrs_prod_domain_scoped_drops_prefix() -> None:
    """PROD HTTPS with cookie_domain → bare name + Domain attr set."""
    cfg = _settings(cookie_secure=True, cookie_domain=".example.com")
    attrs = cfg.cookie_attrs(secure=True)
    assert attrs["key"] == "hireex-session"
    assert attrs["domain"] == ".example.com"
    assert attrs["secure"] is True
    assert attrs["samesite"] == "lax"


def test_cookie_attrs_dev_localhost_drops_secure_and_prefix() -> None:
    """DEV http://localhost → bare name, no Domain, no Secure, Lax."""
    cfg = _settings(cookie_secure=True, cookie_domain=None)
    attrs = cfg.cookie_attrs(secure=False)
    assert attrs["key"] == "hireex-session"
    assert attrs["domain"] is None
    assert attrs["secure"] is False
    assert attrs["httponly"] is True
    assert attrs["samesite"] == "lax"


def test_cookie_attrs_refuses_host_prefix_with_domain() -> None:
    """``__Host-`` + Domain is mutually exclusive — must raise."""
    import pytest

    cfg = _settings(cookie_secure=True, cookie_domain=".example.com")
    # Operator forced the prefix manually — incoherent with Domain.
    cfg.cookie_name = "__Host-hireex-session"
    with pytest.raises(ValueError, match="__Host-"):
        cfg.cookie_attrs(secure=True)


def test_cookie_attrs_refuses_host_prefix_without_secure() -> None:
    """``__Host-`` requires Secure — browsers drop it otherwise."""
    import pytest

    cfg = _settings(cookie_secure=True, cookie_domain=None)
    cfg.cookie_name = "__Host-hireex-session"  # operator-forced
    with pytest.raises(ValueError, match="Secure is False"):
        cfg.cookie_attrs(secure=False)


def test_cookie_attrs_refuses_samesite_none() -> None:
    """SameSite=None is rejected — every HireEx flow is first-party."""
    import pytest

    cfg = _settings(cookie_secure=True, cookie_domain=None)
    cfg.cookie_samesite = "none"
    with pytest.raises(ValueError, match="lax"):
        cfg.cookie_attrs(secure=True)


def test_cookie_attrs_refuses_unknown_samesite() -> None:
    """Typo on SameSite trips the validator (not the browser)."""
    import pytest

    cfg = _settings(cookie_secure=True, cookie_domain=None)
    cfg.cookie_samesite = "laz"
    with pytest.raises(ValueError, match="lax"):
        cfg.cookie_attrs(secure=True)


def test_cookie_attrs_accepts_strict_when_operator_pins_it() -> None:
    """Strict is allowed (escape hatch); Lax is the default."""
    cfg = _settings(cookie_secure=True, cookie_domain=None)
    cfg.cookie_samesite = "strict"
    assert cfg.cookie_attrs(secure=True)["samesite"] == "strict"


def test_validate_runtime_passes_on_default_config() -> None:
    """Stock prod-host-only config must not bail on startup."""
    cfg = _settings(cookie_secure=True, cookie_domain=None)
    cfg.validate_runtime()  # no raise


def test_validate_runtime_passes_on_domain_config() -> None:
    """Domain-scoped prod config also boots cleanly."""
    cfg = _settings(cookie_secure=True, cookie_domain=".example.com")
    cfg.validate_runtime()  # no raise


def test_validate_runtime_bails_on_misconfig() -> None:
    """A nonsensical combo trips startup — better than silent cookie drop."""
    import pytest

    cfg = _settings(cookie_secure=True, cookie_domain=".example.com")
    cfg.cookie_name = "__Host-hireex-session"  # forbidden with Domain
    with pytest.raises(ValueError):
        cfg.validate_runtime()
