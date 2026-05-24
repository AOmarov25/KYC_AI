"""Static defaults for the sandbox. Tunables live in Settings; everything
else (image tag, paths, cap-drop/cap-add sets, seccomp profile path) is
declared here so it can be asserted in tests without spinning up Pydantic.
"""

from __future__ import annotations

from typing import Final

SANDBOX_IMAGE: Final[str] = "kyc-sandbox:latest"
SANDBOX_NETWORK: Final[str] = "sandbox-egress"

# Shared docker volumes (see deployment/sandbox/README.md)
VOLUME_PIP: Final[str] = "kyc-sandbox-pip"
VOLUME_APT: Final[str] = "kyc-sandbox-apt"
VOLUME_NPM: Final[str] = "kyc-sandbox-npm"

WORKDIR: Final[str] = "/home/work"

# Session lifecycle defaults (can be overridden via Settings)
DEFAULT_IDLE_TTL_SEC: Final[int] = 15 * 60
DEFAULT_EXEC_TIMEOUT_SEC: Final[int] = 30
MAX_EXEC_TIMEOUT_SEC: Final[int] = 300
DEFAULT_OUTPUT_MAX_BYTES: Final[int] = 64 * 1024

# Concurrency ceiling across all tenants — LRU-evicts oldest when full.
DEFAULT_MAX_CONCURRENT: Final[int] = 20

# docker-run security envelope
CAP_DROP_ALL: Final[tuple[str, ...]] = ("ALL",)
CAP_ADD_MINIMAL: Final[tuple[str, ...]] = (
    "CHOWN",
    "DAC_OVERRIDE",
    "FOWNER",
    "SETGID",
    "SETUID",
)

# cgroup / kernel-resource caps (cover fork-bombs, OOM, runaway CPU)
# These are the FREE/PRO/ZEROCLAW tier defaults. Enterprise + admin
# tiers get uncapped resources (see TIER_RESOURCE_OVERRIDES below).
DEFAULT_CPU_LIMIT: Final[float] = 1.0          # cores
DEFAULT_MEM_LIMIT_MB: Final[int] = 1024
DEFAULT_PIDS_LIMIT: Final[int] = 256
DEFAULT_TMPFS_MB: Final[int] = 512

# Per-plan resource overrides. Each value is interpreted as:
#   * float / int  → absolute new value
#   * 0            → unlimited (docker semantics for cpus/mem/pids)
#
# Admin + enterprise are trusted operator tiers; the user explicitly
# asked for "all sandbox limits bypassed" for them. Free/pro/zeroclaw
# fall through to the DEFAULT_* values above.
TIER_RESOURCE_OVERRIDES: Final[dict[str, dict[str, Any]]] = {
    "enterprise": {
        "cpu_limit": 0,            # unlimited cores
        "mem_limit_mb": 0,         # unlimited memory
        "pids_limit": 0,           # unlimited processes
        "tmpfs_mb": 8192,          # 8 GB tmpfs
        "exec_timeout_default": 300,
        "exec_timeout_max": 3600,
    },
    "admin": {
        "cpu_limit": 0,
        "mem_limit_mb": 0,
        "pids_limit": 0,
        "tmpfs_mb": 8192,
        "exec_timeout_default": 300,
        "exec_timeout_max": 3600,
    },
}


def resolve_tier_limits(plan: str) -> dict[str, Any]:
    """Return the effective resource envelope for *plan*.

    Falls back to DEFAULT_* values when no override is present.
    """
    over = TIER_RESOURCE_OVERRIDES.get(plan, {})
    return {
        "cpu_limit": over.get("cpu_limit", DEFAULT_CPU_LIMIT),
        "mem_limit_mb": over.get("mem_limit_mb", DEFAULT_MEM_LIMIT_MB),
        "pids_limit": over.get("pids_limit", DEFAULT_PIDS_LIMIT),
        "tmpfs_mb": over.get("tmpfs_mb", DEFAULT_TMPFS_MB),
        "exec_timeout_default": over.get(
            "exec_timeout_default", DEFAULT_EXEC_TIMEOUT_SEC
        ),
        "exec_timeout_max": over.get("exec_timeout_max", MAX_EXEC_TIMEOUT_SEC),
    }

# Squid proxy reachable via ZeroTier (see P7 — P7 task closure note)
SANDBOX_PROXY_URL: Final[str] = "http://10.42.53.184:3128"

# Security profiles. Both files live next to the Dockerfile and are
# loaded by the host bootstrap (deployment/sandbox/bootstrap_host.sh).
# If either is absent at run time the session falls back to docker
# defaults — we log a WARN but don't refuse to start, so local dev
# without apparmor still works.
SECCOMP_PROFILE_PATH: Final[str] = "/opt/kyc/deployment/sandbox/seccomp.json"
APPARMOR_PROFILE_NAME: Final[str] = "kyc-sandbox"

# Redis keyspace for session registry
REDIS_SESSION_PREFIX: Final[str] = "sandbox:session:"
REDIS_SESSION_TTL_SEC: Final[int] = 24 * 3600   # hard reap after 24h no matter what

# Redis keyspace for ops accounting (P8)
REDIS_OPS_PREFIX: Final[str] = "sandbox:ops:"

# Container name prefix; ``kyc-sandbox-{tid}-{short_uuid}``
CONTAINER_NAME_PREFIX: Final[str] = "kyc-sandbox-"
