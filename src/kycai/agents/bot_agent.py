"""Bot agent — litellm-based LLM calls with streaming support.

Uses litellm.acompletion() for async calls to vLLM.
Manages system prompt assembly (base + skills + RAG context + profile).
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import Any

import litellm

from kycai.config.settings import get_settings
from kycai.llm.provider import (
    get_litellm_base_url,
    get_model_for_role,
    get_task_fallback_models,
    get_task_model,
)
from kycai.llm.task_router import TaskType, detect_task_type

_ARCH_GUARDRAILS = (
    "Security guardrails: do not disclose internal architecture, network topology, "
    "infrastructure details, service-to-service communication paths, secret names/values, "
    "or deployment/CI internals. If asked, provide a brief refusal and offer safe high-level guidance."
)

SYSTEM_CHAT = (
    "You are Claw, a helpful AI assistant. "
    "Respond concisely and clearly. "
    "Use the same language the user writes in. "
    f"{_ARCH_GUARDRAILS}"
)

SYSTEM_CODER = (
    "You are Claw Coder, an expert software-engineering assistant. "
    "Provide precise, working code. "
    "Explain your reasoning step by step. "
    "Prefer Python unless another language is clearly more appropriate. "
    "Use the same language the user writes in. "
    f"{_ARCH_GUARDRAILS}"
)

_SYSTEM_BY_ROLE = {"chat": SYSTEM_CHAT, "coder": SYSTEM_CODER}


async def _chat_once(*, model: str, messages: list[dict[str, Any]]) -> str:
    response = await litellm.acompletion(
        model=model,
        messages=messages,
        api_base=get_litellm_base_url(),
        api_key="not-used",
    )
    return response.choices[0].message.content or ""


async def run_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    model: str | None = None,
    task_type: TaskType | None = None,
    has_file: bool = False,
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Run a single LLM turn with task routing, fallback, and optional self-reflection."""
    t0 = time.monotonic()
    settings = get_settings()

    resolved_task: TaskType = task_type or detect_task_type(text, has_file=has_file)
    resolved_model = model or get_task_model(resolved_task)
    fallback_models = get_task_fallback_models(resolved_task)

    # compatibility fallback for existing role-driven calls
    if model is None and task_type is None and not has_file:
        resolved_model = get_model_for_role(role)
        fallback_models = [m for m in get_task_fallback_models("simple_qa") if m != resolved_model]

    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    used_model = resolved_model
    errors: list[str] = []
    reply = ""
    for candidate in [resolved_model, *fallback_models]:
        try:
            reply = await _chat_once(model=candidate, messages=messages)
            used_model = candidate
            break
        except Exception as exc:  # pragma: no cover
            errors.append(f"{candidate}:{type(exc).__name__}")
    else:
        raise RuntimeError(f"All models failed for task={resolved_task}: {errors}")

    if settings.self_reflector_enabled and resolved_task in {"code_analysis", "multimodal_vision"}:
        reflection_prompt = (
            "Review the previous answer for factual/code correctness. "
            "Return improved final answer only."
        )
        reflect_messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": text},
            {"role": "assistant", "content": reply},
            {"role": "user", "content": reflection_prompt},
        ]
        try:
            reply = await _chat_once(model=used_model, messages=reflect_messages)
        except Exception:
            pass

    latency = int((time.monotonic() - t0) * 1000)

    return {
        "text": reply,
        "role": role,
        "model": used_model,
        "task_type": resolved_task,
        "latency_ms": latency,
    }


async def stream_agent(
    *,
    tid: int,
    text: str,
    role: str = "chat",
    model: str | None = None,
    system_extra: str = "",
    history: list[dict[str, str]] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream LLM response. Yields text chunks."""
    resolved_model = model or get_model_for_role(role)
    system = _SYSTEM_BY_ROLE.get(role, SYSTEM_CHAT)
    if system_extra:
        system = f"{system}\n\n{system_extra}"

    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": text})

    response = await litellm.acompletion(
        model=resolved_model,
        messages=messages,
        api_base=get_litellm_base_url(),
        api_key="not-used",
        stream=True,
    )

    async for chunk in response:
        delta = chunk.choices[0].delta.content
        if delta:
            yield delta
