"""Tool surface the coder agent uses to execute code in its sandbox.

Exports:

* :data:`SANDBOX_TOOLS` — list of OpenAI-style tool dicts for the LLM.
* :data:`SANDBOX_EXECUTORS` — ``{name: async executor}`` mapping the
  agent loop dispatches into.

Each executor takes ``(args, *, tid, redis)`` and returns a JSON-safe
dict matching the shape the agent loop expects:

    {"stdout": "...", "stderr": "...", "exit_code": 0, "duration_ms": 42,
     "truncated_stdout": false, "truncated_stderr": false,
     "timed_out": false}

or

    {"error": "...", "detail": "..."}
"""

from __future__ import annotations

import re
from typing import Any

import structlog

from kycai.sandbox.config import (
    DEFAULT_EXEC_TIMEOUT_SEC,
    DEFAULT_OUTPUT_MAX_BYTES,
    MAX_EXEC_TIMEOUT_SEC,
    WORKDIR,
)
from kycai.sandbox.metrics import (
    sandbox_exec_duration,
    sandbox_install,
    sandbox_quota_blocked,
)
from kycai.sandbox.quota import allow_and_bump
from kycai.sandbox.session import (
    SandboxError,
    get_or_create_session,
)

log = structlog.get_logger(__name__)

# ── schema for the LLM ───────────────────────────────────────────────────────


SANDBOX_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "sandbox_exec",
            "description": (
                "Run a shell command in the isolated coder sandbox container. "
                "The filesystem persists across calls within a session, so you "
                "can write a file with sandbox_write_file and then run it with "
                "sandbox_exec. Use this to test and debug the code you wrote "
                "BEFORE replying to the user. The working directory is "
                f"{WORKDIR}. Network egress is restricted to package-manager "
                "mirrors via an HTTP proxy (pypi, npm, github, apt, etc); "
                "arbitrary hosts are blocked."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": (
                            "Shell command. Will be executed under `sh -c`. "
                            "Chain with && / ; / pipes as needed."
                        ),
                    },
                    "timeout_sec": {
                        "type": "integer",
                        "description": (
                            "Max wall-clock seconds. Default 30, max 300. "
                            "Long-running code (training, benchmarks) must "
                            "raise this explicitly."
                        ),
                        "minimum": 1,
                        "maximum": MAX_EXEC_TIMEOUT_SEC,
                        "default": DEFAULT_EXEC_TIMEOUT_SEC,
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sandbox_write_file",
            "description": (
                "Write a file into the sandbox at *path*. Parent directories "
                "are created as needed. Overwrites any existing file. "
                f"Paths MUST stay inside {WORKDIR} or /tmp; "
                "writes anywhere else are rejected."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            f"Destination path. Must start with {WORKDIR}/ "
                            "or /tmp/."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": "File contents. UTF-8.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sandbox_read_file",
            "description": (
                "Read up to 64 KB from a file in the sandbox. Useful after "
                "compiling a program that emits a log or report."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to read.",
                    },
                    "max_bytes": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 65536,
                        "default": 65536,
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sandbox_install",
            "description": (
                "Install a package via pip / apt / npm inside the sandbox. "
                "Equivalent to sandbox_exec with the right command but "
                "better logged. Packages land in the appropriate language "
                "path inside the container. Downloads are cached across "
                "sessions so reinstalls are fast."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "manager": {
                        "type": "string",
                        "enum": ["pip", "apt", "npm"],
                    },
                    "packages": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "One or more package names. For apt these are "
                            "apt package names; for pip, PyPI names; for "
                            "npm, package.json names."
                        ),
                        "minItems": 1,
                        "maxItems": 20,
                    },
                },
                "required": ["manager", "packages"],
            },
        },
    },
]


# ── path validation ──────────────────────────────────────────────────────────

_SAFE_PATH_RE = re.compile(r"^(?:/home/work|/tmp)/[^\x00]*$")


def _is_safe_path(path: str) -> bool:
    if not isinstance(path, str) or not path:
        return False
    # Reject .. traversal
    if "/.." in path or path.endswith("/..") or path.startswith("../"):
        return False
    return bool(_SAFE_PATH_RE.match(path))


# ── executors ────────────────────────────────────────────────────────────────


async def execute_sandbox_exec(
    args: dict[str, Any],
    *,
    tid: int,
    redis: Any,
    plan: str = "admin",
) -> dict[str, Any]:
    cmd = args.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return {"error": "invalid_arguments", "detail": "command required"}
    from kycai.sandbox.config import resolve_tier_limits

    tier_limits = resolve_tier_limits(plan)
    requested = int(args.get("timeout_sec") or tier_limits["exec_timeout_default"])
    timeout = min(requested, tier_limits["exec_timeout_max"])
    allowed, new, cap = await allow_and_bump(redis, tid, plan)
    if not allowed:
        sandbox_quota_blocked.labels(tier=plan).inc()
        return {
            "error": "quota_exceeded",
            "detail": f"sandbox exec limit {cap}/day reached (used {new}).",
        }
    try:
        session = await get_or_create_session(tid, redis, plan=plan)
        res = await session.exec(cmd, timeout=timeout, plan=plan)
    except SandboxError as exc:
        log.warning("sandbox_tool.exec.error", tid=tid, error=str(exc))
        sandbox_exec_duration.labels(tier=plan, outcome="fail").observe(0)
        return {"error": "service_unavailable", "detail": str(exc)}
    outcome = (
        "timeout" if res.timed_out else ("ok" if res.ok else "fail")
    )
    sandbox_exec_duration.labels(tier=plan, outcome=outcome).observe(
        res.duration_ms
    )
    return res.to_llm_dict()


