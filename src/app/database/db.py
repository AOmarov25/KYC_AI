import asyncpg
import hashlib
import json
import re
import secrets
import string
from datetime import datetime, timedelta
from app.config import Config
from app.database.transaction_types import (
    TX_ADMIN_ADJUSTMENT,
    TX_DEPOSIT,
    TX_REFERRAL_BONUS,
)
from app.utils.datetime_format import format_datetime as _fmt_dt

pool: asyncpg.Pool | None = None
ACCESS_CODE_PATTERN = re.compile(r"^[A-Z0-9]{5}(?:-[A-Z0-9]{5}){4}$")
ACCESS_CODE_ALPHABET = string.ascii_uppercase + string.digits


# ================= INTERNAL =================

def _ensure_pool():
    if pool is None:
        raise RuntimeError("Database pool is not initialized. Call init_db() first.")


# ================= INIT =================

async def init_db():
    global pool
    pool = await asyncpg.create_pool(Config.DATABASE_URL)

    async with pool.acquire() as conn:

        # --- USERS ---
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id BIGINT PRIMARY KEY,
            username TEXT,
            language TEXT,
            timezone TEXT,
            subscription TEXT DEFAULT 'free', -- оставляем для совместимости
            subscription_until TIMESTAMP NULL,
            balance NUMERIC DEFAULT 0 CHECK (balance >= 0),
            banned BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # если колонка subscription_until не существует — добавим
        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS subscription_until TIMESTAMP NULL;
        """)
        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS closed_test_expires_at TIMESTAMP NULL;
        """)

        # --- TRANSACTIONS ---
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY,
            user_id BIGINT,
            amount NUMERIC,
            type TEXT,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # --- ADMIN LOGS ---
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS admin_logs (
            id SERIAL PRIMARY KEY,
            admin_id BIGINT,
            action TEXT,
            target_user BIGINT,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        # --- INDEXES ---
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_users_created_at
        ON users(created_at);
        """)

        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_users_username
        ON users(username);
        """)

        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_users_banned
        ON users(banned);
        """)

        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS referrer_id BIGINT NULL;
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_users_referrer_id
        ON users(referrer_id);
        """)

        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS notifications_enabled BOOLEAN DEFAULT TRUE;
        """)
        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS notifications_balance BOOLEAN DEFAULT TRUE;
        """)
        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS notifications_premium BOOLEAN DEFAULT TRUE;
        """)
        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS notifications_promo BOOLEAN DEFAULT TRUE;
        """)

        await conn.execute("""
        ALTER TABLE users
        ADD COLUMN IF NOT EXISTS last_active_at TIMESTAMP NULL;
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_users_last_active_at
        ON users(last_active_at);
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS broadcast_templates (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS broadcast_runs (
            id SERIAL PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'pending',
            broadcast_text TEXT NOT NULL,
            created_by BIGINT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW(),
            last_index INT DEFAULT 0,
            total_users INT DEFAULT 0,
            sent_count INT DEFAULT 0,
            failed_count INT DEFAULT 0,
            blocked_count INT DEFAULT 0
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_broadcast_runs_status
        ON broadcast_runs(status);
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_broadcasts (
            id SERIAL PRIMARY KEY,
            admin_id BIGINT NOT NULL,
            broadcast_text TEXT NOT NULL,
            run_at TIMESTAMP NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_scheduled_broadcasts_run_at
        ON scheduled_broadcasts(run_at) WHERE status = 'pending';
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS ai_requests (
            id SERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            request_type TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_ai_requests_created_at
        ON ai_requests(created_at);
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS notes (
            id SERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW()
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_notes_user_id_created_at
        ON notes(user_id, created_at DESC);
        """)

        await conn.execute("""
        CREATE TABLE IF NOT EXISTS access_codes (
            id SERIAL PRIMARY KEY,
            code_hash TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            max_uses INT NOT NULL DEFAULT 1,
            current_uses INT NOT NULL DEFAULT 0,
            expires_at TIMESTAMP NULL,
            created_by BIGINT NULL,
            created_at TIMESTAMP DEFAULT NOW(),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_access_codes_status
        ON access_codes(status);
        """)
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS access_grants (
            user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            access_code_id INT NULL REFERENCES access_codes(id) ON DELETE SET NULL,
            granted_at TIMESTAMP DEFAULT NOW()
        );
        """)
        await conn.execute("""
        CREATE TABLE IF NOT EXISTS access_code_attempts (
            id SERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            success BOOLEAN NOT NULL,
            reason TEXT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        );
        """)
        await conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_access_attempts_user_created_at
        ON access_code_attempts(user_id, created_at DESC);
        """)


