"""Phase 8C — 3-way merge (variant C)."""
from __future__ import annotations

from kycai.vault.merge import (
    MergeResult,
    format_conflict_summary,
    three_way_merge,
)


def test_identical_inputs_auto_merge() -> None:
    base = "a\nb\nc\n"
    r = three_way_merge(base, base, base)
    assert r.merged is True
    assert r.content == base


def test_non_overlapping_changes_auto_merge() -> None:
    base = "line 1\nline 2\nline 3\nline 4\nline 5\n"
    # user changes line 1
    user = "LINE 1\nline 2\nline 3\nline 4\nline 5\n"
    # current changes line 5
    current = "line 1\nline 2\nline 3\nline 4\nLINE 5\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "LINE 1" in r.content
    assert "LINE 5" in r.content
    assert "line 2" in r.content


def test_overlapping_changes_produce_conflict() -> None:
    base = "alpha\nbeta\ngamma\n"
    user = "alpha\nBETA_USER\ngamma\n"
    current = "alpha\nBETA_CURRENT\ngamma\n"
    r = three_way_merge(base, user, current)
    assert r.merged is False
    assert r.content == user
    assert len(r.conflict_hunks) >= 1


def test_user_only_change_applies() -> None:
    base = "a\nb\nc\n"
    user = "a\nB\nc\n"
    current = "a\nb\nc\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "B" in r.content


def test_current_only_change_applies() -> None:
    base = "a\nb\nc\n"
    user = "a\nb\nc\n"
    current = "a\nb\nZ\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "Z" in r.content


def test_append_only_user_non_overlapping() -> None:
    base = "header\nbody\n"
    user = "header\nbody\nUSER_EXTRA\n"
    current = "header_CURRENT\nbody\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "USER_EXTRA" in r.content
    assert "header_CURRENT" in r.content


def test_both_append_at_end_auto_merge() -> None:
    # Two "insert after last line" ops produce disjoint BASE ranges (both
    # [n, n) where n == len(base_lines)), so our half-open overlap check
    # correctly declares them non-conflicting. Both appends are applied.
    base = "x\ny\n"
    user = "x\ny\nUSER\n"
    current = "x\ny\nCUR\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "USER" in r.content
    assert "CUR" in r.content


def test_format_conflict_summary_empty() -> None:
    assert format_conflict_summary([]) == ""


def test_format_conflict_summary_non_empty() -> None:
    hunks = [("user line\n", "current line\n")]
    out = format_conflict_summary(hunks)
    assert "Конфликт #1" in out
    assert "user line" in out
    assert "current line" in out


def test_merge_result_factories() -> None:
    ok = MergeResult.success("hello")
    assert ok.merged is True
    assert ok.content == "hello"
    assert ok.conflict_hunks == []

    bad = MergeResult.conflict("u", [("u", "c")])
    assert bad.merged is False
    assert bad.content == "u"
    assert bad.conflict_hunks == [("u", "c")]


def test_empty_strings_do_not_crash() -> None:
    r = three_way_merge("", "", "")
    assert r.merged is True
    assert r.content == ""


def test_unicode_preserved() -> None:
    base = "Привет\nмир\n"
    user = "Привет\nMUNDO\n"
    current = "Привет\nмир\n"
    r = three_way_merge(base, user, current)
    assert r.merged is True
    assert "MUNDO" in r.content
