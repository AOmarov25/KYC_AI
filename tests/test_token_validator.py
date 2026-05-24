"""Tests for Telegram bot token validation."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from kycai.zeroclaw.token_validator import (
    TokenValidationError,
    validate_token_format,
    validate_token_online,
)


def test_valid_token_format() -> None:
    assert validate_token_format("123456789:AABBccDDeeFFggHHiiJJkkLL") is True


def test_invalid_token_missing_colon() -> None:
    assert validate_token_format("123456789AABBccDD") is False


def test_invalid_token_empty() -> None:
    assert validate_token_format("") is False


def test_invalid_token_short_id() -> None:
    assert validate_token_format("12:AABBcc") is False


@pytest.mark.asyncio
async def test_validate_online_success() -> None:
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "ok": True,
        "result": {"id": 123, "is_bot": True, "username": "test_bot"},
    }
    with patch("httpx.AsyncClient.get", return_value=mock_resp):
        info = await validate_token_online("123456789:AABBccDDeeFF")
        assert info["username"] == "test_bot"


@pytest.mark.asyncio
async def test_validate_online_invalid_token() -> None:
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.json.return_value = {"ok": False, "description": "Unauthorized"}
    with (
        patch("httpx.AsyncClient.get", return_value=mock_resp),
        pytest.raises(TokenValidationError, match="недействительный"),
    ):
        await validate_token_online("000000:INVALID")
