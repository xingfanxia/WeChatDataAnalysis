"""Time expressions for agent tools, in the backend machine's local time zone.

Accepted for `since` / `until`:
- ISO dates and datetimes: `2026-11-25`, `2026-11-25 14:30`, `2026-11-25T14:30:00`,
  `2026-11` (month), `2026` (year). A date-only `until` means the end of that day.
- Unix seconds (`1764000000`).
- Relative: `now`, `today`, `yesterday`, `3d` / `3 days ago` / `12h` / `90m` / `2w`,
  `this_week`, `last_week`, `this_month`, `last_month`, `this_year`, `last_year`,
  `last_7_days`, `last_30_days`, and the Chinese 今天/昨天/前天/本周/上周/本月/上月/今年/去年/最近N天.
A period name passed as `since` resolves to its start, as `until` to its end.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from typing import Optional

from .registry import ToolError

_REL_RE = re.compile(
    r"^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|week|weeks|mo|month|months|y|yr|year|years)(\s+ago)?$"
)
_LAST_N_RE = re.compile(r"^(?:last|past)[\s_]+(\d+)[\s_]*(day|days|d|week|weeks|w|month|months|hour|hours|h)$")
_ZH_LAST_N_RE = re.compile(r"^(?:最近|过去|近)(\d+)(天|日|周|个?星期|个?月|小时)$")

_ALIASES = {
    "今天": "today", "今日": "today", "昨天": "yesterday", "昨日": "yesterday", "前天": "day_before_yesterday",
    "本周": "this_week", "这周": "this_week", "上周": "last_week", "本月": "this_month", "这个月": "this_month",
    "上月": "last_month", "上个月": "last_month", "今年": "this_year", "去年": "last_year",
}


def _start_of_day(d: date) -> datetime:
    return datetime(d.year, d.month, d.day)


def _month_start(year: int, month: int) -> datetime:
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return datetime(year, month, 1)


def _ts(value: datetime) -> int:
    return int(time.mktime(value.timetuple()))


def period_range(name: str, now: Optional[datetime] = None) -> Optional[tuple[int, int]]:
    """Return (start, end_exclusive) epoch seconds for a named period, or None."""

    now = now or datetime.now()
    key = _ALIASES.get(name.strip(), name.strip().lower().replace("-", "_").replace(" ", "_"))
    today = _start_of_day(now.date())
    if key == "today":
        return _ts(today), _ts(today + timedelta(days=1))
    if key == "yesterday":
        return _ts(today - timedelta(days=1)), _ts(today)
    if key == "day_before_yesterday":
        return _ts(today - timedelta(days=2)), _ts(today - timedelta(days=1))
    if key in {"this_week", "last_week"}:
        monday = today - timedelta(days=today.weekday())
        if key == "last_week":
            return _ts(monday - timedelta(days=7)), _ts(monday)
        return _ts(monday), _ts(monday + timedelta(days=7))
    if key in {"this_month", "last_month"}:
        start = _month_start(now.year, now.month)
        if key == "last_month":
            prev = _month_start(now.year, now.month - 1)
            return _ts(prev), _ts(start)
        return _ts(start), _ts(_month_start(now.year, now.month + 1))
    if key in {"this_year", "last_year"}:
        year = now.year if key == "this_year" else now.year - 1
        return _ts(datetime(year, 1, 1)), _ts(datetime(year + 1, 1, 1))
    match = _LAST_N_RE.match(key.replace("_", " ")) or _LAST_N_RE.match(key)
    zh = _ZH_LAST_N_RE.match(name.strip())
    if match or zh:
        count = int((match or zh).group(1))
        unit = (match or zh).group(2)
        if unit in {"hour", "hours", "h", "小时"}:
            return _ts(now - timedelta(hours=count)), _ts(now) + 1
        if unit in {"week", "weeks", "w", "周", "星期", "个星期"}:
            count *= 7
        elif unit in {"month", "months", "月", "个月"}:
            count *= 30
        return _ts(today - timedelta(days=count - 1)), _ts(now) + 1
    return None


def _relative(text: str, now: datetime) -> Optional[int]:
    match = _REL_RE.match(text)
    if not match:
        return None
    count = int(match.group(1))
    unit = match.group(2)
    if unit in {"m", "min", "mins", "minute", "minutes"}:
        delta = timedelta(minutes=count)
    elif unit in {"h", "hr", "hrs", "hour", "hours"}:
        delta = timedelta(hours=count)
    elif unit in {"d", "day", "days"}:
        delta = timedelta(days=count)
    elif unit in {"w", "wk", "week", "weeks"}:
        delta = timedelta(weeks=count)
    elif unit in {"mo", "month", "months"}:
        delta = timedelta(days=30 * count)
    else:
        delta = timedelta(days=365 * count)
    return _ts(now - delta)


_ISO_FORMATS = (
    ("%Y-%m-%d %H:%M:%S", False),
    ("%Y-%m-%dT%H:%M:%S", False),
    ("%Y-%m-%d %H:%M", False),
    ("%Y-%m-%dT%H:%M", False),
    ("%Y/%m/%d %H:%M", False),
    ("%Y-%m-%d", True),
    ("%Y/%m/%d", True),
    ("%Y%m%d", True),
)


def parse_time(value: object, *, end: bool = False, now: Optional[datetime] = None) -> Optional[int]:
    """Parse a time expression to epoch seconds. `end=True` makes day/period values inclusive ends."""

    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    now = now or datetime.now()
    lowered = text.lower()
    if lowered == "now":
        return _ts(now)
    if re.fullmatch(r"\d{9,11}", text):
        return int(text)
    if re.fullmatch(r"\d{13}", text):
        return int(text) // 1000
    rel = _relative(lowered, now)
    if rel is not None:
        return rel
    period = period_range(text, now)
    if period is not None:
        return period[1] - 1 if end else period[0]
    cleaned = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", text)
    for fmt, date_only in _ISO_FORMATS:
        try:
            parsed = datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
        if date_only and end:
            return _ts(parsed + timedelta(days=1)) - 1
        return _ts(parsed)
    if re.fullmatch(r"\d{4}-\d{1,2}", text):
        year, month = (int(p) for p in text.split("-"))
        if not 1 <= month <= 12:
            raise ToolError(f"Invalid month in {text!r}.")
        return _ts(_month_start(year, month + 1)) - 1 if end else _ts(_month_start(year, month))
    if re.fullmatch(r"\d{4}", text):
        year = int(text)
        return _ts(datetime(year + 1, 1, 1)) - 1 if end else _ts(datetime(year, 1, 1))
    raise ToolError(
        f"Cannot parse time {text!r}. Use an ISO date/datetime (2026-11-25, 2026-11-25 14:30), "
        "a period (today, yesterday, this_week, last_week, this_month, last_month, last_7_days) "
        "or a relative offset (3d, 12h, 2w)."
    )


def resolve_range(arguments: dict, *, since_key: str = "since", until_key: str = "until") -> tuple[Optional[int], Optional[int]]:
    """Resolve `since`/`until` (and an optional `period`) into an inclusive epoch range."""

    since = until = None
    period = arguments.get("period")
    if period:
        rng = period_range(str(period))
        if rng is None:
            start = parse_time(period)
            end_ = parse_time(period, end=True)
            if start is None:
                raise ToolError(f"Unknown period {period!r}.")
            rng = (start, end_ + 1)
        since, until = rng[0], rng[1] - 1
    if arguments.get(since_key) not in (None, ""):
        since = parse_time(arguments.get(since_key))
    if arguments.get(until_key) not in (None, ""):
        until = parse_time(arguments.get(until_key), end=True)
    if since is not None and until is not None and since > until:
        raise ToolError("`since` is after `until`.")
    return since, until


def format_ts(ts: object, *, seconds: bool = False) -> str:
    try:
        value = int(ts or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if value > 10**12:
        value //= 1000
    return time.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M", time.localtime(value))


def local_tz_label() -> str:
    offset = -time.altzone if time.localtime().tm_isdst > 0 else -time.timezone
    sign = "+" if offset >= 0 else "-"
    offset = abs(offset)
    return f"UTC{sign}{offset // 3600:02d}:{offset % 3600 // 60:02d}"


TIME_ARG_HELP = (
    "ISO date/datetime (2026-11-25, 2026-11-25 14:30), unix seconds, a period "
    "(today, yesterday, this_week, last_week, this_month, last_month, last_7_days, 本周, 上周) "
    "or a relative offset (3d, 12h, 2w). Local time of the computer running WeChat."
)
