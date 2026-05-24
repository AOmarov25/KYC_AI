"""Post-call cost-tracking writer for cloud (OpenRouter) inference turns.

Stage 5.0 prerequisite per ``docs/ops/post-activation-plan.md``. Without
this, ``CLOUD_ROUTING_ENABLED=true`` cannot ship — users would make
cloud calls and their daily USD budgets would never be debited.

Call path:

    lite_client.handle_*   → chat.completions.create(model="or-…")
                           ↓
    record_cloud_call(user_id, model_alias, response, latency_ms, api_surface)
                           ↓
    - Prometheus inc
    - Structlog line
    - (optional) DB upsert to user_cloud_budget + insert into cloud_call_log
       when a session_factory has been registered for the process

Design notes:
- **Atomic daily + monthly reset in one upsert.** A single Postgres
  ``INSERT ... ON CONFLICT DO UPDATE`` with CASE expressions zeros
  ``used_today_usd`` when ``reset_day < CURRENT_DATE`` and zeros
  ``used_month_usd`` when the stored month differs from the current
  one. No separate cron job needed — budgets reset lazily on next use.
- **Cost extraction is best-effort.** LiteLLM enriches the response
  with ``_hidden_params.response_cost`` on most providers; when
  absent, we fall back to the ``cost_per_mtok_*`` fields on
  ``ModelProfile``. Both paths record a cost; neither blocks the
  response from reaching the user.
- **User UUID resolution.** Internal user_id is ``tg:<int>``; cloud
  budget rows need the ``users.id`` UUID. A small async-aware LRU
  cache (TTL 10 minutes) maps telegram_id → UUID to avoid a SELECT
  per call. Cache miss = look up once, hit = reuse.
- **Fail-safe.** Any exception is caught and logged; the user still
  gets their response. Silent DB failures only defer budget
  enforcement, they never break inference.
"""

from __future__ import annotations

import time
import uuid
from decimal import Decimal
from typing import Any, Optional

import structlog

from kycai.routing.model_registry import ModelProfile, get_profile, is_cloud_alias

log = structlog.get_logger(__name__)


# ── session_factory hand-off (set once at startup) ─────────────────────────

_SESSION_FACTORY: Any = None


def set_session_factory(factory: Any) -> None:
    """Called from ``main.py`` startup so this module can persist writes
    without threading a session_factory through every lite_client caller.

    Passing ``None`` disables DB writes (module falls back to
    metrics + structlog only, which is the test-suite default).
    """
    global _SESSION_FACTORY
    _SESSION_FACTORY = factory


def _session_factory() -> Any:
    return _SESSION_FACTORY


# ── tg_id → users.id cache ──────────────────────────────────────────────────

_UUID_CACHE: dict[int, tuple[float, uuid.UUID | None]] = {}
_UUID_TTL_S = 600.0


def _uuid_cache_clear() -> None:
    """Test helper."""
    _UUID_CACHE.clear()


async def _user_uuid_for_tg(session: Any, tg_id: int) -> uuid.UUID | None:
    """Resolve telegram_id → users.id UUID, cached for _UUID_TTL_S.

    Returns None when no matching users row exists (e.g. tg_id isn't
    onboarded yet) — caller treats that as "record the call in log
    without a user_id FK rather than fail".
    """
    now = time.monotonic()
    hit = _UUID_CACHE.get(tg_id)
    if hit is not None and (now - hit[0]) < _UUID_TTL_S:
        return hit[1]

    from sqlalchemy import select

    from kycai.db.models import User

    row = await session.execute(
        select(User.id).where(User.telegram_id == tg_id)
    )
    uid: uuid.UUID | None = row.scalar_one_or_none()
    _UUID_CACHE[tg_id] = (now, uid)
    return uid


# ── user_id parser ──────────────────────────────────────────────────────────