async def execute_sandbox_write_file(
    args: dict[str, Any],
    *,
    tid: int,
    redis: Any,
    plan: str = "admin",
) -> dict[str, Any]:
    path = args.get("path")
    content = args.get("content")
    if not isinstance(path, str) or not _is_safe_path(path):
        return {
            "error": "invalid_arguments",
            "detail": f"path must be under {WORKDIR}/ or /tmp/",
        }
    if not isinstance(content, str):
        return {"error": "invalid_arguments", "detail": "content required"}
    # Guard against pathological huge writes (>512 KB)
    if len(content.encode("utf-8")) > 512 * 1024:
        return {"error": "content_too_large", "detail": "max 512 KB"}
    try:
        session = await get_or_create_session(tid, redis, plan=plan)
        await session.write_file(path, content)
    except SandboxError as exc:
        log.warning("sandbox_tool.write_file.error", tid=tid, error=str(exc))
        return {"error": "service_unavailable", "detail": str(exc)}
    return {"ok": True, "path": path, "bytes": len(content.encode("utf-8"))}


async def execute_sandbox_read_file(
    args: dict[str, Any],
    *,
    tid: int,
    redis: Any,
    plan: str = "admin",
) -> dict[str, Any]:
    path = args.get("path")
    if not isinstance(path, str) or not path:
        return {"error": "invalid_arguments", "detail": "path required"}
    max_bytes = int(args.get("max_bytes") or DEFAULT_OUTPUT_MAX_BYTES)
    max_bytes = max(1, min(max_bytes, DEFAULT_OUTPUT_MAX_BYTES))
    try:
        session = await get_or_create_session(tid, redis, plan=plan)
        content = await session.read_file(path, max_bytes=max_bytes)
    except SandboxError as exc:
        log.warning("sandbox_tool.read_file.error", tid=tid, error=str(exc))
        return {"error": "service_unavailable", "detail": str(exc)}
    return {"path": path, "content": content}


async def execute_sandbox_install(
    args: dict[str, Any],
    *,
    tid: int,
    redis: Any,
    plan: str = "admin",
) -> dict[str, Any]:
    manager = args.get("manager")
    packages = args.get("packages")
    if manager not in {"pip", "apt", "npm"}:
        return {"error": "invalid_arguments", "detail": "bad manager"}
    if (
        not isinstance(packages, list)
        or not packages
        or not all(isinstance(p, str) and p.strip() for p in packages)
    ):
        return {
            "error": "invalid_arguments",
            "detail": "packages must be non-empty list of strings",
        }
    # Basic sanity: package names can't contain shell metacharacters.
    bad = [p for p in packages if re.search(r"[;&|`$(){}<>\\!\s]", p)]
    if bad:
        return {
            "error": "invalid_arguments",
            "detail": f"refusing suspect package names: {bad[:3]}",
        }

    allowed, new, cap = await allow_and_bump(redis, tid, plan)
    if not allowed:
        sandbox_quota_blocked.labels(tier=plan).inc()
        return {
            "error": "quota_exceeded",
            "detail": f"sandbox exec limit {cap}/day reached (used {new}).",
        }

    joined = " ".join(packages)
    if manager == "pip":
        cmd = f"pip3 install --quiet {joined}"
    elif manager == "apt":
        cmd = f"apt-get update -qq && apt-get install -y -qq {joined}"
    else:  # npm
        cmd = f"npm install --silent --prefix /home/work {joined}"

    try:
        session = await get_or_create_session(tid, redis, plan=plan)
        res = await session.exec(cmd, timeout=120)
    except SandboxError as exc:
        log.warning("sandbox_tool.install.error", tid=tid, error=str(exc))
        sandbox_install.labels(manager=manager, outcome="error").inc()
        return {"error": "service_unavailable", "detail": str(exc)}
    sandbox_install.labels(
        manager=manager, outcome=("ok" if res.ok else "fail")
    ).inc()
    return {
        "manager": manager,
        "packages": packages,
        "exit_code": res.exit_code,
        "stdout": res.stdout,
        "stderr": res.stderr,
        "duration_ms": res.duration_ms,
        "timed_out": res.timed_out,
    }


SANDBOX_EXECUTORS: dict[str, Any] = {
    "sandbox_exec": execute_sandbox_exec,
    "sandbox_write_file": execute_sandbox_write_file,
    "sandbox_read_file": execute_sandbox_read_file,
    "sandbox_install": execute_sandbox_install,
}
