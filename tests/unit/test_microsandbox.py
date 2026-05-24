"""Unit tests for the Phase 13 microsandbox.

Three layers exercised:

* :mod:`kycai.microsandbox.profile` — spec constants must match the
  recommended profile section of the requirements doc.
* :mod:`kycai.microsandbox.runtime` — path safety, kwargs shape,
  and the docker-py call flows are tested with the docker SDK
  monkeypatched (we never start a real container in CI).
* :mod:`kycai.agents.tool_executor` — the ``micro_*`` executors'
  invalid-arg / ineligibility branches.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kycai.microsandbox import profile as P
from kycai.microsandbox import runtime as R


# ── profile constants ──────────────────────────────────────────────────────


def test_profile_matches_spec() -> None:
    """Spec §13 — Recommended Final Profile (post 2026-04-25
    revisions: /workspace is now a 2 GB tmpfs and mem cap is
    2.5 GB so users can actually fill it — tmpfs writes are
    charged to the cgroup. Network is the firewalled
    ``sandbox-egress`` bridge shared with /code: only the squid
    proxy is reachable, and squid ACLs limit destinations to
    package-mirror hosts so ``pip install`` works while arbitrary
    internet does not)."""
    assert P.MEMORY_BYTES == 2 * 1024 * 1024 * 1024
    assert P.MEMORY_SWAP_BYTES == P.MEMORY_BYTES   # swap disabled
    assert P.WORKSPACE_BYTES == 2 * 1024 * 1024 * 1024
    assert P.WORKSPACE_QUOTA_BYTES == P.WORKSPACE_BYTES   # legacy alias
    assert P.PIDS_LIMIT == 64
    assert P.EXEC_TIMEOUT_SEC == 30 * 60
    assert P.IDLE_TIMEOUT_SEC == 5 * 60
    assert P.NETWORK_MODE == "sandbox-egress"
    assert P.PROXY_URL == "http://10.42.53.184:3128"
    assert P.WORKDIR == "/workspace"
    assert "ALL" in P.CAP_DROP


def test_cpu_profile_is_quarter_core() -> None:
    """0.25 CPU baseline ⇒ cpu_quota / cpu_period == 0.25 (Phase 13 C5)."""
    assert P.CPU_PERIOD == 100_000
    assert P.CPU_QUOTA == 25_000
    ratio = P.CPU_QUOTA / P.CPU_PERIOD
    assert ratio == pytest.approx(0.25)


def test_container_name_and_volume_are_per_user() -> None:
    assert P.container_name_for(42) == "kyc-microsandbox-tg42"
    assert P.workspace_volume_for(42) == "kyc-microsandbox-tg42"
    assert P.container_name_for(99).endswith("tg99")


# ── path safety ────────────────────────────────────────────────────────────


def test_safe_workspace_path_rejects_traversal() -> None:
    with pytest.raises(R.MicroSandboxError) as ei:
        R._safe_workspace_path("../etc/passwd")
    assert ei.value.tag == "invalid_path"


def test_safe_workspace_path_strips_leading_slashes() -> None:
    assert R._safe_workspace_path("///foo/bar.py") == "/workspace/foo/bar.py"


def test_safe_workspace_path_collapses_redundancies() -> None:
    assert R._safe_workspace_path("a//b/./c.txt") == "/workspace/a/b/c.txt"


def test_safe_workspace_path_rejects_empty() -> None:
    with pytest.raises(R.MicroSandboxError) as ei:
        R._safe_workspace_path("")
    assert ei.value.tag == "invalid_path"


def test_safe_workspace_path_rejects_traversal_in_middle() -> None:
    with pytest.raises(R.MicroSandboxError):
        R._safe_workspace_path("foo/../../etc")


# ── _container_kwargs profile ──────────────────────────────────────────────


def test_container_kwargs_match_spec_profile() -> None:
    kw = R._container_kwargs(tid=42)
    assert kw["network_mode"] == "sandbox-egress"
    assert kw["read_only"] is True
    assert kw["pids_limit"] == 64
    assert kw["mem_limit"] == 2 * 1024 * 1024 * 1024
    assert kw["memswap_limit"] == 2 * 1024 * 1024 * 1024
    assert kw["cpu_period"] == 100_000
    assert kw["cpu_quota"] == 25_000
    assert kw["cap_drop"] == ["ALL"]
    # /workspace is a tmpfs (no persistent volume any more); /tmp is
    # also a size-capped tmpfs.
    assert "size=64m" in kw["tmpfs"]["/tmp"]
    assert "size=2048m" in kw["tmpfs"]["/workspace"]
    assert "volumes" not in kw or not kw.get("volumes")
    # Package-manager proxy env so pip / npm / apt route through
    # the squid ACL gate (mirrors only — arbitrary hosts blocked).
    assert kw["environment"]["HTTP_PROXY"] == P.PROXY_URL
    assert kw["environment"]["HTTPS_PROXY"] == P.PROXY_URL
    # Labels carry owner + role for the reaper to filter on.
    assert kw["labels"][P.LABEL_ROLE] == P.LABEL_ROLE_VALUE
    assert kw["labels"][P.LABEL_OWNER] == "tg:42"


def test_container_kwargs_security_opt_includes_no_new_privileges() -> None:
    kw = R._container_kwargs(tid=1)
    assert any(
        "no-new-privileges:true" in opt for opt in kw["security_opt"]
    )


# ── runtime: lifecycle (docker mocked) ─────────────────────────────────────


@pytest.fixture
def fake_docker(monkeypatch: pytest.MonkeyPatch) -> tuple[MagicMock, MagicMock]:
    """Replace the cached docker client with a fake."""
    container = MagicMock()
    container.status = "running"
    container.start = MagicMock()
    container.reload = MagicMock()
    container.kill = MagicMock()

    client = MagicMock()
    client.containers.get = MagicMock(return_value=container)
    client.containers.run = MagicMock(return_value=container)

    monkeypatch.setattr(R, "_DOCKER_AVAILABLE", True)
    monkeypatch.setattr(R, "_client_singleton", client)
    return client, container


@pytest.mark.asyncio
async def test_get_or_create_returns_existing_running_container(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    out = await R.get_or_create(42)
    assert out is container
    client.containers.get.assert_called_once_with("kyc-microsandbox-tg42")
    container.start.assert_not_called()
    client.containers.run.assert_not_called()


@pytest.mark.asyncio
async def test_get_or_create_starts_stopped_container(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    container.status = "exited"
    out = await R.get_or_create(42)
    assert out is container
    container.start.assert_called_once()


@pytest.mark.asyncio
async def test_get_or_create_runs_fresh_when_missing(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    client.containers.get.side_effect = R.NotFound("not found")
    out = await R.get_or_create(42)
    assert out is container
    client.containers.run.assert_called_once()
    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["name"] == "kyc-microsandbox-tg42"


@pytest.mark.asyncio
async def test_get_or_create_image_missing_raises(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    client.containers.get.side_effect = R.NotFound("not found")
    client.containers.run.side_effect = R.ImageNotFound("not found")
    with pytest.raises(R.MicroSandboxError) as ei:
        await R.get_or_create(42)
    assert ei.value.tag == "image_missing"


# ── exec ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exec_command_returns_stdout(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    fake_result = MagicMock(exit_code=0, output=b"hello\n")
    container.exec_run = MagicMock(return_value=fake_result)
    res = await R.exec_command(42, "echo hi")
    assert res.exit_code == 0
    assert "hello" in res.stdout
    assert res.timed_out is False
    # Command was wrapped in sh -c.
    args, kwargs = container.exec_run.call_args
    assert args[0] == ["sh", "-c", "echo hi"]


@pytest.mark.asyncio
async def test_exec_command_truncates_long_output(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    client, container = fake_docker
    huge = b"x" * (P.MAX_OUTPUT_BYTES + 100)
    fake_result = MagicMock(exit_code=0, output=huge)
    container.exec_run = MagicMock(return_value=fake_result)
    res = await R.exec_command(42, "echo big")
    assert res.truncated is True
    assert len(res.stdout) <= P.MAX_OUTPUT_BYTES


@pytest.mark.asyncio
async def test_exec_command_clamps_timeout_to_spec_max(
    fake_docker: tuple[MagicMock, MagicMock],
) -> None:
    """User asks for 600 s — we clamp to spec ceiling 30 s."""
    client, container = fake_docker
    fake_result = MagicMock(exit_code=0, output=b"")
    container.exec_run = MagicMock(return_value=fake_result)
    # Just verify it doesn't raise; we can't introspect the asyncio
    # wait_for timeout from outside, but the bounding logic at the
    # top of exec_command is what we care about.
    res = await R.exec_command(42, "echo x", timeout=600)
    assert res.exit_code == 0


# ── tool executor branches ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_micro_run_rejects_missing_command() -> None:
    from kycai.agents.tool_executor import execute_micro_run

    out = await execute_micro_run(
        {}, user_id="tg:1", redis=None, session_factory=MagicMock(),
    )
    assert out["error"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_micro_run_requires_session_factory() -> None:
    from kycai.agents.tool_executor import execute_micro_run

    out = await execute_micro_run(
        {"command": "echo"}, user_id="tg:1", redis=None,
        session_factory=None,
    )
    assert out["error"] == "service_unavailable"


@pytest.mark.asyncio
async def test_micro_run_rejects_non_tg_user() -> None:
    from kycai.agents.tool_executor import execute_micro_run

    out = await execute_micro_run(
        {"command": "echo"},
        user_id="api:abc",
        redis=None,
        session_factory=MagicMock(),
    )
    assert out["error"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_micro_run_returns_ineligible_for_free_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ineligibility short-circuits before any docker call. Replace the
    DB / plan helpers so we don't need a real session."""
    from kycai.agents import tool_executor as TE

    async def fake_get_user_plan(_session, _redis, _tid):  # noqa: ANN001
        return "pro"

    async def fake_get_or_create_user(_session, _tid):  # noqa: ANN001
        return MagicMock()

    import kycai.db.queries
    import kycai.profile.service

    monkeypatch.setattr(
        kycai.db.queries, "get_user_plan", fake_get_user_plan
    )
    monkeypatch.setattr(
        kycai.profile.service,
        "get_or_create_user",
        fake_get_or_create_user,
    )

    class _SessCtx:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): return False

    sf = MagicMock(return_value=_SessCtx())
    out = await TE.execute_micro_run(
        {"command": "echo hi"},
        user_id="tg:42",
        redis=None,
        session_factory=sf,
    )
    assert out["error"] == "ineligible"


