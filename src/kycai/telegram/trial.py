"""Trial-state helpers for Telegram handlers.

Pure-presentation helpers used by ``onboarding.py`` (/start),
``session_commands.py`` (/status) and the trial-revert job to render
the remaining-days phrase with correct Russian declension, and to
classify a user's current trial state from their ``users`` row.

Trial state enum:
  * ``no_access`` — user has never redeemed a code and isn't on a
    paid plan. Onboarding should ask for a code.
  * ``active``    — ``trial_expires_at`` is in the future.
  * ``expired``   — ``trial_expires_at`` has passed; the revert job
    will catch up within a minute.
  * ``paid``      — the user is on a non-trial plan (pro / zeroclaw /
    paid-enterprise / admin). No trial UX applies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from kycai.db.models import User, UserPlan, UserRole

TrialState = Literal["no_access", "active", "expired", "paid"]


@dataclass(frozen=True)
class TrialStatus:
    state: TrialState
    expires_at: datetime | None
    days_left: int  # rounded up; 0 when state != "active"


def classify(user: User | None, *, now: datetime | None = None) -> TrialStatus:
    """Return the current trial state for *user*.

    Rules:

    * Admins are always ``paid`` — they bypass the trial flow.
    * A user without a ``trial_expires_at`` and on the ``free`` plan
      has never activated a code → ``no_access``.
    * A user on a paid plan (pro / zeroclaw / enterprise without
      ``trial_expires_at`` / admin) is ``paid``.
    * Otherwise compare ``trial_expires_at`` to ``now``.
    """
    now = now or datetime.now(timezone.utc)
    if user is None:
        return TrialStatus(state="no_access", expires_at=None, days_left=0)

    # Admins bypass the trial system.
    role = user.role.value if isinstance(user.role, UserRole) else str(user.role)
    plan = user.plan.value if isinstance(user.plan, UserPlan) else str(user.plan)
    if role == "admin" or plan == "admin":
        return TrialStatus(state="paid", expires_at=None, days_left=0)

    expires = user.trial_expires_at
    if expires is None:
        if plan in {"pro", "zeroclaw"}:
            return TrialStatus(state="paid", expires_at=None, days_left=0)
        # ``enterprise`` with NULL trial_expires_at = paid enterprise
        # (e.g. operator-assigned or future billing-invoice flow).
        if plan == "enterprise":
            return TrialStatus(state="paid", expires_at=None, days_left=0)
        return TrialStatus(state="no_access", expires_at=None, days_left=0)

    # Normalise to timezone-aware for safe comparison.
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)

    if expires <= now:
        return TrialStatus(state="expired", expires_at=expires, days_left=0)

    remaining = expires - now
    # Round UP so "завтра истекает" stays "1 день" for the entire last day.
    days_left = max(1, math.ceil(remaining.total_seconds() / 86400))
    return TrialStatus(state="active", expires_at=expires, days_left=days_left)


def days_phrase(n: int) -> str:
    """Render ``n`` with the Russian declension for "day".

    Examples:
      1  → "1 день"
      2  → "2 дня"
      5  → "5 дней"
      21 → "21 день"
      22 → "22 дня"
    """
    n = abs(int(n))
    tens = n % 100
    if 11 <= tens <= 14:
        return f"{n} дней"
    ones = n % 10
    if ones == 1:
        return f"{n} день"
    if 2 <= ones <= 4:
        return f"{n} дня"
    return f"{n} дней"
