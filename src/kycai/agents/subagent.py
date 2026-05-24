"""Sub-agent framework foundation (Phase C.0).

Sub-agents are specialists that run in isolated context with restricted
tools. Parent agent_loop delegates via ``spawn_subagent`` tool call;
sub-agent returns condensed result.

Design principle: sub-agent context NEVER leaks to parent. Parent sees
only the tool_call (what was delegated) and the tool_result (condensed
summary). The sub-agent's own iterations, tool calls, and reasoning
stay isolated inside ``_run_subagent_loop``.

Registered specialists live under ``kycai.agents.subagents.*`` and
call :func:`register_subagent` at import time. Phase C.0 ships one:
``planner``.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Optional

import structlog
from pydantic import BaseModel

from kycai.llm.lite_client import _resolve_client
from kycai.llm.sampling import SAMPLING
from kycai.observability.metrics import (
    inc_subagent_run,
    observe_subagent_iterations,
    observe_subagent_latency,
)

log = structlog.get_logger(__name__)


# Plain classes — Phase B.2 gotcha: @dataclass crashes LiteLLM's
# importlib.spec_from_file_location loader on Python 3.13 because
# the dataclass inspector looks up ``cls.__module__`` in sys.modules
# and gets None. Plain class with __slots__ sidesteps the trap.
class SubAgentDefinition:
    """Specification for one sub-agent type."""

    __slots__ = (
        "type",
        "description",
        "system_prompt",
        "allowed_tools",
        "max_iterations",
        "sampling_profile",
        "max_output_tokens",
        "model_override",
    )

    def __init__(
        self,
        *,
        type: str,
        description: str,
        system_prompt: str,
        allowed_tools: list[str],
        max_iterations: int,
        sampling_profile: str,
        max_output_tokens: int,
        model_override: Optional[str] = None,
    ) -> None:
        self.type = type
        self.description = description
        self.system_prompt = system_prompt
        self.allowed_tools = allowed_tools
        self.max_iterations = max_iterations
        self.sampling_profile = sampling_profile
        self.max_output_tokens = max_output_tokens
        # Phase C.1 — when set, _run_subagent_loop forces this exact
        # model alias instead of taking the one baked into
        # SAMPLING.<sampling_profile>. Used by cloud_consultant to pin
        # an OR cloud alias regardless of AutoRouterHook classifier
        # decisions on the task content.
        self.model_override = model_override


class SubAgentResult(BaseModel):
    """Condensed output returned to parent agent."""

    subagent_type: str
    success: bool
    output: dict[str, Any] = {}
    iterations_used: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    error: Optional[str] = None


SUBAGENT_REGISTRY: dict[str, SubAgentDefinition] = {}


def register_subagent(definition: SubAgentDefinition) -> None:
    """Called at import time by each subagent module."""
    existing = SUBAGENT_REGISTRY.get(definition.type)
    if existing is not None:
        log.warning(
            "subagent_already_registered",
            type=definition.type,
        )
        return
    SUBAGENT_REGISTRY[definition.type] = definition


def _strip_json_fences(raw: str) -> str:
    """Strip ```json / ``` fences that LLMs often wrap JSON in."""
    s = raw.strip()
    if s.startswith("```json"):
        s = s[7:]
    elif s.startswith("```"):
        s = s[3:]
    if s.endswith("```"):
        s = s[:-3]
    return s.strip()


async def run_subagent(
    subagent_type: str,
    task: str,
    *,
    parent_turn_id: Optional[str] = None,
    api_key: Optional[str] = None,
    session_factory: Any = None,
) -> SubAgentResult:
    """Execute sub-agent in isolated context.

    Returns condensed result. The sub-agent's internal reasoning and
    tool iterations are NOT exposed to parent.

    *session_factory* — optional ``async_sessionmaker`` for persisting
    the run to ``subagent_runs``. When omitted, the run is still
    counted in Prometheus and logged via structlog but not persisted.
    Keeping it optional lets callers without DB plumbing (e.g. the
    current agent_loop) invoke sub-agents without a plumbing refactor.
    """
    if subagent_type not in SUBAGENT_REGISTRY:
        log.warning("subagent_unknown_type", type=subagent_type)
        return SubAgentResult(
            subagent_type=subagent_type,
            success=False,
            error=f"Unknown subagent type: {subagent_type}",
        )

    definition = SUBAGENT_REGISTRY[subagent_type]
    run_id = str(uuid.uuid4())
    start = time.monotonic()

    log.info(
        "subagent_spawn",
        type=subagent_type,
        run_id=run_id,
        parent_turn_id=parent_turn_id,
        task_preview=task[:100],
    )

    try:
        result = await _run_subagent_loop(
            definition=definition,
            task=task,
            api_key=api_key,
            run_id=run_id,
        )
    except Exception as exc:
        latency_ms = int((time.monotonic() - start) * 1000)
        log.warning(
            "subagent_exception",
            type=subagent_type,
            run_id=run_id,
            error=str(exc),
            latency_ms=latency_ms,
        )
        result = SubAgentResult(
            subagent_type=subagent_type,
            success=False,
            iterations_used=0,
            tokens_in=0,
            tokens_out=0,
            latency_ms=latency_ms,
            error=str(exc),
        )

    latency_ms = int((time.monotonic() - start) * 1000)
    result.latency_ms = latency_ms

    inc_subagent_run(type=subagent_type, success=result.success)
    observe_subagent_latency(type=subagent_type, ms=latency_ms)
    observe_subagent_iterations(type=subagent_type, n=result.iterations_used)

    log.info(
        "subagent_done",
        type=subagent_type,
        run_id=run_id,
        success=result.success,
        iterations_used=result.iterations_used,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        latency_ms=latency_ms,
        error=result.error,
    )

    if session_factory is not None:
        try:
            await _log_subagent_run(
                session_factory=session_factory,
                run_id=run_id,
                parent_turn_id=parent_turn_id,
                definition=definition,
                task=task,
                result=result,
            )
        except Exception as log_exc:  # noqa: BLE001 — log is best-effort
            log.warning(
                "subagent_log_failed",
                run_id=run_id,
                error=str(log_exc),
            )

    return result


async def _run_subagent_loop(
    *,
    definition: SubAgentDefinition,
    task: str,
    api_key: Optional[str],
    run_id: str,
) -> SubAgentResult:
    """Core execution loop for a sub-agent.

    Kept separate from ``kycai.agents.agent_loop.handle_tooled_conversation``
    so sub-agents always run in isolation — no shared state, no shared
    tool surface, no shared sampling kwargs.
    """
    client, _fallback = _resolve_client(api_key)
    sampling = getattr(SAMPLING, definition.sampling_profile)
    kwargs = sampling.to_openai_kwargs()
    kwargs["max_tokens"] = definition.max_output_tokens
    # Phase C.1 — `model_override` forces a specific upstream alias
    # (e.g. cloud_consultant pins ``or-deepseek-r1-0528``) regardless
    # of what the sampling profile would have selected. Without this,
    # the proxy's AutoRouterHook would re-classify based on the task
    # content and could route a "specialist consult" call back to a
    # local kus-* model — defeating the whole point of having a
    # cloud-pinned subagent type.
    if definition.model_override:
        kwargs["model"] = definition.model_override
        log.info(
            "subagent_model_override",
            type=definition.type,
            model=definition.model_override,
        )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": definition.system_prompt},
        {"role": "user", "content": task},
    ]

    total_in = 0
    total_out = 0
    iterations = 0

    for iteration in range(1, definition.max_iterations + 1):
        iterations = iteration

        # Phase C.0 — planner-only, no tool filtering yet. Future
        # specialists that expose a tool surface will filter
        # ``get_all_tools()`` by ``definition.allowed_tools`` here.
        response = await client.chat.completions.create(
            messages=messages,
            **kwargs,
        )

        usage = getattr(response, "usage", None)
        if usage is not None:
            total_in += getattr(usage, "prompt_tokens", 0) or 0
            total_out += getattr(usage, "completion_tokens", 0) or 0

        try:
            message = response.choices[0].message
        except (AttributeError, IndexError) as exc:
            log.warning(
                "subagent_malformed_response",
                type=definition.type,
                run_id=run_id,
                error=str(exc),
            )
            return SubAgentResult(
                subagent_type=definition.type,
                success=False,
                iterations_used=iterations,
                tokens_in=total_in,
                tokens_out=total_out,
                error="malformed_llm_response",
            )

        tool_calls = getattr(message, "tool_calls", None)
        content = getattr(message, "content", None) or ""

        if tool_calls:
            # Planner shouldn't call tools. Ask it to return JSON and retry.
            tool_names = [
                getattr(getattr(tc, "function", None), "name", "?")
                for tc in tool_calls
            ]
            log.warning(
                "subagent_unexpected_tool_call",
                type=definition.type,
                run_id=run_id,
                tools=tool_names,
            )
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "You do not have tools available. Return the result as "
                        "valid JSON only, no prose, no code fences."
                    ),
                }
            )
            continue

        if content:
            try:
                output = json.loads(_strip_json_fences(content))
            except json.JSONDecodeError as exc:
                log.warning(
                    "subagent_json_parse_failed",
                    type=definition.type,
                    run_id=run_id,
                    iteration=iteration,
                    error=str(exc),
                    content_preview=content[:200],
                )
                messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your response must be valid JSON. Return only "
                            "the JSON object, no prose and no code fences."
                        ),
                    }
                )
                continue

            if not isinstance(output, dict):
                log.warning(
                    "subagent_non_object_output",
                    type=definition.type,
                    run_id=run_id,
                    got_type=type(output).__name__,
                )
                messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": "Response must be a JSON object, not an array or scalar.",
                    }
                )
                continue

            return SubAgentResult(
                subagent_type=definition.type,
                success=True,
                output=output,
                iterations_used=iterations,
                tokens_in=total_in,
                tokens_out=total_out,
            )

        # Empty content + no tool calls — nothing to do; retry once.
        log.warning(
            "subagent_empty_response",
            type=definition.type,
            run_id=run_id,
            iteration=iteration,
        )
        messages.append({"role": "assistant", "content": ""})
        messages.append(
            {
                "role": "user",
                "content": "You returned an empty message. Return the JSON result now.",
            }
        )

    return SubAgentResult(
        subagent_type=definition.type,
        success=False,
        iterations_used=iterations,
        tokens_in=total_in,
        tokens_out=total_out,
        error=f"Max iterations ({definition.max_iterations}) reached without valid output",
    )


async def _log_subagent_run(
    *,
    session_factory: Any,
    run_id: str,
    parent_turn_id: Optional[str],
    definition: SubAgentDefinition,
    task: str,
    result: SubAgentResult,
) -> None:
    """Persist run to ``subagent_runs`` via provided session_factory."""
    from kycai.db.models import SubAgentRun

    async with session_factory() as session:
        row = SubAgentRun(
            id=uuid.UUID(run_id),
            parent_turn_id=uuid.UUID(parent_turn_id) if parent_turn_id else None,
            subagent_type=definition.type,
            task_preview=task[:500],
            success=result.success,
            iterations_used=result.iterations_used,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            latency_ms=result.latency_ms,
            error=result.error,
        )
        session.add(row)
        await session.commit()
