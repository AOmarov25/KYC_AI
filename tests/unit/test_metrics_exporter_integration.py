"""Phase 9D Commit 21 — integration tests for the Phase 9C metrics exporter.

Retroactive coverage beyond the pure-helper tests in
``test_metrics_exporter.py``. Exercises the full ``scrape_once``
pipeline against a fake asyncpg pool so the SQL-to-gauge path is
validated end-to-end without a live Postgres on the test host.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_EXPORTER_PATH = (
    Path(__file__).resolve().parents[2]
    / "monitoring"
    / "metrics-exporter"
    / "exporter.py"
)
_EXPORTER_DIR = _EXPORTER_PATH.parent


# ── module loader ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def exporter() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "phase9c_exporter_integration", _EXPORTER_PATH
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# ── fake asyncpg pool ────────────────────────────────────────────────────────


class _FakeRow:
    """Duck-typed row that supports both indexing and column-name access."""

    def __init__(self, values: tuple, columns: tuple[str, ...]):
        self._values = values
        self._columns = columns

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._values[self._columns.index(key)]


class _FakeConn:
    """Minimal asyncpg Connection stub for scrape_once.

    Responses are looked up by the *start* of the SQL text (trimmed of
    leading whitespace) so the test authors see the mapping explicitly.
    """

    def __init__(self, responses: dict[str, list[tuple]]):
        self._responses = responses
        self.executed: list[str] = []

    def _lookup(self, sql: str) -> tuple[list[tuple], tuple[str, ...]]:
        normalized = " ".join(sql.split())
        # Prefer the longest matching registered key so more-specific
        # entries (e.g. `… WHERE embedding IS NOT NULL`) win over the
        # bare `… FROM note_chunks` total.
        candidates = sorted(
            self._responses.items(),
            key=lambda kv: len(" ".join(kv[0].split())),
            reverse=True,
        )
        for key, data in candidates:
            if normalized.startswith(" ".join(key.split())):
                columns = ("plan", "n") if "GROUP BY" in normalized else ("n",)
                return data, columns
        raise AssertionError(f"no fake response registered for SQL: {normalized[:80]!r}")

    async def execute(self, sql: str) -> None:
        self.executed.append(sql)

    async def fetchrow(self, sql: str):
        rows, columns = self._lookup(sql)
        if not rows:
            return None
        return _FakeRow(rows[0], columns)

    async def fetch(self, sql: str):
        rows, columns = self._lookup(sql)
        return [_FakeRow(r, columns) for r in rows]


class _FakePool:
    """asyncpg.Pool stand-in. ``acquire()`` is an async context manager."""

    def __init__(self, conn: _FakeConn):
        self._conn = conn

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self_inner):  # noqa: N805
                return pool._conn

            async def __aexit__(self_inner, exc_type, exc, tb):  # noqa: N805
                return False

        return _Ctx()


# ── canned response set mirroring a small kycai deployment ─────────────────


def _build_responses() -> dict[str, list[tuple]]:
    """Responses shaped like ``SELECT count(*) FROM …`` at current scale.

    Mirrors the live deployment at the Phase 9C incident recovery point
    (2 users, 12 notes, 4 chunks) so metric assertions below are honest
    numbers rather than test-only artifacts.
    """
    return {
        "SELECT plan::text AS plan, COUNT(*)::bigint AS n FROM users GROUP BY plan": [
            ("free", 1),
            ("pro", 1),
        ],
        "SELECT plan::text AS plan, COUNT(*)::bigint AS n FROM users WHERE last_seen_at >= NOW() - INTERVAL '7 days'": [
            ("pro", 1),
        ],
        "SELECT plan::text AS plan, COUNT(*)::bigint AS n FROM users WHERE last_seen_at >= NOW() - INTERVAL '30 days'": [
            ("free", 1),
            ("pro", 1),
        ],
        "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '24 hours'": [
            (0,),
        ],
        "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '7 days'": [
            (1,),
        ],
        "SELECT COUNT(*)::bigint FROM users WHERE created_at >= NOW() - INTERVAL '30 days'": [
            (2,),
        ],
        "SELECT u.plan::text AS plan, COUNT(*)::bigint AS n FROM user_notes n JOIN users u ON u.id = n.user_id WHERE n.deleted_at IS NULL": [
            ("free", 2),
            ("pro", 10),
        ],
        "SELECT u.plan::text AS plan, COUNT(*)::bigint AS n FROM user_notes n JOIN users u ON u.id = n.user_id WHERE n.deleted_at IS NOT NULL": [],
        "SELECT u.plan::text AS plan, COALESCE(SUM(n.size_bytes), 0)::bigint AS n FROM user_notes n JOIN users u ON u.id = n.user_id WHERE n.deleted_at IS NULL": [
            ("free", 420),
            ("pro", 8400),
        ],
        "SELECT u.plan::text AS plan, COUNT(DISTINCT u.id)::bigint AS n FROM users u JOIN user_notes n ON n.user_id = u.id WHERE n.deleted_at IS NULL": [
            ("free", 1),
            ("pro", 1),
        ],
        "SELECT COUNT(*)::bigint FROM note_chunks": [(4,)],
        "SELECT COUNT(*)::bigint FROM note_chunks WHERE embedding IS NOT NULL": [(4,)],
        "SELECT COUNT(*)::bigint FROM note_chunks WHERE embedding IS NULL": [(0,)],
    }


# ── end-to-end scrape ────────────────────────────────────────────────────────


async def test_scrape_once_updates_users_total_per_plan(exporter):
    pool = _FakePool(_FakeConn(_build_responses()))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    free = exporter.USERS_TOTAL.labels(plan="free")._value.get()
    pro = exporter.USERS_TOTAL.labels(plan="pro")._value.get()
    enterprise = exporter.USERS_TOTAL.labels(plan="enterprise")._value.get()
    assert free == 1
    assert pro == 1
    # zero-fill must publish 0 for plans not in the response
    assert enterprise == 0


async def test_scrape_once_updates_new_users_counters(exporter):
    pool = _FakePool(_FakeConn(_build_responses()))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    assert exporter.USERS_NEW_24H._value.get() == 0
    assert exporter.USERS_NEW_7D._value.get() == 1
    assert exporter.USERS_NEW_30D._value.get() == 2


async def test_scrape_once_publishes_pro_ratio(exporter):
    pool = _FakePool(_FakeConn(_build_responses()))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    # 1 free + 1 pro → paid / total = 1/2 = 0.5
    assert exporter.USERS_PRO_RATIO._value.get() == 0.5


async def test_scrape_once_updates_vault_chunk_gauges(exporter):
    pool = _FakePool(_FakeConn(_build_responses()))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    assert exporter.VAULT_CHUNKS_TOTAL._value.get() == 4
    assert exporter.VAULT_CHUNKS_EMBEDDED._value.get() == 4
    assert exporter.VAULT_CHUNKS_PENDING._value.get() == 0


async def test_scrape_once_publishes_revenue_estimate(exporter):
    pool = _FakePool(_FakeConn(_build_responses()))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    # 1 pro × $20 = $20 total
    assert exporter.REVENUE_MONTHLY_USD._value.get() == 20.0
    assert exporter.REVENUE_MONTHLY_USD_PER_PLAN.labels(plan="pro")._value.get() == 20.0
    assert (
        exporter.REVENUE_MONTHLY_USD_PER_PLAN.labels(plan="enterprise")._value.get() == 0.0
    )


async def test_scrape_once_forces_read_only_transaction(exporter):
    fake_conn = _FakeConn(_build_responses())
    pool = _FakePool(fake_conn)
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    # Defense-in-depth: the exporter must open every connection in
    # read-only mode so a bug in a SELECT cannot be converted to DML.
    executed = " ".join(fake_conn.executed)
    assert "SET TRANSACTION READ ONLY" in executed


async def test_scrape_once_zero_fills_all_known_plans(exporter):
    """With only 'pro' in the DB, every other known plan must still emit 0."""
    responses = _build_responses()
    responses[
        "SELECT plan::text AS plan, COUNT(*)::bigint AS n FROM users GROUP BY plan"
    ] = [("pro", 3)]
    pool = _FakePool(_FakeConn(responses))
    await exporter.scrape_once(pool)  # type: ignore[arg-type]

    for plan in exporter.KNOWN_PLANS:
        value = exporter.USERS_TOTAL.labels(plan=plan)._value.get()
        assert value >= 0
        if plan == "pro":
            assert value == 3
        else:
            assert value == 0


# ── Dockerfile / requirements — deploy surface guards ─────────────────────────


def test_exporter_dockerfile_exists_and_uses_python_3_12_slim():
    dockerfile = _EXPORTER_DIR / "Dockerfile"
    assert dockerfile.is_file()
    text = dockerfile.read_text()
    assert "python:3.12" in text, "exporter image must pin Python 3.12"


def test_exporter_requirements_are_minimal():
    """The exporter image should only pull asyncpg + prometheus-client.

    Anything more would mean the exporter is importing bot code — which
    defeats the "decoupled process" design goal.
    """
    reqs = _EXPORTER_DIR / "requirements.txt"
    assert reqs.is_file()
    pkgs = {
        line.split("==")[0].split(">=")[0].strip().lower()
        for line in reqs.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }
    assert "asyncpg" in pkgs
    assert "prometheus-client" in pkgs or "prometheus_client" in pkgs
    # Anything else would be a regression.
    allowed = {"asyncpg", "prometheus-client", "prometheus_client"}
    extras = pkgs - allowed
    assert not extras, f"unexpected deps in exporter image: {extras}"
