"""LiteLLM proxy success callback for unified cloud cost tracking.

Background — Findings 3 + 4 from logs/post-marathon-audit-report.md:

Before this module, ``record_cloud_call`` only fired for traffic that
went through the *bot's* ``lite_client.handle_*`` wrappers. Direct
LiteLLM proxy calls (anything posting to ``/v1/chat/completions``
without going through the bot's Python client) skipped accounting
entirely — ``cloud_call_log`` stayed empty, ``user_cloud_budget``
never incremented, and the ``kycai_cloud_*`` Prometheus series
never emitted samples even when real OpenRouter spend was happening.

This module wires a LiteLLM ``CustomLogger`` whose
``async_log_success_event`` runs **inside the proxy process** for
*every* successful completion. It mirrors the bot-side writer by
calling the same ``kycai.llm.cloud_cost.record_cloud_call`` so the
schema, dedup keys, and metric labels stay identical regardless of
entry point.

Three non-trivial concerns:

1. **Async-callable routing.** LiteLLM's
   ``LoggingCallbackManager.add_litellm_success_callback`` inspects
   ``coroutine_checker.is_async_callable`` to decide whether to put a
   callback in the sync ``litellm.success_callback`` list or the async
   ``litellm._async_success_callback`` list. The proxy's actual
   dispatcher (``litellm_logging.async_success_handler``) iterates
   only the async list. A vanilla ``CustomLogger`` subclass instance
   isn't itself async-callable, so it lands in the sync list and
   never fires. We expose a no-op ``async __call__`` purely to flip
   that detector and route the instance correctly. The real work
   happens in ``async_log_success_event``.

2. **Alias recovery.** The dispatcher hands us
   ``kwargs['standard_logging_object']`` where ``model`` is the
   *upstream* provider id (``deepseek/deepseek-r1``, ``openrouter/auto``)
   and ``model_group`` is empty for OpenRouter calls because the
   ``AutoRouterHook`` rewrites ``data['model']`` before dispatch. We
   recognise an OpenRouter call by ``slo.api_base`` containing
   ``openrouter.ai`` and reverse-map the upstream id to the KYC alias
   via a small registry built from ``litellm-config.yaml``.

3. **Session factory bootstrapping + dedup.** ``record_cloud_call``
   reads its ``async_sessionmaker`` from a module-level global that
   the bot's ``main.py`` startup hook fills in. The LiteLLM proxy is
   a separate process, so this module builds an asyncpg engine on
   first use and registers it via ``set_session_factory``. As long as
   ``lite_client.handle_*`` still calls ``record_cloud_call``
   directly, a single bot-initiated cloud turn would otherwise
   produce two ``cloud_call_log`` rows; we guard with a quick
   ``SELECT 1 FROM cloud_call_log WHERE or_gen_id = :g`` before
   writing. There is a small TOCTOU window between processes; with
   admin-only cloud traffic and rare bot-routed cloud turns it is an
   acceptable compromise until the bot-side call is removed.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from litellm.integrations.custom_logger import CustomLogger

log = logging.getLogger("kycai.litellm_cost_tracker")

_DB_INIT_LOCK = asyncio.Lock()
_DB_INITIALISED = False


# ── upstream → alias registry ─────────────────────────────────────────────
#
# The `model:` value in `litellm-config.yaml` for each `or-*` alias.
# Edit alongside the YAML when adding/removing OpenRouter models.

_UPSTREAM_TO_ALIAS: dict[str, str] = {
    # Pre-Phase-E entries
    "deepseek/deepseek-r1": "or-deepseek-r1",
    "deepseek/deepseek-r1-0528": "or-deepseek-r1",
    "deepseek/deepseek-v3.2": "or-deepseek",
    "anthropic/claude-sonnet-4.6": "or-sonnet-4",
    "openrouter/auto": "or-free",
    # T0 free tier (Phase E.9.1) — both bare and `:free` suffix forms
    # because OR's standard_logging_object preserves the suffix on free
    # variants but strips it on paid ones served from the same upstream.
    "qwen/qwen3-next-80b-a3b-instruct": "or-free-chat",
    "qwen/qwen3-next-80b-a3b-instruct:free": "or-free-chat",
    "qwen/qwen3-coder": "or-free-coder",
    "qwen/qwen3-coder:free": "or-free-coder",
    "openai/gpt-oss-120b": "or-free-bigchat",
    "openai/gpt-oss-120b:free": "or-free-bigchat",
    # GLM-4.5-air: free variant maps to or-free-reason, paid → or-glm-air
    "z-ai/glm-4.5-air:free": "or-free-reason",
    "z-ai/glm-4.5-air": "or-glm-air",
    # T1 cheap tier
    "qwen/qwen3-coder-flash": "or-qwen-coder-flash",
    "mistralai/mistral-small-3.2-24b-instruct": "or-mistral-small",
    "x-ai/grok-4-fast": "or-grok-fast",
    # T2 mid tier (paid — critical for budget tracking)
    "z-ai/glm-4.6": "or-glm-46",
    "xiaomi/mimo-v2.5": "or-mimo",
    "moonshotai/kimi-k2-0905": "or-kimi-k2",
    "qwen/qwen3-max": "or-qwen-max",
    # T3 expensive tier
    "anthropic/claude-haiku-4.5": "or-haiku-45",
    "google/gemini-2.5-pro": "or-gemini-pro",
    "openai/gpt-5": "or-gpt5",
    # T4 premium tier (manual /opus only)
    "anthropic/claude-opus-4.5": "or-opus-45",
}


def _resolve_alias_from_kwargs(kwargs: dict) -> str | None:
    """Identify a cloud call and map upstream model → KYC ``or-*`` alias.

    Returns ``None`` for any call that didn't hit OpenRouter or whose
    upstream id we don't recognise (defensive — better to skip
    accounting than write garbage rows).
    """
    slo = kwargs.get("standard_logging_object") or {}
    api_base = slo.get("api_base") or ""
    if "openrouter.ai" not in api_base:
        return None
    upstream = slo.get("model") or kwargs.get("model") or ""
    if not isinstance(upstream, str):
        return None
    if upstream.startswith("openrouter/"):
        upstream = upstream[len("openrouter/"):]
    return _UPSTREAM_TO_ALIAS.get(upstream)


# ── DB session factory bootstrap ──────────────────────────────────────────


async def _ensure_session_factory() -> None:
    """Create an asyncpg sessionmaker once per proxy process.

    The bot's FastAPI startup registers its own factory; the proxy
    runs in a different process and never sees that hook, so we have
    to build one here from ``DATABASE_URL`` (the prisma sync URL set
    in docker-compose) and register it through the same shim
    ``record_cloud_call`` already reads from.
    """
    global _DB_INITIALISED
    if _DB_INITIALISED:
        return
    async with _DB_INIT_LOCK:
        if _DB_INITIALISED:
            return
        try:
            from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

            sync_url = os.environ.get("DATABASE_URL", "")
            # LiteLLM's proxy_cli.py post-startup appends prisma-only
            # query args like ``?connection_limit=10&pool_timeout=60`` to
            # ``DATABASE_URL`` (see /app/litellm/proxy/proxy_cli.py around
            # line 851). Those leak into the asyncpg dialect on connect
            # and the driver raises
            # ``connect() got an unexpected keyword argument
            # 'connection_limit'``. Strip the query string before
            # building our own engine — asyncpg never needs the prisma
            # pooling knobs.
            if "?" in sync_url:
                sync_url = sync_url.split("?", 1)[0]
            async_url = (
                sync_url.replace("postgresql://", "postgresql+asyncpg://", 1)
                if sync_url.startswith("postgresql://")
                else os.environ.get("ASYNC_DATABASE_URL", "")
            )
            if not async_url:
                log.warning(
                    "stage5_callback: no DATABASE_URL — DB writes disabled "
                    "(metrics + structlog still fire)"
                )
                return
            # connect_args={} explicitly drops anything LiteLLM/Prisma may
            # have stashed in the asyncpg dialect's defaults (we observed
            # ``connection_limit`` leaking in from prisma's URL-arg
            # handling). Without this, every persist raises
            # ``connect() got an unexpected keyword argument
            # 'connection_limit'`` and the DB write silently fails with
            # only ``cloud_cost.persist_failed`` as a hint.
            engine = create_async_engine(
                async_url,
                pool_pre_ping=True,
                pool_recycle=3600,
                connect_args={},
            )
            factory = async_sessionmaker(engine, expire_on_commit=False)
            from kycai.llm.cloud_cost import set_session_factory

            set_session_factory(factory)
            log.info("stage5_callback: async session factory initialised")
        except Exception:  # noqa: BLE001
            log.exception("stage5_callback: failed to initialise session factory")
        finally:
            _DB_INITIALISED = True


async def _already_logged(or_gen_id: str | None) -> bool:
    """Return True iff a cloud_call_log row already exists for this gen_id.

    Soft dedup against double-counting when the bot's lite_client path
    also calls record_cloud_call. Fail-open (return False on any error
    so a transient DB blip never silently drops accounting).
    """
    if not or_gen_id:
        return False
    from kycai.llm.cloud_cost import _session_factory  # noqa: SLF001

    factory = _session_factory()
    if factory is None:
        return False
    try:
        from sqlalchemy import text

        async with factory() as session:
            row = await session.execute(
                text("SELECT 1 FROM cloud_call_log WHERE or_gen_id = :g LIMIT 1"),
                {"g": or_gen_id},
            )
            return row.first() is not None
    except Exception:  # noqa: BLE001
        return False


# ── user id normalisation ─────────────────────────────────────────────────


def _user_id_from_kwargs(kwargs: dict) -> str | None:
    """Normalise the caller-provided id into ``record_cloud_call``'s
    expected ``tg:<int>`` form.

    LiteLLM proxy strips top-level ``metadata`` from the success
    callback's ``kwargs`` (it migrates it into
    ``standard_logging_object.metadata.requester_metadata``, but that
    bucket has been empirically empty in 1.82.6 for our requests).
    The reliable surfaces are:

    1. ``kwargs['user']`` — the OpenAI-standard top-level ``user``
       string. Bot's ``lite_client`` should pass this and direct
       callers should be encouraged to.
    2. ``standard_logging_object['end_user']`` — same value LiteLLM
       extracts from ``user`` for spend logging.
    3. ``standard_logging_object.metadata.requester_metadata.user_id``
       — only populated when explicit metadata gets through.
    4. ``standard_logging_object.metadata.user_api_key_user_id`` —
       LiteLLM's auth-derived id (only useful if virtual keys are
       per-user, which is not how this proxy is currently configured).

    Bot path uses ``tg:<int>``; direct API callers might send the
    bare integer. Anything we can't classify yields ``None`` and the
    call still produces a ``cloud_call_log`` row but skips the budget
    upsert.
    """
    raw: Any = kwargs.get("user")
    if raw is None:
        slo = kwargs.get("standard_logging_object") or {}
        raw = slo.get("end_user")
        if not raw:
            slo_md = slo.get("metadata") or {}
            rm = slo_md.get("requester_metadata") or {}
            if isinstance(rm, dict):
                raw = (
                    rm.get("user_id")
                    or rm.get("telegram_id")
                )
            if not raw:
                raw = (
                    slo_md.get("user_api_key_end_user_id")
                    or slo_md.get("user_api_key_user_id")
                )
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.startswith("tg:"):
        return s
    if s.isdigit():
        return f"tg:{s}"
    return None


# ── response shaping ──────────────────────────────────────────────────────


def _ensure_cost_in_hidden_params(response_obj: Any, kwargs: dict) -> None:
    """``record_cloud_call`` reads cost out of ``response._hidden_params``.

    LiteLLM populates the cost in the top-level ``kwargs['response_cost']``
    for proxy-side callbacks but does not always mirror it onto the
    response object. Inject it so the existing extractor finds it.
    """
    rc = kwargs.get("response_cost")
    if rc is None:
        slo = kwargs.get("standard_logging_object") or {}
        rc = slo.get("response_cost")
    if rc is None:
        return
    try:
        hp = getattr(response_obj, "_hidden_params", None)
        if hp is None:
            hp = {}
            try:
                setattr(response_obj, "_hidden_params", hp)
            except Exception:  # noqa: BLE001
                return
        if isinstance(hp, dict) and "response_cost" not in hp:
            hp["response_cost"] = rc
    except Exception:  # noqa: BLE001
        pass


# ── the actual CustomLogger ──────────────────────────────────────────────


class Stage5CostTracker(CustomLogger):
    """Mirror ``record_cloud_call`` for every successful proxy completion.

    The ``async __call__`` is a routing tag (see module docstring,
    point 1). The dispatcher only ever invokes ``async_log_success_event``.
    """

    async def __call__(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def async_log_success_event(  # noqa: D401
        self,
        kwargs: dict,
        response_obj: Any,
        start_time: Any,
        end_time: Any,
    ) -> None:
        try:
            await self._record(kwargs, response_obj, start_time, end_time)
        except Exception:  # noqa: BLE001
            log.exception("stage5_callback: unexpected error in success hook")

    async def _record(
        self,
        kwargs: dict,
        response_obj: Any,
        start_time: Any,
        end_time: Any,
    ) -> None:
        alias = _resolve_alias_from_kwargs(kwargs)
        if alias is None:
            return  # not an OR call (or unknown upstream); no accounting needed


        await _ensure_session_factory()

        gen_id = getattr(response_obj, "id", None)
        if await _already_logged(gen_id):
            log.debug("stage5_callback: dedup skip gen_id=%s", gen_id)
            return

        try:
            latency_ms = int((end_time - start_time).total_seconds() * 1000)
        except Exception:  # noqa: BLE001
            latency_ms = 0

        _ensure_cost_in_hidden_params(response_obj, kwargs)

        from kycai.llm.cloud_cost import record_cloud_call

        await record_cloud_call(
            user_id=_user_id_from_kwargs(kwargs),
            model_alias=alias,
            response=response_obj,
            latency_ms=latency_ms,
            api_surface="/chat/completions",
        )


# Module-level instance LiteLLM picks up via
# ``litellm_settings.success_callback: ["kycai.llm.litellm_callbacks.stage5_handler"]``.
stage5_handler = Stage5CostTracker()