# ================= BASIC USERS =================

async def create_user(
    user_id: int,
    username: str,
    referrer_id: int | None = None
) -> bool:
    """Создаёт пользователя. Возвращает True, если пользователь был создан впервые."""
    _ensure_pool()
    async with pool.acquire() as conn:
        if referrer_id is not None and referrer_id == user_id:
            referrer_id = None
        row = await conn.fetchrow("""
            INSERT INTO users (id, username, referrer_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (id) DO NOTHING
            RETURNING id
        """, user_id, username, referrer_id)
        return row is not None


async def get_user(user_id: int):
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE id=$1",
            user_id
        )

        if not row:
            return None

        user = dict(row)

        # ---- ДИНАМИЧЕСКИЙ СТАТУС ПОДПИСКИ ----
        now = datetime.utcnow()

        if (
            user.get("subscription") == "enterprise"
            and user.get("closed_test_expires_at")
            and user["closed_test_expires_at"] > now
        ):
            user["subscription"] = "enterprise"
        elif user.get("subscription_until") and user["subscription_until"] > now:
            user["subscription"] = "premium"
        else:
            user["subscription"] = "free"

        return user


async def update_language(user_id: int, language: str):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET language=$1 WHERE id=$2",
            language,
            user_id
        )


async def update_timezone(user_id: int, timezone: str):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET timezone=$1 WHERE id=$2",
            timezone,
            user_id
        )


async def update_notifications_enabled(user_id: int, enabled: bool):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET notifications_enabled=$1 WHERE id=$2",
            enabled,
            user_id
        )


NOTIFICATION_KEYS = ("balance", "premium", "promo")


async def update_notification_setting(user_id: int, key: str, enabled: bool):
    """key: balance, premium, promo."""
    if key not in NOTIFICATION_KEYS:
        return
    col = f"notifications_{key}"
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            f"UPDATE users SET {col}=$1 WHERE id=$2",
            enabled,
            user_id
        )


# ================= SUBSCRIPTION =================

async def grant_premium_days(user_id: int, days: int) -> bool:
    _ensure_pool()

    async with pool.acquire() as conn:
        async with conn.transaction():

            row = await conn.fetchrow(
                "SELECT subscription_until FROM users WHERE id=$1",
                user_id
            )

            if not row:
                return False

            now = datetime.utcnow()

            if row["subscription_until"] and row["subscription_until"] > now:
                new_date = row["subscription_until"] + timedelta(days=days)
            else:
                new_date = now + timedelta(days=days)

            await conn.execute(
                "UPDATE users SET subscription_until=$1 WHERE id=$2",
                new_date,
                user_id
            )

    return True


# ================= BALANCE =================

async def adjust_balance_with_log(
    admin_id: int,
    user_id: int,
    amount: float
):
    _ensure_pool()

    async with pool.acquire() as conn:
        async with conn.transaction():

            row = await conn.fetchrow(
                "SELECT balance FROM users WHERE id=$1",
                user_id
            )

            if not row:
                return False

            new_balance = row["balance"] + amount

            if new_balance < 0:
                return False

            await conn.execute(
                "UPDATE users SET balance=$1 WHERE id=$2",
                new_balance,
                user_id
            )

            await conn.execute("""
                INSERT INTO transactions (user_id, amount, type)
                VALUES ($1, $2, $3)
            """, user_id, amount, TX_ADMIN_ADJUSTMENT)

            await conn.execute("""
                INSERT INTO admin_logs (admin_id, action, target_user)
                VALUES ($1, $2, $3)
            """, admin_id, "balance_update", user_id)

    return True


