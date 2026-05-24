"""Validate Telegram BotFather tokens (format + online getMe check)."""

from __future__ import annotations

import re

import httpx


class TokenValidationError(Exception):
    """Raised when a Telegram bot token is invalid."""


_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{20,}$")


def validate_token_format(token: str) -> bool:
    """Return True if *token* matches the BotFather format."""
    return bool(_TOKEN_RE.match(token))


async def validate_token_online(token: str) -> dict:
    """Call Telegram getMe API. Return bot info dict or raise TokenValidationError."""
    url = f"https://api.telegram.org/bot{token}/getMe"
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url)

    if resp.status_code != 200:
        raise TokenValidationError("Токен недействительный или отозван.")

    data = resp.json()
    if not data.get("ok"):
        raise TokenValidationError("Токен недействительный или отозван.")

    return data["result"]
