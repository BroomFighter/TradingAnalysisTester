"""UTC storage, Dubai display, Prague daily reset.

All candle timestamps in this app are timezone-aware UTC datetimes.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from zoneinfo import ZoneInfo

UTC = timezone.utc
DUBAI = ZoneInfo("Asia/Dubai")
PRAGUE = ZoneInfo("Europe/Prague")

TIMEFRAME_MINUTES = {"M5": 5, "M15": 15, "H1": 60, "H4": 240, "D1": 1440}


def now_utc() -> datetime:
    return datetime.now(tz=UTC)


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime rejected; times must carry a timezone")
    return dt.astimezone(UTC)


def to_dubai(dt: datetime) -> datetime:
    return to_utc(dt).astimezone(DUBAI)


def dubai_str(dt: datetime) -> str:
    return to_dubai(dt).strftime("%Y-%m-%d %H:%M Dubai")


def prague_midnight_utc(day: date) -> datetime:
    """The UTC instant of 00:00 Prague time on `day` (handles CET/CEST)."""
    local = datetime.combine(day, time(0, 0), tzinfo=PRAGUE)
    return local.astimezone(UTC)


def dubai_midnight_utc(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=DUBAI).astimezone(UTC)


def last_reset_utc(now: datetime | None = None, tz: ZoneInfo = PRAGUE) -> datetime:
    """Most recent local midnight at or before `now`, returned in UTC."""
    now = to_utc(now or now_utc()).astimezone(tz)
    return datetime.combine(now.date(), time(0, 0), tzinfo=tz).astimezone(UTC)


def next_reset_utc(now: datetime | None = None, tz: ZoneInfo = PRAGUE) -> datetime:
    now_utc_ = to_utc(now or now_utc())
    local = now_utc_.astimezone(tz)
    tomorrow = local.date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(0, 0), tzinfo=tz).astimezone(UTC)


def local_midnight(day: date, tz_name: str) -> datetime:
    tz = ZoneInfo(tz_name)
    return datetime.combine(day, time(0, 0), tzinfo=tz)


def floor_time(dt: datetime, minutes: int) -> datetime:
    """Floor a UTC timestamp to a candle boundary."""
    dt = to_utc(dt)
    epoch = int(dt.timestamp())
    step = minutes * 60
    return datetime.fromtimestamp(epoch - epoch % step, tz=UTC)


def tf_delta(tf: str) -> timedelta:
    return timedelta(minutes=TIMEFRAME_MINUTES[tf])


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)
