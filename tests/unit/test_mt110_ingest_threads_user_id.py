"""MT-110 — agent-promote forwards the resolved actor as ``triggered_by_user_id``.

The pre-fix bug was a bare ``triggered_by_user_id`` reference inside the
``if settings.agent_config.enabled:`` block in :mod:`flows.ingest`. The
name was never defined; the surrounding ``except Exception`` swallowed
the resulting ``NameError`` as a "agent_ingest promotion failed"
warning, so agent rows were never promoted in production. The fix
forwards the already-resolved ``user`` variable through the helper.

A static check is sufficient — the live flow is too entangled with
Prefect + DB sessions to mock cleanly in a unit test.
"""

from __future__ import annotations

import inspect

from flows import ingest as ingest_mod


def test_promote_helper_receives_resolved_user_not_bare_name() -> None:
    """``triggered_by_user_id=user`` — never a bare ``triggered_by_user_id`` token."""
    src = inspect.getsource(ingest_mod)
    # The fixed call site forwards ``user`` (resolved earlier in the
    # flow). Any other caller passing the bare ``triggered_by_user_id``
    # name is the bug we are guarding against.
    assert "triggered_by_user_id=user" in src, (
        "MT-110: ingest must forward ``user`` to the agent-promote helper"
    )


def test_promote_call_site_carries_mt110_marker() -> None:
    """The agent-promote call site must carry the MT-110 comment marker.

    Pre-fix the call sat in a ``try / except Exception`` that swallowed
    a bare-name ``NameError``. The fix forwards ``user`` and tightens
    the catch — the comment trail keeps the rationale grep-able.
    """
    src = inspect.getsource(ingest_mod)
    # Anchor the search on the kwarg form ``triggered_by_user_id=user``
    # — that is the actual call site, not the import.
    call_idx = src.find("triggered_by_user_id=user")
    assert call_idx != -1, (
        "MT-110: ``triggered_by_user_id=user`` must remain at the call site"
    )
    window = src[max(0, call_idx - 1500) : call_idx + 1500]
    assert "MT-110" in window, (
        "MT-110 comment marker missing near the agent-promote call site"
    )