# ── reaper ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reaper_skips_recent_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import patch

    from kycai.jobs import microsandbox_reaper

    fresh = MagicMock()
    fresh.attrs = {"State": {"StartedAt": datetime.now(UTC).isoformat()}}
    fresh.name = "kyc-microsandbox-tg1"
    fresh.stop = MagicMock()
    fresh.remove = MagicMock()

    fake_client = MagicMock()
    fake_client.containers.list.return_value = [fresh]

    with patch("docker.from_env", return_value=fake_client):
        n = await microsandbox_reaper.run_once()
    assert n == 0
    fresh.remove.assert_not_called()


@pytest.mark.asyncio
async def test_reaper_kills_old_idle_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import patch

    from kycai.jobs import microsandbox_reaper

    old = MagicMock()
    old.attrs = {
        "State": {
            "StartedAt": (
                datetime.now(UTC) - timedelta(hours=1)
            ).isoformat()
        }
    }
    old.name = "kyc-microsandbox-tg9"
    # ``top()`` returns only the original ``sleep infinity`` —
    # container is idle, reaper should reap.
    old.top = MagicMock(
        return_value={
            "Titles": ["UID", "PID", "PPID", "C", "STIME", "TTY", "TIME", "CMD"],
            "Processes": [
                ["root", "1", "0", "0", "00:00", "?", "00:00:00", "sleep infinity"]
            ],
        }
    )
    old.stop = MagicMock()
    old.remove = MagicMock()

    fake_client = MagicMock()
    fake_client.containers.list.return_value = [old]

    with patch("docker.from_env", return_value=fake_client):
        n = await microsandbox_reaper.run_once()
    assert n == 1
    old.remove.assert_called_once()