async def add_referral_bonus(referrer_id: int, amount: float, referred_user_id: int) -> bool:
    """Начисляет бонус пригласившему и пишет транзакцию."""
    _ensure_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT balance FROM users WHERE id=$1",
                referrer_id
            )
            if not row:
                return False
            new_balance = row["balance"] + amount
            await conn.execute(
                "UPDATE users SET balance=$1 WHERE id=$2",
                new_balance,
                referrer_id
            )
            await conn.execute("""
                INSERT INTO transactions (user_id, amount, type)
                VALUES ($1, $2, $3)
            """, referrer_id, amount, TX_REFERRAL_BONUS)
    return True


async def count_referrals(user_id: int) -> int:
    """Количество приглашённых пользователей."""
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT COUNT(*) AS c FROM users WHERE referrer_id=$1",
            user_id
        )
        return row["c"] if row else 0


# ================= ADMIN =================

async def set_ban(user_id: int, value: bool):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET banned=$1 WHERE id=$2",
            value,
            user_id
        )


async def log_admin_action(admin_id: int, action: str, target_user: int | None):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            INSERT INTO admin_logs (admin_id, action, target_user)
            VALUES ($1, $2, $3)
        """, admin_id, action, target_user)


async def update_last_active(user_id: int):
    """Обновить last_active_at для пользователя (для DAU/аналитики)."""
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE users SET last_active_at = NOW() WHERE id = $1",
            user_id,
        )


async def get_dau_count() -> int:
    """Активные пользователи за сегодня (UTC) по last_active_at."""
    _ensure_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval("""
            SELECT COUNT(*) FROM users
            WHERE last_active_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC')
        """)
        return int(n) if n is not None else 0


async def get_wau_count() -> int:
    """Активные пользователи за последние 7 дней по last_active_at."""
    _ensure_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval("""
            SELECT COUNT(DISTINCT id) FROM users
            WHERE last_active_at >= NOW() AT TIME ZONE 'UTC' - INTERVAL '7 days'
        """)
        return int(n) if n is not None else 0


async def get_mau_count() -> int:
    """Активные пользователи за последние 30 дней по last_active_at."""
    _ensure_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval("""
            SELECT COUNT(DISTINCT id) FROM users
            WHERE last_active_at >= NOW() AT TIME ZONE 'UTC' - INTERVAL '30 days'
        """)
        return int(n) if n is not None else 0


async def get_all_users():
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id FROM users
            WHERE banned = FALSE
        """)
        return [r["id"] for r in rows]


async def get_broadcast_templates():
    """Список шаблонов рассылки: id, name, body."""
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, name, body FROM broadcast_templates ORDER BY id"
        )
        return [dict(r) for r in rows]


async def get_broadcast_template(template_id: int):
    """Один шаблон по id."""
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, body FROM broadcast_templates WHERE id = $1",
            template_id,
        )
        return dict(row) if row else None


async def add_broadcast_template(name: str, body: str):
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO broadcast_templates (name, body) VALUES ($1, $2)",
            name,
            body,
        )


async def update_broadcast_template(template_id: int, name: str, body: str) -> bool:
    _ensure_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "UPDATE broadcast_templates SET name = $1, body = $2 WHERE id = $3",
            name,
            body,
            template_id,
        )
        return result == "UPDATE 1"


async def delete_broadcast_template(template_id: int) -> bool:
    _ensure_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM broadcast_templates WHERE id = $1",
            template_id,
        )
        return result == "DELETE 1"


async def count_users_for_promo_broadcast() -> int:
    """Число пользователей, которым уйдёт рассылка (не бан, включены рассылки)."""
    _ensure_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval("""
            SELECT COUNT(*) FROM users
            WHERE banned = FALSE
              AND (notifications_enabled IS NULL OR notifications_enabled = TRUE)
              AND (notifications_promo IS NULL OR notifications_promo = TRUE)
        """)
        return int(n) if n is not None else 0


# ================= BROADCAST RUNS (idempotency) =================

BROADCAST_STATUS_PENDING = "pending"
BROADCAST_STATUS_RUNNING = "running"
BROADCAST_STATUS_PAUSED = "paused"
BROADCAST_STATUS_DONE = "done"
BROADCAST_STATUS_FAILED = "failed"
BROADCAST_STATUS_STOPPED = "stopped"


