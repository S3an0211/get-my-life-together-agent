"""Small, dependency-free parser for the time phrases people actually type.

Supported (case-insensitive), anywhere at the end of a message:
    in 20m / in 2h / in 1h30m / in 45 min / in 2 hours
    at 18:30 / 18:30 / 6pm / 6:15pm / at 9am
    today 5pm / tonight / tomorrow / tomorrow 9am / tmr 9 / mon 10am / friday
    noon / midnight

`split_when(text, now)` returns (title_without_time, aware_datetime_or_None).
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5, "sun": 6, "sunday": 6,
}
DEFAULT_DAY_TIME = time(9, 0)
TONIGHT = time(20, 0)

_REL = re.compile(
    r"\bin\s+(?:(?P<h>\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours))?\s*"
    r"(?:(?P<m>\d+)\s*(?:m|min|mins|minute|minutes))?\s*$",
    re.I,
)
_CLOCK = r"(?P<hh>\d{1,2})(?::(?P<mm>\d{2}))?\s*(?P<ampm>am|pm)?"
_DAY = r"(?P<day>today|tonight|tomorrow|tmr|tmrw|" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")"
_ABS = re.compile(
    rf"(?:\b(?:on\s+)?{_DAY}\b)?\s*(?:\b(?:at|@)\s*)?(?:(?P<word>noon|midnight)|\b{_CLOCK})?\s*$",
    re.I,
)


def _clock(hh: str, mm: str | None, ampm: str | None) -> time | None:
    h, m = int(hh), int(mm or 0)
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ampm.lower() == "pm" else 0)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return time(h, m)


def split_when(text: str, now: datetime) -> tuple[str, datetime | None]:
    text = text.strip()
    tz = now.tzinfo or ZoneInfo("UTC")

    m = _REL.search(text)
    if m and (m.group("h") or m.group("m")):
        delta = timedelta(hours=float(m.group("h") or 0), minutes=int(m.group("m") or 0))
        return text[: m.start()].strip(" ,-"), (now + delta).replace(second=0, microsecond=0)

    m = _ABS.search(text)
    if not m or not (m.group("day") or m.group("word") or m.group("hh")):
        return text, None

    # A bare number at the end ("call mom 3") is ambiguous; require am/pm, a colon, "at" or a day.
    has_marker = bool(re.search(r"\b(at|@)\s*" + r"[\d]", m.group(0), re.I))
    if m.group("hh") and not (m.group("mm") or m.group("ampm") or m.group("day") or has_marker):
        return text, None

    if m.group("word"):
        t = time(12, 0) if m.group("word").lower() == "noon" else time(0, 0)
    elif m.group("hh"):
        t = _clock(m.group("hh"), m.group("mm"), m.group("ampm"))
        if t is None:
            return text, None
    else:
        t = None

    local_now = now.astimezone(tz)
    day_word = (m.group("day") or "").lower()
    base = local_now.date()
    explicit_day = True
    if day_word in ("", "today"):
        explicit_day = bool(day_word)
    elif day_word == "tonight":
        t = t or TONIGHT
    elif day_word in ("tomorrow", "tmr", "tmrw"):
        base += timedelta(days=1)
    else:
        ahead = (WEEKDAYS[day_word] - base.weekday()) % 7 or 7
        base += timedelta(days=ahead)

    if t is None:
        t = DEFAULT_DAY_TIME
    if t.hour < 12 and m.group("hh") and not m.group("ampm") and day_word == "tonight":
        t = time(t.hour + 12, t.minute)

    when = datetime.combine(base, t, tzinfo=tz)
    if not explicit_day and when <= local_now:
        when += timedelta(days=1)  # "6pm" after 6pm means tomorrow
    title = text[: m.start()].strip(" ,-")
    return title, when


def fmt_local(dt: datetime | None, tz: ZoneInfo, now: datetime | None = None) -> str:
    if dt is None:
        return "no time"
    local = dt.astimezone(tz)
    today = (now or datetime.now(tz)).astimezone(tz).date()
    if local.date() == today:
        day = "today"
    elif local.date() == today + timedelta(days=1):
        day = "tomorrow"
    elif local.date() == today - timedelta(days=1):
        day = "yesterday"
    else:
        day = local.strftime("%a %b %d")
    return f"{day} {local.strftime('%H:%M')}"
