"""Tests for /status and /usage output formatting (no strict emoji required)."""

from __future__ import annotations

from kycai.telegram.session_commands import _format_status, _format_usage, _progress_bar

# ── progress bar ──────────────────────────────────────────────────────────────


def test_progress_bar_empty() -> None:
    bar = _progress_bar(0, 100)
    assert "0%" in bar


def test_progress_bar_full() -> None:
    bar = _progress_bar(100, 100)
    assert "100%" in bar


def test_progress_bar_half() -> None:
    bar = _progress_bar(50, 100)
    assert "50%" in bar


def test_progress_bar_over_limit_clamped() -> None:
    bar = _progress_bar(150, 100)
    assert "100%" in bar


def test_progress_bar_zero_total() -> None:
    bar = _progress_bar(0, 0)
    assert isinstance(bar, str)


# ── format_status ─────────────────────────────────────────────────────────────


def test_format_status_contains_plan() -> None:
    usage = {"rpm": 5, "tpd": 100, "rpm_ttl": 55, "tpd_ttl": 86000}
    text = _format_status(plan="free", usage=usage)
    assert "free" in text.lower()


def test_format_status_contains_rpm() -> None:
    usage = {"rpm": 5, "tpd": 100, "rpm_ttl": 55, "tpd_ttl": 86000}
    text = _format_status(plan="free", usage=usage)
    assert "5" in text
    assert "10" in text  # rpm limit for free plan


def test_format_status_contains_routing_mode() -> None:
    text = _format_status(plan="pro", usage={"rpm": 0, "tpd": 0, "rpm_ttl": 60, "tpd_ttl": 86400})
    assert "авт" in text.lower() or "auto" in text.lower()


def _allowed_models_line(text: str) -> str:
    """Pull out the 'Доступные модели:' line so assertions ignore the hint footer."""
    for line in text.splitlines():
        if "Доступные модели" in line:
            return line.lower()
    return ""


def test_format_status_free_plan_shows_tier_and_only_chat() -> None:
    text = _format_status(
        plan="free",
        usage={"rpm": 0, "tpd": 0, "rpm_ttl": 60, "tpd_ttl": 86400},
    )
    # Free plan → free tier → only chat category surfaced in allowed-models line
    assert "free" in text.lower()
    line = _allowed_models_line(text)
    assert "chat" in line
    assert "coder" not in line
    assert "reasoning" not in line


def test_format_status_pro_plan_surfaces_all_three_categories() -> None:
    text = _format_status(
        plan="pro",
        usage={"rpm": 0, "tpd": 0, "rpm_ttl": 60, "tpd_ttl": 86400},
    )
    line = _allowed_models_line(text)
    # pro → chat_50 → chat + reasoning + code all allowed
    assert "chat" in line
    assert "reasoning" in line
    assert "coder" in line


def test_format_status_hints_about_slash_commands() -> None:
    text = _format_status(
        plan="free",
        usage={"rpm": 0, "tpd": 0, "rpm_ttl": 60, "tpd_ttl": 86400},
    )
    # Users should see the explicit-command hints
    assert "/code" in text
    assert "/think" in text


# ── format_usage ──────────────────────────────────────────────────────────────


def test_format_usage_contains_reset_info() -> None:
    text = _format_usage(plan="free", usage={"rpm": 3, "tpd": 1000, "rpm_ttl": 30, "tpd_ttl": 3600})
    # Should mention time to reset
    assert "30" in text or "3600" in text


def test_format_usage_contains_progress() -> None:
    usage = {"rpm": 10, "tpd": 25000, "rpm_ttl": 45, "tpd_ttl": 43200}
    text = _format_usage(plan="free", usage=usage)
    # Should have some kind of progress indicator
    assert "%" in text or "█" in text or "/" in text
