"""Формат даты/времени с учётом timezone и локали (ru/en)."""
from datetime import datetime
from zoneinfo import ZoneInfo

# ru: DD.MM.YYYY / en: MM/DD/YYYY
DATETIME_FMT_BY_LANG = {
    "ru": "%d.%m.%Y %H:%M",
    "en": "%m/%d/%Y %I:%M %p",
}
DATE_FMT_BY_LANG = {
    "ru": "%d.%m.%Y",
    "en": "%m/%d/%Y",
}


def _convert_tz(dt: datetime, timezone_str: str | None) -> datetime:
    if not timezone_str:
        return dt
    try:
        tz = ZoneInfo(timezone_str)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        return dt.astimezone(tz)
    except Exception:
        return dt


def format_datetime(
    dt: datetime | None,
    timezone_str: str | None = None,
    lang: str | None = None,
) -> str:
    if not dt:
        return "—"
    dt = _convert_tz(dt, timezone_str)
    fmt = DATETIME_FMT_BY_LANG.get(lang or "ru", DATETIME_FMT_BY_LANG["ru"])
    return dt.strftime(fmt)


def format_date(
    dt: datetime | None,
    timezone_str: str | None = None,
    lang: str | None = None,
) -> str:
    if not dt:
        return "—"
    dt = _convert_tz(dt, timezone_str)
    fmt = DATE_FMT_BY_LANG.get(lang or "ru", DATE_FMT_BY_LANG["ru"])
    return dt.strftime(fmt)
