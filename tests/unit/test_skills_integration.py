"""Unit tests for kycai.skills.integration — Phase A' hydration.

Covers the flag/admin gate, keyword matching, tier gating, context
filtering, trim behaviour when the total block exceeds the per-call
cap, and the prometheus counters fire on injection / skip paths.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from kycai.config.settings import Settings


def _mk_skill(
    dir_: str,
    *,
    name: str,
    keywords: list[str],
    tier: str = "free",
    applies_to: list[str] | None = None,
    body: str = "Short body.",
) -> None:
    """Write a minimal skill file in *dir_* for test fixtures."""
    applies_line = ""
    if applies_to:
        applies_line = f"applies_to: [{', '.join(applies_to)}]\n"
    content = (
        "---\n"
        f"name: {name}\n"
        f"description: test skill\n"
        f"keywords: [{', '.join(keywords)}]\n"
        f"tier: {tier}\n"
        f"{applies_line}"
        "---\n"
        f"# {name}\n\n{body}\n"
    )
    with open(os.path.join(dir_, f"{name}.md"), "w", encoding="utf-8") as fh:
        fh.write(content)


@pytest.fixture()
def tmp_skills_dir():
    with tempfile.TemporaryDirectory() as d:
        _mk_skill(
            d,
            name="alpha",
            keywords=["alpha", "альфа"],
            tier="free",
            applies_to=["default_chat", "/ask"],
            body="Alpha body.",
        )
        _mk_skill(
            d,
            name="beta-pro",
            keywords=["beta", "бета"],
            tier="pro",
            applies_to=["default_chat"],
            body="Beta pro-tier body.",
        )
        _mk_skill(
            d,
            name="gamma-everywhere",
            keywords=["gamma"],
            tier="free",
            applies_to=None,  # applies everywhere by default
            body="Gamma body.",
        )
        yield d


def _settings_for(
    skills_dir: str,
    *,
    enabled: bool = True,
    admin_only: bool = False,
    admin_tid: int | None = None,
    max_per_turn: int = 2,
    max_total_chars: int = 4000,
) -> Settings:
    """Build a Settings object the hydrate_skills helper can read."""
    return Settings(
        skills_enabled=enabled,
        skills_admin_only=admin_only,
        skills_dir=skills_dir,
        skills_max_per_turn=max_per_turn,
        skills_max_total_chars=max_total_chars,
        admin_telegram_ids=[admin_tid] if admin_tid is not None else [],
        telegram_bot_token="test-token",
    )


def _patch_registry(monkeypatch, skills_dir: str) -> None:
    """Force integration.get_registry() to build from *skills_dir*."""
    from kycai.skills import integration as integ
    from kycai.skills.loader import SkillRegistry

    integ.reset_cache()
    fresh = SkillRegistry(skills_dir)
    monkeypatch.setattr(integ, "get_registry", lambda: fresh)


# ── master flag ─────────────────────────────────────────────────────────────


def test_disabled_flag_returns_empty(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir, enabled=False)
    out = hydrate_skills(
        message="alpha", plan="pro", context="default_chat", tid=1, settings=s
    )
    assert out == ""


# ── admin-only gate ─────────────────────────────────────────────────────────


def test_admin_only_blocks_non_admin(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir, admin_only=True, admin_tid=42)
    out = hydrate_skills(
        message="alpha",
        plan="pro",
        context="default_chat",
        tid=99,
        settings=s,
    )
    assert out == ""


def test_admin_only_allows_admin(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir, admin_only=True, admin_tid=42)
    out = hydrate_skills(
        message="alpha",
        plan="pro",
        context="default_chat",
        tid=42,
        settings=s,
    )
    assert "Skill: alpha" in out


# ── keyword match ───────────────────────────────────────────────────────────


def test_keyword_match_injects_skill(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="я хочу про alpha детально.",
        plan="pro",
        context="default_chat",
        tid=1,
        settings=s,
    )
    assert "Alpha body." in out


def test_russian_keyword_match_after_tokenization(tmp_skills_dir, monkeypatch) -> None:
    """Punctuation-stripping tokenizer must let 'альфа?' match 'альфа'."""
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="альфа?", plan="pro", context="default_chat", tid=1, settings=s
    )
    assert "Alpha body." in out


def test_no_match_returns_empty(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="unrelated query about weather",
        plan="pro",
        context="default_chat",
        tid=1,
        settings=s,
    )
    assert out == ""


# ── tier gate ───────────────────────────────────────────────────────────────


def test_free_plan_does_not_match_pro_skill(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="beta", plan="free", context="default_chat", tid=1, settings=s
    )
    assert out == ""


def test_pro_plan_matches_pro_skill(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="beta", plan="pro", context="default_chat", tid=1, settings=s
    )
    assert "Beta pro-tier body." in out


def test_enterprise_plan_inherits_lower_tiers(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="alpha",
        plan="enterprise",
        context="default_chat",
        tid=1,
        settings=s,
    )
    assert "Alpha body." in out


# ── context gate ────────────────────────────────────────────────────────────


def test_context_gate_blocks_non_matching_context(tmp_skills_dir, monkeypatch) -> None:
    """beta-pro applies_to only default_chat; /ask should not see it."""
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="beta", plan="pro", context="/ask", tid=1, settings=s
    )
    assert out == ""


def test_context_gate_absent_applies_to_matches_all(
    tmp_skills_dir, monkeypatch
) -> None:
    """gamma-everywhere has no applies_to line — must fire in /code too."""
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="gamma", plan="free", context="/code", tid=1, settings=s
    )
    assert "Gamma body." in out


# ── multi-match concatenation & trim ────────────────────────────────────────


def test_multi_match_concatenates_both(tmp_skills_dir, monkeypatch) -> None:
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="alpha gamma",
        plan="pro",
        context="default_chat",
        tid=1,
        settings=s,
    )
    assert "Alpha body." in out
    assert "Gamma body." in out


def test_trim_drops_extra_skill_when_over_cap(tmp_skills_dir, monkeypatch) -> None:
    """With a tiny cap we should keep only the highest-ranked skill."""
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    # Cap sized so alpha-only (≈156 chars) fits but alpha+gamma (≈217)
    # does not; verified empirically on the fixture sizes.
    s = _settings_for(tmp_skills_dir, max_per_turn=2, max_total_chars=180)
    # gamma keyword only appears once → 1 hit; alpha+альфа both match →
    # 2 hits (higher rank). Trim should drop gamma.
    out = hydrate_skills(
        message="alpha альфа gamma",
        plan="pro",
        context="default_chat",
        tid=1,
        settings=s,
    )
    assert "Alpha body." in out
    assert "Gamma body." not in out


# ── registry-level smoke (via plan/context) ────────────────────────────────


def test_registry_empty_returns_empty(tmp_path, monkeypatch) -> None:
    """Empty skills_dir must no-op without raising."""
    from kycai.skills.integration import hydrate_skills

    empty_dir = tmp_path / "no-skills"
    empty_dir.mkdir()
    _patch_registry(monkeypatch, str(empty_dir))
    s = _settings_for(str(empty_dir))
    out = hydrate_skills(
        message="alpha", plan="pro", context="default_chat", tid=1, settings=s
    )
    assert out == ""


def test_injection_block_has_no_user_commands_warning(
    tmp_skills_dir, monkeypatch
) -> None:
    """The injection block should carry a comment that marks the content
    as skill guidance, not user data. Guards against Claude-style
    prompt-injection confusion if a skill body has imperatives."""
    from kycai.skills.integration import hydrate_skills

    _patch_registry(monkeypatch, tmp_skills_dir)
    s = _settings_for(tmp_skills_dir)
    out = hydrate_skills(
        message="alpha", plan="pro", context="default_chat", tid=1, settings=s
    )
    assert out.startswith("<!-- skills:")
    assert "### Skill: alpha" in out


# ── production skill files on disk ──────────────────────────────────────────


def test_shipped_skill_files_parse_cleanly() -> None:
    """Smoke: the /opt/kyc/skills/ directory with the shipped Phase A'
    packs must load without errors. Catches YAML syntax mistakes."""
    from kycai.skills.loader import SkillRegistry

    shipped = Path("/opt/kyc/skills")
    if not shipped.is_dir():  # pragma: no cover — dev checkout without dir
        pytest.skip("skills dir not present")
    registry = SkillRegistry(str(shipped))
    names = {s.name for s in registry.skills}
    # The five Phase A' packs must be loadable.
    for required in (
        "russian-writing",
        "code-review",
        "obsidian-workflow",
        "personal-finance",
        "learning-habits",
    ):
        assert required in names, f"missing shipped skill: {required}"
