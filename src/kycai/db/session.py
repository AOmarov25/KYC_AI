"""Async SQLAlchemy engine, session factory, and readiness check."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = structlog.get_logger(__name__)


def build_engine(database_url: str | None = None) -> AsyncEngine:
    """Create an AsyncEngine from settings (or the provided URL).

    Shared-DB quirk: the LiteLLM container's env uses a *sync*
    ``DATABASE_URL`` (``postgresql://…``) because prisma needs that
    form. Pydantic picks the same env var up for ``settings.database_url``
    even though we want the async ``postgresql+asyncpg://…`` form for
    SQLAlchemy. Rather than break LiteLLM or introduce a second env var,
    coerce the bare ``postgresql://`` scheme to ``postgresql+asyncpg://``
    when we know we're building an async engine.

    Second shared-DB quirk: LiteLLM's proxy_cli startup appends
    ``?connection_limit=N&pool_timeout=N`` query-string params to the
    URL it stores back into ``os.environ["DATABASE_URL"]`` so Prisma
    picks them up. Those keys are meaningful to Prisma but NOT to
    asyncpg — when SQLAlchemy's asyncpg dialect parses the URL and
    forwards unrecognised query params as connect kwargs, asyncpg
    raises ``connect() got an unexpected keyword argument
    'connection_limit'``. Strip the query string before creating the
    engine. Prisma / LiteLLM still sees the original env var with the
    params intact.
    """
    if database_url is None:
        from kycai.config import get_settings  # lazy — avoids circular import

        database_url = get_settings().database_url
    url = database_url
    if url.startswith("postgresql://") and "+" not in url.split("://", 1)[0]:
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    # Drop Prisma-only query params that asyncpg rejects. Strips only the
    # known prisma-specific keys to preserve legitimate asyncpg params
    # (ssl, application_name, etc.).
    if "?" in url:
        base, _, qs = url.partition("?")
        _PRISMA_ONLY = {"connection_limit", "pool_timeout", "connect_timeout"}
        keep = [
            part for part in qs.split("&")
            if part and part.split("=", 1)[0] not in _PRISMA_ONLY
        ]
        url = base + ("?" + "&".join(keep) if keep else "")
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        echo=False,
    )


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db(app: FastAPI) -> None:
    """Create engine + session factory; store on app.state."""
    engine = build_engine()
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    logger.debug("db engine initialised")


async def close_db(app: FastAPI) -> None:
    """Dispose engine connection pool."""
    engine: AsyncEngine | None = getattr(app.state, "engine", None)
    if engine is not None:
        await engine.dispose()
        logger.debug("db engine disposed")


async def get_session(app: FastAPI) -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency — yields a managed AsyncSession."""
    factory: async_sessionmaker[AsyncSession] = app.state.session_factory
    async with factory() as session:
        yield session


async def check_postgres(engine: AsyncEngine | None) -> bool:
    """Return True if the database answers SELECT 1, False otherwise."""
    if engine is None:
        return False
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError:
        logger.warning("postgres readiness check failed", exc_info=True)
        return False
