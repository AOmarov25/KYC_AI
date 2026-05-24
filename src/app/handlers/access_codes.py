from __future__ import annotations

from datetime import datetime, timedelta

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.database import db
from app.services import admin_service

router = Router()
WINDOWS_KEY_EXAMPLE = "XXXXX-XXXXX-XXXXX-XXXXX-XXXXX"


@router.message(Command("code_add"))
async def code_add(message: Message):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return
    parts = (message.text or "").split()[1:]

    code = db.generate_access_code()
    rest = parts
    if parts and db.is_access_code_format(parts[0]):
        code = db.normalize_access_code(parts[0])
        rest = parts[1:]
    elif parts and not parts[0].isdigit():
        await message.answer(
            f"Формат: /code_add [код] [max_uses] [ttl_days]\n"
            f"Код как ключ Windows: <code>{WINDOWS_KEY_EXAMPLE}</code>"
        )
        return

    max_uses = int(rest[0]) if len(rest) >= 1 and rest[0].isdigit() else 1
    ttl_days = int(rest[1]) if len(rest) >= 2 and rest[1].isdigit() else 7
    expires_at = datetime.utcnow() + timedelta(days=max(1, ttl_days))

    try:
        code_id = await db.create_access_code(
            raw_code=code,
            created_by=message.from_user.id,
            max_uses=max_uses,
            expires_at=expires_at,
            metadata={"created_via": "telegram_admin"},
        )
    except ValueError:
        await message.answer(f"Код должен быть в формате: <code>{WINDOWS_KEY_EXAMPLE}</code>")
        return
    await message.answer(
        f"✅ Код готов.\n"
        f"Код: <code>{code}</code>\n"
        f"id={code_id}, max_uses={max_uses}, expires_at={expires_at.isoformat()}"
    )


@router.message(Command("code_list"))
async def code_list(message: Message):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return
    rows = await db.list_access_codes(limit=20)
    if not rows:
        await message.answer("Список кодов пуст.")
        return
    lines = ["🔐 Access codes:"]
    for row in rows:
        lines.append(
            f"• id={row['id']} status={row['status']} uses={row['current_uses']}/{row['max_uses']} "
            f"expires={row['expires_at']}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("code_revoke"))
async def code_revoke(message: Message):
    if not message.from_user or not admin_service.has_access(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer(f"Формат: /code_revoke <code>{WINDOWS_KEY_EXAMPLE}</code>")
        return
    ok = await db.revoke_access_code(parts[1].strip())
    await message.answer("✅ Код отозван" if ok else "Код не найден")
