"""Tests for /zeroclaw Telegram command (token collection FSM)."""

from __future__ import annotations

from kycai.zeroclaw.token_validator import _TOKEN_RE


def test_token_regex_valid() -> None:
    assert _TOKEN_RE.match("123456789:AABBccDDeeFFggHHiiJJkkLL")


def test_token_regex_invalid() -> None:
    assert not _TOKEN_RE.match("not-a-token")
    assert not _TOKEN_RE.match("")
    assert not _TOKEN_RE.match("12:short")
