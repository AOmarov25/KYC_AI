"""Per-session code-execution sandbox driven by the coder agent loop.

The coder tier writes code, executes it in an ephemeral Ubuntu container,
reads back stdout/stderr/exit_code, iterates on failures, and only then
returns a final answer to the user. See :mod:`kycai.sandbox.session`.
"""

from kycai.sandbox.exec_result import ExecResult
from kycai.sandbox.session import (
    SandboxError,
    SandboxSession,
    SandboxTimeout,
    get_or_create_session,
)

__all__ = [
    "ExecResult",
    "SandboxError",
    "SandboxSession",
    "SandboxTimeout",
    "get_or_create_session",
]
