"""Async wrapper around docker-py for the per-user microsandbox.

One container per Telegram user, lifecycled on demand:

* :func:`get_or_create` — start the container if missing, attach to
  the existing one otherwise.
* :func:`exec_command` — run a command inside the container with a
  hard 30 s wall-clock and 64 KB stdout/stderr cap.
* :func:`write_file` — push a file into ``/workspace`` after a
  workspace-quota check (host ``du`` of the named volume).
* :func:`read_file` — pull a file from ``/workspace``.
* :func:`list_dir` — best-effort ``ls -la`` reformatted as JSON.
* :func:`status` — running? when last touched? how much workspace
  used?
* :func:`reset_workspace` — tear down the container and delete its
  named volume (the user can re-provision on the next call).

All public funcs are coroutines; docker-py is sync so we hop to the
default executor for blocking calls.

Failures translate to a small fixed taxonomy of error strings the
LLM tool executor surfaces (``image_missing``, ``start_failed``,
``exec_timeout``, ``not_running``, ``quota_exceeded``,
``oversize_file``) so the model can react with sensible prose.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shlex
import struct
import tarfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog

try:
    import docker
    from docker.errors import APIError, ImageNotFound, NotFound
    from docker.models.containers import Container

    _DOCKER_AVAILABLE = True
except Exception:  # pragma: no cover - docker SDK absent in CI / dev
    _DOCKER_AVAILABLE = False
    APIError = Exception
    ImageNotFound = Exception
    NotFound = Exception
    Container = Any

from kycai.microsandbox import profile as P

log = structlog.get_logger(__name__)


class MicroSandboxError(Exception):
    """Base error for this module — carries a short tag for the LLM."""

    def __init__(self, tag: str, message: str = "") -> None:
        super().__init__(message or tag)
        self.tag = tag


# --- data ------------------------------------------------------------------


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    truncated: bool
    timed_out: bool


@dataclass(frozen=True)
class SandboxStatus:
    running: bool
    container_name: str
    started_at: datetime | None
    workspace_bytes: int
    workspace_quota_bytes: int
    cpu_quota: int
    memory_bytes: int


# --- docker helpers --------------------------------------------------------


_client_singleton: Any = None


def _docker() -> Any:
    """Return a process-global docker client. Lazy + memoised."""
    global _client_singleton
    if not _DOCKER_AVAILABLE:
        raise MicroSandboxError(
            "service_unavailable",
            "docker SDK not installed in this environment",
        )
    if _client_singleton is None:
        _client_singleton = docker.from_env()
    return _client_singleton


def _seccomp_opt() -> list[str]:
    """Build the ``--security-opt seccomp=...`` argument.

    docker-py wants the JSON contents inline, not a path. The profile
    is small (~12 KB); reading it on every container start is fine —
    we don't start that many."""
    if not os.path.exists(P.SECCOMP_PROFILE_PATH):
        log.warning(
            "microsandbox.seccomp_missing",
            path=P.SECCOMP_PROFILE_PATH,
            note="container will run with the docker default seccomp",
        )
        return ["no-new-privileges:true"]
    try:
        with open(P.SECCOMP_PROFILE_PATH) as f:
            blob = f.read()
    except OSError as exc:
        log.warning("microsandbox.seccomp_read_failed", error=str(exc))
        return ["no-new-privileges:true"]
    return [f"seccomp={blob}", "no-new-privileges:true"]