async def create_broadcast_run(created_by: int, broadcast_text: str) -> int:
    """Создать запись рассылки, вернуть run_id."""
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO broadcast_runs (status, broadcast_text, created_by, total_users)
            VALUES ($1, $2, $3, (SELECT COUNT(*) FROM users WHERE banned = FALSE
              AND (notifications_enabled IS NULL OR notifications_enabled = TRUE)
              AND (notifications_promo IS NULL OR notifications_promo = TRUE)))
            RETURNING id
        """, BROADCAST_STATUS_PENDING, broadcast_text, created_by)
        return row["id"]


async def get_broadcast_run(run_id: int) -> dict | None:
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM broadcast_runs WHERE id = $1",
            run_id,
        )
        return dict(row) if row else None


async def set_broadcast_run_status(run_id: int, status: str) -> None:
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE broadcast_runs SET status = $1, updated_at = NOW() WHERE id = $2",
            status,
            run_id,
        )


async def update_broadcast_run_progress(
    run_id: int,
    last_index: int,
    sent_count: int,
    failed_count: int,
    blocked_count: int,
    status: str | None = None,
) -> None:
    _ensure_pool()
    async with pool.acquire() as conn:
        if status:
            await conn.execute("""
                UPDATE broadcast_runs
                SET last_index = $1, sent_count = $2, failed_count = $3, blocked_count = $4,
                    status = $5, updated_at = NOW()
                WHERE id = $6
            """, last_index, sent_count, failed_count, blocked_count, status, run_id)
        else:
            await conn.execute("""
                UPDATE broadcast_runs
                SET last_index = $1, sent_count = $2, failed_count = $3, blocked_count = $4,
                    updated_at = NOW()
                WHERE id = $5
            """, last_index, sent_count, failed_count, blocked_count, run_id)


async def create_scheduled_broadcast(admin_id: int, broadcast_text: str, run_at: datetime) -> int:
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            INSERT INTO scheduled_broadcasts (admin_id, broadcast_text, run_at, status)
            VALUES ($1, $2, $3, 'pending')
            RETURNING id
        """, admin_id, broadcast_text, run_at)
        return row["id"]


async def get_pending_scheduled_broadcasts(now: datetime) -> list[dict]:
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, admin_id, broadcast_text, run_at
            FROM scheduled_broadcasts
            WHERE status = 'pending' AND run_at <= $1
            ORDER BY run_at
        """, now)
        return [dict(r) for r in rows]


async def set_scheduled_broadcast_done(scheduled_id: int) -> None:
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE scheduled_broadcasts SET status = 'done' WHERE id = $1",
            scheduled_id,
        )


async def claim_scheduled_broadcast(scheduled_id: int) -> dict | None:
    """Взять рассылку в работу (status pending -> done). Возвращает row при успехе."""
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("""
            UPDATE scheduled_broadcasts SET status = 'done'
            WHERE id = $1 AND status = 'pending'
            RETURNING id, admin_id, broadcast_text
        """, scheduled_id)
        return dict(row) if row else None


async def get_user_ids_for_promo_broadcast():
    """ID пользователей, которым можно слать рассылку: не забанены, включены уведомления «Рассылки»."""
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id FROM users
            WHERE banned = FALSE
              AND (notifications_enabled IS NULL OR notifications_enabled = TRUE)
              AND (notifications_promo IS NULL OR notifications_promo = TRUE)
        """)
        return [r["id"] for r in rows]


async def log_ai_request(user_id: int, request_type: str) -> None:
    """Тип: github, pdf, excel, photo."""
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO ai_requests (user_id, request_type) VALUES ($1, $2)",
            user_id,
            request_type,
        )


