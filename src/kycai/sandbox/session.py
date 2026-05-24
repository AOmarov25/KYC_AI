"""Per-session sandbox container lifecycle + exec primitives.

One ``SandboxSession`` maps to one docker container per (telegram) user.
The container is launched lazily on the first ``get_or_create_session``
call and kept alive between successive execs for cheap reuse of the
filesystem state the agent builds up during a debug loop. A reaper
(``kycai.jobs.sandbox_reaper``) sweeps containers idle beyond the TTL.

The container itself is launched with:

* ``kyc-sandbox:latest`` (P1)
* Shared cache volumes ``kyc-sandbox-{pip,apt,npm}`` (P2)
* Isolated bridge ``sandbox-egress`` (P2) — from which the sandbox can
  reach only the squid proxy (enforced at iptables level in P6)
* cap-drop=ALL + minimal cap-add, no-new-privileges, userns-remap host,
  seccomp/apparmor profiles (applied at host level in P6)

See ``docs/ops/sandbox-runbook.md`` for the full security envelope.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import docker
import structlog
from docker.errors import APIError, NotFound
from docker.models.containers import Container

from kycai.sandbox.config import (
    APPARMOR_PROFILE_NAME,
    CAP_ADD_MINIMAL,
    CAP_DROP_ALL,
    CONTAINER_NAME_PREFIX,
    DEFAULT_EXEC_TIMEOUT_SEC,
    DEFAULT_IDLE_TTL_SEC,
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_OUTPUT_MAX_BYTES,
    MAX_EXEC_TIMEOUT_SEC,
    REDIS_SESSION_PREFIX,
    REDIS_SESSION_TTL_SEC,
    SANDBOX_IMAGE,
    SANDBOX_NETWORK,
    SANDBOX_PROXY_URL,
    SECCOMP_PROFILE_PATH,
    VOLUME_APT,
    VOLUME_NPM,
    VOLUME_PIP,
    WORKDIR,
    resolve_tier_limits,
)
from kycai.sandbox.exec_result import ExecResult

log = structlog.get_logger(__name__)


class SandboxError(RuntimeError):
    """Anything that prevents the sandbox from answering a request."""


class SandboxTimeout(SandboxError):
    """Exec ran past its deadline and was killed."""


# ── docker client (thread-safe per SDK docs) ─────────────────────────────────
_client: docker.DockerClient | None = None


def _docker() -> docker.DockerClient:
    global _client
    if _client is None:
        _client = docker.from_env()
    return _client


# ── registry helpers ─────────────────────────────────────────────────────────


def _registry_key(tid: int) -> str:
    return f"{REDIS_SESSION_PREFIX}{tid}"


async def _load_registry(redis: Any, tid: int) -> dict | None:
    try:
        raw = await redis.get(_registry_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.registry.get_failed", tid=tid, error=str(exc))
        return None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


async def _save_registry(redis: Any, tid: int, data: dict) -> None:
    try:
        await redis.set(
            _registry_key(tid),
            json.dumps(data),
            ex=REDIS_SESSION_TTL_SEC,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.registry.set_failed", tid=tid, error=str(exc))


async def _delete_registry(redis: Any, tid: int) -> None:
    try:
        await redis.delete(_registry_key(tid))
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.registry.del_failed", tid=tid, error=str(exc))


# ── SandboxSession ───────────────────────────────────────────────────────────


class SandboxSession:
    """Thin wrapper around a running kyc-sandbox container.

    All docker ops run in a thread executor because ``docker-py`` is sync.
    """

    __slots__ = ("tid", "_name", "_container")

    def __init__(self, tid: int, name: str, container: Container) -> None:
        self.tid = tid
        self._name = name
        self._container = container

    @property
    def container_name(self) -> str:
        return self._name

    # ── exec ────────────────────────────────────────────────────────────────

    async def exec(
        self,
        command: str | list[str],
        *,
        timeout: int = DEFAULT_EXEC_TIMEOUT_SEC,
        workdir: str = WORKDIR,
        max_output_bytes: int = DEFAULT_OUTPUT_MAX_BYTES,
        env: dict[str, str] | None = None,
        plan: str = "free",
    ) -> ExecResult:
        """Run *command* inside the session container.

        ``command`` is wrapped in ``sh -c`` when a string is passed; a
        pre-split list is executed verbatim (no shell).
        """
        max_timeout = resolve_tier_limits(plan)["exec_timeout_max"]
        timeout = max(1, min(timeout, max_timeout))
        started = time.monotonic()

        if isinstance(command, str):
            cmd_argv: list[str] = ["sh", "-c", command]
            cmd_str = command
        else:
            cmd_argv = list(command)
            cmd_str = " ".join(cmd_argv)

        started_at = datetime.now(timezone.utc)
        try:
            exit_code, stdout_b, stderr_b, tmo = await asyncio.wait_for(
                self._exec_run(cmd_argv, workdir=workdir, env=env),
                timeout=timeout + 5,  # kill docker-side slack
            )
        except asyncio.TimeoutError:
            log.warning(
                "sandbox.exec.timeout",
                tid=self.tid,
                command=cmd_str[:200],
                timeout=timeout,
            )
            exit_code, stdout_b, stderr_b, tmo = 124, b"", b"", True
        except (APIError, NotFound) as exc:
            log.warning(
                "sandbox.exec.docker_error", tid=self.tid, error=str(exc)
            )
            raise SandboxError(f"docker exec failed: {exc}") from exc

        duration_ms = int((time.monotonic() - started) * 1000)
        stdout, truncated_out = _cap(stdout_b, max_output_bytes)
        stderr, truncated_err = _cap(stderr_b, max_output_bytes)

        # Touch registry so the reaper sees us as active.
        await self._touch()

        log.info(
            "sandbox.exec",
            tid=self.tid,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timed_out=tmo,
            stdout_bytes=len(stdout_b),
            stderr_bytes=len(stderr_b),
            started_at=started_at.isoformat(),
        )
        return ExecResult(
            command=cmd_str,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            duration_ms=duration_ms,
            truncated_stdout=truncated_out,
            truncated_stderr=truncated_err,
            timed_out=tmo,
        )

    async def _exec_run(
        self,
        cmd_argv: list[str],
        *,
        workdir: str,
        env: dict[str, str] | None,
    ) -> tuple[int, bytes, bytes, bool]:
        """Invoke docker-py ``exec_run`` with stdout/stderr demuxed.

        Returns (exit_code, stdout_bytes, stderr_bytes, timed_out).
        """
        loop = asyncio.get_running_loop()

        def _run() -> tuple[int, bytes, bytes]:
            res = self._container.exec_run(
                cmd=cmd_argv,
                workdir=workdir,
                environment=env or {},
                demux=True,
                tty=False,
                stdin=False,
            )
            out_b, err_b = res.output if res.output else (b"", b"")
            return int(res.exit_code or 0), out_b or b"", err_b or b""

        exit_code, out_b, err_b = await loop.run_in_executor(None, _run)
        return exit_code, out_b, err_b, False

    # ── file helpers ────────────────────────────────────────────────────────

    async def write_file(
        self, path: str, content: str, *, mode: str = "0644"
    ) -> None:
        """Upload *content* to *path* inside the container.

        The path is not validated here — the tool layer in
        :mod:`kycai.tools.sandbox` is responsible for keeping writes
        under ``/home/work`` or ``/tmp``.
        """
        # Use a single exec with a heredoc so binary-safe content round-trips.
        # base64 avoids shell-escape woes on arbitrary bytes.
        import base64

        b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
        # install-style write: mkdir -p for parent, then atomic write
        cmd = (
            f"mkdir -p $(dirname {_shq(path)}) && "
            f"echo {b64} | base64 -d > {_shq(path)} && "
            f"chmod {mode} {_shq(path)}"
        )
        r = await self.exec(cmd, timeout=15, workdir=WORKDIR)
        if not r.ok:
            raise SandboxError(
                f"write_file failed (exit {r.exit_code}): {r.stderr[:200]}"
            )

    async def read_file(self, path: str, max_bytes: int = 64 * 1024) -> str:
        r = await self.exec(
            f"head -c {max_bytes} {_shq(path)}", timeout=15, workdir=WORKDIR
        )
        if not r.ok:
            raise SandboxError(
                f"read_file failed (exit {r.exit_code}): {r.stderr[:200]}"
            )
        return r.stdout

    # ── bookkeeping ─────────────────────────────────────────────────────────

    async def _touch(self) -> None:
        """Update the session's last-used timestamp in Redis, if available."""
        redis = _session_redis_ref.get()
        if redis is None:
            return
        data = await _load_registry(redis, self.tid) or {}
        data["last_used_ts"] = int(time.time())
        data["container"] = self._name
        await _save_registry(redis, self.tid, data)

    async def shutdown(self) -> None:
        await _shutdown_container(self._name)
        redis = _session_redis_ref.get()
        if redis is not None:
            await _delete_registry(redis, self.tid)


