"""Smoke tests for ZeroClaw ORM models."""

from __future__ import annotations

from kycai.db.models import Subscription, ZeroClawInstance


def test_zeroclaw_instance_table_name() -> None:
    assert ZeroClawInstance.__tablename__ == "zeroclaw_instances"


def test_zeroclaw_instance_has_required_columns() -> None:
    cols = {c.name for c in ZeroClawInstance.__table__.columns}
    expected = {
        "id",
        "user_id",
        "telegram_token_enc",
        "bot_username",
        "container_id",
        "status",
        "created_at",
        "last_active_at",
    }
    assert expected.issubset(cols)


def test_subscription_table_name() -> None:
    assert Subscription.__tablename__ == "subscriptions"


def test_subscription_has_required_columns() -> None:
    cols = {c.name for c in Subscription.__table__.columns}
    expected = {"id", "user_id", "plan", "started_at", "expires_at", "active"}
    assert expected.issubset(cols)