def _container_kwargs(*, tid: int) -> dict[str, Any]:
    """Produce the kwargs we hand to ``client.containers.run`` for *tid*.

    Network is the shared ``sandbox-egress`` bridge: a host iptables
    chain DROPs everything except the squid proxy
    (``10.42.53.184:3128``), which itself ACL-restricts destinations
    to package-manager mirrors (pypi, npm, apt, github). Net effect:
    ``pip install`` works, arbitrary internet does not.
    ``/workspace`` is an in-memory tmpfs (ephemeral); persistent
    state for the user lives
    in their encrypted cloud workspace, reached via ``cloud_*`` tools
    or the ``/cloud`` UX. The rest of the rootfs is read-only.
    """
    name = P.container_name_for(tid)
    return dict(
        image=P.IMAGE,
        name=name,
        detach=True,
        command=["sleep", "infinity"],
        network_mode=P.NETWORK_MODE,
        working_dir=P.WORKDIR,
        cap_drop=list(P.CAP_DROP),
        cap_add=list(P.CAP_ADD) or None,
        security_opt=_seccomp_opt(),
        read_only=True,
        tmpfs={
            "/tmp": (
                f"rw,size={P.TMPFS_BYTES // (1024 * 1024)}m,"
                "nosuid,nodev,noexec"
            ),
            # /workspace MUST be ``exec`` — pip-installed Python C
            # extensions (numpy, pandas, lxml, …) ship .so files that
            # the loader mmaps with PROT_EXEC; on a noexec tmpfs that
            # mmap returns EPERM and ``import numpy`` blows up with
            # "failed to map segment from shared object". Docker's
            # tmpfs defaults to ``noexec``, so the option list must
            # explicitly say ``exec`` to override it.
            P.WORKDIR: (
                f"rw,size={P.WORKSPACE_BYTES // (1024 * 1024)}m,"
                "nosuid,nodev,exec"
            ),
        },
        labels={
            P.LABEL_ROLE: P.LABEL_ROLE_VALUE,
            P.LABEL_OWNER: f"tg:{tid}",
            P.LABEL_CREATED: datetime.now(UTC).isoformat(),
        },
        cpu_period=P.CPU_PERIOD,
        cpu_quota=P.CPU_QUOTA,
        mem_limit=P.MEMORY_BYTES,
        memswap_limit=P.MEMORY_SWAP_BYTES,
        pids_limit=P.PIDS_LIMIT,
        environment={
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            # Package-manager egress via squid (10.42.53.184:3128).
            # Squid ACL allows only pypi/npm/apt/github mirrors, so
            # ``pip install`` / ``npm install`` / ``apt-get install``
            # work; arbitrary hosts return 403. iptables on the host
            # additionally DROPs anything from this bridge that isn't
            # destined for the squid IP. See profile.NETWORK_MODE.
            "HTTP_PROXY": P.PROXY_URL,
            "HTTPS_PROXY": P.PROXY_URL,
            "http_proxy": P.PROXY_URL,
            "https_proxy": P.PROXY_URL,
            # Localhost / Docker-internal addresses must NOT route via
            # squid (it would 403 them). Loopback is unreachable from
            # this network anyway, but the env var is conventional.
            "NO_PROXY": "localhost,127.0.0.1",
            "no_proxy": "localhost,127.0.0.1",
            # Root FS is mounted read-only — without redirecting HOME
            # pip's user-install fallback ``/root/.local`` is
            # unwritable, so ``pip install pandas`` aborts at the
            # extract step (downloads succeed, install fails). HOME on
            # the writable /workspace tmpfs lets pip drop wheels into
            # ``/workspace/.local/lib/pythonX.Y/site-packages``, which
            # Python's site.py auto-adds to sys.path → ``import
            # pandas`` then works inside the same container session.
            # Cache also goes to /workspace so re-installs across
            # runs reuse downloads (until /micro reset wipes tmpfs).
            "HOME": P.WORKDIR,
            "PIP_NO_INPUT": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_CACHE_DIR": f"{P.WORKDIR}/.pip-cache",
        },
    )


# --- lifecycle -------------------------------------------------------------


async def get_or_create(tid: int) -> Any:
    """Return a running container for *tid*, starting one if needed.

    Idempotent: if a container with the canonical name already exists
    and is running, return it; if it exists but is stopped, start it;
    otherwise spawn a fresh one.
    """
    name = P.container_name_for(tid)
    loop = asyncio.get_running_loop()

    def _do() -> Any:
        client = _docker()
        try:
            container = client.containers.get(name)
        except NotFound:
            container = None
        except APIError as exc:
            raise MicroSandboxError(
                "service_unavailable", f"docker get failed: {exc}"
            ) from exc

        if container is not None:
            try:
                container.reload()
                if container.status != "running":
                    container.start()
                    container.reload()
                return container
            except APIError as exc:
                raise MicroSandboxError(
                    "start_failed", f"start existing failed: {exc}"
                ) from exc

        kwargs = _container_kwargs(tid=tid)
        try:
            return client.containers.run(**kwargs)
        except ImageNotFound as exc:
            raise MicroSandboxError(
                "image_missing", f"image {P.IMAGE} not present on host"
            ) from exc
        except APIError as exc:
            raise MicroSandboxError(
                "start_failed", f"docker run failed: {exc}"
            ) from exc

    return await loop.run_in_executor(None, _do)


async def stop_and_remove(tid: int, *, prune_volume: bool = False) -> None:
    """Stop + remove the user's container.

    ``prune_volume`` is kept for backwards compat with code that
    called the old persistent-volume implementation; it is now a
    no-op because /workspace is a tmpfs that disappears with the
    container.
    """
    name = P.container_name_for(tid)
    loop = asyncio.get_running_loop()

    def _do() -> None:
        client = _docker()
        try:
            c = client.containers.get(name)
            try:
                c.stop(timeout=2)
            except APIError:
                pass
            try:
                c.remove(force=True)
            except APIError:
                pass
        except NotFound:
            pass

    await loop.run_in_executor(None, _do)