# A tiny context holder so SandboxSession can reach Redis without the
# caller having to thread it through every write_file/read_file call.
# The bot sets this once at startup via ``set_sandbox_redis``.
import contextvars

_session_redis_ref: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "sandbox_redis", default=None
)


def set_sandbox_redis(redis: Any) -> None:
    _session_redis_ref.set(redis)


# ── container lifecycle ──────────────────────────────────────────────────────


def _new_container_name(tid: int) -> str:
    return f"{CONTAINER_NAME_PREFIX}{tid}-{uuid.uuid4().hex[:8]}"


_SECCOMP_CACHE: str | None = None


def _seccomp_content() -> str | None:
    """Read the seccomp JSON once and cache for the process lifetime.

    docker-py's ``security_opt`` does NOT accept ``seccomp=<path>``: the
    daemon receives the literal string and tries to parse it as JSON,
    which fails when given a path. The CLI does its own path → content
    expansion before sending to the daemon; the SDK delegates that to
    the caller, so we have to inline the JSON.
    """
    global _SECCOMP_CACHE
    if _SECCOMP_CACHE is not None:
        return _SECCOMP_CACHE
    import os

    if not os.path.isfile(SECCOMP_PROFILE_PATH):
        log.warning(
            "sandbox.seccomp_missing",
            path=SECCOMP_PROFILE_PATH,
            note="container will run with docker default seccomp",
        )
        return None
    try:
        with open(SECCOMP_PROFILE_PATH, "r", encoding="utf-8") as f:
            _SECCOMP_CACHE = f.read()
    except OSError as exc:
        log.warning(
            "sandbox.seccomp_read_failed",
            path=SECCOMP_PROFILE_PATH,
            error=str(exc),
        )
        return None
    return _SECCOMP_CACHE


