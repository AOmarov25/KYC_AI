"""Telegram referral commands: /referral, /invite, /ref.

All three commands are gated by ``settings.referral_enabled``. When the
flag is off (default) every command answers with the same "отключена"
stub so the surface is fully hidden from users while the underlying
schema, services, and beta-bot bridge stay intact for re-enablement.
"""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from kycai.config import get_settings
from kycai.profile.service import get_or_create_user
from kycai.referrals.service import ReferralService


def _format_referral_message(
    code: str, pending: int, qualified: int, reward_days_total: int
) -> str:
    return (
        "<b>🤝 Реферальная программа</b>\n\n"
        f"Код: <code>{code}</code>\n"
        f"Ссылка: <code>/start ref_{code}</code>\n"
        f"Pending: <b>{pending}</b>\n"
        f"Qualified: <b>{qualified}</b>\n"
        f"Бонус-дней начислено: <b>{reward_days_total}</b>"
    )


def create_referral_router() -> Router:
    router = Router(name="referral")

    @router.message(Command("referral"))
    async def referral_handler(message: Message, session_factory) -> None:
        settings = get_settings()
        if not settings.referral_enabled:
            await message.answer("Реферальная программа пока отключена.")
            return
        tid = message.from_user.id  # type: ignore[union-attr]
        svc = ReferralService()
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            summary = await svc.get_summary(session, user)
            await session.commit()

        await message.answer(
            _format_referral_message(
                summary.code,
                summary.pending,
                summary.qualified,
                summary.reward_days_total,
            )
        )

    @router.message(Command("invite"))
    async def invite_handler(message: Message, session_factory) -> None:
        settings = get_settings()
        if not settings.referral_enabled:
            await message.answer("Реферальная программа пока отключена.")
            return
        tid = message.from_user.id  # type: ignore[union-attr]
        svc = ReferralService()
        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            code = await svc.ensure_referral_code(session, user)
            await session.commit()
        await message.answer(f"Поделись ссылкой: <code>/start ref_{code}</code>")

    @router.message(Command("ref"))
    async def ref_handler(
        message: Message,
        command: CommandObject,
        state: FSMContext,
        session_factory,
    ) -> None:
        """Apply a referral code on the spot, or stash it for later.

        Accepts the code as the single command arg: ``/ref ABC123XYZ``.
        Three branches:

        * User is new (no User row, or never activated a trial) →
          stash on FSM as ``pending_referral_code`` so ``activate_code``
          will pick it up at redemption time.
        * User is active → apply immediately via ``ReferralService``.
        * Anything else (already-applied / self / unknown code) →
          surface a readable error.
        """
        settings = get_settings()
        if not settings.referral_enabled:
            await message.answer("Реферальная программа пока отключена.")
            return
        raw = (command.args or "").strip().upper()
        if not raw:
            await message.answer(
                "Формат: <code>/ref CODE</code>\n"
                "Где CODE — реферальный код, который тебе прислали."
            )
            return

        tid = message.from_user.id  # type: ignore[union-attr]
        svc = ReferralService()

        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            # Apply right away if the user already exists in our trial
            # table — otherwise we'd silently drop the code.
            if user.trial_expires_at is None:
                # User is parked at /start without a redeemed access
                # code. Stash on FSM so the next access-code
                # redemption picks it up. No DB write here.
                await state.update_data(pending_referral_code=raw)
                await session.rollback()
                await message.answer(
                    f"Реферальный код <code>{raw}</code> запомнен. "
                    "Бонусы применятся, как только активируешь access-код."
                )
                return

            try:
                await svc.apply_code(session, user, raw)
                await session.commit()
            except ValueError as exc:
                await session.rollback()
                reason = str(exc)
                if reason == "referral already applied":
                    await message.answer("Реферальный код уже применён ранее.")
                elif reason == "self referral is not allowed":
                    await message.answer("Нельзя применить собственный код.")
                elif reason == "invalid referral code":
                    await message.answer(
                        f"Код <code>{raw}</code> не найден. Проверь и попробуй ещё раз."
                    )
                else:
                    await message.answer(f"Не удалось применить код: {reason}")
                return

        await message.answer(f"✅ Реферальный код <code>{raw}</code> применён.")

    return router
