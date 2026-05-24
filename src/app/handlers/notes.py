from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.database.db import create_note, get_note, list_notes, get_user

router = Router()


@router.message(Command("notes"))
async def notes_help(message: Message):
    await message.answer(
        "📝 Notes:\n"
        "• /note_new <title> | <text>\n"
        "• /note_list\n"
        "• /note_open <id>"
    )


@router.message(Command("note_new"))
async def note_new(message: Message):
    if not message.from_user or not message.text:
        return

    user = await get_user(message.from_user.id)
    if not user:
        await message.answer("Сначала отправьте /start")
        return

    payload = message.text.split(maxsplit=1)
    if len(payload) < 2 or "|" not in payload[1]:
        await message.answer("Формат: /note_new <заголовок> | <текст>")
        return

    title, body = [x.strip() for x in payload[1].split("|", 1)]
    if not title or not body:
        await message.answer("Заголовок и текст заметки обязательны.")
        return

    note = await create_note(message.from_user.id, title, body)
    await message.answer(f"✅ Заметка сохранена: #{note['id']} — {note['title']}")


@router.message(Command("note_list"))
async def note_list(message: Message):
    if not message.from_user:
        return
    notes = await list_notes(message.from_user.id, limit=20)
    if not notes:
        await message.answer("Заметок пока нет. Создайте первую: /note_new <заголовок> | <текст>")
        return

    lines = ["🗂 Ваши заметки:"]
    for n in notes:
        preview = (n["body"] or "").replace("\n", " ")[:70]
        lines.append(f"• #{n['id']} <b>{n['title']}</b> — {preview}")
    await message.answer("\n".join(lines))


@router.message(Command("note_open"))
async def note_open(message: Message):
    if not message.from_user or not message.text:
        return

    payload = message.text.split(maxsplit=1)
    if len(payload) < 2:
        await message.answer("Формат: /note_open <id>")
        return

    try:
        note_id = int(payload[1].strip())
    except ValueError:
        await message.answer("ID должен быть числом.")
        return

    note = await get_note(message.from_user.id, note_id)
    if not note:
        await message.answer("Заметка не найдена.")
        return

    await message.answer(
        f"📝 <b>{note['title']}</b> (#{note['id']})\n\n{note['body']}"
    )