def _extract_tg_id(user_id: str | None) -> int | None:
    if not user_id or not user_id.startswith("tg:"):
        return None
    try:
        return int(user_id[3:])
    except ValueError:
        return None


# ── cost extraction ─────────────────────────────────────────────────────────


def _cost_from_response(response: Any) -> float | None:
    """Pull the per-turn USD cost out of a LiteLLM response.

    LiteLLM packs this in a few places depending on provider / version:
      1. ``response._hidden_params["response_cost"]`` — canonical path.
      2. ``response.model_extra["response_cost"]``   — pydantic overflow.
      3. ``response.usage._cost`` or ``usage.prompt_tokens_details`` —
         rarer paths kept for forward compat.

    Returns ``None`` if none of the above are present or parseable;
    caller then falls back to computing from model_registry rates.
    """
    for path in (
        lambda r: (r._hidden_params or {}).get("response_cost") if hasattr(r, "_hidden_params") else None,
        lambda r: (getattr(r, "model_extra", None) or {}).get("response_cost"),
        lambda r: getattr(getattr(r, "usage", None), "_cost", None),
    ):
        try:
            v = path(response)
        except Exception:  # noqa: BLE001
            v = None
        if v is None:
            continue
        try:
            return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _cost_from_profile(
    profile: ModelProfile, input_tokens: int, output_tokens: int
) -> float:
    """Fallback: compute cost from per-million-token rates in the registry."""
    return (
        (input_tokens / 1_000_000.0) * profile.cost_per_mtok_in
        + (output_tokens / 1_000_000.0) * profile.cost_per_mtok_out
    )


def _or_gen_id(response: Any) -> str | None:
    """Pull the OpenRouter generation id from the response for auditing."""
    raw = (
        getattr(response, "id", None)
        or (getattr(response, "_hidden_params", {}) or {}).get("openrouter_generation_id")
    )
    return str(raw) if raw is not None else None


# ── writer ──────────────────────────────────────────────────────────────────


async def record_cloud_call(
    *,
    user_id: str | None,
    model_alias: str,
    response: Any,
    latency_ms: int,
    api_surface: str = "/chat/completions",
    turn_id: Optional[str] = None,
) -> None:
    """Record one cloud-tier inference turn. Best-effort; never raises.

    Short-circuits silently for:
    - local-tier aliases (no cloud accounting needed).
    - unknown aliases (not in ``MODEL_REGISTRY``).
    - responses without recoverable token counts (can't compute cost,
      can't write meaningful log row — just bump a Prometheus skip
      counter and move on).
    """
    if not is_cloud_alias(model_alias):
        return

    profile = get_profile(model_alias)
    if profile is None:
        return  # defensive — is_cloud_alias already excluded this

    usage = getattr(response, "usage", None)
    input_tokens = getattr(usage, "prompt_tokens", None) if usage else None
    output_tokens = getattr(usage, "completion_tokens", None) if usage else None

    if input_tokens is None or output_tokens is None:
        log.warning(
            "cloud_cost.missing_usage",
            model_alias=model_alias,
            user_id=user_id,
        )
        _inc_skip(reason="missing_usage", model_alias=model_alias)
        return

    cost = _cost_from_response(response)
    cost_source = "response"
    if cost is None:
        cost = _cost_from_profile(profile, input_tokens, output_tokens)
        cost_source = "profile_fallback"

    or_gen_id = _or_gen_id(response)

    # Prometheus + structlog first — these happen even without a DB
    # session_factory.
    _inc_cost(model_alias=model_alias, cost_usd=cost)
    _obs_latency(model_alias=model_alias, latency_ms=latency_ms)
    log.info(
        "cloud_cost.recorded",
        model_alias=model_alias,
        user_id=user_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=round(cost, 8),
        cost_source=cost_source,
        latency_ms=latency_ms,
        api_surface=api_surface,
        or_gen_id=or_gen_id,
    )

    factory = _session_factory()
    if factory is None:
        return  # metrics-only mode (tests default, or uninitialised prod)

    try:
        await _persist(
            factory=factory,
            user_id_str=user_id,
            model_alias=model_alias,
            profile=profile,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost=Decimal(str(round(cost, 8))),
            latency_ms=latency_ms,
            api_surface=api_surface,
            or_gen_id=or_gen_id,
            turn_id=turn_id,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "cloud_cost.persist_failed",
            model_alias=model_alias,
            user_id=user_id,
            error=str(exc),
        )


