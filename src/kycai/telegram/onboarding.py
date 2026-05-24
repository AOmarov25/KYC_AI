"""User onboarding FSM wizard and profile commands.

States flow (required → optional):
  waiting_display_name → waiting_birth_date
  → waiting_timezone → waiting_language → waiting_goals
  → waiting_preferences → waiting_notes → DONE

Commands:
  /start         begin wizard (or confirm setup complete)
  /skip          advance through an optional step
  /cancel        abort wizard without saving
  /profile       show saved profile
  /profile edit  rerun wizard to update profile

Handler functions are module-level so tests can import and call them directly.
"""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any

import structlog
from aiogram import Router
from aiogram.filters import Command, StateFilter
from aiogram.filters.command import CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import FSInputFile, Message

from kycai.access.codes import activate_code, is_valid_format

_log = structlog.get_logger(__name__)

# Welcome banner sent with every onboarding message. The image is
# baked into the bot image (see backend.Dockerfile COPY assets/).
# Missing asset falls back to text-only so a bad image doesn't block
# onboarding. 1 MB image, 1920×1080 — well under Telegram's 10 MB photo
# cap and 1024-char caption cap.
_WELCOME_IMAGE_PATH = Path("/app/assets/hello.png")


async def _send_welcome(message: Message, text: str) -> None:
    """Send *text* as the caption of hello.png, falling back to plain
    text if the asset is missing or Telegram rejects the photo."""
    if _WELCOME_IMAGE_PATH.is_file():
        try:
            await message.answer_photo(
                photo=FSInputFile(str(_WELCOME_IMAGE_PATH)),
                caption=text,
            )
            return
        except Exception as exc:  # noqa: BLE001
            _log.warning(
                "onboarding.welcome_photo_failed",
                error=str(exc),
                path=str(_WELCOME_IMAGE_PATH),
            )
    with suppress(Exception):
        await message.answer(text)
from kycai.profile.context import build_profile_context
from kycai.profile.service import (
    get_or_create_user,
    get_profile,
    set_onboarding_complete,
    upsert_profile,
)
from kycai.profile.validators import (
    validate_birth_date,
    validate_display_name,
    validate_goals,
    validate_language,
    validate_notes,
    validate_preferences,
    validate_timezone,
)
from kycai.telegram.trial import classify, days_phrase

_WIZARD_TTL = 86400  # seconds


class TrialOnboarding(StatesGroup):
    """FSM state: user has been asked for an access code and we're
    waiting for them to paste one. Set by ``/start`` on first contact
    (and after trial expiry); cleared on successful activation."""

    waiting_code = State()


# Copy from /opt/kyc/logic.txt — kept as module constants so tests
# can assert the exact wording and future edits are one-place changes.
_WELCOME_NO_CODE = (
    "<b>KycAI</b>\n\n"
    "Привет! Я твой ассистент для работы с данными, заметками и задачами.\n\n"
    "Я могу:\n"
    "• Ответить на вопрос\n"
    "• Помочь с кодом\n"
    "• Разобрать сложную задачу\n"
    "• Найти информацию в интернете\n\n"
    "Я умею искать по смыслу, запоминать важное и держать всё в порядке, "
    "чтобы ты не терял контекст.\n\n"
    "Введи код доступа, чтобы продолжить работу, получить его можно у админа"
)

_CODE_RETRY = "Похоже, ты ошибся с кодом доступа, попробуй еще раз"

# Static fallback when we couldn't resolve a plan — covers the
# baseline that's available to every tier.
_COMMANDS_FULL_LIST = (
    "• /ask — задать вопрос\n"
    "• /think — разобрать сложную задачу\n"
    "• /search — найти информацию в интернете\n"
    "• /status — посмотреть тариф\n"
    "• /note — работа с заметками"
)


def _commands_for_plan(plan: str) -> str:
    """Build the /start command list for *plan*.

    Free / pro / zeroclaw / enterprise / admin all see different
    rosters; we read directly from ``PLANS`` capability flags so
    adding a new tier doesn't require touching this function. Cloud
    and micro lines appear only for tiers in
    :data:`kycai.cloud.provisioning.ELIGIBLE_TIERS` — non-admin
    users never see them mentioned because they aren't in the list.
    """
    from kycai.cloud.provisioning import is_eligible
    from kycai.config.plans import PLANS, DEFAULT_PLAN, has_research

    cfg = PLANS.get(plan, PLANS[DEFAULT_PLAN])
    lines: list[str] = ["• /ask — задать вопрос"]
    if cfg.get("can_use_coder"):
        lines.append("• /code — помощь с кодом")
    lines.append("• /think — разобрать сложную задачу")
    lines.append("• /search — найти информацию в интернете")
    if has_research(plan):
        lines.append("• /research — глубокое исследование с планом и отчётом")
    lines.append("• /status — посмотреть тариф")
    if cfg.get("vault", {}).get("crud"):
        lines.append("• /note — работа с заметками")
    lines.append("• /memory — твои предпочтения для ИИ")
    lines.append("• /chats /chat — несколько диалогов с разной памятью")
    lines.append("• /projects /project — папки для чатов с изолированным контекстом")
    lines.append("• /context — context prompt для чата / проекта")
    if is_eligible(plan):
        lines.append("• /cloud — личное шифрованное хранилище 2 GB")
        lines.append(
            "• /micro — изолированная sandbox-среда для запуска кода"
        )
    lines.append("• /manual — мои возможности")
    return "\n".join(lines)


