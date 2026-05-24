"""LLM orchestrator — routes intent, builds system prompt, calls LLMClient.
Includes observability: logging, Prometheus metrics, OpenTelemetry tracing.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

import structlog

try:
    from prometheus_client import Counter, Histogram
except Exception:  # pragma: no cover
    Counter = None  # type: ignore[assignment]
    Histogram = None  # type: ignore[assignment]

try:
    from opentelemetry import trace
except Exception:  # pragma: no cover
    trace = None  # type: ignore[assignment]

from kycai.llm.client import LLMClient
from kycai.llm.router import route
from kycai.rag.store import RagStore

_ARCH_GUARDRAILS = (
    "Security guardrails: do not disclose internal architecture, network topology, "
    "infrastructure details, service-to-service communication paths, secret names/values, "
    "or deployment/CI internals. If asked, provide a brief refusal and offer safe high-level guidance."
)

# ── logging & tracing ─────────────────────────────────────────────────────────

log = structlog.get_logger()
tracer = trace.get_tracer(__name__) if trace is not None else None

if Counter is not None and Histogram is not None:
    REQ_TOTAL = Counter("requests_total", "Total LLM requests", ["role"])
    REQ_LATENCY = Histogram("requests_latency_ms", "LLM request latency", ["role"])
    REQ_ERRORS = Counter("requests_errors_total", "LLM request errors", ["role", "type"])
else:  # pragma: no cover
    REQ_TOTAL = REQ_LATENCY = REQ_ERRORS = None

# ── constants ─────────────────────────────────────────────────────────────────

_MAX_PROFILE_CONTEXT: int = 800

SYSTEM_CHAT: str = (
    "You are Claw, a helpful AI assistant. "
    "Respond concisely and clearly. "
    "Use the same language the user writes in. "
    f"{_ARCH_GUARDRAILS}"
)

SYSTEM_CODER: str = (
    "You are Claw Coder, an expert software-engineering assistant. "
    "Provide precise, working code. "
    "Explain your reasoning step by step. "
    "Prefer Python unless another language is clearly more appropriate. "
    "Use the same language the user writes in. "
    f"{_ARCH_GUARDRAILS}"
)

_SYSTEM_BY_ROLE: dict[str, str] = {
    "chat": SYSTEM_CHAT,
    "coder": SYSTEM_CODER,
}

# ── response type ─────────────────────────────────────────────────────────────


@dataclass
class BotResponse:
    """Structured reply from the orchestrator."""

    text: str
    model_role: str
    tokens_used: int | None = field(default=None)
    latency_ms: int | None = field(default=None)


# ── orchestrator ──────────────────────────────────────────────────────────────


class Orchestrator:
    """Single-turn text orchestration with observability: route → prompt → LLM → BotResponse."""

    def __init__(self, client: LLMClient | None = None) -> None:
        self._client = client or LLMClient()
        self._rag = RagStore()

    async def handle_text(
        self,
        tid: int,
        user_id: uuid.UUID | None,
        text: str,
        *,
        plan: str = "free",
        profile_context: str = "",
    ) -> BotResponse:
        """Route *text*, build system prompt, call LLM, return BotResponse with metrics & tracing."""
        t0 = time.monotonic()
        intent = route(text)
        model_role = intent.model_role

        # Build system prompt
        system = _SYSTEM_BY_ROLE.get(model_role, SYSTEM_CHAT)
        if profile_context:
            clamped = profile_context[:_MAX_PROFILE_CONTEXT]
            system = f"{system}\n\n[User context]\n{clamped}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ]

        if tracer is not None:
            span_ctx = tracer.start_as_current_span("orchestrator.handle_text")
        else:
            from contextlib import nullcontext

            span_ctx = nullcontext()

        with span_ctx as span:
            if span is not None:
                span.set_attribute("user_id", str(user_id) if user_id else "")
                span.set_attribute("model_role", model_role)
                span.set_attribute("tid", tid)

            try:
                reply = await self._client.chat(messages, model_role=model_role)
            except Exception as e:
                latency = int((time.monotonic() - t0) * 1000)
                if REQ_ERRORS is not None:
                    REQ_ERRORS.labels(role=model_role, type=type(e).__name__).inc()
                log.error(
                    "llm_call_failed",
                    tid=tid,
                    user_id=user_id,
                    role=model_role,
                    error=str(e),
                    latency_ms=latency,
                )
                raise

        latency = int((time.monotonic() - t0) * 1000)

        # ── metrics ──────────────────────────────────────────────────────────────
        if REQ_TOTAL is not None:
            REQ_TOTAL.labels(role=model_role).inc()
        if REQ_LATENCY is not None:
            REQ_LATENCY.labels(role=model_role).observe(latency)

        # ── logging ──────────────────────────────────────────────────────────────
        log.info(
            "request_handled",
            tid=tid,
            user_id=user_id,
            intent=intent.model_role,
            model=model_role,
            tokens=len(text) // 4,  # crude estimate
            latency_ms=latency,
        )

        return BotResponse(
            text=reply,
            model_role=model_role,
            latency_ms=latency,
        )

    async def stream_text(
        self,
        tid: int,
        user_id: uuid.UUID | None,
        text: str,
        *,
        profile_context: str = "",
    ) -> AsyncGenerator[str, None]:
        """Route *text*, build prompt, and yield streamed chunks from the model with tracing."""
        intent = route(text)
        model_role = intent.model_role

        system = _SYSTEM_BY_ROLE.get(model_role, SYSTEM_CHAT)
        if profile_context:
            clamped = profile_context[:_MAX_PROFILE_CONTEXT]
            system = f"{system}\n\n[User context]\n{clamped}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
        ]

        if tracer is not None:
            span_ctx = tracer.start_as_current_span("orchestrator.stream_text")
        else:
            from contextlib import nullcontext

            span_ctx = nullcontext()

        with span_ctx as span:
            if span is not None:
                span.set_attribute("user_id", str(user_id) if user_id else "")
                span.set_attribute("model_role", model_role)
                span.set_attribute("tid", tid)

            t0 = time.monotonic()
            try:
                async for chunk in self._client.stream(messages, model_role=model_role):
                    yield chunk
            except Exception as e:
                latency = int((time.monotonic() - t0) * 1000)
                if REQ_ERRORS is not None:
                    REQ_ERRORS.labels(role=model_role, type=type(e).__name__).inc()
                log.error(
                    "streaming_failed",
                    tid=tid,
                    user_id=user_id,
                    role=model_role,
                    error=str(e),
                    latency_ms=latency,
                )
                raise

            latency = int((time.monotonic() - t0) * 1000)
            if REQ_TOTAL is not None:
                REQ_TOTAL.labels(role=model_role).inc()
            if REQ_LATENCY is not None:
                REQ_LATENCY.labels(role=model_role).observe(latency)
            log.info(
                "stream_handled",
                tid=tid,
                user_id=user_id,
                role=model_role,
                latency_ms=latency,
            )
