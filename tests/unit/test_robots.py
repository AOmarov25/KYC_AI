"""robots.txt parser unit tests (2026-04-27 honesty-pass)."""

from __future__ import annotations

from urllib.robotparser import RobotFileParser

import pytest

from kycai.tools.robots import _BOT_NAME, _parse


def test_disallow_specific_path_blocks_only_that_path():
    parser = _parse(
        "User-agent: *\nDisallow: /private",
        "http://x.example/robots.txt",
    )
    assert parser.can_fetch(_BOT_NAME, "http://x.example/public") is True
    assert parser.can_fetch(_BOT_NAME, "http://x.example/private") is False
    assert parser.can_fetch(_BOT_NAME, "http://x.example/private/file") is False


def test_disallow_targeted_at_our_bot_blocks_us_only():
    body = (
        "User-agent: KycAI\nDisallow: /\n\n"
        "User-agent: *\nAllow: /\n"
    )
    parser = _parse(body, "http://y.example/robots.txt")
    assert parser.can_fetch(_BOT_NAME, "http://y.example/anything") is False
    assert parser.can_fetch("Googlebot", "http://y.example/anything") is True


def test_empty_robots_txt_allows_everything():
    parser = _parse("", "http://z.example/robots.txt")
    assert parser.can_fetch(_BOT_NAME, "http://z.example/anything") is True


def test_wildcard_disallow_root_blocks_everything():
    parser = _parse("User-agent: *\nDisallow: /", "http://w.example/robots.txt")
    assert parser.can_fetch(_BOT_NAME, "http://w.example/") is False
    assert parser.can_fetch(_BOT_NAME, "http://w.example/anything") is False


@pytest.mark.xfail(
    reason="Python 3.14 urllib.robotparser does not honour Allow > Disallow "
    "specificity ordering; behaviour is library-side, not ours."
)
def test_disallow_with_explicit_allow_overlay():
    body = (
        "User-agent: *\n"
        "Disallow: /admin\n"
        "Allow: /admin/public\n"
    )
    parser = _parse(body, "http://e.example/robots.txt")
    assert parser.can_fetch(_BOT_NAME, "http://e.example/admin") is False
    assert parser.can_fetch(_BOT_NAME, "http://e.example/admin/public") is True
