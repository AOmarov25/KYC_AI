"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import defaultdict, deque
from contextlib import suppress
from urllib.parse import urljoin

import httpx
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from aiogram.types import Update

from kycai.config import get_settings
from kycai.api.auth import require_api_auth
from kycai.api.error_handlers import register_api_error_handlers
from kycai.errors import ConfigurationError
from kycai.db.redis import check_redis, close_redis, init_redis
from kycai.db.session import check_postgres, close_db, init_db
from kycai.llm.client import LLMClient
from kycai.observability.logging import configure_logging
from kycai.observability.api_v1_metrics import observe_api_v1_request
from kycai.observability.metrics import (
    make_metrics_response,
    observe_api_request,
    set_postgres_ping_ms,
    set_redis_ping_ms,
)


def _record_v1_metric(request: Request, status: int, latency_s: float) -> None:
    """Emit Phase 11 /api/v1 metric if the request targets the v1 surface.

    Non-v1 paths are a no-op so non-API traffic doesn't pollute the
    phase-11 dashboard. ``auth_method`` is extracted from ``request.state``
    if the auth dependency populated it; otherwise we default to
    ``"anon"`` (the request either hit /api/v1/health or failed auth).
    """
    path = request.url.path
    if not path.startswith("/api/v1"):
        return
    auth = getattr(request.state, "auth_method", None) or "anon"
    observe_api_v1_request(
        path=path,
        method=request.method,
        status=status,
        auth_method=auth,
        latency_seconds=latency_s,
    )
from kycai.telegram.bot import create_bot, create_dispatcher, resolve_allowed_updates

logger = structlog.get_logger(__name__)

_start_time = time.time()
_STARTUP_REPORT_WINDOW_S = 60


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()
    client = request.client
    return client.host if client else "unknown"


def _startup_report_rate_limited(request: Request, *, rpm: int) -> bool:
    if rpm <= 0:
        return False
    buckets: dict[str, deque[float]] | None = getattr(
        request.app.state, "startup_report_hits", None
    )
    if buckets is None:
        buckets = defaultdict(deque)
        request.app.state.startup_report_hits = buckets
    now = time.monotonic()
    key = _client_ip(request)
    bucket = buckets[key]
    cutoff = now - _STARTUP_REPORT_WINDOW_S
    while bucket and bucket[0] < cutoff:
        bucket.popleft()
    if len(bucket) >= rpm:
        return True
    bucket.append(now)
    return False


async def _check_vault(settings) -> bool:
    if settings.app_env != "production" or not settings.vault_enabled:
        return True
    try:
        async with httpx.AsyncClient(timeout=2.0, verify=settings.vault_tls_verify) as client:
            resp = await client.get(urljoin(settings.vault_addr, "/v1/sys/health"))
            return resp.status_code < 500
    except Exception:
        return False


async def _check_embedder(settings) -> bool:
    if settings.app_env != "production" or settings.rag_embedder_provider != "litellm":
        return True
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(urljoin(settings.rag_embedder_base_url, "/models"))
            return resp.status_code < 500
    except Exception:
        return False


async def _check_remote_70b(settings) -> bool:
    if not settings.remote_70b_enabled:
        return True
    base = (settings.remote_70b_api_base or "").rstrip("/")
    if not base:
        return False
    try:
        headers = {}
        if settings.remote_70b_api_key:
            headers["Authorization"] = f"Bearer {settings.remote_70b_api_key}"
        async with httpx.AsyncClient(timeout=min(10.0, settings.remote_70b_timeout_s)) as client:
            resp = await client.get(f"{base}/models", headers=headers)
            return resp.status_code < 500
    except Exception:
        return False


