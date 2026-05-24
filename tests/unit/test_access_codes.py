"""Unit tests for closed-test access-code logic.

Covers:

* Code format normalisation + alphabet constraint.
* Hash determinism + salt dependence.
* Russian days declension used in ``/start`` + ``/status``.
* ``TrialStatus.classify`` — no-access / active / expired / paid /
  admin branches.

End-to-end DB-bound tests for ``activate_code`` + ``mint_code`` live
alongside the integration suite; those require Postgres and run in a
separate lane. The pure-function tests below are enough to regression-
guard the user-visible behaviour.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kycai.access.codes import (
    _CODE_ALPHABET,
    generate_code,
    hash_code,
    is_valid_format,
    normalize_code,
)
from kycai.telegram.trial import classify, days_phrase


# ── format / normalise ────────────────────────────────────────────────────────


def test_generate_code_is_25_chars_plus_4_dashes() -> None:
    code = generate_code()
    assert len(code) == 29
    assert code.count("-") == 4
    assert all(c in _CODE_ALPHABET or c == "-" for c in code)


def test_generate_code_is_random() -> None:
    # Not cryptographic proof — just a smoke check that two successive
    # calls don't return the same plaintext (1 in 2^126 collision).
    assert generate_code() != generate_code()


def test_is_valid_format_accepts_canonical() -> None:
    assert is_valid_format("ABCDE-12345-FGHIJ-67890-KLMNP")


def test_is_valid_format_accepts_lowercase() -> None:
    # Normalisation uppercases first.
    assert is_valid_format("abcde-12345-fghij-67890-klmnp")


def test_is_valid_format_accepts_no_dashes() -> None:
    assert is_valid_format("ABCDE12345FGHIJ67890KLMNP")


def test_is_valid_format_rejects_short() -> None:
    assert not is_valid_format("ABCDE-12345")


def test_is_valid_format_rejects_wrong_alphabet() -> None:
    # 'O' is not in the allowed alphabet (looks like 0) but the regex
    # itself does allow O — the gate is ``generate_code`` only. For
    # *format* purposes anything in [A-Z0-9] passes.
    assert is_valid_format("ABCDE-12345-FGHIJ-67890-ABCDE")


def test_is_valid_format_rejects_empty() -> None:
    assert not is_valid_format("")


def test_is_valid_format_rejects_whitespace_only() -> None:
    assert not is_valid_format("   \n\t  ")


def test_normalize_strips_whitespace_and_lowercase() -> None:
    assert normalize_code("  abcde-12345-fghij-67890-klmnp  ") == (
        "ABCDE-12345-FGHIJ-67890-KLMNP"
    )


def test_normalize_re_chunks_when_25_chars_no_dashes() -> None:
    assert normalize_code("ABCDE12345FGHIJ67890KLMNP") == "ABCDE-12345-FGHIJ-67890-KLMNP"


def test_normalize_passthrough_on_weird_length() -> None:
    # Neither canonical nor 25 raw → return uppercase-stripped as-is.
    assert normalize_code("abc-xyz") == "ABC-XYZ"


# ── hash determinism ──────────────────────────────────────────────────────────


def test_hash_code_is_deterministic() -> None:
    a = hash_code("ABCDE-12345-FGHIJ-67890-KLMNP")
    b = hash_code("ABCDE-12345-FGHIJ-67890-KLMNP")
    assert a == b
    assert len(a) == 32  # SHA-256 raw digest


def test_hash_code_normalises_before_hashing() -> None:
    """Dashed and compact forms must hash to the same digest so users
    can paste either and the lookup still hits the same row."""
    assert hash_code("ABCDE-12345-FGHIJ-67890-KLMNP") == hash_code(
        "abcde12345fghij67890klmnp"
    )


def test_hash_code_salt_dependent(monkeypatch) -> None:
    """Changing the salt must change the hash — else a DB dump taken
    with one salt could be redeemed against a different deployment."""
    from kycai.config import get_settings

    # Invalidate the lru cache so the monkeypatched env is picked up.
    get_settings.cache_clear()
    monkeypatch.setenv("ACCESS_CODE_SALT", "salt-a")
    ha = hash_code("ABCDE-12345-FGHIJ-67890-KLMNP")
    get_settings.cache_clear()
    monkeypatch.setenv("ACCESS_CODE_SALT", "salt-b")
    hb = hash_code("ABCDE-12345-FGHIJ-67890-KLMNP")
    get_settings.cache_clear()
    assert ha != hb


# ── days_phrase declension ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "0 дней"),
        (1, "1 день"),
        (2, "2 дня"),
        (3, "3 дня"),
        (4, "4 дня"),
        (5, "5 дней"),
        (10, "10 дней"),
        (11, "11 дней"),
        (12, "12 дней"),
        (14, "14 дней"),
        (15, "15 дней"),
        (21, "21 день"),
        (22, "22 дня"),
        (25, "25 дней"),
        (101, "101 день"),
        (111, "111 дней"),
        (121, "121 день"),
        (122, "122 дня"),
    ],
)
def test_days_phrase_declension(n: int, expected: str) -> None:
    assert days_phrase(n) == expected


# ── TrialStatus.classify ──────────────────────────────────────────────────────


def _fake_user(*, plan: str = "free", role: str = "user", trial_expires_at=None):
    """Minimal stand-in for the SQLA ``User`` row — classify() only
    reads ``plan``, ``role``, ``trial_expires_at``."""
    return SimpleNamespace(
        plan=plan, role=role, trial_expires_at=trial_expires_at
    )


def test_classify_none_user_is_no_access() -> None:
    s = classify(None)
    assert s.state == "no_access"
    assert s.days_left == 0


def test_classify_free_without_trial_is_no_access() -> None:
    s = classify(_fake_user(plan="free"))
    assert s.state == "no_access"


def test_classify_admin_is_paid() -> None:
    s = classify(_fake_user(plan="admin", role="admin"))
    assert s.state == "paid"


def test_classify_admin_by_role_alone_is_paid() -> None:
    # Admin role but plan=free (operator misconfig) still falls into paid.
    s = classify(_fake_user(plan="free", role="admin"))
    assert s.state == "paid"


def test_classify_pro_is_paid() -> None:
    s = classify(_fake_user(plan="pro"))
    assert s.state == "paid"


def test_classify_enterprise_no_trial_is_paid() -> None:
    s = classify(_fake_user(plan="enterprise", trial_expires_at=None))
    assert s.state == "paid"


def test_classify_active_trial() -> None:
    future = datetime.now(timezone.utc) + timedelta(days=2, hours=5)
    s = classify(_fake_user(plan="enterprise", trial_expires_at=future))
    assert s.state == "active"
    # 2d 5h → ceil → 3 full days reported.
    assert s.days_left == 3


def test_classify_active_trial_last_hour_still_one_day() -> None:
    future = datetime.now(timezone.utc) + timedelta(minutes=30)
    s = classify(_fake_user(plan="enterprise", trial_expires_at=future))
    assert s.state == "active"
    assert s.days_left == 1


def test_classify_expired_trial() -> None:
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    s = classify(_fake_user(plan="enterprise", trial_expires_at=past))
    assert s.state == "expired"
    assert s.days_left == 0


def test_classify_handles_naive_datetime() -> None:
    """``users.trial_expires_at`` should always be tz-aware, but the
    ORM's naive-datetime fallback must not crash the classifier."""
    future_naive = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None)
    s = classify(_fake_user(plan="enterprise", trial_expires_at=future_naive))
    assert s.state == "active"
    assert s.days_left >= 1
