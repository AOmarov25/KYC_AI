"""Unit tests for optional TELEGRAM_PROXY_URL in create_bot.

We only assert on AiohttpSession.proxy attribute — no network calls are
made. create_bot is pure construction; the aiohttp session's proxy
property reflects what we passed in.
"""

from __future__ import annotations

import pytest

from kycai.config.settings import Settings
from kycai.telegram.bot import create_bot


def _mk_settings(proxy: str = "") -> Settings:
    # pydantic-settings reads env, so inject via model_construct to bypass
    # the .env pick-up and get a clean instance with only the fields we
    # care about.
    return Settings.model_construct(
        telegram_bot_token="123:test-token",
        telegram_proxy_url=proxy,
    )


def test_bot_uses_proxy_when_env_set():
    bot = create_bot(_mk_settings(proxy="http://proxy.example:7890"))
    assert bot.session.proxy == "http://proxy.example:7890"


def test_bot_works_without_proxy_env():
    bot = create_bot(_mk_settings(proxy=""))
    # Either None or absent — aiogram's default.
    assert getattr(bot.session, "proxy", None) is None


@pytest.mark.parametrize(
    "scheme",
    ["http://host:7890", "socks5://user:pass@host:1080", "socks4://host:1080"],
)
def test_bot_accepts_http_socks4_socks5(scheme: str):
    bot = create_bot(_mk_settings(proxy=scheme))
    assert bot.session.proxy == scheme
