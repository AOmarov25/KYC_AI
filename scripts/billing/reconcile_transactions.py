#!/usr/bin/env python3
"""Basic reconciliation report for billing invoices/transactions.

Current scope:
- finds invoices pending beyond configured age
- finds paid invoices without transactions
- emits JSON report for ops review
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from kycai.config import get_settings
from kycai.db.models import BillingInvoice, BillingTransaction
from kycai.db.session import build_engine, build_session_factory


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--pending-max-minutes", type=int, default=30)
    args = p.parse_args()

    settings = get_settings()
    engine = build_engine(settings.database_url)
    sf = build_session_factory(engine)

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=args.pending_max_minutes)
    report: dict[str, object] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pending_max_minutes": args.pending_max_minutes,
        "stale_pending_invoices": [],
        "paid_without_tx": [],
    }

    try:
        async with sf() as session:
            stale = (
                await session.execute(
                    sa.select(BillingInvoice.id, BillingInvoice.issued_at)
                    .where(BillingInvoice.status == "pending", BillingInvoice.issued_at < cutoff)
                    .order_by(BillingInvoice.issued_at.asc())
                )
            ).all()
            report["stale_pending_invoices"] = [
                {"invoice_id": str(row[0]), "issued_at": row[1].isoformat()} for row in stale
            ]

            paid_without_tx = (
                await session.execute(
                    sa.select(BillingInvoice.id)
                    .where(BillingInvoice.status == "paid")
                    .where(
                        ~sa.exists(
                            sa.select(BillingTransaction.id).where(
                                BillingTransaction.invoice_id == BillingInvoice.id
                            )
                        )
                    )
                )
            ).all()
            report["paid_without_tx"] = [str(row[0]) for row in paid_without_tx]

        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