def _build_startup_report(settings, *, vault_enabled: bool) -> dict[str, Any]:
    checks = [
        {"name": "auth_mode", "status": "ok", "details": settings.api_auth_mode},
        {
            "name": "vault",
            "status": "ok" if vault_enabled else "disabled",
            "details": settings.vault_addr if vault_enabled else "vault disabled",
        },
        {"name": "rag_embedder", "status": "ok", "details": settings.rag_embedder_provider},
        {
            "name": "telegram_metrics",
            "status": "ok" if settings.telegram_metrics_enabled else "disabled",
            "details": f"{settings.telegram_metrics_host}:{settings.telegram_metrics_port}",
        },
    ]
    status = "ok" if all(c["status"] in {"ok", "disabled"} for c in checks) else "error"
    return {
        "status": status,
        "env": settings.app_env,
        "version": "0.1.0",
        "checks": checks,
    }


def _validate_startup_settings(settings) -> None:
    if settings.app_env != "production":
        return

    required = {
        "TOKEN_ENCRYPTION_KEY(S)": bool(settings.token_keyring),
        "LITELLM_MASTER_KEY": bool(settings.litellm_master_key),
        "API_JWT_SECRET" if settings.api_auth_mode == "jwt" else "API_AUTH_TOKEN": bool(
            settings.api_jwt_secret if settings.api_auth_mode == "jwt" else settings.api_auth_token
        ),
        "RAG_EMBEDDER_API_KEY": bool(settings.rag_embedder_api_key),
    }
    missing = [name for name, ok in required.items() if not ok]
    if missing:
        raise ConfigurationError(f"Missing required production settings: {', '.join(missing)}")

    if settings.rag_embedder_provider != "litellm":
        raise ConfigurationError("RAG_EMBEDDER_PROVIDER must be litellm in production")

    if settings.telegram_provider_token:
        raise ConfigurationError("TELEGRAM_PROVIDER_TOKEN must be empty when using Telegram Stars")
    if settings.telegram_mode == "webhook":
        if not settings.telegram_bot_token:
            raise ConfigurationError("TELEGRAM_BOT_TOKEN must be configured for webhook mode")
        if not settings.telegram_webhook_url:
            raise ConfigurationError("TELEGRAM_WEBHOOK_URL must be configured for webhook mode")
        if not settings.telegram_webhook_secret:
            raise ConfigurationError("TELEGRAM_WEBHOOK_SECRET must be configured for webhook mode")


async def _init_telegram_webhook(app: FastAPI, settings) -> None:
    if settings.telegram_mode != "webhook" or not settings.telegram_bot_token:
        return

    # The ``telegram-bot`` container (entrypoint: ``kycai-telegram``
    # → ``kycai.telegram.bot.run_webhook``) owns the set_webhook
    # call — it's the only process that has the outbound-proxy
    # mapping (`extra_hosts: host.docker.internal:host-gateway`) and
    # the aiohttp server listening for Telegram's POSTs. The FastAPI
    # app (api-v1) doesn't serve webhook traffic, so any failure here
    # (e.g., it's running in a container without proxy access) is
    # tolerable — log it and continue so `/api/v1/*` stays up.
    try:
        bot = create_bot(settings)
        dispatcher = create_dispatcher(
            settings,
            getattr(app.state, "session_factory", None),
            getattr(app.state, "redis", None),
        )
        webhook_url = urljoin(
            settings.telegram_webhook_url.rstrip("/") + "/",
            settings.telegram_webhook_path.lstrip("/"),
        )
        allowed_updates = resolve_allowed_updates(settings, dispatcher)

        await bot.set_webhook(
            url=webhook_url,
            secret_token=settings.telegram_webhook_secret,
            drop_pending_updates=settings.telegram_webhook_drop_pending_updates,
            allowed_updates=allowed_updates,
        )
        app.state.telegram_bot = bot
        app.state.telegram_dispatcher = dispatcher
        logger.info(
            "telegram_webhook_configured",
            webhook_url=webhook_url,
            allowed_updates=allowed_updates,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "telegram_webhook_skipped",
            reason=str(exc),
            note=(
                "Non-fatal — the kycai-telegram container owns the "
                "webhook setup. This log line only appears in the "
                "FastAPI api-v1 process."
            ),
        )