def _welcome_active(days_left: int, plan: str = "enterprise") -> str:
    return (
        "<b>KycAI</b>\n\n"
        "Привет! Я твой ассистент для работы с данными, заметками и задачами.\n\n"
        f"После активации у тебя осталось <b>{days_phrase(days_left)}</b> "
        "Enterprise — можно пользоваться всеми возможностями без ограничений.\n\n"
        "Команды:\n"
        f"{_commands_for_plan(plan)}\n\n"
        "Можно писать как обычно — я сам пойму, что нужно.\n\n"
        "Я умею искать по смыслу, запоминать важное и держать всё в порядке, "
        "чтобы ты не терял контекст.\n\n"
        "Начнем работу?"
    )


def _welcome_just_activated(days_left: int, plan: str = "enterprise") -> str:
    return (
        "Доступ получен!\n\n"
        f"После активации у тебя есть <b>{days_phrase(days_left)}</b> Enterprise — "
        "можно пользоваться всеми возможностями без ограничений.\n\n"
        "Команды:\n"
        f"{_commands_for_plan(plan)}\n\n"
        "Можно писать как обычно — я сам пойму, что нужно.\n\n"
        "Я умею искать по смыслу, запоминать важное и держать всё в порядке, "
        "чтобы ты не терял контекст.\n\n"
        "Начнем работу?"
    )


_RATE_LIMITED_MSG = (
    "⏱ Слишком много неверных попыток. Подожди несколько минут и попробуй снова."
)
_CODE_USED_UP_MSG = "Этот код уже исчерпан. Запроси у админа новый."
_CODE_EXPIRED_MSG = "Срок действия кода истёк. Запроси у админа новый."


# ── FSM states ────────────────────────────────────────────────────────────────


class WizardStates(StatesGroup):
    waiting_display_name = State()
    waiting_birth_date = State()
    waiting_timezone = State()
    waiting_language = State()
    waiting_goals = State()
    waiting_preferences = State()
    waiting_notes = State()


# ── Step descriptors ──────────────────────────────────────────────────────────
# Each entry: (State, field_name, required, prompt, validator | None)

_STEPS: list[tuple[State, str, bool, str, Any]] = [
    (
        WizardStates.waiting_display_name,
        "display_name",
        True,
        "Введите ваше имя или псевдоним (1-40 символов):",
        validate_display_name,
    ),
    (
        WizardStates.waiting_birth_date,
        "birth_date",
        True,
        "Дата рождения в формате ГГГГ-ММ-ДД:",
        validate_birth_date,
    ),
    (
        WizardStates.waiting_timezone,
        "timezone",
        False,
        "Часовой пояс (например Europe/Moscow) или /skip:",
        validate_timezone,
    ),
    (
        WizardStates.waiting_language,
        "language",
        False,
        "Язык ответов — ru или en — или /skip:",
        validate_language,
    ),
    (
        WizardStates.waiting_goals,
        "goals",
        False,
        "Расскажите о своих целях (до 2000 символов) или /skip:",
        validate_goals,
    ),
    (
        WizardStates.waiting_preferences,
        "preferences",
        False,
        "Настройки (например: tone=friendly, style=brief) или /skip:",
        validate_preferences,
    ),
    (
        WizardStates.waiting_notes,
        "notes",
        False,
        "Дополнительные заметки о себе или /skip:",
        validate_notes,
    ),
]


def _step_idx(state_str: str | None) -> int:
    """Return index in _STEPS matching *state_str*, or -1."""
    if state_str is None:
        return -1
    for i, (s, *_) in enumerate(_STEPS):
        if s.state == state_str:
            return i
    return -1


# ── Redis snapshot helpers ────────────────────────────────────────────────────


async def _save_snapshot(redis: Any, tid: int, data: dict[str, Any]) -> None:
    await redis.set(
        f"profile_wizard:{tid}",
        json.dumps(data, default=str),
        ex=_WIZARD_TTL,
    )


