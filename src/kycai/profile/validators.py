"""Profile field validators.

Every function raises ValueError with a human-readable message on bad input
and returns the cleaned / coerced value on success.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_NAME_RE = re.compile(r"^[A-Za-zА-Яа-яёЁ0-9\s_-]+$")
_PREF_KEYS: frozenset[str] = frozenset({"style", "verbosity", "emoji", "tone", "taboo_topics"})


def validate_display_name(v: str) -> str:
    v = v.strip()
    if not 1 <= len(v) <= 40:
        raise ValueError("Name must be 1–40 characters")
    if not _NAME_RE.match(v):
        raise ValueError("Name contains invalid characters (letters, digits, spaces, - _)")
    return v


def validate_birth_date(v: str) -> date:
    try:
        d = date.fromisoformat(v.strip())
    except ValueError:
        raise ValueError("Date must be in YYYY-MM-DD format") from None
    if d >= date.today():
        raise ValueError("Birth date must be in the past")
    return d


def validate_timezone(v: str) -> str:
    v = v.strip()
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, KeyError):
        raise ValueError(f"Unknown timezone: {v!r}") from None
    return v


def validate_language(v: str) -> str:
    v = v.strip().lower()
    if v not in ("ru", "en"):
        raise ValueError("Language must be 'ru' or 'en'")
    return v


def validate_goals(v: str) -> str:
    v = v.strip()
    if len(v) > 2000:
        raise ValueError("Goals must be at most 2000 characters")
    return v


def validate_notes(v: str) -> str:
    v = v.strip()
    if len(v) > 2000:
        raise ValueError("Notes must be at most 2000 characters")
    return v


def validate_preferences(v: str | dict[str, Any]) -> dict[str, Any]:
    """Accept a dict, a JSON string, or 'key=value, …' text.

    Drops unknown keys; clamps strings > 100 chars; clamps lists > 10 items.
    """
    if isinstance(v, dict):
        raw: dict[str, Any] = v
    elif isinstance(v, str):
        raw = _parse_prefs_text(v)
    else:
        raw = {}

    result: dict[str, Any] = {}
    for k, val in raw.items():
        if k not in _PREF_KEYS:
            continue
        if isinstance(val, str) and len(val) > 100:
            val = val[:100]
        elif isinstance(val, list) and len(val) > 10:
            val = val[:10]
        result[k] = val
    return result


def _parse_prefs_text(text: str) -> dict[str, Any]:
    """Parse a JSON object string or 'key=value, key2=value2' pairs."""
    text = text.strip()
    if text.startswith("{"):
        try:
            return json.loads(text)  # type: ignore[no-any-return]
        except json.JSONDecodeError:
            pass
    result: dict[str, Any] = {}
    for part in text.split(","):
        part = part.strip()
        if "=" in part:
            k, _, val = part.partition("=")
            result[k.strip()] = val.strip()
    return result