async def get_ai_stats_weekly() -> dict[str, int]:
    """За последние 7 дней: количество по типам github, pdf, excel, photo."""
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT request_type, COUNT(*) AS cnt
            FROM ai_requests
            WHERE created_at >= NOW() - INTERVAL '7 days'
            GROUP BY request_type
        """)
        out = {"github": 0, "pdf": 0, "excel": 0, "photo": 0}
        for r in rows:
            t = (r["request_type"] or "").lower()
            if t in out:
                out[t] = int(r["cnt"])
        return out


async def get_referral_stats(limit: int = 20):
    """Топ рефереров: referrer_id, username, referral_count, total_bonus."""
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT
                u.id AS referrer_id,
                u.username,
                (SELECT COUNT(*) FROM users u2 WHERE u2.referrer_id = u.id) AS referral_count,
                (SELECT COALESCE(SUM(t.amount), 0) FROM transactions t
                 WHERE t.user_id = u.id AND t.type = $1) AS total_bonus
            FROM users u
            WHERE u.id IN (SELECT DISTINCT referrer_id FROM users WHERE referrer_id IS NOT NULL)
            ORDER BY referral_count DESC
            LIMIT $2
        """, TX_REFERRAL_BONUS, limit)
        return [
            {
                "referrer_id": r["referrer_id"],
                "username": r["username"] or "-",
                "referral_count": r["referral_count"],
                "total_bonus": float(r["total_bonus"]) if r["total_bonus"] is not None else 0,
            }
            for r in rows
        ]


# ================= SEARCH =================

async def search_users(query: str, limit: int = 20):
    _ensure_pool()

    query = query.strip()
    if not query:
        return []

    async with pool.acquire() as conn:

        if query.isdigit():
            rows = await conn.fetch("""
                SELECT id, username, balance, banned, subscription_until
                FROM users
                WHERE id = $1
                LIMIT 1
            """, int(query))
        else:
            query = query.lstrip("@")

            rows = await conn.fetch("""
                SELECT id, username, balance, banned, subscription_until
                FROM users
                WHERE username ILIKE $1
                ORDER BY id DESC
                LIMIT $2
            """, f"%{query}%", limit)

        results = []

        for r in rows:
            user = dict(r)
            now = datetime.utcnow()

            if user.get("subscription_until") and user["subscription_until"] > now:
                user["subscription"] = "premium"
            else:
                user["subscription"] = "free"

            results.append(user)

        return results

# ================= ADMIN FILTERS =================

async def get_users_by_filter(
    filter_type: str,
    limit: int = 15,
    offset: int = 0
):
    _ensure_pool()

    async with pool.acquire() as conn:

        if filter_type == "premium":
            rows = await conn.fetch("""
                SELECT id, username, balance, banned, subscription_until
                FROM users
                WHERE subscription_until IS NOT NULL
                  AND subscription_until > NOW()
                ORDER BY id DESC
                LIMIT $1 OFFSET $2
            """, limit, offset)

        elif filter_type == "banned":
            rows = await conn.fetch("""
                SELECT id, username, balance, banned, subscription_until
                FROM users
                WHERE banned = TRUE
                ORDER BY id DESC
                LIMIT $1 OFFSET $2
            """, limit, offset)

        else:  # all
            rows = await conn.fetch("""
                SELECT id, username, balance, banned, subscription_until
                FROM users
                ORDER BY id DESC
                LIMIT $1 OFFSET $2
            """, limit, offset)

        result = []
        for r in rows:
            user = dict(r)
            if user.get("subscription_until"):
                user["subscription"] = "premium"
            else:
                user["subscription"] = "free"
            result.append(user)

        return result


async def get_users_count_by_filter(filter_type: str) -> int:
    _ensure_pool()
    async with pool.acquire() as conn:
        if filter_type == "premium":
            return await conn.fetchval("""
                SELECT COUNT(*) FROM users
                WHERE subscription_until IS NOT NULL
                  AND subscription_until > NOW()
            """) or 0
        if filter_type == "banned":
            return await conn.fetchval(
                "SELECT COUNT(*) FROM users WHERE banned = TRUE"
            ) or 0
        return await conn.fetchval("SELECT COUNT(*) FROM users") or 0
    
# ================= TRANSACTION HISTORY =================

