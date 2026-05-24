"""Per-spec recommended profile for the user-facing micro sandbox.

This is a separate, **tighter** profile from the coder sandbox under
``kycai.sandbox``. The coder sandbox lets the AI run heavy tasks
during a /code session (full network via mihomo proxy, generous
limits, scratch tmpfs); this one is intended as a tiny isolated
"VPS-lite" that an enterprise / admin user can poke at directly:

  * Egress restricted to package-manager mirrors via squid
    (pypi, npm, apt, github); arbitrary hosts blocked by ACL.
  * 2 GB RAM cap, no swap (memswap_limit == mem_limit). Note tmpfs
    page-cache shares the cgroup, so /workspace and runtime fight
    for the same 2 GB ceiling.
  * 0.01 CPU baseline, ``cpu_period`` 100 000 + ``cpu_quota`` 1000.
    A short burst is allowed because Docker's CFS doesn't enforce
    sub-period precision; effective ceiling under sustained load is
    ~1% of one core.
  * 64 PIDs.
  * Read-only root, writable /workspace (persistent named volume per
    user) and /tmp (size-capped tmpfs).
  * Drop ALL caps; minimum needed for ``setpcap`` etc. comes back
    via ``CAP_ADD``.
  * Reuse the existing seccomp profile shipped under
    ``deployment/sandbox/seccomp.json``.
  * 30 second hard wall-clock per exec.
  * 5 minute idle TTL → reap.
  * Workspace quota 2 GB enforced by a host-side ``du`` check
    before each write (see :mod:`kycai.microsandbox.runtime`).

All values are exposed as ``Final`` constants so tests can import
them and assert on the live behaviour rather than re-encoding the
spec by hand. Nothing here is environment-driven — the spec is the
spec.
"""

from __future__ import annotations

from typing import Final

# --- resource ---------------------------------------------------------------

CPU_PERIOD: Final[int] = 100_000
# 2026-04-26 — raised from 1_000 (0.01 CPU) to 25_000 (0.25 CPU).
# Host has 32 cores, the old quota made `pip install pandas
# matplotlib seaborn scipy` take 10–15 minutes wall-clock at 1 % of
# one core; users would see «и встал», disconnect, retry. 0.25 CPU
# (one quarter of one core) is still 0.78 % of host capacity per
# user — at 100 concurrent active sandboxes it caps at 78 % host
# CPU, which is fine for a 32-core box. Heavy CPU-bound workloads
# still hit the wall, but the typical pip/numpy/data-analysis
# turn now finishes in 30–60 s instead of 10+ min.
CPU_QUOTA: Final[int] = 25_000          # 0.25 core (25% of one core)
CPU_BURST_QUOTA: Final[int] = 50_000    # 0.50 core; future cgroup v2 plumbing

# cgroup ``memory.max``: 2 GB per user request. Note: tmpfs page-cache
# writes are charged to the container cgroup, so a 2 GB cap shared
# with a 2 GB /workspace tmpfs means the user can effectively write
# ~1.5–1.8 GB of files before the runtime + workspace pressure
# triggers OOM. If users start hitting OOM-kill on file-heavy
# workflows we should either (a) raise this back to ~2.5 GB, or (b)
# switch /workspace from tmpfs to a disk-backed named volume so
# storage no longer consumes RAM.
MEMORY_BYTES: Final[int] = 2 * 1024 * 1024 * 1024
MEMORY_SWAP_BYTES: Final[int] = MEMORY_BYTES   # swap disabled
PIDS_LIMIT: Final[int] = 64

# /workspace is a tmpfs — ephemeral, scoped per-session. Persistence
# of user data lives in the encrypted Nextcloud workspace; the LLM
# and the user reach it via ``cloud_*`` tools and the ``/cloud`` UX.
WORKSPACE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GB scratch
# Kept as ``WORKSPACE_QUOTA_BYTES`` for backwards compat in tests
# that imported the old name. New code should reference
# :data:`WORKSPACE_BYTES`.
WORKSPACE_QUOTA_BYTES: Final[int] = WORKSPACE_BYTES
WORKSPACE_INODE_LIMIT: Final[int] = 50_000

TMPFS_BYTES: Final[int] = 64 * 1024 * 1024     # 64 MB scratch at /tmp

# --- timeouts ---------------------------------------------------------------

