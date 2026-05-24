"""Aiogram middlewares: access gate, rate limiting, observability."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from aiogram import BaseMiddleware

from kycai.access.gate import AccessGate
from kycai.observability.metrics import (
    observe_telegram_handler,
    observe_telegram_handler_error,
)
from kycai.rate_limit.limiter import RateLimitError, check_daily_limit, check_request_limit

try:
    from opentelemetry import trace
except Exception:  # pragma: no cover
    trace = None  # type: ignore[assignment]

try:
    from prometheus_client import Counter, Histogram
except Exception:  # pragma: no cover
    Counter = None  # type: ignore[assignment]
    Histogram = None  # type: ignore[assignment]

log = structlog.get_logger()
tracer = trace.get_tracer(__name__) if trace is not None else None

# ── Prometheus metrics ─────────────────────────────────────────────────────────
if Counter is not None and Histogram is not None:
    HANDLER_TOTAL = Counter(
        "handler_requests_total",
        "Total bot handler calls",
        ["handler", "update_type"],
    )
    HANDLER_LATENCY = Histogram(
        "handler_latency_ms",
        "Handler execution latency",
        ["handler", "update_type"],
    )
    HANDLER_ERRORS = Counter(
        "handler_errors_total",
        "Handler errors",
        ["handler", "update_type", "type"],
    )
else:  # pragma: no cover
    HANDLER_TOTAL = HANDLER_LATENCY = HANDLER_ERRORS = None


class AccessMiddleware(BaseMiddleware):
    """Enforce DM access policy via AccessGate before any handlers run."""

    def __init__(self, settings, session_factory, redis) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._redis = redis

    async def __call__(
        self,
        handler: Callable[[Any, Any], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        msg = event
        from_user = getattr(msg, "from_user", None)
        if from_user is None:
            return None

        tid = int(from_user.id)
        text = (getattr(msg, "text", "") or "").strip()

        if text.startswith("/admin") and tid not in self._settings.admin_ids_set:
            return None

        try:
            async with self._session_factory() as session:
                decision = await AccessGate.check(
                    tid=tid,
                    policy=self._settings.dm_policy,
                    admin_ids=self._settings.admin_ids_set,
                    allow_from=self._settings.allow_from_set,
                    session=session,
                    redis=self._redis,
                    ttl_s=self._settings.pairing_code_ttl,
                    pending_limit=self._settings.pairing_pending_limit,
                )
        except Exception:
            await msg.answer("Сервис временно недоступен. Попробуйте позже.")
            return None

        if decision.decision == "block":
            if decision.message:
                await msg.answer(decision.message)
            return None
        if decision.decision != "allow":
            return None

        # ── Trial gate ────────────────────────────────────────────────────
        # Non-admin users must have an active Enterprise trial or be on
        # a paid plan. Anything else gets parked in
        # ``TrialOnboarding.waiting_code`` with the welcome copy from
        # ``/opt/kyc/logic.txt``. Whitelisted commands (/start, /help,
        # /manual, /privacy, /cancel) pass through so users can read
        # docs + restart the onboarding at any time.
        if tid in self._settings.admin_ids_set:
            return await handler(event, data)

        import sqlalchemy as sa

        from kycai.db.models import User
        from kycai.telegram.onboarding import (
            TrialOnboarding,
            _WELCOME_NO_CODE,
            _send_welcome,
        )
        from kycai.telegram.trial import classify

        _WHITELIST = {"/start", "/help", "/manual", "/privacy", "/cancel"}
        first_token = text.split()[0].split("@", 1)[0].lower() if text else ""

        try:
            async with self._session_factory() as session:
                user = await session.scalar(
                    sa.select(User).where(User.telegram_id == tid)
                )
            status = classify(user)
        except Exception:
            # DB failure — fail open so admins can debug. Log via
            # structlog for ops visibility.
            log.warning("trial_gate.lookup_failed", tid=tid)
            return await handler(event, data)

        if status.state in ("active", "paid"):
            return await handler(event, data)

        # ``no_access`` / ``expired`` — only whitelisted commands + the
        # waiting_code FSM get through.
        if first_token in _WHITELIST:
            return await handler(event, data)

        fsm = data.get("state")
        if fsm is not None:
            try:
                current = await fsm.get_state()
            except Exception:
                current = None
            if current == TrialOnboarding.waiting_code.state:
                return await handler(event, data)
            # Park them in waiting_code and send the welcome so the
            # next message goes straight to code activation.
            try:
                await fsm.set_state(TrialOnboarding.waiting_code)
            except Exception as exc:
                log.warning("trial_gate.set_state_failed", tid=tid, error=str(exc))
        await _send_welcome(msg, _WELCOME_NO_CODE)
        return None


class RateLimitMiddleware(BaseMiddleware):
    """Per-message rate-limit guard in dispatcher layer."""

    def __init__(self, session_factory, redis) -> None:
        self._session_factory = session_factory
        self._redis = redis

    async def __call__(
        self,
        handler: Callable[[Any, Any], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        msg = event
        from_user = getattr(msg, "from_user", None)
        if from_user is None:
            return None

        text = (getattr(msg, "text", "") or "").strip()
        if not text or text.startswith("/"):
            return await handler(event, data)

        tid = int(from_user.id)
        from kycai.db.queries import get_user_plan

        try:
            async with self._session_factory() as session:
                plan = await get_user_plan(session, self._redis, tid)
        except Exception:
            plan = await get_user_plan(None, self._redis, tid)

        try:
            # Redis/network hiccups should not hard-fail bot handlers.
            # We retry once and then degrade gracefully (fail-open) while logging.
            for attempt in (1, 2):
                try:
                    await check_request_limit(self._redis, tid, plan)
                    await check_daily_limit(self._redis, tid, plan)
                    break
                except RateLimitError:
                    raise
                except Exception as exc:  # pragma: no cover - typed by concrete redis client
                    if attempt == 1:
                        await asyncio.sleep(0.05)
                        continue
                    log.warning(
                        "rate_limit_backend_degraded",
                        user_id=tid,
                        plan=plan,
                        error=str(exc),
                    )
                    data["rate_limit_degraded"] = True
        except RateLimitError as exc:
            await msg.answer(str(exc))
            return None
        except Exception:
            # Redis degradation: continue without rate-limit enforcement.
            data["degraded_rate_limit"] = True

        data["plan"] = plan
        return await handler(event, data)


class ObservabilityMiddleware(BaseMiddleware):
    """Logs, metrics and trace wrapper around handler execution."""

    async def __call__(
        self,
        handler: Callable[[Any, Any], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        handler_name = handler.__name__
        update_type = type(event).__name__
        t0 = time.monotonic()
        user_id = getattr(event.from_user, "id", None) if hasattr(event, "from_user") else None

        def _on_success(latency: int) -> None:
            if HANDLER_TOTAL is not None:
                HANDLER_TOTAL.labels(handler=handler_name, update_type=update_type).inc()
            if HANDLER_LATENCY is not None:
                HANDLER_LATENCY.labels(
                    handler=handler_name,
                    update_type=update_type,
                ).observe(latency)
            observe_telegram_handler(
                handler=handler_name,
                update_type=update_type,
                status="ok",
                latency_ms=float(latency),
            )
            log.info(
                "handler_executed",
                handler=handler_name,
                update_type=update_type,
                user_id=user_id,
                latency_ms=latency,
            )

        def _on_error(exc: Exception, latency: int) -> None:
            if HANDLER_ERRORS is not None:
                HANDLER_ERRORS.labels(
                    handler=handler_name,
                    update_type=update_type,
                    type=type(exc).__name__,
                ).inc()
            observe_telegram_handler_error(
                handler=handler_name,
                update_type=update_type,
                error_type=type(exc).__name__,
            )
            observe_telegram_handler(
                handler=handler_name,
                update_type=update_type,
                status="error",
                latency_ms=float(latency),
            )
            log.error(
                "handler_failed",
                handler=handler_name,
                update_type=update_type,
                user_id=user_id,
                error=str(exc),
                latency_ms=latency,
            )

        if tracer is None:
            try:
                result = await handler(event, data)
            except Exception as exc:
                _on_error(exc, int((time.monotonic() - t0) * 1000))
                raise
            _on_success(int((time.monotonic() - t0) * 1000))
            return result

        with tracer.start_as_current_span(f"handler.{handler_name}") as span:
            span.set_attribute("handler", handler_name)
            span.set_attribute("update_type", update_type)
            span.set_attribute("user_id", str(user_id) if user_id else "")
            try:
                result = await handler(event, data)
            except Exception as exc:
                _on_error(exc, int((time.monotonic() - t0) * 1000))
                raise
            _on_success(int((time.monotonic() - t0) * 1000))
            return result