async def get_user_transactions(user_id: int, limit: int = 20):
    _ensure_pool()

    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT amount, type, created_at
            FROM transactions
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT $2
        """, user_id, limit)

        return [dict(r) for r in rows]
    
# ================= FINANCIAL ANALYTICS =================

async def get_financial_stats():
    _ensure_pool()

    async with pool.acquire() as conn:

        today = await conn.fetchrow("""
            SELECT
                COALESCE(SUM(amount), 0) as turnover,
                COUNT(*) as transactions
            FROM transactions
            WHERE DATE(created_at) = CURRENT_DATE
        """)

        month = await conn.fetchrow("""
            SELECT
                COALESCE(SUM(amount), 0) as turnover,
                COUNT(*) as transactions
            FROM transactions
            WHERE DATE_TRUNC('month', created_at) = DATE_TRUNC('month', CURRENT_DATE)
        """)

        total = await conn.fetchrow("""
            SELECT
                COALESCE(SUM(amount), 0) as turnover,
                COUNT(*) as transactions
            FROM transactions
        """)

        premium_count = await conn.fetchval("""
            SELECT COUNT(*)
            FROM users
            WHERE subscription_until IS NOT NULL
              AND subscription_until > NOW()
        """)

        today_deposits = await conn.fetchval("""
            SELECT COALESCE(SUM(amount), 0)
            FROM transactions
            WHERE DATE(created_at) = CURRENT_DATE AND type = $1
        """, TX_DEPOSIT)

        month_deposits = await conn.fetchval("""
            SELECT COALESCE(SUM(amount), 0)
            FROM transactions
            WHERE DATE_TRUNC('month', created_at) = DATE_TRUNC('month', CURRENT_DATE)
              AND type = $1
        """, TX_DEPOSIT)

        total_deposits = await conn.fetchval("""
            SELECT COALESCE(SUM(amount), 0)
            FROM transactions
            WHERE type = $1
        """, TX_DEPOSIT)

        return {
            "today_turnover": today["turnover"],
            "today_transactions": today["transactions"],
            "month_turnover": month["turnover"],
            "month_transactions": month["transactions"],
            "total_turnover": total["turnover"],
            "total_transactions": total["transactions"],
            "today_deposits": today_deposits or 0,
            "month_deposits": month_deposits or 0,
            "total_deposits": total_deposits or 0,
            "active_premium": premium_count
        }


async def get_users_stats():
    """Пользователи за период и конверсия в premium."""
    _ensure_pool()
    async with pool.acquire() as conn:
        users_today = await conn.fetchval("""
            SELECT COUNT(*) FROM users
            WHERE created_at >= CURRENT_DATE
        """)
        users_week = await conn.fetchval("""
            SELECT COUNT(*) FROM users
            WHERE created_at >= CURRENT_DATE - INTERVAL '7 days'
        """)
        users_month = await conn.fetchval("""
            SELECT COUNT(*) FROM users
            WHERE created_at >= CURRENT_DATE - INTERVAL '30 days'
        """)
        total_users = await conn.fetchval("SELECT COUNT(*) FROM users")
        premium_count = await conn.fetchval("""
            SELECT COUNT(*)
            FROM users
            WHERE subscription_until IS NOT NULL
              AND subscription_until > NOW()
        """)
    return {
        "users_today": users_today or 0,
        "users_week": users_week or 0,
        "users_month": users_month or 0,
        "total_users": total_users or 0,
        "active_premium": premium_count or 0,
        "conversion": round(100 * (premium_count or 0) / (total_users or 1), 1),
    }


async def get_admin_logs(limit: int = 50, target_user_id: int | None = None):
    """Последние записи admin_logs, опционально по пользователю."""
    _ensure_pool()
    async with pool.acquire() as conn:
        if target_user_id is not None:
            rows = await conn.fetch("""
                SELECT id, admin_id, action, target_user, created_at
                FROM admin_logs
                WHERE target_user = $1
                ORDER BY created_at DESC
                LIMIT $2
            """, target_user_id, limit)
        else:
            rows = await conn.fetch("""
                SELECT id, admin_id, action, target_user, created_at
                FROM admin_logs
                ORDER BY created_at DESC
                LIMIT $1
            """, limit)
        return [dict(r) for r in rows]


async def get_all_users_export():
    """Все пользователи для экспорта CSV: id, username, balance, subscription, created_at."""
    _ensure_pool()
    now = datetime.utcnow()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, username, balance, subscription_until, created_at
            FROM users
            ORDER BY id
        """)
    result = []
    for r in rows:
        sub = "premium" if r["subscription_until"] and r["subscription_until"] > now else "free"
        result.append({
            "id": r["id"],
            "username": r["username"] or "",
            "balance": float(r["balance"]) if r["balance"] is not None else 0,
            "subscription": sub,
            "created_at": _fmt_dt(r["created_at"], None),
        })
    return result