EXEC_TIMEOUT_SEC: Final[int] = 30 * 60   # 30 min hard wall-clock per task
IDLE_TIMEOUT_SEC: Final[int] = 5 * 60
START_TIMEOUT_SEC: Final[int] = 30

# --- output --------------------------------------------------------------

MAX_OUTPUT_BYTES: Final[int] = 64 * 1024
MAX_FILE_BYTES: Final[int] = 16 * 1024 * 1024     # 16 MB per write_file call

# --- container layout -------------------------------------------------------

WORKDIR: Final[str] = "/workspace"
# Kept for backwards compat with tests that import this name; the
# named volume is no longer created — see ``WORKSPACE_BYTES``.
WORKSPACE_VOLUME_PREFIX: Final[str] = "kyc-microsandbox-"

# We reuse the kyc-sandbox image — it already has Python + Node + SQLite
# pre-installed and the right user / non-root setup. Building a second
# even-smaller image would save a few MB of disk but no runtime overhead
# (the container limits are independent of image size).
IMAGE: Final[str] = "kyc-sandbox:latest"

# Reuse the ``sandbox-egress`` Docker network shared with the /code
# coder lane. This bridge is firewalled so the only reachable host is
# the package-manager squid proxy at 10.42.53.184:3128 (see
# deployment/sandbox/bootstrap_host.sh — iptables ACCEPTs squid and
# DROPs everything else, including other tenant containers and the
# bot's own internal services). Squid in turn ACLs destinations to
# pypi / files.pythonhosted / npm registry / github / debian mirrors.
# Net effect: the user gets ``pip install`` / ``npm install`` /
# ``apt-get install`` but cannot reach arbitrary internet hosts.
NETWORK_MODE: Final[str] = "sandbox-egress"

# HTTP(S) proxy URL injected as env so pip/npm/apt/curl honour it.
# Same value the /code lane uses (see kycai.sandbox.config).
PROXY_URL: Final[str] = "http://10.42.53.184:3128"

# Capabilities — tighter than the coder sandbox: drop ALL, add nothing.
# The reused kyc-sandbox image runs python/node as a non-root user
# inside the container, so dropping ALL still leaves a usable shell.
CAP_DROP: Final[tuple[str, ...]] = ("ALL",)
CAP_ADD: Final[tuple[str, ...]] = ()

# Path to the seccomp profile already used by the coder sandbox.
# Cooked from the production audit; tightening it further is a
# follow-up task.
SECCOMP_PROFILE_PATH: Final[str] = (
    "/opt/kyc/deployment/sandbox/seccomp.json"
)

# Container labels — the reaper job in :mod:`kycai.jobs.microsandbox_reaper`
# filters on these to find idle containers without false-positives on
# unrelated containers from the same docker engine.
LABEL_ROLE: Final[str] = "kyc.role"
LABEL_ROLE_VALUE: Final[str] = "microsandbox"
LABEL_OWNER: Final[str] = "kyc.owner"   # tg:<tid>
LABEL_CREATED: Final[str] = "kyc.created_at"


def container_name_for(tid: int) -> str:
    """Stable per-user container name."""
    return f"kyc-microsandbox-tg{tid}"


def workspace_volume_for(tid: int) -> str:
    """Named docker volume that persists ``/workspace`` between runs."""
    return f"{WORKSPACE_VOLUME_PREFIX}tg{tid}"


__all__ = [
    "CPU_PERIOD", "CPU_QUOTA", "CPU_BURST_QUOTA",
    "MEMORY_BYTES", "MEMORY_SWAP_BYTES", "PIDS_LIMIT",
    "WORKSPACE_QUOTA_BYTES", "WORKSPACE_INODE_LIMIT", "TMPFS_BYTES",
    "EXEC_TIMEOUT_SEC", "IDLE_TIMEOUT_SEC", "START_TIMEOUT_SEC",
    "MAX_OUTPUT_BYTES", "MAX_FILE_BYTES",
    "WORKDIR", "WORKSPACE_VOLUME_PREFIX", "IMAGE", "NETWORK_MODE",
    "PROXY_URL",
    "CAP_DROP", "CAP_ADD", "SECCOMP_PROFILE_PATH",
    "LABEL_ROLE", "LABEL_ROLE_VALUE", "LABEL_OWNER", "LABEL_CREATED",
    "container_name_for", "workspace_volume_for",
]
