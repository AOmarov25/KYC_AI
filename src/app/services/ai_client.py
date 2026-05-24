"""Клиент к ИИ-API (OpenAI-совместимый): текст и vision."""
import base64
import logging
from typing import Optional

from app.config import Config

logger = logging.getLogger(__name__)


async def chat(text: str, system_prompt: Optional[str] = None) -> str:
    """Отправка текста в ИИ, возврат ответа. При ошибке — строка с описанием."""
    if not Config.AI_API_KEY:
        return "Ошибка: не настроен AI_API_KEY в .env"

    try:
        from openai import AsyncOpenAI
        client = AsyncOpenAI(
            api_key=Config.AI_API_KEY,
            base_url=Config.AI_API_BASE or None,
        )
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": text})

        response = await client.chat.completions.create(
            model=Config.AI_MODEL,
            messages=messages,
            max_tokens=4000,
        )
        return (response.choices[0].message.content or "").strip()
    except Exception as e:
        logger.exception("AI chat error: %s", e)
        return f"Ошибка ИИ: {e!s}"


async def chat_vision(image_bytes: bytes, prompt: str) -> str:
    """Анализ изображения через vision-модель."""
    if not Config.AI_API_KEY:
        return "Ошибка: не настроен AI_API_KEY в .env"

    try:
        from openai import AsyncOpenAI
        client = AsyncOpenAI(
            api_key=Config.AI_API_KEY,
            base_url=Config.AI_API_BASE or None,
        )
        b64 = base64.standard_b64encode(image_bytes).decode("ascii")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                ],
            }
        ]
        response = await client.chat.completions.create(
            model=Config.AI_MODEL_VISION,
            messages=messages,
            max_tokens=2000,
        )
        return (response.choices[0].message.content or "").strip()
    except Exception as e:
        logger.exception("AI vision error: %s", e)
        return f"Ошибка ИИ: {e!s}"