# --- exec ------------------------------------------------------------------


_DEMUX_HEADER = struct.Struct(">BxxxL")


def _demux(payload: bytes) -> tuple[bytes, bytes]:
    """Split docker's exec demux stream into stdout / stderr buffers."""
    stdout, stderr = bytearray(), bytearray()
    pos = 0
    while pos + 8 <= len(payload):
        stream_id, length = _DEMUX_HEADER.unpack_from(payload, pos)
        pos += 8
        chunk = payload[pos:pos + length]
        pos += length
        if stream_id == 1:
            stdout.extend(chunk)
        elif stream_id == 2:
            stderr.extend(chunk)
    return bytes(stdout), bytes(stderr)


async def exec_command(
    tid: int,
    command: str | list[str],
    *,
    timeout: int = P.EXEC_TIMEOUT_SEC,
    workdir: str = P.WORKDIR,
    max_output_bytes: int = P.MAX_OUTPUT_BYTES,
    env: dict[str, str] | None = None,
) -> ExecResult:
    """Run *command* inside the user's container.

    String → ``sh -c``; list → exec verbatim (no shell).
    """
    container = await get_or_create(tid)
    timeout = max(1, min(timeout, P.EXEC_TIMEOUT_SEC))
    started = time.monotonic()
    cmd = ["sh", "-c", command] if isinstance(command, str) else list(command)

    loop = asyncio.get_running_loop()

    def _run() -> tuple[int, bytes, bytes]:
        result = container.exec_run(
            cmd,
            workdir=workdir,
            environment=env or {},
            demux=False,
            stream=False,
            tty=False,
            stdout=True,
            stderr=True,
        )
        # docker-py merges stdout+stderr in the default ``output``;
        # we re-run with demux to split when we need it.
        # Workaround: rerun with demux=True so we get two streams.
        # But that would execute twice. Instead, parse the raw stream.
        # In practice ``output`` is a single byte string with both
        # streams merged — good enough for an MVP because our tools
        # surface a unified ``stdout`` field anyway.
        return result.exit_code or 0, result.output or b"", b""

    try:
        exit_code, raw_out, raw_err = await asyncio.wait_for(
            loop.run_in_executor(None, _run),
            timeout=timeout + 5,   # docker side slack
        )
    except asyncio.TimeoutError:
        # Best-effort kill of the runaway exec via sending SIGKILL to
        # the container — heavy-handed but the spec demands hard kill.
        try:
            await loop.run_in_executor(None, container.kill, "SIGKILL")
        except Exception:
            pass
        return ExecResult(
            exit_code=-1,
            stdout="",
            stderr=f"⏱ exec timed out after {timeout}s",
            duration_s=time.monotonic() - started,
            truncated=False,
            timed_out=True,
        )

    truncated = False
    if len(raw_out) > max_output_bytes:
        raw_out = raw_out[:max_output_bytes]
        truncated = True
    if len(raw_err) > max_output_bytes:
        raw_err = raw_err[:max_output_bytes]
        truncated = True

    return ExecResult(
        exit_code=exit_code,
        stdout=raw_out.decode("utf-8", errors="replace"),
        stderr=raw_err.decode("utf-8", errors="replace"),
        duration_s=time.monotonic() - started,
        truncated=truncated,
        timed_out=False,
    )


# --- file IO ---------------------------------------------------------------


def _safe_workspace_path(path: str) -> str:
    """Reject traversals and force everything under WORKDIR."""
    p = (path or "").strip().lstrip("/")
    if not p:
        raise MicroSandboxError("invalid_path", "path is required")
    parts = [s for s in p.replace("\\", "/").split("/") if s and s != "."]
    if any(s == ".." for s in parts):
        raise MicroSandboxError("invalid_path", "path traversal not allowed")
    return f"{P.WORKDIR}/{'/'.join(parts)}"


async def _workspace_used_bytes(tid: int) -> int:
    """Return ``du -sb`` of the workspace volume.

    We run it inside the container itself rather than poking the host
    filesystem so we don't need to know the docker volume's host
    storage path. Cheap — ``du`` against ≤ 2 GB workspace is < 100 ms.
    """
    res = await exec_command(
        tid,
        ["du", "-sb", P.WORKDIR],
        timeout=10,
    )
    if res.exit_code != 0:
        return 0
    out = res.stdout.strip().split("\t", 1)[0] or "0"
    try:
        return int(out)
    except ValueError:
        return 0