async def _close_telegram_webhook(app: FastAPI) -> None:
    bot = getattr(app.state, "telegram_bot", None)
    if bot is None:
        return
    with suppress(Exception):
        await bot.session.close()


async def _rotation_worker(app: FastAPI, previous_keys: list[bytes]) -> None:
    settings = get_settings()
    logger.info("token_rotation_worker_started", interval_s=settings.token_rotation_interval_s)
    while getattr(app.state, "ready", False):
        try:
            rotated = await app.state.zeroclaw_service.rotate_all_tokens(
                previous_keys=previous_keys
            )
            if rotated:
                logger.info("token_rotation_completed", rotated=rotated)
        except Exception as exc:  # pragma: no cover
            logger.warning("token_rotation_worker_error", error=str(exc))
        await asyncio.sleep(max(60, settings.token_rotation_interval_s))


class APIMetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        started = time.monotonic()
        route = request.url.path
        route_obj = request.scope.get("route")
        templated_path = getattr(route_obj, "path", None)
        if isinstance(templated_path, str) and templated_path:
            route = templated_path

        try:
            response = await call_next(request)
        except Exception:
            elapsed = time.monotonic() - started
            observe_api_request(
                route=route,
                method=request.method,
                status=500,
                latency_ms=elapsed * 1000,
            )
            _record_v1_metric(request, 500, elapsed)
            raise

        elapsed = time.monotonic() - started
        observe_api_request(
            route=route,
            method=request.method,
            status=response.status_code,
            latency_ms=elapsed * 1000,
        )
        _record_v1_metric(request, response.status_code, elapsed)
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    logger.info("kycai starting", env=settings.app_env)

    await init_db(app)

    # 2026-04-27 — schema integrity guard. The litellm-proxy container
    # shares this Postgres instance; its Prisma logs ~80 DROP statements
    # for our tables on every restart. The DROPs are only suggested,
    # not applied — but a single accidental ``prisma migrate deploy``
    # would silently wipe production. ``verify_schema`` checks critical
    # tables + columns survived since the last bot start; missing rows
    # mean a third party touched the DB and we refuse to continue
    # rather than serve users with half a vault.
    from kycai.db.integrity import verify_schema

    await verify_schema(app.state.session_factory)

    await init_redis(app)

    # Stage 5.0 prerequisite — hand the session_factory to the cloud
    # cost-tracking writer so post-call cost accounting can persist
    # without threading a factory through every lite_client caller.
    # Same handoff for the pre-call budget gate; AutoRouterHook lives
    # in the LiteLLM-proxy container and will fall back to a lazy
    # engine when main.py startup hasn't run (that container has no
    # FastAPI app).
    from kycai.llm import cloud_budget as _cloud_budget
    from kycai.llm import cloud_cost as _cloud_cost

    _cloud_cost.set_session_factory(app.state.session_factory)
    _cloud_budget.set_session_factory(app.state.session_factory)

    # Phase E.7 — sync metadata.tier='admin' on admin virtual keys so
    # the TIER_CLOUD_MATRIX['admin'] row (with T4 premium access) is
    # actually reachable. Fail-open: any error is logged but does not
    # block startup; gate falls back to enterprise caps which are safe.
    try:
        from kycai.access.admin_sync import sync_admin_tiers

        await sync_admin_tiers(app.state.session_factory, settings=settings)
    except Exception as exc:
        logger.warning("admin_sync.bootstrap_failed", error=str(exc))

    # LLM client — created eagerly so /health/ready can probe it.
    app.state.llm_client = LLMClient(settings)

    # ZeroClaw service — wired to Docker orchestrator.
    from kycai.crypto.secret_store import SecretStore
    from kycai.crypto.vault_store import VaultSecretStore
    from kycai.crypto.tokens import generate_key
    from kycai.zeroclaw.orchestrator import ContainerOrchestrator
    from kycai.zeroclaw.service import ZeroClawService

    orch = ContainerOrchestrator(
        image=settings.zeroclaw_image,
        network=settings.zeroclaw_network,
        litellm_url=settings.litellm_proxy_url,
        mem_limit=settings.zeroclaw_mem_limit,
        cpu_limit=settings.zeroclaw_cpu_limit,
    )
    keyring = settings.token_keyring
    _validate_startup_settings(settings)
    if not keyring:
        if settings.app_env == "production":
            raise RuntimeError("TOKEN_ENCRYPTION_KEY(S) must be configured in production")
        enc_key, prev_keys = generate_key(), []
        logger.warning("token_encryption_key_missing_generated_ephemeral")
    else:
        enc_key, prev_keys = keyring[0], keyring[1:]

    if settings.app_env == "production" and not settings.litellm_master_key:
        raise RuntimeError("LITELLM_MASTER_KEY must be configured in production")

    if (
        settings.app_env == "production"
        and settings.api_auth_mode == "jwt"
        and not settings.api_jwt_secret
    ):
        raise RuntimeError("API_JWT_SECRET must be configured in production")
    if (
        settings.app_env == "production"
        and settings.api_auth_mode == "static"
        and not settings.api_auth_token
    ):
        raise RuntimeError("API_AUTH_TOKEN must be configured in production")

    if settings.app_env == "production" and settings.rag_embedder_provider != "litellm":
        raise RuntimeError("RAG_EMBEDDER_PROVIDER must be litellm in production")

    if settings.app_env == "production" and settings.telegram_provider_token:
        raise RuntimeError("TELEGRAM_PROVIDER_TOKEN must be empty when using Telegram Stars")

    if settings.vault_enabled:
        secret_store = VaultSecretStore(
            url=settings.vault_addr,
            token=settings.vault_token,
            mount_point=settings.vault_mount,
            prefix=settings.vault_prefix,
            encryption_key=enc_key,
            decryption_keys=prev_keys,
            verify=settings.vault_tls_verify,
        )
    else:
        secret_store = SecretStore(settings.secret_store_dir, enc_key, decryption_keys=prev_keys)

    app.state.zeroclaw_service = ZeroClawService(
        orchestrator=orch,
        encryption_key=enc_key,
        litellm_master_key=settings.litellm_master_key,
        secret_store=secret_store,
        session_factory=app.state.session_factory,
        allow_docker_fallback=settings.app_env != "production",
    )

    app.state.startup_report = _build_startup_report(settings, vault_enabled=settings.vault_enabled)
    logger.info("startup_validation_report", report=app.state.startup_report)

    await _init_telegram_webhook(app, settings)

    app.state.ready = True

    if settings.token_rotation_enabled and prev_keys:
        app.state.rotation_task = asyncio.create_task(_rotation_worker(app, prev_keys))

    # Phase I7 — cloud-integrations RAG ingest loop.  Self-disables
    # if `cloud_integrations_enabled=false`, so registering it here
    # unconditionally is safe.
    from kycai.integrations.ingest import run_ingest_loop

    app.state.cloud_ingest_stop = asyncio.Event()
    app.state.cloud_ingest_task = asyncio.create_task(
        run_ingest_loop(
            session_factory=app.state.session_factory,
            settings=settings,
            stop_event=app.state.cloud_ingest_stop,
        )
    )

    logger.info("kycai ready")

    yield

    app.state.ready = False
    rotation_task = getattr(app.state, "rotation_task", None)
    if rotation_task is not None:
        rotation_task.cancel()
    cloud_ingest_stop = getattr(app.state, "cloud_ingest_stop", None)
    if cloud_ingest_stop is not None:
        cloud_ingest_stop.set()
    cloud_ingest_task = getattr(app.state, "cloud_ingest_task", None)
    if cloud_ingest_task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(cloud_ingest_task, timeout=10)
    await _close_telegram_webhook(app)
    await close_db(app)
    await close_redis(app)
    logger.info("kycai shutdown")


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="KycAI",
        version="0.1.0",
        description="Multi-tenant Telegram AI assistant",
        # Phase 11C: docs are a public-API feature, expose in every env.
        # Before Phase 11 this was dev-only because the API surface was
        # an internal control plane; the Phase 11 /api/v1 routers are
        # user-facing, so Swagger UI + Redoc need to be reachable
        # wherever the server runs.
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(APIMetricsMiddleware)

    # Phase 11A — uniform JSON error envelope for auth + rate-limit
    # failures raised inside async request handlers (e.g. the /api/v1
    # vault routers mounted in Phase 11B).
    register_api_error_handlers(app)

    # ── routes ───────────────────────────────────────────────────────────────

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": "0.1.0",
            "uptime_seconds": round(time.time() - _start_time, 1),
        }

    @app.get("/health/ready", tags=["ops"])
    async def health_ready(request: Request) -> JSONResponse:
        engine = getattr(request.app.state, "engine", None)
        redis = getattr(request.app.state, "redis", None)
        llm_client = getattr(request.app.state, "llm_client", None)

        pg_t0 = time.monotonic()
        pg_ok = await check_postgres(engine)
        set_postgres_ping_ms((time.monotonic() - pg_t0) * 1000)

        redis_t0 = time.monotonic()
        r_ok = await check_redis(redis)
        set_redis_ping_ms((time.monotonic() - redis_t0) * 1000)

        # Non-critical dependencies: LLM/embedder. Critical: postgres/redis/vault.
        vllm_ok = False
        if llm_client is not None:
            try:
                result = await llm_client.health()
                vllm_ok = result.get("status") == "ok"
            except (TimeoutError, ValueError):
                pass

        vault_ok = await _check_vault(settings)
        embedder_ok = await _check_embedder(settings)
        remote_70b_ok = await _check_remote_70b(settings)

        checks: dict[str, Any] = {
            "postgres": {"status": "ok" if pg_ok else "error", "critical": True},
            "redis": {"status": "ok" if r_ok else "error", "critical": True},
            "vault": {"status": "ok" if vault_ok else "error", "critical": True},
            "vllm": {"status": "ok" if vllm_ok else "degraded", "critical": False},
            "embedder": {"status": "ok" if embedder_ok else "degraded", "critical": False},
            "remote_70b": {"status": "ok" if remote_70b_ok else "degraded", "critical": False},
        }

        if not pg_ok or not r_ok or not vault_ok:
            return JSONResponse({"status": "error", "checks": checks}, status_code=503)
        if not vllm_ok or not embedder_ok or not remote_70b_ok:
            return JSONResponse({"status": "degraded", "checks": checks})
        return JSONResponse({"status": "ready", "checks": checks})

    from kycai.api.zeroclaw import router as zeroclaw_api_router
    from kycai.api.billing import router as billing_api_router
    from kycai.api.billing_dvnet import router as billing_dvnet_api_router
    from kycai.api.referrals import router as referrals_api_router

    app.include_router(zeroclaw_api_router)
    app.include_router(billing_api_router)
    app.include_router(billing_dvnet_api_router)
    app.include_router(referrals_api_router)

    # Phase 11B — /api/v1 vault routers (public REST surface).
    from kycai.api.v1._errors import register_vault_error_handlers
    from kycai.api.v1.admin_codes import router as admin_codes_v1_router
    from kycai.api.v1.admin_referrals import router as admin_referrals_v1_router
    from kycai.api.v1.folders import router as folders_v1_router
    from kycai.api.v1.links import router as links_v1_router
    from kycai.api.v1.me import router as me_v1_router
    from kycai.api.v1.notes import router as notes_v1_router
    from kycai.api.v1.revisions import router as revisions_v1_router
    from kycai.api.v1.search import router as search_v1_router

    register_vault_error_handlers(app)
    app.include_router(notes_v1_router, prefix="/api/v1")
    app.include_router(search_v1_router, prefix="/api/v1")
    app.include_router(folders_v1_router, prefix="/api/v1")
    app.include_router(links_v1_router, prefix="/api/v1")
    app.include_router(revisions_v1_router, prefix="/api/v1")
    app.include_router(me_v1_router, prefix="/api/v1")
    # Admin code-mint endpoint — secret-gated at the router layer,
    # no JWT/OAuth dependency. See kycai/api/v1/admin_codes.py.
    app.include_router(admin_codes_v1_router, prefix="/api/v1")
    # Same-secret referral preflight for beta-bot, see admin_referrals.py.
    app.include_router(admin_referrals_v1_router, prefix="/api/v1")

    # Phase I2 — cloud-integrations OAuth callback surface.  The
    # router prefix is `/oauth/v1` (NOT under /api/v1) because the
    # endpoint is hit by a browser following the redirect from
    # Dropbox / Box / Slack — its URL must match the redirect URI we
    # registered on each provider's developer console.  Runtime feature
    # flag (`cloud_integrations_enabled`) is checked inside the handler
    # so a config flip doesn't require redeploy.
    from kycai.api.v1.integrations_oauth import (
        router as integrations_oauth_router,
    )
    app.include_router(integrations_oauth_router)

    # Phase 11B Commit 12 — OpenAPI polish (bearer security scheme,
    # shared ApiError envelope, tag descriptions).
    from kycai.api.v1._openapi import customise_openapi

    customise_openapi(app)

    @app.get("/metrics", tags=["ops"])
    async def metrics():
        resp = make_metrics_response()
        if resp is None:
            return JSONResponse({"detail": "prometheus_client not installed"}, status_code=404)
        return resp

    @app.get("/internal/startup-report", tags=["ops"])
    async def startup_report(
        request: Request,
        authorization: str | None = Header(default=None),
    ):
        if not settings.internal_startup_report_enabled:
            logger.info("startup_report_disabled")
            return JSONResponse({"detail": "disabled"}, status_code=404)
        if _startup_report_rate_limited(
            request, rpm=settings.internal_startup_report_rate_limit_rpm
        ):
            logger.warning(
                "startup_report_rate_limited",
                client_ip=_client_ip(request),
                limit_rpm=settings.internal_startup_report_rate_limit_rpm,
            )
            return JSONResponse({"detail": "rate limited"}, status_code=429)
        try:
            ctx = require_api_auth(authorization, required_scopes={"ops:read"})
            logger.info(
                "startup_report_access_granted",
                user_tid=ctx.user_tid,
                jti=ctx.jti,
                client_ip=_client_ip(request),
            )
        except HTTPException as exc:
            logger.warning(
                "startup_report_access_denied",
                status_code=exc.status_code,
                client_ip=_client_ip(request),
            )
            raise
        report = getattr(request.app.state, "startup_report", {"status": "unknown", "checks": []})
        return JSONResponse(report)

    async def telegram_webhook(request: Request) -> JSONResponse:
        if settings.telegram_mode != "webhook":
            return JSONResponse({"detail": "telegram webhook disabled"}, status_code=404)
        expected_secret = settings.telegram_webhook_secret.strip()
        if not expected_secret:
            return JSONResponse(
                {"detail": "telegram webhook secret not configured"}, status_code=503
            )

        supplied_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").strip()
        if supplied_secret != expected_secret:
            logger.warning("telegram_webhook_secret_mismatch")
            return JSONResponse({"detail": "forbidden"}, status_code=403)

        dispatcher = getattr(request.app.state, "telegram_dispatcher", None)
        bot = getattr(request.app.state, "telegram_bot", None)
        if dispatcher is None or bot is None:
            return JSONResponse({"detail": "telegram webhook unavailable"}, status_code=503)

        update = Update.model_validate(await request.json())
        await dispatcher.feed_update(bot, update)
        return JSONResponse({"status": "accepted"})

    app.add_api_route(
        settings.telegram_webhook_path,
        telegram_webhook,
        methods=["POST"],
        tags=["telegram"],
    )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    s = get_settings()
    uvicorn.run(
        "kycai.main:app",
        host=s.api_host,
        port=s.api_port,
        reload=s.app_env == "development",
    )
