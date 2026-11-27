"""Conservative field-date adapter over project HistoricalDate and dateparser."""

import re
from datetime import datetime
from functools import lru_cache

from genealogy_matching.models import HistoricalDate
from pydantic import ValidationError

UNKNOWN_VALUES = frozenset(
    {
        "",
        "?",
        "-",
        "—",
        "–",
        "неизвестно",
        "неизвестен",
        "неизвестна",
        "неизвестный",
        "неизвестная",
        "неизвестные",
        "не указан",
        "не указана",
        "не указано",
        "не установлен",
        "не установлена",
        "не установлено",
        "неразборчиво",
        "нет сведений",
        "нет данных",
        "неизв.",
    }
)


@lru_cache(maxsize=1)
def _months():
    from dateparser.languages import default_loader

    locale = default_loader.get_locale("ru")
    return frozenset(
        word
        for month in (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        )
        for word in locale.info[month]
    )


@lru_cache(maxsize=1)
def _parser():
    from dateparser import DateDataParser

    return DateDataParser(
        languages=["ru"],
        settings={
            "DATE_ORDER": "DMY",
            "STRICT_DATE_ORDER": "all",
            "PREFER_LOCALE_DATE_ORDER": False,
            "REQUIRE_PARTS": ["year"],
            "PARSERS": ["absolute-time"],
            "RELATIVE_BASE": datetime(2000, 1, 1),
            "TIMEZONE": "UTC",
            "RETURN_AS_TIMEZONE_AWARE": False,
        },
    )


def historical_date(text: str | None, original: str) -> HistoricalDate:
    unknown = HistoricalDate(original=original)
    if text is None:
        return unknown
    value = " ".join(text.casefold().split())
    if value in UNKNOWN_VALUES or "?" in value:
        return unknown
    calendar = "unknown"
    for pattern, name in (
        (r"\s*\(?\s*(?:по старому стилю|ст\.?\s*ст\.?|юлианский)\s*\)?$", "julian"),
        (r"\s*\(?\s*(?:по новому стилю|н\.?\s*ст\.?|григорианский)\s*\)?$", "gregorian"),
    ):
        if re.search(pattern, value):
            calendar = name
            value = re.sub(pattern, "", value).strip()
            break
    approximate = bool(re.match(r"^(?:около|ок\.|примерно|приблизительно|~)\s*", value))
    value = re.sub(r"^(?:около|ок\.|примерно|приблизительно|~)\s*", "", value)
    value = re.sub(r"\s*г(?:ода|оду|г\.?|\.)?\s*$", "", value).strip()
    if re.match(r"^(?:до|после|не ранее|не позднее)\b", value):
        return HistoricalDate(original=original, calendar=calendar)
    pair = re.fullmatch(r"(\d{4})\s*[-–—/]\s*(\d{4})", value)
    if not pair:
        pair = re.fullmatch(r"(?:между\s+(.+)\s+и\s+(.+)|с\s+(.+)\s+по\s+(.+))", value)
    if pair:
        ends = [v for v in pair.groups() if v is not None]
        left = historical_date(ends[0], ends[0])
        right = historical_date(ends[1], ends[1])
        styles = {d.calendar for d in (left, right) if d.calendar != "unknown"}
        if calendar != "unknown":
            styles.add(calendar)
        if len(styles) > 1:
            return unknown
        if left.value and right.value and not approximate:
            try:
                return HistoricalDate(
                    precision="range",
                    earliest=left.value,
                    latest=right.value,
                    original=original,
                    calendar=calendar,
                )
            except ValidationError:
                pass
        return HistoricalDate(original=original, calendar=calendar)
    if re.fullmatch(r"[а-яё]+", value) and value in _months():
        return HistoricalDate(
            value=value,
            precision="approximate" if approximate else "exact",
            original=original,
            calendar=calendar,
        )
    normalized = None
    if re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        normalized = value
    else:
        numeric = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", value)
        if numeric:
            day, month, year = map(int, numeric.groups())
            normalized = f"{year:04}-{month:02}-{day:02}"
        elif re.fullmatch(r"\d{1,2}[./]\d{4}", value):
            month, year = map(int, re.split(r"[./]", value))
            normalized = f"{year:04}-{month:02}"
        elif re.fullmatch(r"(?:\d{1,2}\s+)?[а-яё]+\s+\d{4}", value):
            month_word = re.search(r"[а-яё]+", value).group()
            if month_word not in _months():
                return HistoricalDate(original=original, calendar=calendar)
            parsed = _parser().get_date_data(value)
            if parsed.date_obj is not None and parsed.period in {"month", "day", "year"}:
                fmt = {"month": "%Y-%m", "day": "%Y-%m-%d", "year": "%Y"}[parsed.period]
                normalized = parsed.date_obj.strftime(fmt)
    if normalized is None:
        return HistoricalDate(original=original, calendar=calendar)
    try:
        return HistoricalDate(
            value=normalized,
            precision="approximate" if approximate else "exact",
            original=original,
            calendar=calendar,
        )
    except ValidationError:
        return HistoricalDate(original=original, calendar=calendar)