async def _clear_snapshot(redis: Any, tid: int) -> None:
    await redis.delete(f"profile_wizard:{tid}")


# ── Wizard navigation ─────────────────────────────────────────────────────────


async def _advance(
    message: Message,
    state: FSMContext,
    current_idx: int,
    session_factory: Any,
    redis: Any,
    tid: int,
) -> None:
    """Move to next step, or finalise if all steps done."""
    data = await state.get_data()
    await _save_snapshot(redis, tid, data)

    next_idx = current_idx + 1
    if next_idx < len(_STEPS):
        next_state, _, _, prompt, _ = _STEPS[next_idx]
        await state.set_state(next_state)
        await message.answer(prompt)
    else:
        await _finalize(message, state, session_factory, redis, tid)


async def _finalize(
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
    tid: int,
) -> None:
    """Persist wizard data to Postgres and mark onboarding complete."""
    raw = await state.get_data()

    field_names = (
        "display_name",
        "birth_date",
        "timezone",
        "language",
        "goals",
        "preferences",
        "notes",
    )
    data: dict[str, Any] = {k: raw[k] for k in field_names if k in raw}

    # birth_date was stored as ISO string for JSON serialisation
    if "birth_date" in data and isinstance(data["birth_date"], str):
        data["birth_date"] = date.fromisoformat(data["birth_date"])

    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        await upsert_profile(session, user.id, data)
        await set_onboarding_complete(session, user.id, True)

    await state.clear()
    await _clear_snapshot(redis, tid)
    await message.answer(
        "✅ Профиль сохранён. Можешь писать запросы.\n\n"
        "Используй /profile, чтобы посмотреть профиль."
    )


# ── /start ────────────────────────────────────────────────────────────────────


