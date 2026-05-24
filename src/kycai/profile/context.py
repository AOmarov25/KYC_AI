"""Build a compact profile context string for LLM system prompts."""

from __future__ import annotations

from kycai.db.models import UserProfile

_MAX_CHARS = 800


def build_profile_context(profile: UserProfile) -> str:
    """Return a <= 800-char summary of *profile* suitable for a system prompt."""
    name = profile.display_name or "?"
    bd = str(profile.birth_date) if profile.birth_date else "unknown"
    tz = profile.timezone or "UTC"
    lang = profile.language or "ru"

    parts = [f"User: {name}, birth_date: {bd}, timezone: {tz}, lang: {lang}"]

    if profile.goals:
        parts.append(f"Goals: {profile.goals}")

    if profile.preferences:
        prefs_str = ", ".join(f"{k}={v}" for k, v in profile.preferences.items())
        parts.append(f"Preferences: {prefs_str}")

    if profile.notes:
        parts.append(f"Notes: {profile.notes}")

    return "\n".join(parts)[:_MAX_CHARS]