async def create_note(user_id: int, title: str, body: str) -> dict:
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO notes (user_id, title, body)
            VALUES ($1, $2, $3)
            RETURNING id, user_id, title, body, created_at, updated_at
            """,
            user_id, title.strip(), body.strip(),
        )
        return dict(row)


async def list_notes(user_id: int, limit: int = 20) -> list[dict]:
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, title, body, created_at, updated_at
            FROM notes
            WHERE user_id = $1
            ORDER BY updated_at DESC
            LIMIT $2
            """,
            user_id, limit,
        )
        return [dict(r) for r in rows]


async def get_note(user_id: int, note_id: int) -> dict | None:
    _ensure_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, title, body, created_at, updated_at
            FROM notes
            WHERE user_id = $1 AND id = $2
            """,
            user_id, note_id,
        )
        return dict(row) if row else None


def normalize_access_code(raw_code: str) -> str:
    raw = (raw_code or "").strip().upper()
    if not raw:
        return ""
    compact = re.sub(r"[^A-Z0-9]+", "", raw)
    if len(compact) == 25:
        chunks = [compact[i:i + 5] for i in range(0, 25, 5)]
        return "-".join(chunks)
    return raw


def is_access_code_format(raw_code: str) -> bool:
    return bool(ACCESS_CODE_PATTERN.fullmatch(normalize_access_code(raw_code)))


def generate_access_code() -> str:
    chunks = [
        "".join(secrets.choice(ACCESS_CODE_ALPHABET) for _ in range(5))
        for _ in range(5)
    ]
    return "-".join(chunks)


def _hash_access_code(raw_code: str) -> str:
    normalized = normalize_access_code(raw_code)
    return hashlib.sha256(f"{Config.ACCESS_CODE_SALT}:{normalized}".encode("utf-8")).hexdigest()


async def has_closed_test_access(user_id: int) -> bool:
    return (await get_closed_test_access_status(user_id)) == "active"


async def get_closed_test_access_status(user_id: int) -> str:
    """Return user state in closed-test: active | need_code | expired."""
    _ensure_pool()
    if user_id in Config.ADMIN_IDS:
        return "active"

    now = datetime.utcnow()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT u.closed_test_expires_at, g.user_id IS NOT NULL AS has_grant
            FROM users u
            LEFT JOIN access_grants g ON g.user_id = u.id
            WHERE u.id=$1
            """,
            user_id,
        )
        if not row or not row["has_grant"]:
            return "need_code"

        expires_at = row["closed_test_expires_at"]
        if expires_at is None or expires_at > now:
            return "active"

        await conn.execute(
            """
            UPDATE users
            SET subscription='free',
                subscription_until=NULL,
                banned=TRUE
            WHERE id=$1
            """,
            user_id,
        )
        return "expired"


async def log_access_attempt(user_id: int, success: bool, reason: str | None) -> None:
    _ensure_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO access_code_attempts (user_id, success, reason)
            VALUES ($1, $2, $3)
            """,
            user_id,
            success,
            reason,
        )


async def is_rate_limited_access_attempt(user_id: int) -> bool:
    _ensure_pool()
    window_start = datetime.utcnow() - timedelta(minutes=Config.ACCESS_CODE_ATTEMPTS_WINDOW_MIN)
    async with pool.acquire() as conn:
        attempts = await conn.fetchval(
            """
            SELECT COUNT(*)
            FROM access_code_attempts
            WHERE user_id=$1 AND created_at >= $2
            """,
            user_id,
            window_start,
        )
        return int(attempts or 0) >= Config.ACCESS_CODE_ATTEMPTS_LIMIT


async def create_access_code(
    raw_code: str,
    created_by: int | None,
    max_uses: int = 1,
    expires_at: datetime | None = None,
    metadata: dict | None = None,
) -> int:
    _ensure_pool()
    if not is_access_code_format(raw_code):
        raise ValueError("invalid_access_code_format")
    code_hash = _hash_access_code(raw_code)
    meta_raw = json.dumps(metadata or {})
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO access_codes (code_hash, status, max_uses, expires_at, created_by, metadata)
            VALUES ($1, 'active', $2, $3, $4, $5::jsonb)
            ON CONFLICT (code_hash) DO UPDATE SET
                status='active',
                max_uses=EXCLUDED.max_uses,
                expires_at=EXCLUDED.expires_at,
                metadata=EXCLUDED.metadata
            RETURNING id
            """,
            code_hash,
            max(1, max_uses),
            expires_at,
            created_by,
            meta_raw,
        )
        return int(row["id"])


