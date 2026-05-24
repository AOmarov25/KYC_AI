"""Temporal workflow contracts (default scaffolding)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class WorkflowPolicy:
    name: str
    max_retries: int
    timeout_s: int


DEFAULT_WORKFLOWS: dict[str, WorkflowPolicy] = {
    "multi_step_llm": WorkflowPolicy(name="multi_step_llm", max_retries=2, timeout_s=120),
    "code_verify": WorkflowPolicy(name="code_verify", max_retries=1, timeout_s=180),
}
