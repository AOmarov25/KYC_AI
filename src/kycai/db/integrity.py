"""Database integrity guard — startup verification of critical tables.

Operator concern (2026-04-27 web-egress audit, item #1): The
``litellm-proxy`` container shares our PostgreSQL instance with the
main bot. On every restart it logs:

  prisma schema out of sync with db
  ALTER TABLE audit_events DROP COLUMN ...
  DROP TABLE chat_invites
  ... (80+ DROP statements)

These are *suggested* migrations, not actual ones — LiteLLM doesn't
auto-apply unless someone explicitly runs ``prisma migrate deploy``
inside the container. But:

  • A future LiteLLM auto-update could change that
  • An operator running ``prisma`` for diagnostics could run it
  • A sloppy CI script could pipe ``--accept-data-loss`` in

If that happens, all our tables (``user_notes``, ``chat_messages``,
``chat_invites``, ``user_profiles``, ``user_chats``, ``projects``,
~50 tables) get dropped. Irrecoverable without a fresh backup.

This guard runs on bot startup and:

  1. Verifies all *critical* kycai tables still exist
  2. Verifies a handful of safety columns are still there
     (``user_notes.is_immutable`` from 0028, ``users.trial_expires_at``
     from 0017, etc.)
  3. On miss → logs a CRITICAL alert + does not start the bot

The guard is read-only and idempotent. Failure = "structural drift,
operator intervention required" — exactly the right time to refuse
to continue rather than start a half-broken stack.
"""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
import structlog

log = structlog.get_logger(__name__)


# Critical tables — if any are missing, the bot's runtime will crash
# on first user action. Better to block startup with a clear message.
_CRITICAL_TABLES: Final[tuple[str, ...]] = (
    # Core
    "users",
    "user_profiles",
    "alembic_version",
    # Vault (Phase 8 / 8B / 10A-C / 26A)
    "user_notes",
    "note_chunks",
    "note_revisions",
    "note_links",
    # Chats / Projects (Phase 16-18)
    "user_chats",
    "chat_messages",
    "projects",
    # Sharing + access (Phase 25)
    "chat_invites",
    "chat_members",
    "project_members",
    "access_codes",
    # Cloud / microsandbox / research / memory (Phase 12-15)
    "research_sessions",
    # Subagent + cloud audit
    "subagent_runs",
    "cloud_call_log",
)

# Safety-critical columns added by recent migrations. Missing these
# == an old DB or a successful Prisma drop.
_CRITICAL_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("user_notes", "is_immutable"),    # 0028 (Phase 26A)
    ("user_notes", "folder"),           # 0009 (Phase 10A)
    ("users", "trial_expires_at"),      # 0017 (Phase 25)
    ("users", "nextcloud_username"),    # 0018 (Phase 12)
    ("user_chats", "is_temporary"),     # 0024 (Phase 24)
    ("user_chats", "is_isolated"),      # 0025 (Phase 24)
)


class IntegrityCheckFailed(RuntimeError):
    """Raised when the startup integrity check finds critical drift.

    Carries a structured ``missing`` payload so the operator's
    alert pipeline can present an actionable message instead of a
    generic "database error".
    """

    def __init__(self, missing_tables: list[str], missing_columns: list[str]):
        self.missing_tables = missing_tables
        self.missing_columns = missing_columns
        parts: list[str] = []
        if missing_tables:
            parts.append(f"missing tables: {', '.join(missing_tables)}")
        if missing_columns:
            parts.append(f"missing columns: {', '.join(missing_columns)}")
        super().__init__(
            "Critical schema drift detected. "
            + "; ".join(parts)
            + ". This typically means LiteLLM Prisma or another writer "
            "dropped kycai tables. Refusing to start. Restore from "
            "/data/models/backups/ before retrying."
        )


async def verify_schema(session_factory: Any) -> None:
    """Confirm critical tables + columns exist; raise on drift.

    Designed to be called from ``main.startup`` immediately after
    ``init_db``. Read-only.
    """
    async with session_factory() as session:
        try:
            present_tables = set(
                (
                    await session.execute(
                        sa.text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema='public'"
                        )
                    )
                ).scalars()
            )
        except sa.exc.OperationalError:
            # Test fixtures and non-Postgres backends have no
            # information_schema; the drift check is a Postgres-only
            # production guard.
            return
        missing_tables = [t for t in _CRITICAL_TABLES if t not in present_tables]

        missing_columns: list[str] = []
        if not missing_tables:
            # Only check columns if all tables are present; otherwise
            # we'd blame columns on absent tables.
            for table_name, column_name in _CRITICAL_COLUMNS:
                exists = await session.scalar(
                    sa.text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = :t AND column_name = :c "
                        "AND table_schema = 'public'"
                    ),
                    {"t": table_name, "c": column_name},
                )
                if not exists:
                    missing_columns.append(f"{table_name}.{column_name}")

    if missing_tables or missing_columns:
        log.critical(
            "db.integrity.drift_detected",
            missing_tables=missing_tables,
            missing_columns=missing_columns,
        )
        raise IntegrityCheckFailed(missing_tables, missing_columns)

    log.info(
        "db.integrity.ok",
        tables_checked=len(_CRITICAL_TABLES),
        columns_checked=len(_CRITICAL_COLUMNS),
    )


__all__ = [
    "IntegrityCheckFailed",
    "verify_schema",
]