def _build_security_opt() -> list[str]:
    """Security-opt list for docker run.

    Always includes ``no-new-privileges`` and AppArmor. Seccomp is added
    when the profile file can be read; missing profile downgrades to
    docker's default seccomp (still safe) so local dev without the
    bootstrap still boots.
    """
    opts = ["no-new-privileges:true"]
    seccomp = _seccomp_content()
    if seccomp:
        opts.append(f"seccomp={seccomp}")
    opts.append(f"apparmor={APPARMOR_PROFILE_NAME}")
    return opts


def _run_kwargs_for_session(name: str, plan: str = "free") -> dict[str, Any]:
    """Assemble the docker-py ``containers.run`` kwargs for a fresh session.

    *plan* selects the tier-specific resource envelope. Admin + enterprise
    tiers get all caps removed (cpu/mem/pids unlimited) per
    :data:`kycai.sandbox.config.TIER_RESOURCE_OVERRIDES`.

    Centralized so tests can assert on them.
    """
    limits = resolve_tier_limits(plan)
    cpu_limit = limits["cpu_limit"]
    mem_limit_mb = limits["mem_limit_mb"]
    pids_limit = limits["pids_limit"]
    tmpfs_mb = limits["tmpfs_mb"]

    kwargs: dict[str, Any] = dict(
        image=SANDBOX_IMAGE,
        name=name,
        detach=True,
        command=["sleep", "infinity"],
        network=SANDBOX_NETWORK,
        working_dir=WORKDIR,
        cap_drop=list(CAP_DROP_ALL),
        cap_add=list(CAP_ADD_MINIMAL),
        security_opt=_build_security_opt(),
        read_only=False,
        tmpfs={
            "/tmp": f"rw,size={tmpfs_mb}m,nosuid,nodev",
        },
        volumes={
            VOLUME_PIP: {"bind": "/root/.cache/pip", "mode": "rw"},
            VOLUME_APT: {"bind": "/var/cache/apt/archives", "mode": "rw"},
            VOLUME_NPM: {"bind": "/root/.npm", "mode": "rw"},
        },
        environment={
            "HTTP_PROXY": SANDBOX_PROXY_URL,
            "HTTPS_PROXY": SANDBOX_PROXY_URL,
            "http_proxy": SANDBOX_PROXY_URL,
            "https_proxy": SANDBOX_PROXY_URL,
            "NO_PROXY": "localhost,127.0.0.1,.local",
        },
        labels={
            "kyc.role": "sandbox",
            "kyc.tier": plan,
        },
    )

    # Per-tier knobs. 0 = unlimited; we simply omit the kwarg so docker
    # falls back to its default of "no limit".
    if cpu_limit and cpu_limit > 0:
        kwargs["cpu_period"] = 100000
        kwargs["cpu_quota"] = int(cpu_limit * 100000)
    if mem_limit_mb and mem_limit_mb > 0:
        kwargs["mem_limit"] = f"{mem_limit_mb}m"
        kwargs["memswap_limit"] = f"{mem_limit_mb}m"  # no swap
    if pids_limit and pids_limit > 0:
        kwargs["pids_limit"] = pids_limit
    return kwargs


