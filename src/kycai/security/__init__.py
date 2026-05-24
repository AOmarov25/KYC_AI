"""Security primitives for tool use (Phase 5.3).

Three submodules:

* :mod:`.guardrails` — pre-flight filters (harmful query, SSRF, PII)
* :mod:`.quotas`     — per-user daily caps on tool invocations
* :mod:`.audit`      — Prometheus counters + structlog events

Nothing in this package talks to an LLM or hits external endpoints by
itself — callers compose these gates around their own tool executor.
"""

from __future__ import annotations

from kycai.security.guardrails import GuardrailBlock, is_harmful_query, is_safe_url, mask_pii
from kycai.security.quotas import (
    ToolQuotaError,
    check_tool_quota,
    get_tool_usage,
    increment_tool_usage,
    peek_tool_quota,
)

__all__ = [
    "GuardrailBlock",
    "ToolQuotaError",
    "check_tool_quota",
    "get_tool_usage",
    "increment_tool_usage",
    "is_harmful_query",
    "is_safe_url",
    "mask_pii",
    "peek_tool_quota",
]
