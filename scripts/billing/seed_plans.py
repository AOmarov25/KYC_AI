#!/usr/bin/env python3
"""Seed billing plans (free/pro/enterprise) idempotently."""

from __future__ import annotations

import asyncio

import sqlalchemy as sa

from kycai.config import get_settings
from kycai.db.models import BillingPlan
from kycai.db.session import build_engine, build_session_factory

PLANS = [
    {"code": "free", "price_minor": 0, "currency": "USD", "active": True},
    {"code": "pro", "price_minor": 990, "currency": "USD", "active": True},
    {"code": "enterprise", "price_minor": 0, "currency": "USD", "active": False},
]


async def main() -> int:
    settings = get_settings()
    engine = build_engine(settings.database_url)
    sf = build_session_factory(engine)
    try:
        async with sf() as session:
            for item in PLANS:
                row = await session.scalar(
                    sa.select(BillingPlan).where(BillingPlan.code == item["code"])
                )
                if row is None:
                    row = BillingPlan(**item)
                    session.add(row)
                else:
                    row.price_minor = item["price_minor"]
                    row.currency = item["currency"]
                    row.active = item["active"]
            await session.commit()
        print("Seeded billing plans: free, pro, enterprise")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