async def list_access_codes(limit: int = 20) -> list[dict]:
    _ensure_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, status, max_uses, current_uses, expires_at, created_by, created_at, metadata
            FROM access_codes
            ORDER BY created_at DESC
            LIMIT $1
            """,
            max(1, min(limit, 100)),
        )
        return [dict(r) for r in rows]


async def revoke_access_code(raw_code: str) -> bool:
    _ensure_pool()
    if not is_access_code_format(raw_code):
        return False
    code_hash = _hash_access_code(raw_code)
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE access_codes
            SET status='revoked'
            WHERE code_hash=$1
            """,
            code_hash,
        )
        updated = int(result.split()[-1])
        return updated > 0


async def activate_closed_test_access(user_id: int, raw_code: str) -> tuple[bool, str]:
    """Validate access code and grant closed-test access idempotently."""
    _ensure_pool()
    if user_id in Config.ADMIN_IDS:
        await log_access_attempt(user_id, True, "admin_exempt")
        return True, "admin_exempt"

    state = await get_closed_test_access_status(user_id)
    if state == "active":
        await log_access_attempt(user_id, True, "already_granted")
        return True, "already_granted"
    if state == "expired":
        await log_access_attempt(user_id, False, "trial_expired")
        return False, "trial_expired"

    if await is_rate_limited_access_attempt(user_id):
        await log_access_attempt(user_id, False, "rate_limited")
        return False, "rate_limited"
    if not is_access_code_format(raw_code):
        await log_access_attempt(user_id, False, "invalid_format")
        return False, "invalid_format"

    code_hash = _hash_access_code(raw_code)
    now = datetime.utcnow()
    result_ok = False
    reason = "not_found"
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT id, status, max_uses, current_uses, expires_at
                FROM access_codes
                WHERE code_hash=$1
                FOR UPDATE
                """,
                code_hash,
            )
            if not row:
                reason = "not_found"
            elif row["status"] != "active":
                reason = f"status_{row['status']}"
            elif row["expires_at"] and row["expires_at"] < now:
                await conn.execute("UPDATE access_codes SET status='expired' WHERE id=$1", row["id"])
                reason = "expired"
            elif int(row["current_uses"]) >= int(row["max_uses"]):
                await conn.execute("UPDATE access_codes SET status='used' WHERE id=$1", row["id"])
                reason = "used_up"
            else:
                await conn.execute(
                    """
                    UPDATE access_codes
                    SET current_uses = current_uses + 1,
                        status = CASE WHEN current_uses + 1 >= max_uses THEN 'used' ELSE status END
                    WHERE id=$1
                    """,
                    row["id"],
                )
                await conn.execute(
                    """
                    INSERT INTO access_grants (user_id, access_code_id)
                    VALUES ($1, $2)
                    ON CONFLICT (user_id) DO NOTHING
                    """,
                    user_id,
                    row["id"],
                )
                trial_until = now + timedelta(days=3)
                await conn.execute(
                    """
                    UPDATE users
                    SET subscription='enterprise',
                        subscription_until=$1,
                        closed_test_expires_at=$1
                    WHERE id=$2
                    """,
                    trial_until,
                    user_id,
                )
                result_ok = True
                reason = "ok"
    await log_access_attempt(user_id, result_ok, reason)
    return result_ok, reason
