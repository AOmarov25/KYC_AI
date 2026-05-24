from app.database import db


async def get_lang(user_id: int) -> str:
    user = await db.get_user(user_id)
    return user.get("language") if user and user.get("language") else "ru"