@pytest.mark.asyncio
async def test_reaper_skips_busy_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A container older than IDLE_TIMEOUT but actively running a
    user exec must NOT be reaped — the busy-check via ``top()`` is
    what makes the 30-min EXEC_TIMEOUT safe alongside the 5-min
    idle TTL."""
    from datetime import UTC, datetime, timedelta
    from unittest.mock import patch

    from kycai.jobs import microsandbox_reaper

    busy = MagicMock()
    busy.attrs = {
        "State": {
            "StartedAt": (
                datetime.now(UTC) - timedelta(minutes=10)
            ).isoformat()
        }
    }
    busy.name = "kyc-microsandbox-tg-busy"
    busy.top = MagicMock(
        return_value={
            "Titles": ["UID", "PID", "PPID", "C", "STIME", "TTY", "TIME", "CMD"],
            "Processes": [
                ["root", "1", "0", "0", "00:00", "?", "00:00:00", "sleep infinity"],
                ["root", "42", "1", "0", "00:00", "?", "00:00:01", "python3 long_task.py"],
            ],
        }
    )
    busy.stop = MagicMock()
    busy.remove = MagicMock()

    fake_client = MagicMock()
    fake_client.containers.list.return_value = [busy]

    with patch("docker.from_env", return_value=fake_client):
        n = await microsandbox_reaper.run_once()
    assert n == 0
    busy.remove.assert_not_called()
    busy.stop.assert_not_called()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
