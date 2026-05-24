"""Unit tests for the sandbox session manager (no real docker).

The sandbox session module talks to docker-py synchronously via a
thread-executor. These tests stub out ``kycai.sandbox.session._docker``
and the ``Container`` proxy so we can assert on:

* ``_run_kwargs_for_session`` envelope (security-opt, cap, volume, env)
* registry lifecycle (start → reuse → idle-scan → shutdown)
* exec argument marshalling and output capping
* LRU eviction at the concurrency ceiling
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kycai.sandbox import config as sandbox_config
from kycai.sandbox import session as sb


# ── stubs ────────────────────────────────────────────────────────────────────


class StubRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v, ex=None):
        self.store[k] = v

    async def delete(self, k):
        self.store.pop(k, None)

    async def scan(self, cursor=0, match=None, count=100):
        return 0, list(self.store.keys())

    async def incr(self, k):
        cur = int(self.store.get(k, "0"))
        self.store[k] = str(cur + 1)
        return cur + 1

    async def expire(self, k, ttl):
        return True


class StubContainer:
    def __init__(
        self,
        name: str,
        started_at: str = "2026-04-24T00:00:00Z",
        owner: "StubDockerClient | None" = None,
    ) -> None:
        self.name = name
        self.status = "running"
        self.attrs = {"State": {"StartedAt": started_at, "Status": "running"}}
        self.killed = False
        self.removed = False
        self._owner = owner

    def exec_run(self, cmd, workdir=None, environment=None, demux=False, tty=False, stdin=False):
        stdout = ("ran:" + " ".join(cmd)).encode()
        return SimpleNamespace(exit_code=0, output=(stdout, b""))

    def kill(self):
        self.killed = True
        self.status = "exited"

    def remove(self, force=False):
        self.removed = True
        if self._owner is not None:
            self._owner._by_name.pop(self.name, None)


class StubDockerClient:
    def __init__(self) -> None:
        self._by_name: dict[str, StubContainer] = {}

    @property
    def containers(self):
        return self

    def run(self, **kwargs):
        c = StubContainer(kwargs["name"], owner=self)
        self._by_name[c.name] = c
        return c

    def get(self, name):
        if name not in self._by_name:
            from docker.errors import NotFound

            raise NotFound(f"{name} not found")
        return self._by_name[name]

    def list(self, filters=None):
        return list(self._by_name.values())


@pytest.fixture
def stub_docker(monkeypatch):
    client = StubDockerClient()

    def _docker():
        return client

    monkeypatch.setattr(sb, "_docker", _docker)
    return client


# ── run_kwargs envelope ──────────────────────────────────────────────────────


def test_run_kwargs_envelope_has_security_hardening():
    kw = sb._run_kwargs_for_session("kyc-sandbox-abc-000")
    assert kw["cap_drop"] == ["ALL"]
    # Minimal cap-add for apt/pip convenience
    for c in ("CHOWN", "DAC_OVERRIDE", "SETUID"):
        assert c in kw["cap_add"]
    # no-new-privileges always present
    assert any(opt.startswith("no-new-privileges") for opt in kw["security_opt"])
    # apparmor profile always attached
    assert any("apparmor=kyc-sandbox" in opt for opt in kw["security_opt"])
    # pids + mem + cpu limits present
    assert kw["pids_limit"] == sandbox_config.DEFAULT_PIDS_LIMIT
    assert kw["mem_limit"].endswith("m")
    assert kw["memswap_limit"] == kw["mem_limit"]  # no swap
    # All three shared volumes mapped
    assert set(kw["volumes"]) == {
        sandbox_config.VOLUME_PIP,
        sandbox_config.VOLUME_APT,
        sandbox_config.VOLUME_NPM,
    }
    # Proxy env wired
    assert kw["environment"]["HTTPS_PROXY"] == sandbox_config.SANDBOX_PROXY_URL


def test_run_kwargs_network_is_isolated_bridge():
    kw = sb._run_kwargs_for_session("kyc-sandbox-abc-000")
    assert kw["network"] == sandbox_config.SANDBOX_NETWORK
    # tmpfs /tmp hardened
    assert "nosuid" in kw["tmpfs"]["/tmp"]
    assert "nodev" in kw["tmpfs"]["/tmp"]


# ── session lifecycle ────────────────────────────────────────────────────────


def test_start_then_reuse(stub_docker):
    async def _run():
        r = StubRedis()
        s1 = await sb.get_or_create_session(111, r)
        s2 = await sb.get_or_create_session(111, r)
        return s1, s2

    s1, s2 = asyncio.run(_run())
    assert s1.container_name == s2.container_name  # reuse


def test_stale_registry_spawns_fresh(stub_docker, monkeypatch):
    async def _run():
        r = StubRedis()
        # Seed a registry entry for a container docker doesn't know about.
        r.store[sb._registry_key(222)] = json.dumps(
            {"container": "kyc-sandbox-222-ghost", "last_used_ts": 0}
        )
        s = await sb.get_or_create_session(222, r)
        return s, r

    session, redis = asyncio.run(_run())
    assert session.container_name != "kyc-sandbox-222-ghost"
    # A fresh registry row must be in place
    fresh = json.loads(redis.store[sb._registry_key(222)])
    assert fresh["container"] == session.container_name


def test_shutdown_clears_registry(stub_docker):
    async def _run():
        r = StubRedis()
        sb.set_sandbox_redis(r)
        s = await sb.get_or_create_session(333, r)
        await s.shutdown()
        return r

    r = asyncio.run(_run())
    assert sb._registry_key(333) not in r.store


# ── idle scan ────────────────────────────────────────────────────────────────


def test_list_idle_returns_older_than_ttl(stub_docker):
    async def _run():
        r = StubRedis()
        # One fresh, one expired
        now = int(time.time())
        r.store[sb._registry_key(444)] = json.dumps(
            {"container": "kyc-sandbox-444-aaa", "last_used_ts": now}
        )
        r.store[sb._registry_key(555)] = json.dumps(
            {"container": "kyc-sandbox-555-bbb", "last_used_ts": now - 3600}
        )
        return await sb.list_idle_sessions(r, idle_ttl_sec=600)

    idle = asyncio.run(_run())
    tids = {t for t, _ in idle}
    assert 555 in tids
    assert 444 not in tids


# ── concurrency cap ─────────────────────────────────────────────────────────


def test_concurrency_cap_evicts_oldest(stub_docker):
    async def _run():
        r = StubRedis()
        # Pre-populate docker with 3 running containers
        for i, tid in enumerate((100, 200, 300)):
            name = f"kyc-sandbox-{tid}-x"
            stub_docker._by_name[name] = StubContainer(
                name,
                started_at=f"2026-04-24T00:0{i}:00Z",
                owner=stub_docker,
            )
        # Cap = 3 → starting a 4th should evict the oldest (100)
        await sb.get_or_create_session(999, r, max_concurrent=3)
        return list(stub_docker._by_name.keys())

    remaining = asyncio.run(_run())
    # Oldest by StartedAt was kyc-sandbox-100-x
    assert "kyc-sandbox-100-x" not in remaining
    assert any(n.startswith("kyc-sandbox-999-") for n in remaining)
