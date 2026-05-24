"""Unit tests for :mod:`kycai.jobs.scheduler` (Phase 9A commit 1).

Uses the in-memory jobstore so no live Postgres is required.
"""

from __future__ import annotations

import asyncio

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from kycai.jobs import scheduler as sched


@pytest.fixture(autouse=True)
def _reset_global_scheduler():
    sched.reset_scheduler()
    yield
    sched.reset_scheduler()


def test_to_sync_url_rewrites_asyncpg_to_psycopg_v3():
    assert (
        sched._to_sync_url("postgresql+asyncpg://u:p@h:5432/d")
        == "postgresql+psycopg://u:p@h:5432/d"
    )


def test_to_sync_url_rewrites_psycopg_async_to_psycopg_v3():
    assert (
        sched._to_sync_url("postgresql+psycopg_async://u:p@h:5432/d")
        == "postgresql+psycopg://u:p@h:5432/d"
    )


def test_to_sync_url_pins_bare_postgresql_to_psycopg_v3():
    assert (
        sched._to_sync_url("postgresql://u:p@h:5432/d")
        == "postgresql+psycopg://u:p@h:5432/d"
    )


def test_to_sync_url_passthrough_non_postgres_url():
    assert sched._to_sync_url("sqlite:///:memory:") == "sqlite:///:memory:"


def test_build_scheduler_memory_when_no_url():
    s = sched.build_scheduler(None)
    assert isinstance(s, AsyncIOScheduler)
    jobstore = s._jobstores["default"]
    assert isinstance(jobstore, MemoryJobStore)


def test_build_scheduler_postgres_when_url():
    # Use an asyncpg-style URL; build must translate it and NOT fail even
    # though Postgres is unreachable — SQLAlchemyJobStore lazy-connects.
    s = sched.build_scheduler("postgresql+asyncpg://u:p@127.0.0.1:5432/kycai")
    jobstore = s._jobstores["default"]
    assert isinstance(jobstore, SQLAlchemyJobStore)


def test_build_scheduler_job_defaults():
    s = sched.build_scheduler(None)
    defaults = s._job_defaults
    assert defaults["coalesce"] is True
    assert defaults["max_instances"] == 1
    assert defaults["misfire_grace_time"] == 3600


def test_get_scheduler_is_idempotent():
    sched.set_scheduler(sched.build_scheduler(None))
    first = sched.get_scheduler()
    second = sched.get_scheduler()
    assert first is second


def test_set_and_reset_scheduler():
    custom = sched.build_scheduler(None)
    sched.set_scheduler(custom)
    assert sched.get_scheduler() is custom
    sched.reset_scheduler()
    # After reset the global should be None; getting it again builds a new one.
    assert sched._scheduler is None


@pytest.mark.asyncio
async def test_start_and_shutdown_scheduler():
    sched.set_scheduler(sched.build_scheduler(None))
    scheduler = await sched.start_scheduler()
    assert scheduler.running is True

    # second call must be a no-op, not a crash
    await sched.start_scheduler()
    assert scheduler.running is True

    await sched.shutdown_scheduler()
    # After shutdown the singleton is cleared
    assert sched._scheduler is None

    # Allow event loop to settle any APScheduler teardown tasks
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_register_all_jobs_returns_int():
    sched.set_scheduler(sched.build_scheduler(None))
    await sched.start_scheduler()
    try:
        count = sched.register_all_jobs()
        assert isinstance(count, int)
        assert count >= 0
    finally:
        await sched.shutdown_scheduler()


def test_shutdown_is_safe_when_never_started():
    # Must not raise if no scheduler exists yet.
    asyncio.run(sched.shutdown_scheduler())
