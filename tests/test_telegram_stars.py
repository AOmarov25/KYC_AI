"""Test Telegram Stars payment flow."""

from __future__ import annotations

from kycai.telegram.subscription import (
    PRO_STARS_PRICE,
    ZEROCLAW_STARS_PRICE,
)


def test_prices_defined():
    assert PRO_STARS_PRICE > 0
    assert ZEROCLAW_STARS_PRICE > PRO_STARS_PRICE
