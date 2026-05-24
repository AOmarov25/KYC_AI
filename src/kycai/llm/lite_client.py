"""Async client to the LiteLLM proxy (kycai virtual model + explicit roles).

This module complements `kycai.llm.client.LLMClient` (which talks directly
to vLLM/remote 70B backends). `lite_client` targets the **LiteLLM proxy** at
`settings.litellm_proxy_url` and the complexity router alias `kycai` plus
per-role model names (`kus-chat`, `kus-reasoning`, `kus-coder`).

Multi-tenant mode (Phase 5.1 Gate 2):
- Every handler accepts optional ``api_key`` (virtual key from ``User.litellm_virtual_key_id``)
  and ``user_id`` (e.g. ``"tg:12345"``) that get forwarded to the request.
- If ``api_key`` is None, we fall back to ``settings.litellm_master_key`` and
  log a WARN — expected for background workers, test probes, and users who
  predate Gate-1 provisioning.
- Per-key ``AsyncOpenAI`` clients are cached (LRU 1024) so we don't churn
  httpx pools per request.

Used by `kycai.telegram.ai_commands` for /ask, /code, /think.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Any

from httpx import Timeout as HttpxTimeout
from openai import AsyncOpenAI

from kycai.config.settings import Settings, get_settings
from kycai.llm.sampling import SAMPLING

log = logging.getLogger(__name__)


class BudgetExceededError(RuntimeError):
    """Raised when the proxy rejects a request with a budget/rate-limit error.

    Caller should surface a user-friendly message instead of a generic 500.
    """


@lru_cache(maxsize=1024)
def _client_for(api_key: str, base_url: str) -> AsyncOpenAI:
    """Return a cached AsyncOpenAI client for (api_key, base_url).

    Keyed on both so that base_url changes (e.g. staging override) don't
    collide with prod cache entries. LRU caps us at 1024 live users; beyond
    that, least-recently-used clients get evicted and their httpx pools
    torn down.
    """
    return AsyncOpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=HttpxTimeout(connect=5.0, read=300.0, write=10.0, pool=5.0),
        max_retries=0,
    )


def _resolve_client(
    api_key: str | None, settings: Settings | None = None
) -> tuple[AsyncOpenAI, bool]:
    """Return (client, used_fallback). ``used_fallback`` is True when we had
    to drop back to the master key."""
    s = settings or get_settings()
    if api_key:
        return _client_for(api_key, s.litellm_proxy_url), False
    master = s.litellm_master_key or "dummy"
    log.warning("lite_client.fallback_to_master reason=no_user_key")
    return _client_for(master, s.litellm_proxy_url), True


def _is_budget_error(exc: Exception) -> bool:
    """Detect LiteLLM's budget / rate-limit rejections in proxy responses."""
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "budgetexceeded",
            "exceeded max budget",
            "rate_limit",
            "tpm limit",
            "rpm limit",
            "max parallel requests",
        )
    )


def _extra_body_with_user(user_id: str | None, extra_body: dict[str, Any] | None = None) -> dict:
    """Merge user attribution metadata into an ``extra_body`` dict.

    We set both top-level ``user`` (standard OpenAI field) and
    ``metadata.user_api_key_alias`` so SpendLogs attribute correctly even if
    the caller uses the master key fallback.
    """
    merged: dict[str, Any] = dict(extra_body or {})
    if user_id is None:
        return merged
    merged.setdefault("metadata", {})
    if isinstance(merged["metadata"], dict):
        merged["metadata"].setdefault("user_api_key_alias", user_id)
    return merged


def _resolve_actual_model(response: Any, request_model: str | None) -> str | None:
    """Return the alias that actually served this turn.

    The proxy rewrites ``data["model"]`` inside ``AutoRouterHook`` before
    dispatching — so the ``model`` the caller originally sent is *not* a
    reliable signal of what ran. Preference order:

    1. ``response.model`` — LiteLLM echoes back the chosen deployment's
       ``model_info.id`` (e.g. ``"or-deepseek-r1"``). Canonical source.
    2. ``response._hidden_params["model_id"]`` — fallback some versions
       put the aliased id here when ``response.model`` is the upstream
       string (``"deepseek/deepseek-r1"``) instead of our alias.
    3. ``request_model`` — last resort; only correct when the caller
       bypassed the router with an explicit ``or-*`` request.
    """
    actual = getattr(response, "model", None)
    if isinstance(actual, str) and actual:
        return actual
    hidden = getattr(response, "_hidden_params", None) or {}
    if isinstance(hidden, dict):
        mid = hidden.get("model_id") or hidden.get("model_group")
        if isinstance(mid, str) and mid:
            return mid
    return request_model


