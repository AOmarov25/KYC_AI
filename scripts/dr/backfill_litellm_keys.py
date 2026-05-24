#!/usr/bin/env python3
"""Backfill LiteLLM virtual keys for Users predating Phase 5.1 Gate 1.

Idempotent. Safe to run repeatedly — skips Users that already have a
``litellm_virtual_key_id`` set. Processes users in batches and commits per
batch so a partial run leaves consistent DB state.

Usage:
    DATABASE_URL=postgresql+asyncpg://... \\
    LITELLM_MASTER_KEY=sk-... \\
    LITELLM_PROXY_URL=http://litellm-proxy:4000/v1 \\
    python3 scripts/dr/backfill_litellm_keys.py [--batch N] [--dry-run] [--limit N]

Honours DRY_RUN=1 env var too (scripts/ convention).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

import sqlalchemy as sa

# Make `src` importable when run from repo root
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.join(REPO, "src") not in sys.path:
    sys.path.insert(0, os.path.join(REPO, "src"))

from kycai.config.settings import get_settings  # noqa: E402
from kycai.db.models import User  # noqa: E402
from kycai.db.session import build_engine, build_session_factory  # noqa: E402
from kycai.llm.tenancy import ensure_user_key  # noqa: E402

log = logging.getLogger("backfill_litellm_keys")


async def backfill(batch: int = 25, limit: int | None = None, dry_run: bool = False) -> dict:
    settings = get_settings()
    engine = build_engine(settings.database_url)
    session_factory = build_session_factory(engine)

    processed = ok = failed = skipped = 0
    try:
        async with session_factory() as session:
            stmt = (
                sa.select(User)
                .where(User.litellm_virtual_key_id.is_(None))
                .where(User.telegram_id.is_not(None))
                .order_by(User.created_at.asc())
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            result = await session.execute(stmt)
            users = result.scalars().all()

            log.info("backfill.found users=%d batch=%d dry_run=%s", len(users), batch, dry_run)

            for i, user in enumerate(users, start=1):
                processed += 1
                if dry_run:
                    log.info("dry-run skip uuid=%s telegram_id=%s", user.id, user.telegram_id)
                    skipped += 1
                    continue
                try:
                    await ensure_user_key(user, settings=settings)
                    ok += 1
                except Exception as exc:
                    failed += 1
                    log.warning(
                        "provision.failed uuid=%s telegram_id=%s err=%s",
                        user.id,
                        user.telegram_id,
                        exc,
                    )
                if i % batch == 0:
                    await session.commit()
                    log.info(
                        "commit batch=%d processed=%d ok=%d failed=%d", i, processed, ok, failed
                    )
            await session.commit()
    finally:
        await engine.dispose()

    return {"processed": processed, "ok": ok, "failed": failed, "skipped": skipped}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=25)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true", default=bool(os.environ.get("DRY_RUN")))
    args = ap.parse_args()

    stats = asyncio.run(backfill(batch=args.batch, limit=args.limit, dry_run=args.dry_run))
    log.info("backfill.done %s", stats)
    return 0 if stats["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
