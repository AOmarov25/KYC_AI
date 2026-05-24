"""Telegram notifications for billing events (Phase 12).

Standalone surface so :mod:`kycai.billing.tier_upgrade` can trigger a
DM to a user after a successful plan change without hard-coupling the
billing domain to aiogram. The notification path is best-effort:
failures log a warning and do not block the upgrade (the user can
always check ``/plan``).
"""

from __future__ import annotations

from typing import Any

import structlog

log = structlog.get_logger(__name__)

_PLAN_LABELS_RU: dict[str, str] = {
    "free": "Free",
    "pro": "Pro",
    "zeroclaw": "ZeroClaw",
    "enterprise": "Enterprise",
}


def _plan_label(code: str) -> str:
    return _PLAN_LABELS_RU.get(code, code)


async def notify_plan_upgraded(
    bot: Any,
    *,
    telegram_id: int,
    old_plan: str,
    new_plan: str,
) -> bool:
    """Send a DM announcing a plan change to *telegram_id*.

    Returns ``True`` if the send appeared to succeed, ``False`` on any
    failure (network, Telegram API, blocked bot, etc.). Never raises.

    *bot* is intentionally typed as ``Any`` so this module doesn't need
    to import aiogram — callers in the aiogram-aware surface (bot
    runtime) pass a real Bot; unit tests pass a mock with an async
    ``send_message`` method.
    """
    old_label = _plan_label(old_plan)
    new_label = _plan_label(new_plan)

    text = (
        f"✅ Оплата получена!\n\n"
        f"Твой план обновлён:\n"
        f"<b>{old_label} → {new_label}</b>\n\n"
        f"Новые лимиты активны немедленно.\n"
        f"Команда /plan покажет актуальное состояние."
    )

    try:
        await bot.send_message(telegram_id, text, parse_mode="HTML")
        log.info(
            "plan_upgrade_notification_sent",
            telegram_id=telegram_id,
            old_plan=old_plan,
            new_plan=new_plan,
        )
        return True
    except Exception as exc:  # noqa: BLE001 — we log and swallow by design
        log.warning(
            "plan_upgrade_notification_failed",
            telegram_id=telegram_id,
            old_plan=old_plan,
            new_plan=new_plan,
            error=str(exc),
        )
        return False