async def _start_container(name: str, plan: str = "free") -> Container:
    loop = asyncio.get_running_loop()

    def _run() -> Container:
        client = _docker()
        kwargs = _run_kwargs_for_session(name, plan=plan)
        return client.containers.run(**kwargs)

    return await loop.run_in_executor(None, _run)


async def _shutdown_container(name: str) -> None:
    loop = asyncio.get_running_loop()

    def _kill() -> None:
        try:
            c = _docker().containers.get(name)
        except NotFound:
            return
        try:
            c.kill()
        except APIError:
            pass
        try:
            c.remove(force=True)
        except APIError:
            pass

    await loop.run_in_executor(None, _kill)
    log.info("sandbox.session.shutdown", container=name)


async def _find_container(name: str) -> Container | None:
    loop = asyncio.get_running_loop()

    def _get() -> Container | None:
        try:
            return _docker().containers.get(name)
        except NotFound:
            return None

    return await loop.run_in_executor(None, _get)


async def _enforce_concurrency_cap(
    redis: Any, max_concurrent: int
) -> None:
    """LRU-evict oldest idle session when the global count exceeds cap.

    Best-effort — failures just return quietly, the reaper will mop up.
    """
    loop = asyncio.get_running_loop()

    def _list() -> list[Container]:
        try:
            return _docker().containers.list(
                filters={"label": "kyc.role=sandbox"}
            )
        except APIError:
            return []

    containers = await loop.run_in_executor(None, _list)
    if len(containers) < max_concurrent:
        return

    # Sort by earliest "StartedAt"; evict the head until under the cap.
    def _started_at(c: Container) -> str:
        try:
            return c.attrs["State"]["StartedAt"]
        except (KeyError, AttributeError):
            return "0"

    containers.sort(key=_started_at)
    to_evict = containers[: len(containers) - max_concurrent + 1]
    for c in to_evict:
        log.warning(
            "sandbox.concurrency.evict",
            container=c.name,
            total=len(containers),
            cap=max_concurrent,
        )
        await _shutdown_container(c.name)


# ── public entry point ───────────────────────────────────────────────────────


