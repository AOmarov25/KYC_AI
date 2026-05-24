from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from kycai.billing.webhook import PaymentWebhookVerifier
from kycai.db.models import (
    BillingInvoice,
    BillingPlan,
    BillingTransaction,
    Referral,
    ReferralReward,
    Subscription,
    User,
    UserReferralCode,
)
from kycai.main import create_app
from tests.fake_redis import FakeRedis
from tests.jwt_utils import make_test_jwt

_PATCH_PG = "kycai.main.check_postgres"
_PATCH_REDIS = "kycai.main.check_redis"
_PATCH_LLM = "kycai.main.LLMClient"
_PATCH_DOCKER = "docker.from_env"
_PATCH_INIT_DB = "kycai.main.init_db"
_PATCH_CLOSE_DB = "kycai.main.close_db"
_PATCH_INIT_REDIS = "kycai.main.init_redis"
_PATCH_CLOSE_REDIS = "kycai.main.close_redis"


class _AsyncSessionAdapter:
    def __init__(self, session: Session) -> None:
        self._session = session

    async def execute(self, *args, **kwargs):
        return self._session.execute(*args, **kwargs)

    async def scalar(self, *args, **kwargs):
        return self._session.scalar(*args, **kwargs)

    async def get(self, *args, **kwargs):
        return self._session.get(*args, **kwargs)

    def add(self, *args, **kwargs) -> None:
        self._session.add(*args, **kwargs)

    async def commit(self) -> None:
        self._session.commit()

    async def refresh(self, *args, **kwargs) -> None:
        self._session.refresh(*args, **kwargs)

    async def flush(self) -> None:
        self._session.flush()

    async def rollback(self) -> None:
        self._session.rollback()


class _AsyncSessionFactory:
    def __init__(self, factory: sessionmaker[Session], *, engine) -> None:
        self._factory = factory
        self.engine = engine

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[_AsyncSessionAdapter]:
        session = self._factory()
        try:
            yield _AsyncSessionAdapter(session)
        finally:
            session.close()


async def _mock_init_redis(app) -> None:
    app.state.redis = FakeRedis()


async def _mock_close_redis(app) -> None:
    redis = getattr(app.state, "redis", None)
    if redis is not None:
        await redis.aclose()


async def _mock_close_db(app) -> None:
    return None


def _mock_llm_client() -> MagicMock:
    instance = MagicMock()
    instance.health = AsyncMock(return_value={"status": "ok"})
    return MagicMock(return_value=instance)


def _sqlite_session_factory() -> _AsyncSessionFactory:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _register_sqlite_functions(dbapi_connection, _connection_record) -> None:
        dbapi_connection.create_function(
            "NOW",
            0,
            lambda: datetime.now(timezone.utc).isoformat(),
        )
        dbapi_connection.create_function(
            "now",
            0,
            lambda: datetime.now(timezone.utc).isoformat(),
        )

    for table in (
        User.__table__,
        BillingPlan.__table__,
        BillingInvoice.__table__,
        BillingTransaction.__table__,
        UserReferralCode.__table__,
        Referral.__table__,
        ReferralReward.__table__,
        Subscription.__table__,
    ):
        table.create(engine)

    sync_factory = sessionmaker(bind=engine, expire_on_commit=False)
    with sync_factory() as session:
        session.add(BillingPlan(code="pro", price_minor=1500, currency="USDT", active=True))
        session.commit()

    return _AsyncSessionFactory(sync_factory, engine=engine)


