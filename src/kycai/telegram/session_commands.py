"""Session management commands: /status, /usage."""

from __future__ import annotations

from typing import Any

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from kycai.config.plans import CATEGORY_LABELS_RU, get_plan, plan_to_tier
from kycai.db.queries import get_user_plan
from kycai.rate_limit.limiter import get_usage
from kycai.routing.auto_router_hook import TIER_MATRIX

# ── formatting helpers ────────────────────────────────────────────────────────


def _progress_bar(used: int, total: int, width: int = 20) -> str:
    """Return an ASCII progress bar string like '[████░░░░░░░░] 40%'."""
    if total <= 0:
        return f"[{'░' * width}] 0%"
    pct = min(1.0, used / total)
    filled = int(pct * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {pct * 100:.0f}%"


_PLAN_LABELS_RU: dict[str, str] = {
    "free": "Free",
    "pro": "Pro",
    "zeroclaw": "ZeroClaw",
    "enterprise": "Enterprise",
    "admin": "Admin",
}

_CATEGORY_LABELS_STATUS: dict[str, str] = {
    "chat": "💬 чат",
    "reasoning": "🧠 анализ",
    "code": "💻 код",
    "embedding": "🔗 эмбеддинги",
}


def _format_allowed_categories(tier: str) -> str:
    """Render allowed auto-routing categories for *tier* as a pretty list."""
    allowed = TIER_MATRIX.get(tier, TIER_MATRIX["free"])["allowed"]
    return ", ".join(CATEGORY_LABELS_RU.get(cat, cat) for cat in allowed)


def _format_status(
    plan: str, usage: dict[str, int], trial_days_left: int | None = None
) -> str:
    """Render /status per the user manual spec in /opt/kyc/logic.txt.

    Layout:

        📊 Статус

        Тариф: <Human-cased>
        Пробный доступ: осталось N дней/дня/день    ← only on active trial

        Лимиты:
        • RPM: <used>/<cap>
        • TPD: <used>/<cap>

        Модели:
        💬 чат
        🧠 анализ
        💻 код
        🔗 эмбеддинги

        Режим: авто — подбираю модель под задачу

        Подсказки:
        • /code — для кода
        • /think — для сложных задач
    """
    from kycai.telegram.trial import days_phrase

    cfg = get_plan(plan)
    tier = plan_to_tier(plan)
    plan_label = _PLAN_LABELS_RU.get(plan, plan.capitalize())
    rpm_cap = "∞" if cfg["rpm"] == 0 else cfg["rpm"]
    tpd_cap = "∞" if cfg["tpd"] == 0 else f"{cfg['tpd']:,}"
    tpd_used = f"{usage['tpd']:,}"

    lines: list[str] = ["📊 Статус", "", f"Тариф: {plan_label}"]
    if trial_days_left is not None:
        lines.append(f"Пробный доступ: осталось {days_phrase(trial_days_left)}")

    lines += [
        "",
        "Лимиты:",
        f"• RPM: {usage['rpm']}/{rpm_cap}",
        f"• TPD: {tpd_used}/{tpd_cap}",
        "",
        "Модели:",
    ]

    allowed = TIER_MATRIX.get(tier, TIER_MATRIX["free"])["allowed"]
    for cat in allowed:
        label = _CATEGORY_LABELS_STATUS.get(cat, CATEGORY_LABELS_RU.get(cat, cat))
        lines.append(label)

    lines += [
        "",
        "Режим: авто — подбираю модель под задачу",
        "",
        "Подсказки:",
        "• /code — для кода",
        "• /think — для сложных задач",
    ]
    return "\n".join(lines)


def _format_usage(plan: str, usage: dict[str, int]) -> str:
    cfg = get_plan(plan)
    rpm_bar = _progress_bar(usage["rpm"], cfg["rpm"])
    tpd_bar = _progress_bar(usage["tpd"], cfg["tpd"])
    lines = [
        "📈 Использование",
        f"  RPM: {rpm_bar}  ({usage['rpm']}/{cfg['rpm']})",
        f"  TPD: {tpd_bar}  ({usage['tpd']:,}/{cfg['tpd']:,})",
        f"  Сброс RPM через: {usage['rpm_ttl']} с",
        f"  Сброс TPD через: {usage['tpd_ttl'] // 3600} ч {(usage['tpd_ttl'] % 3600) // 60} мин",
    ]
    return "\n".join(lines)


# ── handlers ──────────────────────────────────────────────────────────────────


async def handle_status(message: Message, redis: Any, session_factory: Any) -> None:
    """/status — show plan limits, current usage, and trial days left if on trial."""
    import sqlalchemy as sa
    from kycai.db.models import User
    from kycai.telegram.trial import classify

    tid: int = message.from_user.id  # type: ignore[union-attr]
    usage = await get_usage(redis, tid)
    trial_days_left: int | None = None
    async with session_factory() as session:
        plan = await get_user_plan(session, redis, tid)
        user = await session.scalar(sa.select(User).where(User.telegram_id == tid))
        status_obj = classify(user)
        if status_obj.state == "active":
            trial_days_left = status_obj.days_left
    await message.answer(_format_status(plan, usage, trial_days_left=trial_days_left))


async def handle_usage(message: Message, redis: Any, session_factory: Any) -> None:
    """/usage — show usage progress bars."""
    tid: int = message.from_user.id  # type: ignore[union-attr]
    usage = await get_usage(redis, tid)
    async with session_factory() as session:
        plan = await get_user_plan(session, redis, tid)
    await message.answer(_format_usage(plan, usage))


# ── router factory ────────────────────────────────────────────────────────────


def create_session_commands_router() -> Router:
    """Return a Router with /status, /usage registered."""
    router = Router(name="session_commands")

    router.message.register(handle_status, Command("status"))
    router.message.register(handle_usage, Command("usage"))

    return router