async def get_or_create_session(
    tid: int,
    redis: Any,
    *,
    plan: str = "free",
    max_concurrent: int = DEFAULT_MAX_CONCURRENT,
) -> SandboxSession:
    """Return a live session for *tid*, starting a container if needed."""
    data = await _load_registry(redis, tid)
    name: str | None = data.get("container") if data else None

    if name:
        existing = await _find_container(name)
        if existing is not None and existing.status == "running":
            log.debug("sandbox.session.reuse", tid=tid, container=name)
            session = SandboxSession(tid, name, existing)
            await session._touch()
            return session
        # Stale entry — drop it.
        await _delete_registry(redis, tid)

    await _enforce_concurrency_cap(redis, max_concurrent)

    name = _new_container_name(tid)
    container = await _start_container(name, plan=plan)
    log.info("sandbox.session.started", tid=tid, container=name, plan=plan)

    session = SandboxSession(tid, name, container)
    await _save_registry(
        redis,
        tid,
        {
            "container": name,
            "created_ts": int(time.time()),
            "last_used_ts": int(time.time()),
        },
    )
    return session


# ── reaper helpers (used by kycai.jobs.sandbox_reaper) ─────────────────────


async def list_idle_sessions(
    redis: Any, *, idle_ttl_sec: int = DEFAULT_IDLE_TTL_SEC
) -> list[tuple[int, str]]:
    """Return (tid, container_name) pairs for sessions idle longer than TTL.

    Scans both the Redis registry and docker's live container list — so
    orphaned containers without a registry row are also reaped.
    """
    now = int(time.time())
    out: list[tuple[int, str]] = []

    # 1) Registry-known entries.
    try:
        cursor = 0
        while True:
            cursor, keys = await redis.scan(
                cursor=cursor, match=f"{REDIS_SESSION_PREFIX}*", count=100
            )
            for k in keys:
                key = k.decode() if isinstance(k, bytes) else k
                tid_str = key[len(REDIS_SESSION_PREFIX) :]
                try:
                    tid = int(tid_str)
                except ValueError:
                    continue
                data = await _load_registry(redis, tid) or {}
                last = int(data.get("last_used_ts", 0))
                if last and (now - last) >= idle_ttl_sec:
                    out.append((tid, data.get("container", "")))
            if cursor == 0:
                break
    except Exception as exc:  # noqa: BLE001
        log.warning("sandbox.reaper.scan_failed", error=str(exc))

    # 2) Orphan docker containers (no registry row).
    loop = asyncio.get_running_loop()

    def _live_orphans() -> list[str]:
        try:
            live = _docker().containers.list(
                filters={"label": "kyc.role=sandbox"}
            )
        except APIError:
            return []
        names = [c.name for c in live]
        return names

    names = await loop.run_in_executor(None, _live_orphans)
    registered = {n for _, n in out}
    for n in names:
        if n in registered:
            continue
        # Check age via docker inspect
        c = await _find_container(n)
        if c is None:
            continue
        try:
            started = c.attrs["State"].get("StartedAt", "")
            # ISO format "2026-04-24T22:00:00.123456789Z"
            dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - dt).total_seconds()
        except Exception:  # noqa: BLE001
            age = idle_ttl_sec + 1
        if age >= idle_ttl_sec:
            # -1 sentinel for "no tid known"
            out.append((-1, n))

    return out


async def reap_session(redis: Any, tid: int, container_name: str) -> None:
    if container_name:
        await _shutdown_container(container_name)
    if tid >= 0:
        await _delete_registry(redis, tid)


# ── utilities ────────────────────────────────────────────────────────────────


def _cap(raw: bytes, max_bytes: int) -> tuple[str, bool]:
    if len(raw) <= max_bytes:
        return raw.decode("utf-8", errors="replace"), False
    head = raw[:max_bytes]
    return (
        head.decode("utf-8", errors="replace")
        + f"\n[… truncated {len(raw) - max_bytes} bytes …]",
        True,
    )


def _shq(s: str) -> str:
    """POSIX-safe shell quote."""
    import shlex

    return shlex.quote(s)