async def _persist(
    *,
    factory: Any,
    user_id_str: str | None,
    model_alias: str,
    profile: ModelProfile,
    input_tokens: int,
    output_tokens: int,
    cost: Decimal,
    latency_ms: int,
    api_surface: str,
    or_gen_id: str | None,
    turn_id: Optional[str],
) -> None:
    """Atomic upsert to user_cloud_budget + insert to cloud_call_log.

    The upsert handles daily + monthly reset in one statement so there
    is no cron job dependency and no race with concurrent calls for
    the same user.
    """
    from sqlalchemy import text as _text

    from kycai.db.models import CloudCallLog

    async with factory() as session:
        user_uuid: uuid.UUID | None = None
        tg_id = _extract_tg_id(user_id_str)
        if tg_id is not None:
            user_uuid = await _user_uuid_for_tg(session, tg_id)

        if user_uuid is not None:
            # Atomic budget upsert — zero used_today when the day has
            # rolled over, zero used_month when the month has rolled over,
            # then add this call's cost to both.
            await session.execute(
                _text(
                    """
                    INSERT INTO user_cloud_budget
                        (user_id, used_today_usd, used_month_usd, reset_day)
                    VALUES
                        (:uid, :cost, :cost, CURRENT_DATE)
                    ON CONFLICT (user_id) DO UPDATE SET
                        used_today_usd = CASE
                            WHEN user_cloud_budget.reset_day < CURRENT_DATE THEN :cost
                            ELSE user_cloud_budget.used_today_usd + :cost
                        END,
                        used_month_usd = CASE
                            WHEN date_trunc('month', user_cloud_budget.reset_day)
                                 != date_trunc('month', CURRENT_DATE)
                                THEN :cost
                            ELSE user_cloud_budget.used_month_usd + :cost
                        END,
                        reset_day = CURRENT_DATE,
                        updated_at = NOW()
                    """
                ),
                {"uid": user_uuid, "cost": cost},
            )

        # Call log — always insert, even when user_uuid is None, so
        # unknown-user calls still leave an audit trail.
        session.add(
            CloudCallLog(
                id=uuid.uuid4(),
                user_id=user_uuid,
                turn_id=uuid.UUID(turn_id) if turn_id else None,
                model_alias=model_alias,
                or_model_id=None,  # LiteLLM aliases hide the upstream id
                or_gen_id=or_gen_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                api_surface=api_surface,
            )
        )
        await session.commit()


# ── metrics glue (imported lazily to keep module importable in tests) ──────


def _inc_cost(*, model_alias: str, cost_usd: float) -> None:
    try:
        from kycai.observability.metrics import inc_cloud_call_cost

        inc_cloud_call_cost(model_alias=model_alias, cost_usd=cost_usd)
    except Exception:  # noqa: BLE001
        pass


def _obs_latency(*, model_alias: str, latency_ms: int) -> None:
    try:
        from kycai.observability.metrics import observe_cloud_call_latency

        observe_cloud_call_latency(model_alias=model_alias, latency_ms=latency_ms)
    except Exception:  # noqa: BLE001
        pass


def _inc_skip(*, reason: str, model_alias: str) -> None:
    try:
        from kycai.observability.metrics import inc_cloud_call_skipped

        inc_cloud_call_skipped(reason=reason, model_alias=model_alias)
    except Exception:  # noqa: BLE001
        pass