async def handle_start(
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    """/start — branching welcome.

    First contact (no access code ever redeemed) shows the short
    welcome + "enter access code" prompt and parks the user in
    ``TrialOnboarding.waiting_code``. Active-trial users see the full
    menu with remaining-days banner. Expired trials fall back to the
    waiting-code state so the user can redeem a new code.
    """
    tid: int = message.from_user.id  # type: ignore[union-attr]
    from kycai.db.queries import get_user_plan

    # Capture deep-link payload BEFORE state.clear() in branches below
    # so it survives across /start replays. Format: ``/start ref_<CODE>``.
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if payload.startswith("ref_"):
        from kycai.config import get_settings

        if get_settings().referral_enabled:
            ref_code = payload[4:].strip().upper()
            if ref_code:
                await state.update_data(pending_referral_code=ref_code)

    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        await set_onboarding_complete(session, user.id, True)
        status_obj = classify(user)
        plan = await get_user_plan(session, redis, tid)

    await _clear_snapshot(redis, tid)

    if status_obj.state == "active":
        await state.clear()
        await _send_welcome(
            message, _welcome_active(status_obj.days_left, plan=plan)
        )
        return

    if status_obj.state == "paid":
        # Paid plans (and admins) get the full menu without days-left
        # (it's a trial-only concept).
        await state.clear()
        await _send_welcome(
            message,
            "<b>KycAI</b>\n\n"
            "Привет! Я твой ассистент для работы с данными, заметками и задачами.\n\n"
            "Команды:\n"
            f"{_commands_for_plan(plan)}\n\n"
            "Можно писать как обычно — я сам пойму, что нужно.",
        )
        return

    # no_access OR expired — park in waiting_code.
    await state.set_state(TrialOnboarding.waiting_code)
    await _send_welcome(message, _WELCOME_NO_CODE)


async def handle_code_input(
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    """Handle a message while the user is parked in ``waiting_code``.

    The user could paste the code with or without dashes — the
    normaliser in ``access.codes`` handles both. Anything else
    collapses to ``invalid_format`` and the user sees the retry
    message. Rate-limiting (5 failures / 10 min) prevents brute-force
    guessing without having to involve Redis.
    """
    tid: int = message.from_user.id  # type: ignore[union-attr]
    raw = (message.text or "").strip()

    # Empty / command-like input stays in the waiting state silently.
    # /start, /cancel, /profile are caught by dedicated handlers
    # because Command(...) handlers are registered first and aiogram
    # walks them in registration order.
    if not raw or raw.startswith("/"):
        return

    fsm_data = await state.get_data()
    fallback_ref = fsm_data.get("pending_referral_code")

    async with session_factory() as session:
        result = await activate_code(
            session, redis, tid, raw, fallback_referral_code=fallback_ref
        )
        await session.commit()

    if result.ok:
        await state.clear()
        # ``days_left`` on a fresh activation is exactly trial_days.
        from kycai.config import get_settings
        from kycai.db.queries import get_user_plan

        async with session_factory() as session:
            plan = await get_user_plan(session, redis, tid)
        await _send_welcome(
            message,
            _welcome_just_activated(get_settings().trial_days, plan=plan),
        )
        return

    if result.reason == "rate_limited":
        await message.answer(_RATE_LIMITED_MSG)
        return
    if result.reason == "used_up":
        await message.answer(_CODE_USED_UP_MSG)
        return
    if result.reason in ("expired", "status_expired", "status_used", "status_revoked"):
        await message.answer(_CODE_EXPIRED_MSG)
        return
    if result.reason == "already_active" and result.trial_until is not None:
        # Race: user somehow fell into waiting_code while already
        # holding a trial. Restore the menu.
        await state.clear()
        from kycai.telegram.trial import classify  # local import avoids cycle

        from kycai.db.queries import get_user_plan

        async with session_factory() as session:
            user = await get_or_create_user(session, tid)
            status_obj = classify(user)
            plan = await get_user_plan(session, redis, tid)
        if status_obj.state == "active":
            await _send_welcome(
                message, _welcome_active(status_obj.days_left, plan=plan)
            )
        return

    # ``invalid_format`` / ``not_found`` / ``internal_error`` — retry.
    await message.answer(_CODE_RETRY)


# ── /cancel ───────────────────────────────────────────────────────────────────


async def handle_cancel(
    message: Message,
    state: FSMContext,
    redis: Any,
) -> None:
    tid: int = message.from_user.id  # type: ignore[union-attr]
    await state.clear()
    await _clear_snapshot(redis, tid)
    await message.answer(
        "Настройка отменена. Профиль не сохранён.\nОтправь /start, чтобы начать заново."
    )


# ── /skip ─────────────────────────────────────────────────────────────────────


async def handle_skip(
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    current = await state.get_state()
    idx = _step_idx(current)
    if idx == -1:
        return  # not in wizard — silent no-op

    _, _, required, prompt, _ = _STEPS[idx]
    if required:
        await message.answer(f"❌ Это поле обязательно.\n{prompt}")
        return

    tid: int = message.from_user.id  # type: ignore[union-attr]
    await _advance(message, state, idx, session_factory, redis, tid)


# ── /profile [edit] ───────────────────────────────────────────────────────────


async def handle_profile(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    tid: int = message.from_user.id  # type: ignore[union-attr]

    if command.args and command.args.strip().lower() == "edit":
        await state.clear()
        first_state, _, _, prompt, _ = _STEPS[0]
        await state.set_state(first_state)
        await message.answer("Начинаем редактирование профиля.\n\n" + prompt)
        return

    async with session_factory() as session:
        user = await get_or_create_user(session, tid)
        profile = await get_profile(session, user.id)

    if profile is None:
        await message.answer("Профиль ещё не создан. Отправь /start для настройки.")
        return

    ctx = build_profile_context(profile)
    await message.answer(f"📋 Твой профиль:\n\n{ctx}")


# ── Wizard text input (catch-all for WizardStates) ───────────────────────────


async def handle_wizard_input(
    message: Message,
    state: FSMContext,
    session_factory: Any,
    redis: Any,
) -> None:
    current = await state.get_state()
    idx = _step_idx(current)
    if idx == -1:
        return

    _, field, required, prompt, validator = _STEPS[idx]
    text = (message.text or "").strip()
    tid: int = message.from_user.id  # type: ignore[union-attr]

    value: Any
    if validator is not None:
        try:
            value = validator(text)
        except ValueError as exc:
            suffix = "" if required else " Или введи /skip"
            await message.answer(f"❌ {exc}.{suffix}\n{prompt}")
            return
    else:
        value = text

    # Store date as ISO string so it survives JSON serialisation in Redis FSM
    if field == "birth_date" and isinstance(value, date):
        value = value.isoformat()

    await state.update_data(**{field: value})
    await _advance(message, state, idx, session_factory, redis, tid)


# ── Router factory ────────────────────────────────────────────────────────────


def create_onboarding_router() -> Router:
    """Return a fresh Router with all onboarding handlers registered."""
    router = Router(name="onboarding")

    # Commands — must be registered before the state catch-all
    router.message.register(handle_start, Command("start"))
    router.message.register(handle_cancel, Command("cancel"))
    router.message.register(handle_skip, Command("skip"))
    router.message.register(handle_profile, Command("profile"))

    # Wizard text input — only fires while inside a WizardStates state
    router.message.register(handle_wizard_input, StateFilter(WizardStates))

    # Trial onboarding — captures free-text while waiting for an
    # access code. Registered AFTER command handlers so /start etc.
    # remain escape hatches out of the state.
    router.message.register(
        handle_code_input, StateFilter(TrialOnboarding.waiting_code)
    )

    return router
