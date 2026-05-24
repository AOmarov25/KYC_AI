"""Typed result returned by ``SandboxSession.exec``."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExecResult:
    """Outcome of a single exec inside a sandbox container."""

    command: str
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int
    truncated_stdout: bool = False
    truncated_stderr: bool = False
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def to_llm_dict(self) -> dict:
        """Compact JSON payload the coder agent consumes.

        Large stdout/stderr are capped by the caller; this object just carries
        the already-capped strings plus metadata.
        """
        return {
            "command": self.command,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "truncated_stdout": self.truncated_stdout,
            "truncated_stderr": self.truncated_stderr,
            "timed_out": self.timed_out,
        }
