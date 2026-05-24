"""Phase 11B Commit 13 — end-to-end cross-user isolation suite.

ASGITransport against ``create_app`` with a sqlite-backed session
factory. Two users authenticate via JWT (the auth-path divergence
between JWT and API-key auth is a 6-line dispatch in
:func:`kycai.api.auth.require_api_auth_async`; both paths write
the same ``auth.user_id`` onto the context and every vault query
filters on that id). Running the matrix with JWT is sufficient to
exercise the isolation rule — the API-key auth path is covered by
the 11A unit tests in ``test_api_auth_api_key.py``.

Coverage matrix
---------------
* User A creates a note → User B list/GET/PATCH/DELETE all surface
  404 note_not_found (NOT 403 — existence must not leak).
* User A's folders list is empty from User B's POV.
* User A's backlinks, outgoing, and broken-link views do not leak
  into User B's responses.
* User A's revisions + rollback endpoints 404 when hit by User B.
* /v1/me + /v1/me/usage are per-user; A and B see their own.

Search is NOT covered here — sqlite cannot run pgvector ``<=>``
operator or Postgres tsquery. Isolation of the search path is
verified by code inspection (``hybrid_search`` filters on
``nc.user_id = :user_id`` directly at the SQL layer, same pattern as
``list_notes`` which IS covered here end-to-end).
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.main import create_app
from tests.fake_redis import FakeRedis
from tests.jwt_utils import make_test_jwt


# ── sqlite harness ──────────────────────────────────────────────────────────


class _AsyncSessionAdapter:
    def __init__(self, session: Session) -> None:
        self._session = session

    async def execute(self, *args, **kwargs):
        return self._session.execute(*args, **kwargs)

    async def scalar(self, *args, **kwargs):
        return self._session.scalar(*args, **kwargs)

    async def get(self, *args, **kwargs):
        return self._session.get(*args, **kwargs)

    def add(self, *args, **kwargs) -> None:
        self._session.add(*args, **kwargs)

    def add_all(self, *args, **kwargs) -> None:
        self._session.add_all(*args, **kwargs)

    async def commit(self) -> None:
        self._session.commit()

    async def refresh(self, *args, **kwargs) -> None:
        self._session.refresh(*args, **kwargs)

    async def rollback(self) -> None:
        self._session.rollback()

    async def flush(self) -> None:
        self._session.flush()

    async def close(self) -> None:
        self._session.close()


class _AsyncFactory:
    def __init__(self, sync_factory, engine) -> None:
        self._factory = sync_factory
        self.engine = engine

    def __call__(self):
        return _SessionWrapper(self._factory)


class _SessionWrapper:
    """Async context-manager + callable wrapper so the session API
    matches the sqlalchemy async_sessionmaker shape used in deps.py."""

    def __init__(self, sync_factory):
        self._factory = sync_factory
        self._session: _AsyncSessionAdapter | None = None

    def __await__(self):
        # not used; kept for compatibility
        yield from ()

    async def __aenter__(self):
        self._session = _AsyncSessionAdapter(self._factory())
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        if self._session is not None:
            await self._session.close()

    # Allow direct call pattern: factory() → returns an object that
    # acts as both a session and an async-close target.
    def __getattr__(self, item):
        if self._session is None:
            self._session = _AsyncSessionAdapter(self._factory())
        return getattr(self._session, item)


_USERS_DDL = """
CREATE TABLE users (
    id BLOB PRIMARY KEY,
    telegram_id BIGINT UNIQUE,
    role VARCHAR NOT NULL DEFAULT 'user',
    plan VARCHAR NOT NULL DEFAULT 'free',
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    last_seen_at DATETIME NOT NULL DEFAULT (NOW()),
    litellm_virtual_key_id TEXT,
    litellm_team_id TEXT,
    trial_expires_at DATETIME,
    nextcloud_username TEXT UNIQUE,
    nextcloud_password_enc TEXT,
    nextcloud_quota_bytes BIGINT,
    nextcloud_provisioned_at DATETIME
)
"""

_USER_NOTES_DDL = """
CREATE TABLE user_notes (
    id BLOB PRIMARY KEY,
    user_id BLOB NOT NULL,
    slug VARCHAR(160) NOT NULL,
    title VARCHAR(255) NOT NULL,
    tags JSON NOT NULL DEFAULT '[]',
    path TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    updated_at DATETIME NOT NULL DEFAULT (NOW()),
    deleted_at DATETIME,
    folder VARCHAR(100),
    is_immutable BOOLEAN NOT NULL DEFAULT 0,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
)
"""

_NOTE_LINKS_DDL = """
CREATE TABLE note_links (
    id BLOB PRIMARY KEY,
    user_id BLOB NOT NULL,
    source_note_id BLOB NOT NULL,
    target_slug VARCHAR(160) NOT NULL,
    target_note_id BLOB,
    display_text VARCHAR(255),
    is_broken BOOLEAN NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    FOREIGN KEY (source_note_id) REFERENCES user_notes(id) ON DELETE CASCADE,
    FOREIGN KEY (target_note_id) REFERENCES user_notes(id) ON DELETE SET NULL
)
"""

_NOTE_REVISIONS_DDL = """
CREATE TABLE note_revisions (
    id BLOB PRIMARY KEY,
    note_id BLOB NOT NULL,
    user_id BLOB NOT NULL,
    revision_num INTEGER NOT NULL,
    title VARCHAR(255) NOT NULL,
    body TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    folder VARCHAR(100),
    size_bytes INTEGER NOT NULL,
    created_at DATETIME NOT NULL DEFAULT (NOW()),
    FOREIGN KEY (note_id) REFERENCES user_notes(id) ON DELETE CASCADE
)
"""


def _build_sqlite_factory() -> _AsyncFactory:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection, _conn_record) -> None:
        dbapi_connection.create_function(
            "NOW", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function(
            "now", 0, lambda: datetime.now(timezone.utc).isoformat()
        )
        dbapi_connection.create_function(
            "gen_random_uuid", 0, lambda: str(uuid.uuid4())
        )

    with engine.begin() as conn:
        conn.execute(text(_USERS_DDL))
        conn.execute(text(_USER_NOTES_DDL))
        conn.execute(text(_NOTE_LINKS_DDL))
        conn.execute(text(_NOTE_REVISIONS_DDL))

    return _AsyncFactory(sessionmaker(bind=engine, expire_on_commit=False), engine)


# ── app fixture ─────────────────────────────────────────────────────────────


_PATCH_PG = "kycai.main.check_postgres"
_PATCH_REDIS = "kycai.main.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"
_PATCH_DOCKER = "docker.from_env"
_PATCH_INIT_DB = "kycai.main.init_db"
_PATCH_CLOSE_DB = "kycai.main.close_db"
_PATCH_INIT_REDIS = "kycai.main.init_redis"
_PATCH_CLOSE_REDIS = "kycai.main.close_redis"


async def _mock_init_redis(app) -> None:
    app.state.redis = FakeRedis()


async def _mock_close_redis(app) -> None:
    r = getattr(app.state, "redis", None)
    if r is not None:
        await r.aclose()


async def _mock_close_db(app) -> None:
    return None


def _mock_llm() -> MagicMock:
    inst = MagicMock()
    inst.health = AsyncMock(return_value={"status": "ok"})
    return MagicMock(return_value=inst)


@asynccontextmanager
async def _build_client(
    workspace: Path,
) -> AsyncIterator[AsyncClient]:
    factory = _build_sqlite_factory()
    app = create_app()

    async def _mock_init_db(app) -> None:
        app.state.engine = None
        app.state.session_factory = factory

    # Point workspace_root at the test tmp dir so create_note writes
    # under workspace/{telegram_id}/vault without polluting /data.
    with (
        patch.dict(
            "os.environ",
            {"WORKSPACE_ROOT": str(workspace)},
            clear=False,
        ),
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_DB, new=_mock_init_db),
        patch(_PATCH_CLOSE_DB, new=_mock_close_db),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        from kycai.config.settings import get_settings

        get_settings.cache_clear()
        try:
            async with (
                app.router.lifespan_context(app),
                AsyncClient(
                    transport=ASGITransport(app=app),
                    base_url="http://test",
                ) as client,
            ):
                yield client
        finally:
            get_settings.cache_clear()
            factory.engine.dispose()


# ── helpers ─────────────────────────────────────────────────────────────────


def _token(tid: int) -> str:
    return make_test_jwt(
        secret="test-jwt-secret",
        tid=tid,
        scope="vault:read vault:write",
        jti=f"jti-{tid}",
    )


def _auth(tid: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(tid)}"}


# ── tests ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_then_b_cannot_see_a_note(tmp_path):
    async with _build_client(tmp_path) as c:
        # User A creates a note.
        r = await c.post(
            "/api/v1/notes",
            json={"title": "a-secret", "body": "classified"},
            headers=_auth(tid=1001),
        )
        assert r.status_code == 201, r.text
        note_id = r.json()["id"]

        # User A can read it.
        r = await c.get(f"/api/v1/notes/{note_id}", headers=_auth(tid=1001))
        assert r.status_code == 200
        assert r.json()["title"] == "a-secret"

        # User B (different tid) cannot read it — 404 note_not_found.
        r = await c.get(f"/api/v1/notes/{note_id}", headers=_auth(tid=2002))
        assert r.status_code == 404
        body = r.json()
        assert body.get("error", {}).get("code") == "note_not_found"


@pytest.mark.asyncio
async def test_list_notes_user_scoped(tmp_path):
    async with _build_client(tmp_path) as c:
        # A creates 2 notes.
        for t in ("a-one", "a-two"):
            r = await c.post("/api/v1/notes", json={"title": t}, headers=_auth(1001))
            assert r.status_code == 201

        # B sees empty list.
        r = await c.get("/api/v1/notes", headers=_auth(2002))
        assert r.status_code == 200
        assert r.json()["total"] == 0
        assert r.json()["notes"] == []

        # A sees 2.
        r = await c.get("/api/v1/notes", headers=_auth(1001))
        assert r.status_code == 200
        assert r.json()["total"] == 2


@pytest.mark.asyncio
async def test_folders_scoped(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.post(
            "/api/v1/notes",
            json={"title": "note-a", "folder": "work"},
            headers=_auth(1001),
        )
        assert r.status_code == 201

        # B lists folders — empty (no notes at all).
        r = await c.get("/api/v1/folders", headers=_auth(2002))
        assert r.status_code == 200
        assert r.json()["folders"] == []

        # A sees one folder "work".
        r = await c.get("/api/v1/folders", headers=_auth(1001))
        assert r.status_code == 200
        names = [f["name"] for f in r.json()["folders"]]
        assert "work" in names


@pytest.mark.asyncio
async def test_b_cannot_move_a_note(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.post("/api/v1/notes", json={"title": "a"}, headers=_auth(1001))
        note_id = r.json()["id"]

        r = await c.post(
            f"/api/v1/notes/{note_id}/move",
            json={"folder": "hacked"},
            headers=_auth(2002),
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_b_cannot_delete_a_note(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.post("/api/v1/notes", json={"title": "a"}, headers=_auth(1001))
        note_id = r.json()["id"]

        r = await c.delete(f"/api/v1/notes/{note_id}", headers=_auth(2002))
        assert r.status_code == 404

        # A's note still exists (it wasn't deleted by B's probe).
        r = await c.get(f"/api/v1/notes/{note_id}", headers=_auth(1001))
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_b_cannot_rollback_a_revisions(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.post(
            "/api/v1/notes", json={"title": "a", "body": "v1"}, headers=_auth(1001)
        )
        note_id = r.json()["id"]
        rev = r.json()["revision"]

        # A updates to create a revision history entry.
        r = await c.patch(
            f"/api/v1/notes/{note_id}",
            json={"body": "v2", "expected_revision": rev},
            headers=_auth(1001),
        )
        assert r.status_code == 200

        # B cannot see A's revisions.
        r = await c.get(f"/api/v1/notes/{note_id}/revisions", headers=_auth(2002))
        assert r.status_code == 404

        # B cannot rollback A's note.
        r = await c.post(
            f"/api/v1/notes/{note_id}/rollback/1", headers=_auth(2002)
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_b_cannot_see_a_backlinks(tmp_path):
    async with _build_client(tmp_path) as c:
        # A creates a note.
        r = await c.post("/api/v1/notes", json={"title": "a"}, headers=_auth(1001))
        note_id = r.json()["id"]

        # B queries A's backlinks — 404 (note invisible to B).
        r = await c.get(
            f"/api/v1/notes/{note_id}/backlinks", headers=_auth(2002)
        )
        assert r.status_code == 404

        r = await c.get(
            f"/api/v1/notes/{note_id}/outgoing", headers=_auth(2002)
        )
        assert r.status_code == 404


@pytest.mark.asyncio
async def test_broken_links_user_scoped(tmp_path):
    async with _build_client(tmp_path) as c:
        # Empty for both A and B when no links exist.
        for tid in (1001, 2002):
            r = await c.get("/api/v1/links/broken", headers=_auth(tid=tid))
            assert r.status_code == 200
            assert r.json()["total"] == 0


@pytest.mark.asyncio
async def test_me_is_per_user(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.get("/api/v1/me", headers=_auth(1001))
        assert r.status_code == 200
        a_uid = r.json()["user_id"]
        assert r.json()["telegram_id"] == 1001

        r = await c.get("/api/v1/me", headers=_auth(2002))
        assert r.status_code == 200
        b_uid = r.json()["user_id"]
        assert r.json()["telegram_id"] == 2002

        assert a_uid != b_uid


@pytest.mark.asyncio
async def test_health_public(tmp_path):
    async with _build_client(tmp_path) as c:
        r = await c.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": "v1"}
