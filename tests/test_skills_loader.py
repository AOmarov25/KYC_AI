"""Tests for filesystem skills loader."""

from __future__ import annotations

import os
import tempfile

import pytest

from kycai.skills.loader import SkillRegistry


@pytest.fixture()
def skills_dir():
    """Create a temp dir with sample skill files."""
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "trading.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                "name: trading-analysis\n"
                "description: Analyze charts and market data\n"
                "keywords: [trading, crypto, chart, market, price]\n"
                "tier: pro\n"
                "---\n"
                "# Trading Analysis\n"
                "When user asks about prices, use technical analysis.\n"
            )
        with open(os.path.join(d, "coding.md"), "w", encoding="utf-8") as f:
            f.write(
                "---\n"
                "name: coding\n"
                "description: Python coding best practices\n"
                "keywords: [python, code, programming, debug, fix]\n"
                "tier: free\n"
                "---\n"
                "# Coding\n"
                "Help with Python code.\n"
            )
        with open(os.path.join(d, "notes.txt"), "w") as f:
            f.write("ignore me")
        yield d


def test_load_skills(skills_dir):
    registry = SkillRegistry(skills_dir)
    assert len(registry.skills) == 2
    names = {s.name for s in registry.skills}
    assert names == {"trading-analysis", "coding"}


def test_match_skills_by_keyword(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("напиши python код для парсинга")
    assert len(matched) >= 1
    assert any(s.name == "coding" for s in matched)


def test_match_skills_no_match(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("какая погода сегодня")
    assert matched == []


def test_match_skills_limit(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("crypto python chart code price trading", max_skills=1)
    assert len(matched) == 1


def test_get_skill_content(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("python code")
    assert len(matched) >= 1
    content = registry.get_content(matched[0])
    assert "# Coding" in content
    assert "Help with Python code." in content


def test_skill_tier_filtering(skills_dir):
    registry = SkillRegistry(skills_dir)
    matched = registry.match("crypto chart price", plan="free")
    assert all(s.name != "trading-analysis" for s in matched)


def test_skill_meta_fields(skills_dir):
    registry = SkillRegistry(skills_dir)
    trading = next(s for s in registry.skills if s.name == "trading-analysis")
    assert trading.tier == "pro"
    assert "chart" in trading.keywords
    assert trading.description == "Analyze charts and market data"