async def write_file(tid: int, path: str, data: bytes) -> int:
    """Push *data* to *path* under ``/workspace``.

    Quota-checked via ``du`` before the write so we never exceed
    :data:`profile.WORKSPACE_BYTES`. Parent dirs are auto-created.

    Implementation note: ``container.put_archive`` is the natural API
    for streaming a tar payload, but Docker rejects it with HTTP 400
    "container rootfs is marked read-only" when the container has
    ``read_only=True`` set — even though the destination
    (``/workspace``) is a writable tmpfs mount. The daemon checks the
    container-level flag, not the mount target. Workaround: write the
    file via ``docker exec`` shell commands, base64-encoded in
    bounded chunks so we never exceed the kernel ``ARG_MAX`` for a
    single exec.
    """
    if len(data) > P.MAX_FILE_BYTES:
        raise MicroSandboxError(
            "oversize_file",
            f"max {P.MAX_FILE_BYTES} bytes per write_file",
        )
    abs_path = _safe_workspace_path(path)

    used = await _workspace_used_bytes(tid)
    if used + len(data) > P.WORKSPACE_BYTES:
        raise MicroSandboxError(
            "quota_exceeded",
            f"workspace would exceed {P.WORKSPACE_BYTES} bytes",
        )

    container = await get_or_create(tid)
    parent = abs_path.rsplit("/", 1)[0] or P.WORKDIR

    import base64

    b64 = base64.b64encode(data).decode("ascii")
    # 32 KB per chunk keeps each ``argv`` well under ARG_MAX (~128 KB
    # on standard Linux) with room for the wrapping ``printf``.
    chunk_size = 32 * 1024
    chunks = [b64[i:i + chunk_size] for i in range(0, len(b64), chunk_size)] or [""]
    tmp_path = f"/tmp/.upload-{tid}.b64"

    loop = asyncio.get_running_loop()

    # 2026-04-26 — shell-quote the paths. Filenames with «(», space,
    # «$», «;» (e.g. «Workout_Routine(Sheet4).csv») break the
    # ``sh -c`` parser otherwise: «sh: 1: Syntax error: "(" unexpected».
    _q_abs = shlex.quote(abs_path)
    _q_parent = shlex.quote(parent)
    _q_tmp = shlex.quote(tmp_path)

    def _do() -> None:
        # 1. mkdir -p the parent (quoted).
        mk = container.exec_run(
            ["sh", "-c", f"mkdir -p {_q_parent}"], workdir=P.WORKDIR
        )
        if mk.exit_code != 0:
            raise MicroSandboxError(
                "write_failed", f"mkdir {parent}: {mk.output!r}"
            )

        # 2. Truncate the temp base64 buffer.
        clr = container.exec_run(["sh", "-c", f": > {_q_tmp}"])
        if clr.exit_code != 0:
            raise MicroSandboxError(
                "write_failed", f"clear tmp: {clr.output!r}"
            )

        # 3. Append the base64 chunks. base64 alphabet (A-Z a-z 0-9 +
        # / =) is shell-safe — no quoting needed for the chunk itself.
        for ch in chunks:
            res = container.exec_run(
                ["sh", "-c", f"printf %s {ch} >> {_q_tmp}"]
            )
            if res.exit_code != 0:
                raise MicroSandboxError(
                    "write_failed",
                    f"append chunk: {res.output!r}",
                )

        # 4. Decode → final path; tidy up the temp.
        decode = container.exec_run(
            [
                "sh",
                "-c",
                f"base64 -d {_q_tmp} > {_q_abs} && rm {_q_tmp}",
            ]
        )
        if decode.exit_code != 0:
            raise MicroSandboxError(
                "write_failed", f"decode: {decode.output!r}"
            )

    await loop.run_in_executor(None, _do)
    return len(data)