async def _record_cloud_if_applicable(
    response: Any,
    request_model: str | None,
    user_id: str | None,
    start_monotonic: float,
) -> None:
    """Thin wrapper that routes to the cost-tracking writer.

    Reads the *actual* model that served the turn off the response,
    not the ``request_model`` the caller sent — the AutoRouterHook
    may have rewritten the request alias before dispatch. No-op when
    the resolved alias isn't a registered cloud model. Catches any
    exception — cost-tracking must never break inference for the user.
    """
    actual_model = _resolve_actual_model(response, request_model)
    if not actual_model:
        return
    try:
        from kycai.llm.cloud_cost import record_cloud_call

        await record_cloud_call(
            user_id=user_id,
            model_alias=actual_model,
            response=response,
            latency_ms=int((time.monotonic() - start_monotonic) * 1000),
        )
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).warning(
            "cloud_cost.hook_failed", extra={"error": str(exc)}
        )


async def handle_auto(
    user_text: str,
    *,
    max_tokens: int = 4096,
    api_key: str | None = None,
    user_id: str | None = None,
) -> str:
    """Auto-routing via LiteLLM `kycai` alias (complexity router picks target)."""
    client, _ = _resolve_client(api_key)
    _start = time.monotonic()
    try:
        resp = await client.chat.completions.create(
            model="kycai",
            messages=[{"role": "user", "content": user_text}],
            max_tokens=max_tokens,
            temperature=0.7,
            top_p=0.8,
            user=user_id or "",
            extra_body=_extra_body_with_user(user_id),
        )
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    await _record_cloud_if_applicable(resp, "kycai", user_id, _start)
    return resp.choices[0].message.content or ""


def _maybe_v2_system_for_role(role: str) -> str | None:
    """Return a Phase A v2 system prompt for ``role`` when PROMPT_REVISION=v2.

    ``role="coder"`` → /code builder; ``role="reasoning_think"`` → /think
    builder. Returns ``None`` (no injection) when the flag is v1 or the
    role is unmapped — which preserves the historical behaviour where
    /code and /think sent no system message.
    """
    try:
        from kycai.agents.prompts_v2 import (
            build_code_prompt_v2,
            build_think_prompt_v2,
            prompt_revision_active,
        )
    except Exception:  # noqa: BLE001
        return None
    if prompt_revision_active() != "v2":
        return None
    if role == "coder":
        return build_code_prompt_v2()
    if role == "reasoning_think":
        return build_think_prompt_v2()
    return None


async def handle_role(
    user_text: str,
    role: str = "chat",
    *,
    history: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    user_id: str | None = None,
) -> str:
    """Explicit role: chat | reasoning | reasoning_hard | coder | coder_precise."""
    kwargs = SAMPLING.by_role(role).to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    messages: list[dict[str, Any]] = list(history or [])
    messages.append({"role": "user", "content": user_text})
    client, _ = _resolve_client(api_key)
    _start = time.monotonic()
    try:
        resp = await client.chat.completions.create(messages=messages, user=user_id or "", **kwargs)
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    await _record_cloud_if_applicable(resp, kwargs.get("model"), user_id, _start)
    return resp.choices[0].message.content or ""


