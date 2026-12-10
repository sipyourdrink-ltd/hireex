"""Integration tests for ``GET /admin/docs`` and ``GET /admin/docs/{slug}`` (MT-48).

Covers:
* 200 on GET tree as admin.
* 403 on GET tree as non-admin.
* 200 on individual slug GET.
* 404 on unknown slug.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.db.models import User

# ---------------------------------------------------------------------------
# Minimal fake session — docs route doesn't touch the DB.
# ---------------------------------------------------------------------------


class _NoopSession:
    async def execute(self, *_a: Any, **_kw: Any) -> Any:
        return None

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
    )


def _plain_user() -> User:
    return User(
        id=uuid4(),
        email="user@example.com",
        is_admin=False,
        is_ultra_admin=False,
    )


def _build_app(user: User, *, apply_admin_gate: bool = False) -> FastAPI:
    """Build a minimal FastAPI app with the admin router mounted.

    Args:
        user: Resolved user returned by all auth deps.
        apply_admin_gate: When True the router is mounted with
            ``dependencies=[Depends(require_admin)]``, mirroring production.
            The real ``require_admin`` dep fires for non-admin users.
    """
    app = FastAPI()
    if apply_admin_gate:
        app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])
    else:
        app.include_router(build_admin_router())

    session = _NoopSession()

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user

    if not apply_admin_gate:
        # Bypass the guard so route body runs without DB auth.
        app.dependency_overrides[require_admin] = lambda: user

    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestAdminDocsList:
    def test_admin_gets_200_with_list(self) -> None:
        """Admin user receives the grouped doc tree."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs")
        assert r.status_code == 200, r.text
        body = r.json()
        assert isinstance(body, list)
        # At least one group returned.
        assert len(body) > 0
        first_group = body[0]
        assert "group" in first_group
        assert "items" in first_group
        # Each item has the expected shape.
        for item in first_group["items"]:
            assert "slug" in item
            assert "title" in item
            assert "has_ru" in item

    def test_non_admin_gets_403(self) -> None:
        """Non-admin user is rejected by the mount-level ``require_admin``."""
        plain = _plain_user()
        # Mount with the real gate so the 403 actually fires.
        app = _build_app(plain, apply_admin_gate=True)
        with TestClient(app, raise_server_exceptions=False) as client:
            r = client.get("/admin/docs")
        assert r.status_code == 403


class TestAdminDocsGet:
    def test_known_slug_returns_200_with_markdown(self) -> None:
        """A known slug returns the doc content."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/ingestion")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["slug"] == "ingestion"
        assert isinstance(body["content_md"], str)
        assert len(body["content_md"]) > 0
        assert "last_updated" in body
        assert "content_md_ru" in body

    def test_unknown_slug_returns_404(self) -> None:
        """A slug not in the static allowlist returns 404."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/does-not-exist-at-all")
        assert r.status_code == 404

    def test_nested_slug_returns_200(self) -> None:
        """Nested slug (e.g. guides/prefilter-usage) is resolved."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/guides/prefilter-usage")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["slug"] == "guides/prefilter-usage"

    def test_model_keys_slug_documents_own_keys(self) -> None:
        """``model-keys`` documents bring-your-own-key; the old slugs are gone."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            gone = [
                client.get("/admin/docs/wallet-and-billing"),
                client.get("/admin/docs/billing"),
            ]
            r = client.get("/admin/docs/model-keys")
        assert [g.status_code for g in gone] == [404, 404]
        assert r.status_code == 200, r.text
        assert "own" in r.json()["content_md"].lower()

    def test_russian_translation_present_for_ingestion(self) -> None:
        """ingestion slug returns non-null content_md_ru (translation shipped)."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/ingestion")
        assert r.status_code == 200, r.text
        body = r.json()
        # Translation was written as part of MT-48.
        assert isinstance(body["content_md_ru"], str)
        assert len(body["content_md_ru"]) > 0

    def test_russian_translation_contains_cyrillic(self) -> None:
        """MT-363 — the RU body must contain at least one Cyrillic char.

        Guards against a regression where ``_ru_path`` is wired to a stub
        that mirrors EN bytes (e.g. a build step that copies EN to RU
        when a translation is missing). The acceptance criterion in the
        ticket asks for end-to-end RU delivery — the simplest content
        check that survives without false positives is ``[А-Яа-я]``.
        """
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/ingestion")
        assert r.status_code == 200, r.text
        body = r.json()
        ru_body = body["content_md_ru"]
        assert ru_body is not None
        assert any("Ѐ" <= ch <= "ӿ" for ch in ru_body), (
            "RU body has no Cyrillic chars — translation file likely missing "
            "or the path resolver is loading the EN copy."
        )

    def test_russian_translation_loads_for_nested_slug(self) -> None:
        """MT-363 — nested slugs (guides/, operations/) resolve their RU sibling."""
        app = _build_app(_admin_user())
        with TestClient(app) as client:
            r = client.get("/admin/docs/guides/local-db")
        assert r.status_code == 200, r.text
        body = r.json()
        ru_body = body["content_md_ru"]
        assert ru_body is not None
        assert len(ru_body) > 0
        assert any("Ѐ" <= ch <= "ӿ" for ch in ru_body)