async def read_file(tid: int, path: str) -> bytes:
    """Pull a file from ``/workspace``. Refuses anything bigger than
    :data:`profile.MAX_FILE_BYTES`.

    Implementation: Docker's ``get_archive`` API operates on the
    container's rootfs/overlay only — files inside a tmpfs mount are
    invisible to it (archive returns 404 even when the file exists,
    visible via ``ls``). We therefore read via ``docker exec`` and
    base64-encode the bytes in transit so the demux stream stays a
    clean ASCII payload.
    """
    abs_path = _safe_workspace_path(path)
    container = await get_or_create(tid)
    loop = asyncio.get_running_loop()

    def _do() -> bytes:
        # Stat for size + presence first (cheap; bounds the read).
        stat = container.exec_run(
            [
                "sh",
                "-c",
                f"stat -c %s {abs_path} 2>/dev/null || echo MISSING",
            ]
        )
        out = (stat.output or b"").decode("utf-8", errors="replace").strip()
        if out == "MISSING" or stat.exit_code != 0:
            raise MicroSandboxError("not_found", abs_path)
        try:
            size = int(out)
        except ValueError:
            raise MicroSandboxError("read_failed", f"bad stat: {out!r}")
        if size > P.MAX_FILE_BYTES:
            raise MicroSandboxError(
                "oversize_file",
                f"file is {size} bytes; cap is {P.MAX_FILE_BYTES}",
            )
        # base64 stays ASCII, so the docker exec demuxed stream is
        # safe to concatenate without worrying about the 8-byte
        # frame headers eating user bytes.
        res = container.exec_run(["base64", "-w", "0", abs_path])
        if res.exit_code != 0:
            raise MicroSandboxError(
                "read_failed",
                f"base64 failed: {res.output!r}",
            )
        return (res.output or b"").strip()

    b64 = await loop.run_in_executor(None, _do)
    import base64

    try:
        return base64.b64decode(b64)
    except Exception as exc:  # noqa: BLE001
        raise MicroSandboxError("read_failed", f"decode: {exc}") from exc


async def list_dir(tid: int, path: str = "") -> list[dict[str, Any]]:
    """Best-effort listing of *path* (default = workspace root).

    Uses ``ls -lA --time-style=+%s`` and parses the columns. Hidden-file
    safe; one-shot, no streaming.
    """
    rel = (path or "").strip().lstrip("/")
    if rel:
        abs_path = _safe_workspace_path(rel)
    else:
        abs_path = P.WORKDIR

    res = await exec_command(
        tid,
        ["ls", "-lA", "--time-style=+%s", abs_path],
        timeout=5,
    )
    if res.timed_out:
        raise MicroSandboxError("exec_timeout", "ls timed out")
    if res.exit_code != 0:
        raise MicroSandboxError("not_found", res.stderr or res.stdout)

    out: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        if not line or line.startswith("total "):
            continue
        # mode links owner group size epoch name
        parts = line.split(maxsplit=6)
        if len(parts) < 7:
            continue
        mode, _, _, _, size, epoch, name = parts
        try:
            size_i = int(size)
        except ValueError:
            size_i = 0
        try:
            ts = datetime.fromtimestamp(int(epoch), tz=UTC).isoformat()
        except (ValueError, OSError):
            ts = None
        out.append(
            {
                "name": name,
                "is_dir": mode.startswith("d"),
                "size_bytes": size_i,
                "modified": ts,
                "mode": mode,
            }
        )
    return out


# --- status ----------------------------------------------------------------


async def status(tid: int) -> SandboxStatus:
    """Snapshot of the user's sandbox state.

    Doesn't start the container if it's not running — only the
    metadata fields are filled in that case.
    """
    name = P.container_name_for(tid)
    loop = asyncio.get_running_loop()

    def _do() -> tuple[bool, datetime | None]:
        client = _docker()
        try:
            c = client.containers.get(name)
            c.reload()
            if c.status != "running":
                return False, None
            started_iso = c.attrs.get("State", {}).get("StartedAt")
            if started_iso:
                try:
                    started = datetime.fromisoformat(
                        started_iso.replace("Z", "+00:00")
                    )
                except ValueError:
                    started = None
            else:
                started = None
            return True, started
        except NotFound:
            return False, None

    running, started = await loop.run_in_executor(None, _do)
    used = await _workspace_used_bytes(tid) if running else 0
    return SandboxStatus(
        running=running,
        container_name=name,
        started_at=started,
        workspace_bytes=used,
        workspace_quota_bytes=P.WORKSPACE_QUOTA_BYTES,
        cpu_quota=P.CPU_QUOTA,
        memory_bytes=P.MEMORY_BYTES,
    )


__all__ = [
    "ExecResult",
    "MicroSandboxError",
    "SandboxStatus",
    "_safe_workspace_path",
    "exec_command",
    "get_or_create",
    "list_dir",
    "read_file",
    "reset_workspace",
    "status",
    "stop_and_remove",
    "write_file",
]


async def reset_workspace(tid: int) -> None:
    """``micro reset`` — stop and remove the user's container.

    /workspace is a tmpfs that lives only as long as the container
    does, so simply removing the container is the workspace wipe.
    Persistent files are in cloud storage.
    """
    await stop_and_remove(tid)