@asynccontextmanager
async def _build_referral_client() -> AsyncIterator[AsyncClient]:
    sqlite_session_factory = _sqlite_session_factory()
    app = create_app()

    async def _mock_init_db(app) -> None:
        app.state.engine = None
        app.state.session_factory = sqlite_session_factory

    env = {
        "REFERRAL_ENABLED": "true",
        "PAYMENTS_USDT_ENABLED": "true",
        "PAYMENTS_USDT_WEBHOOK_SECRET": "test-webhook-secret",
        "PAYMENTS_USDT_TRC20_WALLET": "TRC20_TEST_WALLET",
        "PAYMENTS_USDT_REQUIRED_CONFIRMATIONS": "1",
    }

    with (
        patch.dict("os.environ", env, clear=False),
        patch(_PATCH_PG, new=AsyncMock(return_value=True)),
        patch(_PATCH_REDIS, new=AsyncMock(return_value=True)),
        patch(_PATCH_INIT_DB, new=_mock_init_db),
        patch(_PATCH_CLOSE_DB, new=_mock_close_db),
        patch(_PATCH_INIT_REDIS, new=_mock_init_redis),
        patch(_PATCH_CLOSE_REDIS, new=_mock_close_redis),
        patch(_PATCH_LLM, new=_mock_llm_client()),
        patch(_PATCH_DOCKER, return_value=MagicMock()),
    ):
        from kycai.config.settings import get_settings

        get_settings.cache_clear()
        try:
            async with (
                app.router.lifespan_context(app),
                AsyncClient(
                    transport=ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                yield client
        finally:
            get_settings.cache_clear()
            sqlite_session_factory.engine.dispose()


def test_payment_webhook_qualifies_referral_and_reflects_reward_in_me() -> None:
    async def _run() -> None:
        async with _build_referral_client() as referral_client:
            referrer_token = make_test_jwt(
                secret="test-jwt-secret",
                tid=1001,
                scope="billing:write zeroclaw:read zeroclaw:write",
                jti="referrer-jti",
            )
            referee_token = make_test_jwt(
                secret="test-jwt-secret",
                tid=2002,
                scope="billing:write zeroclaw:read zeroclaw:write",
                jti="referee-jti",
            )

            referrer_summary = await referral_client.get(
                "/api/referrals/me",
                headers={"Authorization": f"Bearer {referrer_token}"},
            )
            assert referrer_summary.status_code == 200
            referral_code = referrer_summary.json()["referral_code"]

            apply_resp = await referral_client.post(
                "/api/referrals/apply",
                headers={"Authorization": f"Bearer {referee_token}"},
                json={"code": referral_code},
            )
            assert apply_resp.status_code == 200
            assert apply_resp.json() == {"status": "pending"}

            invoice_resp = await referral_client.post(
                "/api/billing/invoices",
                headers={"Authorization": f"Bearer {referee_token}"},
                json={"plan_code": "pro"},
            )
            assert invoice_resp.status_code == 200
            invoice = invoice_resp.json()

            webhook_payload = {
                "timestamp": int(time.time()),
                "retry_attempt": 1,
                "confirmations": 1,
                "currency": invoice["currency"],
                "amount_minor": invoice["amount_minor"],
                "from_address": "REFEREE_WALLET",
                "to_address": "TRC20_TEST_WALLET",
                "network": "trc20",
                "provider": "test-usdt",
                "invoice_id": invoice["invoice_id"],
            }
            raw_payload = json.dumps(webhook_payload, indent=2).encode("utf-8")
            signature = PaymentWebhookVerifier("test-webhook-secret").sign(raw_payload)

            webhook_resp = await referral_client.post(
                "/api/billing/webhooks/usdt",
                headers={
                    "content-type": "application/json",
                    "x-signature": signature,
                    "x-tx-id": "tx-001",
                },
                content=raw_payload,
            )
            assert webhook_resp.status_code == 200
            assert webhook_resp.json() == {
                "status": "paid",
                "invoice_id": invoice["invoice_id"],
                "idempotent_replay": False,
                "retry_after_seconds": None,
            }

            replay_resp = await referral_client.post(
                "/api/billing/webhooks/usdt",
                headers={
                    "content-type": "application/json",
                    "x-signature": signature,
                    "x-tx-id": "tx-001",
                },
                content=raw_payload,
            )
            assert replay_resp.status_code == 200
            assert replay_resp.json() == {
                "status": "already_processed",
                "invoice_id": invoice["invoice_id"],
                "idempotent_replay": True,
                "retry_after_seconds": None,
            }

            referrer_after = await referral_client.get(
                "/api/referrals/me",
                headers={"Authorization": f"Bearer {referrer_token}"},
            )
            assert referrer_after.status_code == 200
            assert referrer_after.json() == {
                "referral_code": referral_code,
                "referral_link": f"ref_{referral_code}",
                "pending_count": 0,
                "qualified_count": 1,
                "reward_days_total": 7,
            }

            referee_after = await referral_client.get(
                "/api/referrals/me",
                headers={"Authorization": f"Bearer {referee_token}"},
            )
            assert referee_after.status_code == 200
            assert referee_after.json()["reward_days_total"] == 3

    asyncio.run(_run())
