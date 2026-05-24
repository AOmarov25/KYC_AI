"""Path safety tests for the Obsidian vault — Phase 8A.

Cyrillic transliteration + timestamp fallback added in the Phase 9 slug-fix
patch so Russian-language titles (target market) land on a usable slug
without the LLM having to retry with an English rewrite.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest

from kycai.vault.paths import (
    MAX_SLUG_LEN,
    VaultPathError,
    safe_note_path,
    slugify,
    vault_path_for_user,
)


_TIMESTAMP_FALLBACK_RE = re.compile(r"^note-\d{8}-\d{6}$")


# ── slugify — Latin path (no regression) ──────────────────────────────────────


def test_slugify_basic():
    assert slugify("Hello World") == "hello-world"


def test_slugify_latin_no_regression():
    assert slugify("My Note") == "my-note"


def test_slugify_collapses_repeated_dashes():
    assert slugify("hello --- world") == "hello-world"


def test_slugify_strips_leading_and_trailing_dashes():
    assert slugify("---hello---") == "hello"


def test_slugify_enforces_max_length():
    long = "a" * 200
    result = slugify(long)
    assert len(result) <= MAX_SLUG_LEN


# ── slugify — empty/whitespace still rejected ────────────────────────────────


def test_slugify_empty_raises():
    with pytest.raises(VaultPathError):
        slugify("")


def test_slugify_whitespace_only_raises():
    with pytest.raises(VaultPathError):
        slugify("   ")


# ── slugify — Cyrillic transliteration (Phase 9 fix) ─────────────────────────


def test_slugify_cyrillic_plan_na_zavtra():
    assert slugify("План на завтра") == "plan-na-zavtra"


def test_slugify_cyrillic_proekt_kycai():
    assert slugify("Проект KycAI") == "proekt-kycai"


def test_slugify_cyrillic_moj_proekt():
    # transliterate's Russian profile outputs "Moj" (not "Moi") for "Мой".
    assert slugify("Мой проект") == "moj-proekt"


def test_slugify_cyrillic_with_digits():
    assert slugify("План 2026") == "plan-2026"


def test_slugify_mixed_cyrillic_latin():
    # Mixed RU + EN transliterates the RU tokens instead of dropping them.
    assert slugify("My Заметка 2026") == "my-zametka-2026"


# ── slugify — timestamp fallback for untransliteratable input ────────────────


def _fixed_now() -> datetime:
    return datetime(2026, 4, 21, 23, 45, 17, tzinfo=timezone.utc)


def test_slugify_cjk_falls_back_to_timestamp():
    result = slugify("中文文档", _now=_fixed_now)
    assert result == "note-20260421-234517"
    assert _TIMESTAMP_FALLBACK_RE.match(result)


def test_slugify_special_chars_only_falls_back_to_timestamp():
    # Previously raised; now yields a timestamp slug so LLM tool-calling
    # succeeds on the first attempt.
    result = slugify("!!!@@@###", _now=_fixed_now)
    assert _TIMESTAMP_FALLBACK_RE.match(result)


def test_slugify_fallback_pattern_is_stable():
    # No _now override — the real clock must still produce a matching slug.
    result = slugify("!!!")
    assert _TIMESTAMP_FALLBACK_RE.match(result), f"unexpected fallback: {result!r}"


# ── vault_path_for_user ───────────────────────────────────────────────────────


def test_vault_path_for_user_creates_directory(tmp_path):
    result = vault_path_for_user(tmp_path, 12345)
    assert result.exists()
    assert result.is_dir()
    assert result.name == "vault"
    assert result.parent.name == "12345"


def test_vault_path_for_user_is_idempotent(tmp_path):
    first = vault_path_for_user(tmp_path, 12345)
    second = vault_path_for_user(tmp_path, 12345)
    assert first == second


def test_vault_path_for_user_rejects_negative(tmp_path):
    with pytest.raises(VaultPathError):
        vault_path_for_user(tmp_path, -1)


def test_vault_path_for_user_rejects_zero(tmp_path):
    with pytest.raises(VaultPathError):
        vault_path_for_user(tmp_path, 0)


def test_vault_path_for_user_rejects_bool(tmp_path):
    # bool is a subclass of int in Python — reject explicitly so no one
    # can accidentally pass True and land on vault_path_for_user(wm, 1).
    with pytest.raises(VaultPathError):
        vault_path_for_user(tmp_path, True)  # type: ignore[arg-type]


# ── safe_note_path ────────────────────────────────────────────────────────────


def test_safe_note_path_basic(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    result = safe_note_path(vault, "my-note")
    assert result == (vault / "my-note.md").resolve()


def test_safe_note_path_empty_slug_raises(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    with pytest.raises(VaultPathError):
        safe_note_path(vault, "")


@pytest.mark.parametrize(
    "bad_slug",
    [
        "../escape",
        "../../etc/passwd",
        "normal/subfolder",
        "back\\slash",
        "null\x00byte",
        "new\nline",
        "carriage\rreturn",
    ],
)
def test_safe_note_path_rejects_dangerous_slugs(tmp_path, bad_slug):
    vault = tmp_path / "vault"
    vault.mkdir()
    with pytest.raises(VaultPathError):
        safe_note_path(vault, bad_slug)


def test_safe_note_path_rejects_oversize_slug(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    with pytest.raises(VaultPathError):
        safe_note_path(vault, "a" * (MAX_SLUG_LEN + 1))


def test_safe_note_path_does_not_follow_symlink_escape(tmp_path):
    """A symlink in vault pointing outside must not be resolvable as a note."""
    vault = tmp_path / "vault"
    vault.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("classified")

    # Plant a symlink inside vault pointing outside.
    link = vault / "escape.md"
    try:
        link.symlink_to(outside / "secret.md")
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable on this platform")

    # Requesting a fresh slug must still land inside the *resolved* vault
    # and ignore the symlink that was planted.
    result = safe_note_path(vault, "other-note")
    assert result.parent == vault.resolve()