async def handle_streaming(
    user_text: str,
    role: str = "chat",
    *,
    history: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    user_id: str | None = None,
) -> AsyncGenerator[str, None]:
    """Streaming variant of `handle_role`; yields text chunks."""
    kwargs = SAMPLING.by_role(role).to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    messages: list[dict[str, Any]] = list(history or [])
    # Phase A — inject v2 system prompt for /code under PROMPT_REVISION=v2.
    # v1 path stays untouched: /code has never carried a system prompt, and
    # the coder tier is instruction-tuned to answer coding turns directly.
    _v2_system = _maybe_v2_system_for_role(role)
    if _v2_system and not any(m.get("role") == "system" for m in messages):
        messages.insert(0, {"role": "system", "content": _v2_system})
    messages.append({"role": "user", "content": user_text})
    client, _ = _resolve_client(api_key)
    try:
        stream = await client.chat.completions.create(
            messages=messages, stream=True, user=user_id or "", **kwargs
        )
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    async for chunk in stream:
        delta = chunk.choices[0].delta.content or ""
        if delta:
            yield delta


async def handle_reasoning_streaming(
    user_text: str,
    *,
    history: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    user_id: str | None = None,
) -> AsyncGenerator[tuple[str, str], None]:
    """Streaming reasoning: yields ``(kind, delta)`` tuples.

    ``kind`` is one of ``"thinking"`` (reasoning_content delta) or
    ``"answer"`` (regular content delta). Consumers can route each
    delta to the right UI region — e.g. OpenClaw-style `/reasoning
    stream` in Telegram shows thinking in the live preview and
    answer as a separate final message.
    """
    kwargs = SAMPLING.reasoning.to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    messages: list[dict[str, Any]] = list(history or [])
    # Phase A — inject v2 /think system prompt (Track 4 §4.3). v1 path keeps
    # raw user text as a single-turn message for backwards compatibility.
    _v2_system = _maybe_v2_system_for_role("reasoning_think")
    if _v2_system and not any(m.get("role") == "system" for m in messages):
        messages.insert(0, {"role": "system", "content": _v2_system})
    messages.append({"role": "user", "content": user_text})
    client, _ = _resolve_client(api_key)
    try:
        stream = await client.chat.completions.create(
            messages=messages, stream=True, user=user_id or "", **kwargs
        )
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    async for chunk in stream:
        delta = chunk.choices[0].delta
        thinking_delta = getattr(delta, "reasoning_content", None)
        if thinking_delta:
            yield ("thinking", thinking_delta)
        if delta.content:
            yield ("answer", delta.content)


async def handle_reasoning(
    user_text: str,
    *,
    expose_thinking: bool = False,
    history: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Reasoning call; optionally returns the `<think>` block separately."""
    kwargs = SAMPLING.reasoning.to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    messages: list[dict[str, Any]] = list(history or [])
    messages.append({"role": "user", "content": user_text})
    client, _ = _resolve_client(api_key)
    _start = time.monotonic()
    try:
        resp = await client.chat.completions.create(messages=messages, user=user_id or "", **kwargs)
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    await _record_cloud_if_applicable(resp, kwargs.get("model"), user_id, _start)
    msg = resp.choices[0].message
    return {
        "answer": msg.content or "",
        "thinking": getattr(msg, "reasoning_content", None) if expose_thinking else None,
    }


async def handle_agentic(
    user_text: str,
    tools: list[dict[str, Any]],
    *,
    history: list[dict[str, Any]] | None = None,
    api_key: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Agentic reasoning call with tools; `preserve_thinking` keeps CoT across turns."""
    kwargs = SAMPLING.reasoning.to_openai_kwargs()
    kwargs["extra_body"] = _extra_body_with_user(user_id, kwargs.get("extra_body"))
    messages: list[dict[str, Any]] = list(history or [])
    messages.append({"role": "user", "content": user_text})
    client, _ = _resolve_client(api_key)
    _start = time.monotonic()
    try:
        resp = await client.chat.completions.create(
            messages=messages,
            tools=tools,  # type: ignore[arg-type]
            tool_choice="auto",
            user=user_id or "",
            **kwargs,
        )
    except Exception as exc:
        if _is_budget_error(exc):
            raise BudgetExceededError(str(exc)) from exc
        raise
    await _record_cloud_if_applicable(resp, kwargs.get("model"), user_id, _start)
    msg = resp.choices[0].message
    return {
        "answer": msg.content or "",
        "thinking": getattr(msg, "reasoning_content", None),
        "tool_calls": msg.tool_calls,
    }
